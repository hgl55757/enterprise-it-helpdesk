import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from helpdesk import settings as helpdesk_settings
from helpdesk.decorators import (
    is_helpdesk_staff,
)
from helpdesk.lib import (
    process_attachments,
    safe_template_context,
    validate_ticket_owner,
)
from helpdesk.models import (
    FollowUp,
    Ticket,
    TicketCC,
)
from helpdesk.signals import update_ticket_done
from helpdesk.user import HelpdeskUser
from helpdesk.workflow import (
    WorkflowConflict,
    validate_owner_change,
    validate_queue_change,
    validate_resolution_details,
    validate_status_change,
)
from itservice.sla_events import defer_ticket_sla

User = get_user_model()

# 匹配 #42 形式的工单引用，跳过 &#39; 一类 HTML 实体。
TICKET_REF_RE = re.compile(r"(?:[^&]|\b|^)#(\d+)\b")


def create_ticket_backlinks(source_ticket, followup, user=None):
    if not helpdesk_settings.HELPDESK_ENABLE_BACKLINKS:
        # 功能已关闭时不执行。
        return

    if not (user and hasattr(user, "is_authenticated") and user.is_authenticated):
        return

    text = followup.comment or ""
    referenced_ids = set()
    for match in TICKET_REF_RE.finditer(text):
        try:
            ticket_id = int(match.group(1))
        except ValueError:
            continue
        if ticket_id != source_ticket.id:
            referenced_ids.add(ticket_id)

    if not referenced_ids:
        return

    referenced_tickets = Ticket.objects.filter(id__in=referenced_ids).select_related(
        "queue"
    )

    huser = HelpdeskUser(user)
    referenced_tickets = [t for t in referenced_tickets if huser.can_access_ticket(t)]

    if not referenced_tickets:
        return

    backlink_title = _("Referenced in ticket #%(ticket_id)s") % {
        "ticket_id": source_ticket.id
    }
    already_linked = set(
        FollowUp.objects.filter(
            ticket__in=referenced_tickets, title=backlink_title
        ).values_list("ticket_id", flat=True)
    )

    for ref_ticket in referenced_tickets:
        if ref_ticket.id in already_linked:
            continue
        FollowUp.objects.create(
            ticket=ref_ticket,
            title=backlink_title,
            date=timezone.now(),
            public=False,
            user=user,
        )


def add_staff_subscription(user: User, ticket: Ticket) -> None:
    """
    配置允许，且用户已认证并为工作人员时，自动将其添加为工单关注者。
    """
    if (
        helpdesk_settings.HELPDESK_AUTO_SUBSCRIBE_ON_TICKET_RESPONSE
        and user.is_authenticated
        and return_ticketccstring_and_show_subscribe(user, ticket)[1]
    ):
        subscribe_to_ticket_updates(ticket, user.id)


def return_ticketccstring_and_show_subscribe(user, ticket):
    """
    供 view_ticket() 和 followup_edit() 使用。
    """
    # 生成 ticketcc_string，并检查当前用户是否已关注。
    username = user.get_username().upper()
    try:
        useremail = user.email.upper()
    except AttributeError:
        useremail = ""
    strings_to_check = []
    strings_to_check.append(username)
    strings_to_check.append(useremail)

    ticketcc_string = ""
    all_ticketcc = ticket.ticketcc_set.all()
    counter_all_ticketcc = len(all_ticketcc) - 1
    show_subscribe = True
    for i, ticketcc in enumerate(all_ticketcc):
        ticketcc_this_entry = str(ticketcc.display)
        ticketcc_string += ticketcc_this_entry
        if i < counter_all_ticketcc:
            ticketcc_string += ", "
        if strings_to_check.__contains__(ticketcc_this_entry.upper()):
            show_subscribe = False

    # 检查当前用户是否为提交人或处理人。
    assignedto_username = str(ticket.assigned_to).upper()
    strings_to_check = []
    if ticket.submitter_email is not None:
        submitter_email = ticket.submitter_email.upper()
        strings_to_check.append(submitter_email)
    strings_to_check.append(assignedto_username)
    if strings_to_check.__contains__(username) or strings_to_check.__contains__(
        useremail
    ):
        show_subscribe = False

    return ticketcc_string, show_subscribe


def subscribe_to_ticket_updates(
    ticket, user_id=None, email=None, can_view=True, can_update=False
):
    if ticket is not None:
        queryset = TicketCC.objects.filter(ticket=ticket, user_id=user_id, email=email)

        # 避免重复创建关注记录。
        if queryset.count() > 0:
            return queryset.first()

        if user_id is None and len(email) < 5:
            raise ValidationError(
                _(
                    "When you add somebody on Cc, you must provide either a User or a valid email. Email: {}"
                ).format(email)
            )

        return ticket.ticketcc_set.create(
            user_id=user_id, email=email, can_view=can_view, can_update=can_update
        )


def get_and_set_ticket_status(
    new_status: int, ticket: Ticket, follow_up: FollowUp
) -> tuple[str, int]:
    """
    比较旧状态与新状态，按需更新处理记录标题。
    返回旧状态的显示文字和状态代码字符串。
    """
    old_status_str = ticket.get_status_display()
    old_status = ticket.status
    if new_status != ticket.status:
        ticket.status = new_status
        # 在核心事务最后统一保存，SLA先以同一事件时间记录响应与终态。
        follow_up.new_status = new_status
        if follow_up.title:
            follow_up.title += f" and {ticket.get_status_display()}"
        else:
            follow_up.title = f"{ticket.get_status_display()}"

    if not follow_up.title:
        if follow_up.comment:
            follow_up.title = _("Comment")
        else:
            follow_up.title = _("Updated")

    follow_up.save()
    return old_status_str, old_status


def process_email_notifications_for_ticket_update(
    public: bool,
    ticket: Ticket,
    follow_up: FollowUp,
    context: dict,
    messages_sent_to: set[str],
    files: list[tuple[str, str]],
    reassigned: bool = False,
    sent_to: set[str] | None = None,
):
    """
    工单发生更新时发送邮件通知。
    """
    # 配置已启用且记录为私有时，跳过全部邮件通知。
    if helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS and not public:
        return

    template_prefix = get_email_template_prefix(reassigned, follow_up)
    if helpdesk_settings.HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES or (
        public
        and (
            follow_up.comment
            or (follow_up.new_status in (Ticket.RESOLVED_STATUS, Ticket.CLOSED_STATUS))
        )
    ):
        submitter_prefix = "updated_" if reassigned else template_prefix
        messages_sent_to.update(
            ticket.send(
                {
                    "submitter": (submitter_prefix + "submitter", context),
                },
                dont_send_to=messages_sent_to,
                sent_to=sent_to,
                fail_silently=True,
                files=files,
            )
        )
    if ticket.assigned_to and (
        ticket.assigned_to.usersettings_helpdesk.email_on_ticket_change
        or (
            reassigned
            and ticket.assigned_to.usersettings_helpdesk.email_on_ticket_assign
        )
    ):
        messages_sent_to.update(
            ticket.send(
                {"assigned_to": (template_prefix + "owner", context)},
                dont_send_to=messages_sent_to,
                sent_to=sent_to,
                fail_silently=True,
                files=files,
            )
        )

    messages_sent_to.update(
        ticket.send(
            {"ticket_cc": (template_prefix + "cc", context)},
            dont_send_to=messages_sent_to,
            sent_to=sent_to,
            fail_silently=True,
            files=files,
        )
    )


def get_email_template_prefix(reassigned, follow_up: FollowUp) -> str:
    if reassigned:
        return "assigned_"
    elif follow_up.new_status == Ticket.RESOLVED_STATUS:
        return "resolved_"
    elif follow_up.new_status == Ticket.CLOSED_STATUS:
        return "closed_"
    else:
        return "updated_"


@transaction.atomic
@defer_ticket_sla
def update_ticket(
    user,
    ticket,
    title=None,
    comment="",
    files=None,
    public=False,
    owner=-1,
    priority=-1,
    queue=-1,
    new_status=None,
    time_spent=None,
    due_date=None,
    new_checklists=None,
    message_id=None,
    customfields_form=None,
    submitter_reply=False,
    handoff_reason="",
    expected_owner=None,
    queue_change_reason="",
    sla_event_kind="reply",
):
    # 先校验，再写记录；核心锁使受控接手与更新处于同一事务。
    actual = Ticket.objects.select_for_update().get(pk=ticket.pk)
    if (
        actual.queue_id != ticket.queue_id
        or actual.assigned_to_id != ticket.assigned_to_id
        or actual.status != ticket.status
        or actual.modified != ticket.modified
    ):
        raise WorkflowConflict(
            _("The ticket changed while you were editing. Refresh before saving.")
        )
    new_status = validate_status_change(
        ticket, ticket.status if new_status is None else new_status
    )
    validate_owner_change(ticket, user, owner, handoff_reason, expected_owner)
    queue = validate_queue_change(ticket, user, queue, queue_change_reason)
    # 允许在评论中使用受控的 ticket 和 queue 模板上下文。
    context = safe_template_context(ticket)
    if title is None:
        title = ticket.title
    if priority == -1:
        priority = ticket.priority
    if queue == -1:
        queue = ticket.queue.id
    if new_status is None:
        new_status = ticket.status
    if new_checklists is None:
        new_checklists = {}

    from django.template import engines

    template_func = engines["django"].from_string
    # 先中和模板标记，防止执行不允许的标签；分两步替换，避免语法冲突导致第一步结果再次被第二步修改。
    comment = comment.replace("{%", "X-HELPDESK-COMMENT-VERBATIM").replace(
        "%}", "X-HELPDESK-COMMENT-ENDVERBATIM"
    )
    comment = comment.replace(
        "X-HELPDESK-COMMENT-VERBATIM", "{% verbatim %}{%"
    ).replace("X-HELPDESK-COMMENT-ENDVERBATIM", "%}{% endverbatim %}")
    # 渲染已中和标记的模板。
    comment = template_func(comment).render(context)
    validate_resolution_details(ticket, new_status, comment)
    comment_for_notification = comment
    if (
        owner not in (-1, 0)
        and owner != ticket.assigned_to_id
        and (handoff_reason or "").strip()
    ):
        # 交接原因作为普通文本保存，不执行其中可能出现的模板标记。
        comment += "\n\n" + _("Handoff reason: ") + handoff_reason.strip()

    # 先验证显式的新分派，失败前不能写入处理记录或状态。
    # 未修改的历史处理人不阻止补充评论，管理员可另行转派或清空。
    new_owner = None
    if owner not in (-1, 0) and owner != ticket.assigned_to_id:
        try:
            new_owner = validate_ticket_owner(User.objects.get(pk=owner))
        except User.DoesNotExist:
            raise ValidationError(
                _("Select an active user eligible for ticket assignment.")
            ) from None

    if owner == -1 and ticket.assigned_to:
        owner = ticket.assigned_to.id

    f = FollowUp(
        ticket=ticket,
        date=timezone.now(),
        comment=comment,
        time_spent=time_spent,
        message_id=message_id,
        title=title,
    )

    if is_helpdesk_staff(user) or (
        submitter_reply and user.is_authenticated and ticket.submitter_id == user.pk
    ):
        f.user = user

    f.public = public

    reassigned = False

    old_owner = ticket.assigned_to
    if owner != -1:
        if owner != 0 and (
            (ticket.assigned_to and owner != ticket.assigned_to.id)
            or not ticket.assigned_to
        ):
            new_user = new_owner
            f.title = _("Assigned to %(username)s") % {
                "username": new_user.get_username(),
            }
            ticket.assigned_to = new_user
            reassigned = True
        # 用户将处理人改为“未分配”。
        elif owner == 0 and ticket.assigned_to is not None:
            f.title = _("Unassigned")
            ticket.assigned_to = None

    old_status_str, old_status = get_and_set_ticket_status(new_status, ticket, f)

    files = process_attachments(f, files, allow_partial=False) if files else []

    if title and title != ticket.title:
        f.ticketchange_set.create(
            field=_("Title"),
            old_value=ticket.title,
            new_value=title,
        )
        ticket.title = title

    if new_status != old_status:
        f.ticketchange_set.create(
            field=_("Status"),
            old_value=old_status_str,
            new_value=ticket.get_status_display(),
        )

    if ticket.assigned_to != old_owner:
        f.ticketchange_set.create(
            field=_("Owner"),
            old_value=old_owner,
            new_value=ticket.assigned_to if ticket.assigned_to else _("Unassigned"),
        )

    if priority != ticket.priority:
        f.ticketchange_set.create(
            field=_("Priority"),
            old_value=ticket.priority,
            new_value=priority,
        )
        ticket.priority = priority

    if queue != ticket.queue.id:
        # 转组原因独立内部保存，不能因同次回复公开而进入员工页面或邮件正文。
        queue_audit = FollowUp(
            ticket=ticket,
            user=user,
            public=False,
            title="工单转队列",
            comment=queue_change_reason.strip(),
            date=f.date,
            time_spent=timedelta(0),
        )
        # 同一次动作的内部说明不再计一份工时。FollowUp.save() 会对零值
        # 自动计时，因此直接插入这条审计；主回复 f 已负责更新时间及工时。
        FollowUp.objects.bulk_create([queue_audit])
        queue_audit.ticketchange_set.create(
            field=_("Queue"),
            old_value=ticket.queue.id,
            new_value=queue,
        )
        ticket.queue_id = queue

    if due_date and due_date != ticket.due_date:
        f.ticketchange_set.create(
            field=_("Due on"),
            old_value=ticket.due_date,
            new_value=due_date,
        )
        ticket.due_date = due_date

    # 保存自定义字段及工单变更记录。
    if customfields_form and customfields_form.is_valid():
        customfields_form.save(followup=f)

    for checklist in ticket.checklists.all():
        if checklist.id not in new_checklists:
            continue
        new_completed_tasks = new_checklists[checklist.id]
        for task in checklist.tasks.all():
            changed = None

            # 尚未完成时添加完成标记。
            if not task.completion_date and task.id in new_completed_tasks:
                task.completion_date = timezone.now()
                changed = "completed"
            # 此前已完成时移除完成标记。
            elif task.completion_date and task.id not in new_completed_tasks:
                task.completion_date = None
                changed = "uncompleted"

            # 任务状态改变时保存并添加工单变更记录。
            if changed:
                task.save(update_fields=["completion_date"])
                f.ticketchange_set.create(
                    field=f"[{checklist.name}] {task.description}",
                    old_value=_("To do") if changed == "completed" else _("Completed"),
                    new_value=_("Completed") if changed == "completed" else _("To do"),
                )

    should_update_resolution = (
        new_status == Ticket.RESOLVED_STATUS and old_status != new_status
    ) or (
        new_status == Ticket.CLOSED_STATUS
        and old_status != new_status
        and (
            ticket.resolution is None
            or (old_status == Ticket.REOPENED_STATUS and bool(comment))
        )
    )
    # 提交人补充说明只新增处理记录，不覆盖工作人员填写的解决方案。
    if should_update_resolution and public and not submitter_reply:
        ticket.resolution = comment

    # 上方可能已修改工单，因此用最新工单重新创建上下文。
    context = safe_template_context(ticket)
    context.update(
        resolution=ticket.resolution,
        # 未公开的交接原因保存在记录中，不混入可能发送给提交人的通知正文。
        comment=comment_for_notification
        if handoff_reason and not public
        else f.comment,
    )

    from itservice.sla import record_update

    record_update(
        ticket,
        followup=f,
        actor=user,
        comment=comment_for_notification,
        public=FollowUp._meta.get_field("public").to_python(f.public),
        event_kind=sla_event_kind,
        at=f.date,
        old_status=old_status,
    )

    messages_sent_to = set()
    try:
        messages_sent_to.add(user.email)
    except AttributeError:
        pass
    emailed_to = set()
    process_email_notifications_for_ticket_update(
        public,
        ticket,
        f,
        context,
        messages_sent_to,
        files,
        reassigned=reassigned,
        sent_to=emailed_to,
    )
    f.email_recipients = sorted(emailed_to)
    f.save()
    ticket.save()

    create_ticket_backlinks(ticket, f, user=user if is_helpdesk_staff(user) else None)

    # 更新完成后携带处理记录发送信号，内部用于 Webhook。
    update_ticket_done.send(sender="update_ticket", followup=f)

    # 配置允许时自动添加关注者。
    add_staff_subscription(user, ticket)
    return f
