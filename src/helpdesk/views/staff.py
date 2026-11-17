"""
django-helpdesk：基于 Django、面向小型企业的工单跟踪系统。

(c) Copyright 2008-2026 Jutda. All Rights Reserved. See LICENSE for details.

views/staff.py：应用的主要业务逻辑，负责渲染面向工作人员的页面。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.handlers.wsgi import WSGIRequest
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db import transaction
from django.db.models import Case, F, Q, When
from django.forms import HiddenInput, TextInput, inlineformset_factory
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.html import escape
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST
from django.views.generic.edit import FormView, UpdateView
from rest_framework import status
from rest_framework.decorators import api_view

from helpdesk import settings as helpdesk_settings
from helpdesk.copy_followup import copy_followup
from helpdesk.decorators import (
    helpdesk_staff_member_required,
    is_helpdesk_staff,
    superuser_required,
)
from helpdesk.forms import (
    CUSTOMFIELD_DATE_FORMAT,
    ChecklistForm,
    ChecklistTemplateForm,
    CreateChecklistForm,
    EditFollowUpForm,
    EditTicketCustomFieldForm,
    EditTicketForm,
    EmailIgnoreForm,
    FormControlDeleteFormSet,
    MultipleTicketSelectForm,
    TicketCCEmailForm,
    TicketCCForm,
    TicketCCUserForm,
    TicketDependencyForm,
    TicketForm,
    TicketResolvesForm,
    UserSettingsForm,
)
from helpdesk.lib import (
    get_assignable_users,
    queue_template_context,
    safe_template_context,
    validate_ticket_owner,
)
from helpdesk.models import (
    Checklist,
    ChecklistTask,
    ChecklistTemplate,
    CustomField,
    FollowUp,
    FollowUpAttachment,
    IgnoreEmail,
    PreSetReply,
    Queue,
    SavedSearch,
    Ticket,
    TicketCC,
    TicketCustomFieldValue,
    TicketDependency,
    UserSettings,
)
from helpdesk.query import get_query_class, query_from_base64, query_to_base64
from helpdesk.sanitize import preview_csp, sanitize_email_html, sanitizer_available
from helpdesk.ticket_hold import set_ticket_hold
from helpdesk.update_ticket import (
    return_ticketccstring_and_show_subscribe,
    subscribe_to_ticket_updates,
    update_ticket,
)
from helpdesk.user import HelpdeskUser
from helpdesk.views import abstract_views
from helpdesk.views.permissions import MustBeStaffMixin
from helpdesk.workflow import WorkflowConflict, validate_status_change
from itservice.sla_display import sla_summary

from ..lib import format_time_spent
from ..templated_email import send_templated_mail

if helpdesk_settings.HELPDESK_KB_ENABLED:
    from helpdesk.models import KBItem


DATE_RE: re.Pattern = re.compile(
    r"(?P<month>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{4})$"
)

User = get_user_model()
Query = get_query_class()


def _get_queue_choices(queues):
    """
    根据给定的服务队列，生成 HTML 表单所需的 choices 选项列表。
    只有一个队列时，只返回该选项；有多个队列时，在列表开头添加空选项。
    """
    queue_choices = []
    if len(queues) > 1:
        queue_choices = [("", "--------")]
    queue_choices += [(q.id, q.title) for q in queues]
    return queue_choices


def get_user_queues(user) -> dict[str, str]:
    queues = HelpdeskUser(user).get_queues()
    return _get_queue_choices(queues)


def get_ticket_queue_choices(user, ticket):
    queues = HelpdeskUser(user).accessible_queues()
    return _get_queue_choices(
        Queue.objects.filter(
            Q(pk=ticket.queue_id) | Q(pk__in=[q.pk for q in queues])
        ).distinct()
    )


def get_form_extra_kwargs(user) -> dict[str, object]:
    return {
        "assignable_users": get_assignable_users(
            helpdesk_settings.HELPDESK_STAFF_ONLY_TICKET_OWNERS
        ),
        "queues": get_user_queues(user),
        "priorities": Ticket.PRIORITY_CHOICES,
    }


# 仪表盘模板实际使用的排序键，参见
# templates/helpdesk/include/tickets.html 和 include/unassigned.html。
# 可添加前缀 "-" 表示降序。这些值会直接传给 order_by()，
# 因此必须丢弃允许列表之外的值，否则排序字段可以跨越任意关联，
# 例如 ?una_sort=queue__email_box_pass 会按队列邮箱的明文密码排序，
# 使未分配工单的行顺序泄露其他表中敏感信息的相对关系，
# 形成排序侧信道。
DASHBOARD_ALLOWED_SORTS = {
    "created",
    "id",
    "modified",
    "priority",
    "queue",
    "status",
}

DASHBOARD_DEFAULT_SORT = "-created"


def get_dashboard_sort(request, param, default=DASHBOARD_DEFAULT_SORT):
    """
    从查询字符串读取仪表盘排序参数，仅接受允许列表中的值，否则使用 default。
    采用静默回退，避免旧书签或自定义模板中的无效参数导致页面报错。
    这与 ticket_list() 处理 sort 参数的方式保持一致。
    """
    sorting = request.GET.get(param) or default
    field = sorting.removeprefix("-")
    if field not in DASHBOARD_ALLOWED_SORTS:
        return default
    return sorting


@helpdesk_staff_member_required
def dashboard(request):
    """
    显示用户的工单概览：本人相关工单列表、按队列与状态统计的数量表，
    以及可由工作人员主动领取的未分配工单列表。
    """
    # 从用户设置中获取每页工单数量
    if request.user.is_authenticated and hasattr(request.user, "usersettings_helpdesk"):
        tickets_per_page = request.user.usersettings_helpdesk.tickets_per_page
    else:
        tickets_per_page = 25

    # 四张工单表各自的分页参数
    user_tickets_page = request.GET.get(_("ut_page"), 1)
    user_tickets_closed_resolved_page = request.GET.get(_("utcr_page"), 1)
    all_tickets_reported_by_current_user_page = request.GET.get(_("atrbcu_page"), 1)
    unassigned_tickets_page = request.GET.get(_("una_page"), 1)

    # 各工单表的排序参数
    user_tickets_sort = get_dashboard_sort(request, "ut_sort")
    user_tickets_closed_sort = get_dashboard_sort(request, "utcr_sort")
    all_tickets_reported_sort = get_dashboard_sort(request, "atrbcu_sort")
    unassigned_tickets_sort = get_dashboard_sort(request, "una_sort")

    huser = HelpdeskUser(request.user)
    active_tickets = Ticket.objects.select_related("queue").exclude(
        status__in=[
            Ticket.CLOSED_STATUS,
            Ticket.RESOLVED_STATUS,
            Ticket.DUPLICATE_STATUS,
        ],
    )

    # 分配给当前用户的待处理及重新打开的工单
    tickets = active_tickets.filter(
        assigned_to=request.user,
    ).order_by(user_tickets_sort)

    # 分配给当前用户的已关闭及已解决工单
    tickets_closed_resolved = (
        Ticket.objects.select_related("queue")
        .filter(
            assigned_to=request.user,
            status__in=[
                Ticket.CLOSED_STATUS,
                Ticket.RESOLVED_STATUS,
                Ticket.DUPLICATE_STATUS,
            ],
        )
        .order_by(user_tickets_closed_sort)
    )

    user_queues = huser.accessible_queues()

    unassigned_tickets = active_tickets.filter(
        assigned_to__isnull=True, queue__in=user_queues
    ).order_by(unassigned_tickets_sort)
    kbitems = None
    # 团队模式通过知识库条目分配工单，因此排除已分配给知识库条目的工单
    if helpdesk_settings.HELPDESK_TEAMS_MODE_ENABLED:
        unassigned_tickets = unassigned_tickets.filter(kbitem__isnull=True)
        kbitems = huser.get_assigned_kb_items()

    # 当前用户提交的所有工单
    all_tickets_reported_by_current_user = (
        Ticket.objects.select_related("queue")
        .filter(submitter=request.user)
        .order_by(all_tickets_reported_sort)
    )

    tickets_in_queues = Ticket.objects.filter(
        queue__in=user_queues,
    )
    basic_ticket_stats = calc_basic_ticket_stats(tickets_in_queues)

    # 下方查询构建按服务队列和工单状态划分的数量表，
    # 展示给用户，例如：
    #          待处理  已解决
    # 队列 1      10      4
    # 队列 2       4     12
    # 以下旧代码未使用，且存在 SQL 注入风险
    # queues = HelpdeskUser(request.user).get_queues().values_list('id', flat=True)
    # from_clause = """FROM    helpdesk_ticket t,
    #                 helpdesk_queue q"""
    # if queues:
    #     where_clause = """WHERE   q.id = t.queue_id AND
    #                     q.id IN (%s)""" % (",".join(("%d" % pk for pk in queues)))
    # else:
    #     where_clause = """WHERE   q.id = t.queue_id"""

    # 获取分配给当前用户的工单分页结果
    paginator = Paginator(tickets, tickets_per_page)
    try:
        tickets = paginator.page(user_tickets_page)
    except PageNotAnInteger:
        tickets = paginator.page(1)
    except EmptyPage:
        tickets = paginator.page(paginator.num_pages)

    # 获取当前用户已完成工单的分页结果
    paginator = Paginator(tickets_closed_resolved, tickets_per_page)
    try:
        tickets_closed_resolved = paginator.page(user_tickets_closed_resolved_page)
    except PageNotAnInteger:
        tickets_closed_resolved = paginator.page(1)
    except EmptyPage:
        tickets_closed_resolved = paginator.page(paginator.num_pages)

    # 获取当前用户提交工单的分页结果
    paginator = Paginator(all_tickets_reported_by_current_user, tickets_per_page)
    try:
        all_tickets_reported_by_current_user = paginator.page(
            all_tickets_reported_by_current_user_page
        )
    except PageNotAnInteger:
        all_tickets_reported_by_current_user = paginator.page(1)
    except EmptyPage:
        all_tickets_reported_by_current_user = paginator.page(paginator.num_pages)

    # 获取未分配工单的分页结果
    paginator = Paginator(unassigned_tickets, tickets_per_page)
    try:
        unassigned_tickets = paginator.page(unassigned_tickets_page)
    except PageNotAnInteger:
        unassigned_tickets = paginator.page(1)
    except EmptyPage:
        unassigned_tickets = paginator.page(paginator.num_pages)

    return render(
        request,
        "helpdesk/dashboard.html",
        {
            "user_tickets": tickets,
            "user_tickets_closed_resolved": tickets_closed_resolved,
            "unassigned_tickets": unassigned_tickets,
            "kbitems": kbitems,
            "all_tickets_reported_by_current_user": all_tickets_reported_by_current_user,
            "basic_ticket_stats": basic_ticket_stats,
            "user_tickets_sort": user_tickets_sort,
            "user_tickets_closed_sort": user_tickets_closed_sort,
            "all_tickets_reported_sort": all_tickets_reported_sort,
            "unassigned_tickets_sort": unassigned_tickets_sort,
        },
    )


def ticket_perm_check(request, ticket):
    # 只调用 can_access_ticket()。若先调用 can_access_queue()，
    # 会在检查“工单已分配给当前用户”的分支之前拒绝访问，
    # 导致用户无法打开队列权限范围之外却已分配给自己的工单，
    # 使 can_access_ticket() 中的分配判断分支无法生效。
    if not HelpdeskUser(request.user).can_access_ticket(ticket):
        raise PermissionDenied()


@helpdesk_staff_member_required
def delete_ticket(request, ticket_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)

    if request.method == "GET":
        return render(
            request,
            "helpdesk/delete_ticket.html",
            {"ticket": ticket, "next": request.GET.get("next", "home")},
        )
    else:
        ticket.delete()
        redirect_to = "helpdesk:home"
        if request.POST.get("next") == "dashboard":
            redirect_to = "helpdesk:dashboard"
        return HttpResponseRedirect(reverse(redirect_to))


@helpdesk_staff_member_required
def followup_edit(request, ticket_id, followup_id):
    """
    编辑处理记录的选项，并允许更改其所属工单。
    """
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    # 将处理记录限定到调用者刚通过权限检查的工单。
    # 若分别按两个 ID 查询，只能证明用户可访问网址中的工单，
    # 却可能把它与其他任意队列的处理记录配对，造成越权。
    followup = get_object_or_404(FollowUp, id=followup_id, ticket=ticket)

    if request.method == "GET":
        form = EditFollowUpForm(
            instance=followup,
            initial={
                "title": escape(followup.title),
                "ticket": followup.ticket,
                "comment": escape(followup.comment),
                "public": followup.public,
                "new_status": followup.new_status,
                "time_spent": format_time_spent(followup.time_spent),
            },
        )

        # 将所属工单字段的可选范围设为当前工单与所有可选的未关闭工单
        if ticket.status not in Ticket.OPEN_STATUSES:
            # 若当前工单已关闭，仍将它加入可选查询集
            form.fields["ticket"].queryset = (
                HelpdeskUser(request.user)
                .accessible_tickets()
                .filter(Q(id=ticket.id) | Q(status__in=Ticket.OPEN_STATUSES))
                .distinct()
                .order_by("-id")
            )
        else:
            # 当前工单未关闭时，只提供未关闭工单作为选项
            form.fields["ticket"].queryset = (
                HelpdeskUser(request.user)
                .accessible_tickets()
                .filter(status__in=Ticket.OPEN_STATUSES)
                .order_by("-id")
            )

        ticketcc_string = return_ticketccstring_and_show_subscribe(
            request.user, ticket
        )[0]
        return render(
            request,
            "helpdesk/followup_edit.html",
            {
                "followup": followup,
                "ticket": ticket,
                "form": form,
                "ticketcc_string": ticketcc_string,
                "ticket_attachments": get_attachments_for_ticket(ticket),
            },
        )
    elif request.method == "POST":
        # ModelForm 校验会修改 instance；使用独立实例，保留复制操作的原始来源。
        form = EditFollowUpForm(
            request.POST, instance=FollowUp.objects.get(pk=followup.pk)
        )

        # 允许编辑已关闭工单的处理记录
        original_ticket = get_object_or_404(Ticket, id=followup.ticket.id)
        form.fields["ticket"].queryset = (
            HelpdeskUser(request.user)
            .accessible_tickets()
            .filter(Q(id=original_ticket.id) | Q(status__in=Ticket.OPEN_STATUSES))
            .distinct()
        )

        if form.is_valid() and form.cleaned_data["copy_to_ticket"]:
            destination = form.cleaned_data["ticket"]
            if destination.pk == ticket.pk:
                form.add_error("ticket", _("Choose another ticket for the copy."))
            else:
                try:
                    copied = copy_followup(
                        followup,
                        destination,
                        request.user,
                        title=form.cleaned_data["title"],
                        comment=form.cleaned_data["comment"],
                        public=form.cleaned_data["public"],
                    )
                except OSError:
                    form.add_error(
                        None, _("Unable to copy the attachments. No copy was created.")
                    )
                else:
                    return HttpResponseRedirect(copied.get_absolute_url())
        elif form.is_valid():
            # 直接修改原记录；若复制后删除旧记录，会丢失邮件消息 ID，
            # 且关联的 TicketChange 会随旧记录级联删除。
            followup.title = form.cleaned_data["title"]
            followup.ticket = form.cleaned_data["ticket"]
            followup.comment = form.cleaned_data["comment"]
            followup.public = form.cleaned_data["public"]
            followup.time_spent = form.cleaned_data["time_spent"]
            followup.save()
            return HttpResponseRedirect(reverse("helpdesk:view", args=[ticket.id]))

        # 旧实现遇到无效表单时会执行到函数末尾，返回 None。
        # 限制工单查询范围后，提交范围之外的 ID 会触发表单校验错误，
        # 不再被当作有效值接受；此时应重新展示表单及其错误信息，
        # 而不是让视图无响应返回值。
        ticketcc_string = return_ticketccstring_and_show_subscribe(
            request.user, ticket
        )[0]
        return render(
            request,
            "helpdesk/followup_edit.html",
            {
                "followup": followup,
                "ticket": ticket,
                "form": form,
                "ticketcc_string": ticketcc_string,
                "ticket_attachments": get_attachments_for_ticket(ticket),
            },
        )


@helpdesk_staff_member_required
def followup_delete(request, ticket_id, followup_id):
    """
    供超级用户删除处理记录。
    """

    ticket = get_object_or_404(Ticket, id=ticket_id)
    if not request.user.is_superuser:
        return HttpResponseRedirect(reverse("helpdesk:view", args=[ticket.id]))

    followup = get_object_or_404(FollowUp, id=followup_id)
    followup.delete()
    return HttpResponseRedirect(reverse("helpdesk:view", args=[ticket.id]))


def get_followups_for_ticket(ticket):
    """
    返回工单的处理记录，按 HELPDESK_FOLLOWUP_NEWEST_FIRST 配置排序。
    """
    order = "-date" if helpdesk_settings.HELPDESK_FOLLOWUP_NEWEST_FIRST else "date"
    return ticket.followup_set.order_by(order)


def get_attachments_for_ticket(ticket):
    """
    返回工单所有处理记录的附件，最新的排在前面。
    """
    return (
        FollowUpAttachment.objects.filter(followup__ticket=ticket)
        .select_related("followup")
        .order_by("-id")
    )


def _wants_ticket_json(request):
    return "application/json" in request.headers.get("Accept", "")


def _ticket_form_errors(form):
    errors = []
    for name, field_errors in form.errors.items():
        label = form.fields[name].label if name in form.fields else None
        errors.extend(
            f"{label}：{message}" if label else str(message) for message in field_errors
        )
    return list(dict.fromkeys(errors))


def _ticket_action_error(request, ticket_id, error, status=400):
    if _wants_ticket_json(request):
        return JsonResponse({"errors": error.messages}, status=status)
    return view_ticket(
        request, ticket_id, ticket_errors=error.messages, response_status=status
    )


def _ticket_action_success(request, ticket):
    if _wants_ticket_json(request):
        return JsonResponse({"redirect": str(ticket.get_absolute_url())})
    return return_to_ticket(request.user, ticket)


@helpdesk_staff_member_required
@require_POST
@csrf_protect
def take_ticket(request, ticket_id):
    # 先按权限查询，再决定是否展示工单错误页。
    with transaction.atomic():
        ticket = get_object_or_404(
            HelpdeskUser(request.user).accessible_tickets().select_for_update(),
            pk=ticket_id,
        )
        try:
            validate_ticket_owner(request.user)
            if ticket.assigned_to_id == request.user.pk:
                return _ticket_action_success(request, ticket)
            expected_owner = request.POST.get("expected_owner")
            if expected_owner is None and ticket.assigned_to_id is None:
                expected_owner = 0
            update_ticket(
                request.user,
                ticket,
                owner=request.user.pk,
                sla_event_kind="system",
                handoff_reason=request.POST.get(
                    "reason", request.POST.get("handoff_reason", "")
                ),
                expected_owner=expected_owner,
            )
        except WorkflowConflict as error:
            return _ticket_action_error(request, ticket_id, error, status=409)
        except ValidationError as error:
            return _ticket_action_error(request, ticket_id, error)
    return _ticket_action_success(request, ticket)


@helpdesk_staff_member_required
@require_POST
@csrf_protect
def close_ticket(request, ticket_id):
    with transaction.atomic():
        ticket = get_object_or_404(
            HelpdeskUser(request.user).accessible_tickets().select_for_update(),
            pk=ticket_id,
        )
        if ticket.status == Ticket.CLOSED_STATUS:
            return return_to_ticket(request.user, ticket)
        if ticket.status != Ticket.RESOLVED_STATUS or not ticket.can_be_resolved:
            return HttpResponse(
                _("This ticket cannot be closed in its current state."), status=409
            )
        update_ticket(
            request.user,
            ticket,
            public=True,
            comment=_("Accepted resolution and closed ticket"),
            sla_event_kind="system",
            new_status=Ticket.CLOSED_STATUS,
        )
    return return_to_ticket(request.user, ticket)


@helpdesk_staff_member_required
def view_ticket(request, ticket_id, *, ticket_errors=None, response_status=200):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    try:
        ticket_perm_check(request, ticket)
    except PermissionDenied:
        # 拒绝访问时只显示工单 ID。Ticket.__str__ 包含标题，
        # 若直接将工单对象插入提示，会泄露用户刚被拒绝访问的工单标题，
        # 使拒绝信息本身成为信息泄露渠道。
        messages.error(
            request,
            _("You don't have permission to view ticket %(ticket_id)s.")
            % {"ticket_id": ticket.id},
        )
        return HttpResponseRedirect(reverse("helpdesk:list"))

    if "subscribe" in request.GET and ticket_errors is None:
        # 允许用户在查看工单时，
        # 将自己添加为关注者。
        show_subscribe = return_ticketccstring_and_show_subscribe(request.user, ticket)[
            1
        ]

        if show_subscribe:
            subscribe_to_ticket_updates(ticket, request.user.id)
            return HttpResponseRedirect(reverse("helpdesk:view", args=[ticket.id]))

    extra_context_kwargs = get_form_extra_kwargs(request.user)
    extra_context_kwargs["queues"] = get_ticket_queue_choices(request.user, ticket)
    form = TicketForm(
        initial={"due_date": ticket.due_date},
        queue_choices=extra_context_kwargs["queues"],
    )
    ticketcc_string, show_subscribe = return_ticketccstring_and_show_subscribe(
        request.user, ticket
    )

    notification_recipients = ticket.get_notification_recipients(user=request.user)

    submitter_userprofile = ticket.get_submitter_userprofile()
    if submitter_userprofile is not None:
        content_type = ContentType.objects.get_for_model(submitter_userprofile)
        submitter_userprofile_url = reverse(
            f"admin:{content_type.app_label}_{content_type.model}_change",
            kwargs={"object_id": submitter_userprofile.id},
        )
    else:
        submitter_userprofile_url = None

    # 接手失败的回显只读渲染，不能把同一POST当作创建检查清单。
    checklist_data = (request.POST or None) if ticket_errors is None else None
    checklist_form = CreateChecklistForm(checklist_data)
    if checklist_form.is_valid():
        checklist = checklist_form.save(commit=False)
        checklist.ticket = ticket
        checklist.save()

        checklist_template = checklist_form.cleaned_data.get("checklist_template")
        # 已选择模板时，添加预定义的检查任务
        if checklist_template:
            checklist.create_tasks_from_template(checklist_template)

        return redirect("helpdesk:edit_ticket_checklist", ticket.id, checklist.id)

    # 两个方向的依赖关系都会暴露对方工单的 ID 和标题，
    # 因此均需限制到当前用户可访问的工单。否则用户只需打开自己的工单，
    # 就可能看到任意队列中与之关联的其他工单标题，
    # 无需修改任何请求 ID。
    reachable = HelpdeskUser(request.user).accessible_tickets()
    # 将未关闭的工单排在前面
    dependencies = (
        ticket.ticketdependency.filter(depends_on__in=reachable)
        .annotate(
            rank=Case(
                When(depends_on__status__in=Ticket.OPEN_STATUSES, then=1), default=2
            )
        )
        .order_by("rank")
    )
    resolves = ticket.depends_on.filter(ticket__in=reachable)

    # 在详细信息面板中添加自定义字段
    customfields_form = EditTicketCustomFieldForm(None, instance=ticket)

    return render(
        request,
        "helpdesk/ticket.html",
        {
            "ticket": ticket,
            "ticket_errors": ticket_errors or [],
            "assignment_owner": request.POST.get(
                "owner", str(ticket.assigned_to_id or 0)
            ),
            "assignment_handoff_reason": request.POST.get(
                "handoff_reason", request.POST.get("reason", "")
            ),
            "followups": get_followups_for_ticket(ticket),
            "sla_summary": sla_summary(ticket),
            "dependencies": dependencies,
            "resolves": resolves,
            "ticket_attachments": get_attachments_for_ticket(ticket),
            "submitter_userprofile_url": submitter_userprofile_url,
            "form": form,
            "preset_replies": PreSetReply.objects.filter(
                Q(queues=ticket.queue) | Q(queues__isnull=True)
            ),
            "ticketcc_string": ticketcc_string,
            "notification_recipients": notification_recipients,
            "SHOW_SUBSCRIBE": show_subscribe,
            "checklist_form": checklist_form,
            "customfields_form": customfields_form,
            "assignable_users": get_assignable_users(
                helpdesk_settings.HELPDESK_STAFF_ONLY_TICKET_OWNERS
            ),
            **extra_context_kwargs,
        },
        status=response_status,
    )


@helpdesk_staff_member_required
def edit_ticket_checklist(request, ticket_id, checklist_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    checklist = get_object_or_404(ticket.checklists.all(), id=checklist_id)

    form = ChecklistForm(request.POST or None, instance=checklist)
    TaskFormSet = inlineformset_factory(
        Checklist,
        ChecklistTask,
        formset=FormControlDeleteFormSet,
        fields=["description", "position"],
        widgets={
            "position": HiddenInput(),
            "description": TextInput(attrs={"class": "form-control"}),
        },
        can_delete=True,
        extra=0,
    )
    formset = TaskFormSet(request.POST or None, instance=checklist)
    if form.is_valid() and formset.is_valid():
        form.save()
        formset.save()
        return redirect(ticket)

    return render(
        request,
        "helpdesk/checklist_form.html",
        {
            "ticket": ticket,
            "checklist": checklist,
            "form": form,
            "formset": formset,
        },
    )


@helpdesk_staff_member_required
def delete_ticket_checklist(request, ticket_id, checklist_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    checklist = get_object_or_404(ticket.checklists.all(), id=checklist_id)

    if request.method == "POST":
        checklist.delete()
        return redirect(ticket)

    return render(
        request,
        "helpdesk/checklist_confirm_delete.html",
        {
            "ticket": ticket,
            "checklist": checklist,
        },
    )


def get_ticket_from_request_with_authorisation(
    request: WSGIRequest, ticket_id: str, public: bool
) -> Ticket:
    """
    根据公开访问标识获取工单；对已认证用户，检查其更新工单的权限。

    异常：
        找不到工单或用户无权访问时，抛出 Http404。
    """
    if not (
        public
        or (
            request.user.is_authenticated
            and request.user.is_active
            and (
                is_helpdesk_staff(request.user)
                or helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE
            )
        )
    ):
        try:
            return Ticket.objects.get(
                id=ticket_id,
                submitter_email__iexact=request.POST.get("mail"),
                secret_key__iexact=request.POST.get("key"),
            )
        except (Ticket.DoesNotExist, ValueError):
            raise PermissionDenied()

    # 工作人员分支：将工单限定在用户可访问的队列范围内，
    # 避免 POST 更新请求能够访问 GET 页面无法访问的工单。
    return get_object_or_404(
        HelpdeskUser(request.user).accessible_tickets(), id=ticket_id
    )


def get_due_date_from_form_or_ticket(form, ticket: Ticket) -> datetime.date | None:
    """
    尝试从表单的 due_date 参数或 due_date_* 分项参数中解析工单截止时间。
    """
    due_date = form.cleaned_data.get("due_date") or None
    if due_date is None:
        due_date_year = int(form.cleaned_data.get("due_date_year", 0))
        due_date_month = int(form.cleaned_data.get("due_date_month", 0))
        due_date_day = int(form.cleaned_data.get("due_date_day", 0))
        # 旧方式，可能已弃用？
        if not (due_date_year and due_date_month and due_date_day):
            due_date = ticket.due_date
        else:
            # 注意：是否有比当前写法更简单的
            # 日期创建方式？
            if ticket.due_date:
                due_date = ticket.due_date
            else:
                due_date = timezone.now()
                due_date = due_date.replace(due_date_year, due_date_month, due_date_day)
    return due_date


def get_time_spent_from_form(form: dict) -> timedelta | None:
    if form.data.get("time_spent"):
        (hours, minutes) = [int(f) for f in form.data.get("time_spent").split(":")]
        return timedelta(hours=hours, minutes=minutes)
    return None


def update_ticket_view(request, ticket_id, *args, **kwargs):
    return UpdateTicketView.as_view()(request, *args, ticket_id=ticket_id, **kwargs)


def save_ticket_update(form, ticket, user):
    comment = form.data.get("comment", "")
    new_status = validate_status_change(
        ticket, form.data.get("new_status", ticket.status)
    )
    title = form.cleaned_data.get("title", ticket.title)
    owner = int(form.data.get("owner", -1))
    priority = int(form.cleaned_data.get("priority", ticket.priority))
    queue = int(form.cleaned_data.get("queue", ticket.queue.id))

    # 自定义字段
    customfields_form = EditTicketCustomFieldForm(
        form.cleaned_data or None, instance=ticket
    )

    # 检查检查清单是否发生变更
    new_checklists = {}
    changes_in_checklists = False
    for checklist in ticket.checklists.all():
        old_completed = set(checklist.tasks.completed().values_list("id", flat=True))
        # 检查清单不在 cleaned_data 中，因此直接读取提交数据
        new_checklist = set(
            map(int, form.data.getlist(f"checklist-{checklist.id}", []))
        )
        new_checklists[checklist.id] = new_checklist
        if new_checklist != old_completed:
            changes_in_checklists = True

    # 注意：jQuery 日期格式默认是 mm/dd/yy，
    # 此格式偏向美国习惯，目前仅支持该格式，
    # 有待进一步完善国际化处理。
    due_date = get_due_date_from_form_or_ticket(form, ticket)
    no_changes = all(
        [
            not form.files,
            not comment,
            not changes_in_checklists,
            new_status == ticket.status,
            title == ticket.title,
            priority == int(ticket.priority),
            queue == int(ticket.queue.id),
            due_date == ticket.due_date,
            (owner == -1)
            or (not owner and not ticket.assigned_to)
            or (owner and User.objects.get(id=owner) == ticket.assigned_to),
            not customfields_form.has_changed(),
        ]
    )
    if no_changes:
        return ticket

    update_ticket(
        user,
        ticket,
        title=title,
        comment=comment,
        files=form.files.getlist("attachment"),
        public=form.data.get("public", False),
        owner=owner,
        priority=priority,
        queue=queue,
        new_status=new_status,
        time_spent=get_time_spent_from_form(form),
        due_date=due_date,
        new_checklists=new_checklists,
        customfields_form=customfields_form,
        queue_change_reason=form.data.get("queue_change_reason", ""),
        handoff_reason=form.data.get("handoff_reason", ""),
        expected_owner=form.data.get("expected_owner"),
    )

    return ticket


def return_to_ticket(user, ticket):
    """
    更新工单流程使用的辅助函数。
    """

    if is_helpdesk_staff(user):
        return HttpResponseRedirect(ticket.get_absolute_url())
    else:
        return HttpResponseRedirect(ticket.ticket_url)


@helpdesk_staff_member_required
@require_POST
@transaction.atomic
def mass_update(request):
    tickets = request.POST.getlist("ticket_id")
    action = request.POST.get("action", None)
    if not (tickets and action):
        return HttpResponseRedirect(reverse("helpdesk:list"))

    user = kbitem = None

    if action.startswith("assign_"):
        try:
            user = validate_ticket_owner(
                User.objects.get(pk=int(action.removeprefix("assign_")))
            )
        except (ValueError, User.DoesNotExist, ValidationError):
            return HttpResponseBadRequest(
                _("Select an active user eligible for ticket assignment.")
            )
        action = "assign"
    if action == "kbitem_none":
        action = "set_kbitem"
    if action.startswith("kbitem_"):
        parts = action.split("_")
        kbitem = KBItem.objects.get(id=parts[1])
        action = "set_kbitem"
    elif action == "take":
        try:
            user = validate_ticket_owner(request.user)
        except ValidationError as error:
            return HttpResponseBadRequest("; ".join(error.messages))
        action = "assign"
    elif action == "merge":
        # 将选中的工单 ID 放入 GET 参数，
        # 跳转到合并页面。
        return redirect(
            reverse("helpdesk:merge_tickets")
            + "?"
            + "&".join([f"tickets={ticket_id}" for ticket_id in tickets])
        )

    if action == "assign" and user is None:
        return HttpResponseBadRequest(
            _("Select an active user eligible for ticket assignment.")
        )
    huser = HelpdeskUser(request.user)
    selected = list(
        Ticket.objects.filter(
            id__in=tickets, queue__in=huser.accessible_queues()
        ).select_for_update()
    )
    if (
        action == "assign"
        and user.pk == request.user.pk
        and any(t.assigned_to_id not in (None, request.user.pk) for t in selected)
    ):
        return HttpResponseBadRequest(
            _("Take over assigned tickets individually and provide a handoff reason.")
        )
    if action in ("close", "close_public"):
        try:
            for t in selected:
                validate_status_change(t, Ticket.CLOSED_STATUS)
        except ValidationError as error:
            return HttpResponseBadRequest("; ".join(error.messages))
    for t in selected:
        if not huser.can_access_queue(t.queue):
            continue

        if action == "assign" and t.assigned_to != user:
            t.assigned_to = user
            t.save()
            t.followup_set.create(
                date=timezone.now(),
                title=_("Assigned to {username} in bulk update").format(
                    username=user.get_username()
                ),
                public=True,
                user=request.user,
            )
        elif action == "unassign" and t.assigned_to is not None:
            t.assigned_to = None
            t.save()
            t.followup_set.create(
                date=timezone.now(),
                title=_("Unassigned in bulk update"),
                public=True,
                user=request.user,
            )
        elif action == "set_kbitem":
            t.kbitem = kbitem
            t.save()
            t.followup_set.create(
                date=timezone.now(),
                title=_("KBItem set in bulk update"),
                public=False,
                user=request.user,
                email_recipients=[],
            )
        elif action == "close" and t.status != Ticket.CLOSED_STATUS:
            t.status = Ticket.CLOSED_STATUS
            t.save()
            t.followup_set.create(
                date=timezone.now(),
                title=_("Closed in bulk update"),
                public=False,
                user=request.user,
                new_status=Ticket.CLOSED_STATUS,
                email_recipients=[],
            )
        elif action == "close_public" and t.status != Ticket.CLOSED_STATUS:
            t.status = Ticket.CLOSED_STATUS
            t.save()
            followup = t.followup_set.create(
                date=timezone.now(),
                title=_("Closed in bulk update"),
                public=True,
                user=request.user,
                new_status=Ticket.CLOSED_STATUS,
            )
            # 向提交人、处理人和队列抄送地址发送邮件
            context = safe_template_context(t)
            context.update(
                resolution=t.resolution, queue=queue_template_context(t.queue)
            )

            messages_sent_to = set()
            try:
                messages_sent_to.add(request.user.email)
            except AttributeError:
                pass

            roles = {
                "submitter": ("closed_submitter", context),
                "ticket_cc": ("closed_cc", context),
            }
            if (
                t.assigned_to
                and t.assigned_to.usersettings_helpdesk.email_on_ticket_change
            ):
                roles["assigned_to"] = ("closed_owner", context)

            sent_to = set()
            messages_sent_to.update(
                t.send(
                    roles,
                    dont_send_to=messages_sent_to,
                    sent_to=sent_to,
                    fail_silently=True,
                )
            )
            followup.email_recipients = sorted(sent_to)
            followup.save()

        elif action == "delete":
            t.delete()

    return HttpResponseRedirect(reverse("helpdesk:list"))


# 准备在合并选择表格中展示的工单属性，
# 供用户选择各字段要保留的值。
TICKET_ATTRIBUTES = (
    ("created", _("Created date")),
    ("due_date", _("Due on")),
    ("get_status_display", _("Status")),
    ("submitter_email", _("Submitter email")),
    ("assigned_to", _("Owner")),
    ("description", _("Description")),
    ("resolution", _("Resolution")),
)


def merge_ticket_values(
    request: WSGIRequest, tickets: list[Ticket], custom_fields
) -> None:
    for ticket in tickets:
        ticket.values = {}
        # 准备此工单各属性的值
        for attribute, __ in TICKET_ATTRIBUTES:
            value = getattr(ticket, attribute, TicketCustomFieldValue.default_value)
            # 检查属性是否为 get_FIELD_display 方法
            if attribute.startswith("get_") and attribute.endswith("_display"):
                # 动态调用 get_FIELD_display() 一类的方法
                value = getattr(
                    ticket, attribute, TicketCustomFieldValue.default_value
                )()
            ticket.values[attribute] = {
                "value": value,
                "checked": str(ticket.id) == request.POST.get(attribute),
            }
        # 准备此工单各自定义字段的值
        for custom_field in custom_fields:
            try:
                value = ticket.ticketcustomfieldvalue_set.get(field=custom_field).value
            except (TicketCustomFieldValue.DoesNotExist, ValueError):
                value = TicketCustomFieldValue.default_value
            ticket.values[custom_field.name] = {
                "value": value,
                "checked": str(ticket.id) == request.POST.get(custom_field.name),
            }


def redirect_from_chosen_ticket(
    request, chosen_ticket, tickets, custom_fields
) -> HttpResponseRedirect:
    # 保存工单普通字段的值
    for attribute, __ in TICKET_ATTRIBUTES:
        id_for_attribute = request.POST.get(attribute)
        if id_for_attribute != chosen_ticket.id:
            try:
                selected_ticket = tickets.get(id=id_for_attribute)
            except (Ticket.DoesNotExist, ValueError):
                continue

            # 检查属性是否为 get_FIELD_display 方法
            if attribute.startswith("get_") and attribute.endswith("_display"):
                # 仅保留其中的 FIELD 字段名部分
                attribute = attribute[4:-8]
            # 从选中的来源工单读取值，
            # 保存到目标主工单。
            value = getattr(selected_ticket, attribute)
            setattr(chosen_ticket, attribute, value)
    # 保存自定义字段的值
    for custom_field in custom_fields:
        id_for_custom_field = request.POST.get(custom_field.name)
        if id_for_custom_field != chosen_ticket.id:
            try:
                selected_ticket = tickets.get(id=id_for_custom_field)
            except (Ticket.DoesNotExist, ValueError):
                continue

            # 检查此工单的自定义字段值
            # 是否已经存在。
            try:
                value = selected_ticket.ticketcustomfieldvalue_set.get(
                    field=custom_field
                ).value
            except TicketCustomFieldValue.DoesNotExist:
                continue

            # 新建自定义字段值记录，或使用
            # 所选来源工单的值更新已有记录。
            custom_field_value, created = (
                chosen_ticket.ticketcustomfieldvalue_set.get_or_create(
                    field=custom_field, defaults={"value": value}
                )
            )
            if not created:
                custom_field_value.value = value
                custom_field_value.save(update_fields=["value"])
    # 保存变更
    chosen_ticket.save()

    # 为其他工单保存指向主工单的合并关联，
    # 并将状态设为 DUPLICATE。
    for ticket in tickets.exclude(id=chosen_ticket.id):
        ticket.merged_to = chosen_ticket
        ticket.status = Ticket.DUPLICATE_STATUS
        ticket.save()

        # 向提交人和工单抄送关注者发送邮件，
        # 通知工单已合并。
        context = safe_template_context(ticket)
        if ticket.submitter_email:
            send_templated_mail(
                template_name="merged",
                context=context,
                recipients=[ticket.submitter_email],
                bcc=[
                    cc.email_address
                    for cc in ticket.ticketcc_set.select_related("user")
                ],
                sender=ticket.queue.from_address,
                fail_silently=True,
            )

        # 移动所有处理记录，并修改标题，
        # 标明这些记录来自其他工单。
        ticket.followup_set.update(
            ticket=chosen_ticket,
            # 下方生成的标题可能超过 200 字符的长度限制
            title=_("[Merged from #%(id)d] %(title)s")
            % {"id": ticket.id, "title": ticket.title},
        )

        # 必要时，将提交人邮箱、处理人邮箱和抄送关注者
        # 加入所选主工单。
        chosen_ticket.add_email_to_ticketcc_if_not_in(email=ticket.submitter_email)
        if ticket.assigned_to and ticket.assigned_to.email:
            chosen_ticket.add_email_to_ticketcc_if_not_in(
                email=ticket.assigned_to.email
            )
        for ticketcc in ticket.ticketcc_set.all():
            chosen_ticket.add_email_to_ticketcc_if_not_in(ticketcc=ticketcc)
    return redirect(chosen_ticket)


@helpdesk_staff_member_required
def merge_tickets(request):
    """
    合并工单的中间页面，最多可将三张工单合并为一张主工单。
    用户先选择接收其他工单信息的主工单，再为各普通字段及自定义字段选择保留的值。
    处理记录和抄送关注者会移到主工单，其他被合并工单不再接收新的回复。
    """
    ticket_select_form = MultipleTicketSelectForm(
        request.GET or None, user=request.user
    )
    tickets = custom_fields = None
    if ticket_select_form.is_valid():
        tickets = ticket_select_form.cleaned_data.get("tickets")

        huser = HelpdeskUser(request.user)
        for t in tickets:
            if not huser.can_access_queue(t.queue):
                raise PermissionDenied()

        custom_fields = CustomField.objects.all()

        merge_ticket_values(request, tickets, custom_fields)

        if request.method == "POST":
            # 确定用户选择哪张工单作为主工单
            try:
                chosen_ticket = tickets.get(id=request.POST.get("chosen_ticket"))
            except Ticket.DoesNotExist:
                ticket_select_form.add_error(
                    field="tickets",
                    error=_(
                        "Please choose a ticket in which the others will be merged into."
                    ),
                )
            else:
                return redirect_from_chosen_ticket(
                    request, chosen_ticket, tickets, custom_fields
                )

    return render(
        request,
        "helpdesk/ticket_merge.html",
        {
            "tickets": tickets,
            "ticket_attributes": TICKET_ATTRIBUTES,
            "custom_fields": custom_fields,
            "ticket_select_form": ticket_select_form,
        },
    )


def check_redirect_on_user_query(request, huser):
    """
    处理来自顶部导航搜索框的查询。
    若输入的是有效工单编号，则直接跳转到对应工单；否则按关键词搜索处理。
    """
    if request.GET.get("search_type", None) == "header":
        query = request.GET.get("q")
        filter_ = None
        if query.find("-") > 0:
            try:
                queue, id_ = Ticket.queue_and_id_from_query(query)
                id_ = int(id_)
            except ValueError:
                pass
            else:
                filter_ = {"queue__slug": queue, "id": id_}
        else:
            try:
                query = int(query)
            except ValueError:
                pass
            else:
                filter_ = {"id": int(query)}

        if filter_:
            try:
                # 使用 accessible_tickets()，而不是 get_tickets_in_queues()：
                # 否则按编号搜索可能跳转到用户无权访问的工单，
                # 间接证实该工单 ID 确实存在。
                ticket = huser.accessible_tickets().get(**filter_)
                return HttpResponseRedirect(ticket.staff_url)
            except Ticket.DoesNotExist:
                # 继续执行普通关键词搜索
                pass
    return None


@helpdesk_staff_member_required
def ticket_list(request: HttpRequest) -> HttpResponse:
    """
    工单列表主页面，使用支持多种筛选条件的数据表展示工单。
    """

    huser = HelpdeskUser(request.user)

    # query_params 保存与查询相关的参数字典，
    # 需要时可将它保存为常用查询。
    query_params = {
        "filtering": {},
        "filtering_null": {},
        "sorting": None,
        "sortreverse": False,
        "search_string": "",
    }

    default_query_params = {
        "filtering": {
            "status__in": [1, 2],
        },
        "sorting": "created",
        "search_string": "",
        "sortreverse": False,
    }

    filter_in_params = [
        ("queue", "queue__id__in"),
        ("assigned_to", "assigned_to__id__in"),
        ("status", "status__in"),
        ("priority", "priority__in"),
        ("kbitem", "kbitem__in"),
    ]

    filter_null_params = {
        "queue": "queue__id__isnull",
        "assigned_to": "assigned_to__id__isnull",
        "status": "status__isnull",
        "priority": "priority__isnull",
        "kbitem": "kbitem__isnull",
    }

    ALLOWED_SORTS = {
        "status",
        "assigned_to",
        "created",
        "title",
        "queue",
        "priority",
        "last_followup",
        "kbitem",
        "id",
        "due_date",
        "submitter_email",
    }

    FILTERS = {
        "queue",
        "assigned_to",
        "status",
        "priority",
        "q",
        "sort",
        "sortreverse",
        "kbitem",
    }

    filters_applied = FILTERS.intersection(request.GET)

    # 从导航栏搜索时，尝试跳转到具体工单的详情页
    redirect = check_redirect_on_user_query(request, huser)
    if redirect:
        return redirect

    try:
        saved_query, query_params = load_saved_query(request, query_params)
    except QueryLoadError:
        return HttpResponseRedirect(reverse("helpdesk:list"))

    if saved_query:
        pass

    elif not filters_applied:
        # 没有查询条件时使用默认值
        query_params = deepcopy(default_query_params)

    else:
        for param, filter_command in filter_in_params:
            if request.GET.get(param) is not None:
                patterns = request.GET.getlist(param)
                if not patterns:
                    # 处理筛选条件仅包含空值筛选的情况
                    continue
                try:
                    minus_1_ndx = patterns.index("-1")
                    # 存在实际筛选值时移除空值标记，改为与 NULL 条件做 OR 组合
                    patterns.pop(minus_1_ndx)
                    query_params["filtering_null"][filter_null_params[param]] = True
                except ValueError:
                    pass
                try:
                    pattern_pks = [int(pattern) for pattern in patterns]
                    query_params["filtering"][filter_command] = pattern_pks
                except ValueError:
                    pass

        date_from = request.GET.get("date_from")
        if date_from:
            query_params["filtering"]["created__gte"] = date_from

        date_to = request.GET.get("date_to")
        if date_to:
            query_params["filtering"]["created__lte"] = date_to

        # 关键词搜索
        query_params["search_string"] = request.GET.get("q", "")

        # 排序
        sort = request.GET.get("sort", None)
        sortreverse = request.GET.get("sortreverse", None)
        query_params["sorting"] = sort if sort in ALLOWED_SORTS else "created"
        query_params["sortreverse"] = sortreverse

    urlsafe_query = query_to_base64(query_params)

    user_saved_queries = SavedSearch.objects.filter(
        Q(user=request.user) | Q(shared__exact=True)
    )

    # 搜索提示信息
    search_message = ""
    is_sqlite = settings.DATABASES["default"]["ENGINE"].endswith("sqlite")
    user_is_searching = query_params.get("search_string")
    q = request.GET.get("q", "")

    if user_is_searching and is_sqlite:
        search_message = _(
            "<p><strong>Note:</strong> Your keyword search is case sensitive "
            "because of your database. This means the search will <strong>not</strong> "
            "be accurate. By switching to a different database system you will gain "
            "better searching! For more information, read the "
            '<a href="http://docs.djangoproject.com/en/dev/ref/databases/#sqlite-string-matching">'
            "Django Documentation on string matching in SQLite</a>."
        )

    kbitem_choices = []
    kbitems = []

    if helpdesk_settings.HELPDESK_KB_ENABLED:
        kbitem_choices = [(item.pk, str(item)) for item in KBItem.objects.all()]
        kbitems = KBItem.objects.all()

    ctx = {
        "query": q,
        "query_params": query_params,
        "default_tickets_per_page": request.user.usersettings_helpdesk.tickets_per_page,
        "assignable_users": get_assignable_users(
            helpdesk_settings.HELPDESK_STAFF_ONLY_TICKET_OWNERS
        ),
        "kb_items": kbitems,
        "kbitem_choices": kbitem_choices,
        "queue_choices": huser.get_queues(),
        "status_choices": Ticket.STATUS_CHOICES,
        "priority_choices": Ticket.PRIORITY_CHOICES,
        "urlsafe_query": urlsafe_query,
        "user_saved_queries": user_saved_queries,
        "from_saved_query": saved_query is not None,
        "saved_query": saved_query,
        "search_message": search_message,
        "helpdesk_settings": helpdesk_settings,
    }

    return render(request, "helpdesk/ticket_list.html", ctx)


class QueryLoadError(Exception):
    pass


def load_saved_query(request, query_params=None):
    saved_query = None

    if request.GET.get("saved_query", None):
        try:
            saved_query = SavedSearch.objects.get(
                Q(pk=request.GET.get("saved_query"))
                & (Q(shared=True) | Q(user=request.user))
            )
        except (SavedSearch.DoesNotExist, ValueError):
            raise QueryLoadError()

        try:
            # 转换后得到的字符串形如 b'stuff'，
            # 因此移除开头两个字符 b' 及末尾的引号。
            if saved_query.query.startswith("b'"):
                b64query = saved_query.query[2:-1]
            else:
                b64query = saved_query.query
            query_params = query_from_base64(b64query)
        except json.JSONDecodeError:
            raise QueryLoadError()
    return saved_query, query_params


@helpdesk_staff_member_required
@api_view(["GET"])
def datatables_ticket_list(request, query):
    """
    为 ticket_list.html 中的数据表提供展示数据。
    query_tickets_by_args 定义在 lib.py，DatatablesTicketSerializer 定义在 serializers.py。
    此视图和序列化器均使用 Django REST framework 的方法。
    """
    query = Query(HelpdeskUser(request.user), base64query=query)
    result = query.get_datatables_context(**request.query_params)
    return JsonResponse(result, status=status.HTTP_200_OK)


@helpdesk_staff_member_required
@api_view(["GET"])
def timeline_ticket_list(request, query):
    query = Query(HelpdeskUser(request.user), base64query=query)
    return JsonResponse(query.get_timeline_context(), status=status.HTTP_200_OK)


@helpdesk_staff_member_required
def edit_ticket(request, ticket_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)

    form = EditTicketForm(request.POST or None, instance=ticket)
    if form.is_valid():
        ticket = form.save()
        return redirect(ticket)

    return render(
        request,
        "helpdesk/edit_ticket.html",
        {"form": form, "ticket": ticket, "errors": form.errors},
    )


class CreateTicketView(
    MustBeStaffMixin, abstract_views.AbstractCreateTicketMixin, FormView
):
    template_name = "helpdesk/create_ticket.html"
    form_class = TicketForm

    def get_initial(self):
        initial_data = super().get_initial()
        return initial_data

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["queue_choices"] = get_user_queues(self.request.user)
        kwargs["actor"] = self.request.user
        kwargs["business_create"] = True
        return kwargs

    def form_valid(self, form):
        self.ticket = form.save(
            user=self.request.user if self.request.user.is_authenticated else None
        )
        return super().form_valid(form)

    def get_success_url(self):
        request = self.request
        if HelpdeskUser(request.user).can_access_queue(self.ticket.queue):
            return self.ticket.get_absolute_url()
        else:
            return reverse("helpdesk:dashboard")


class UpdateTicketView(
    MustBeStaffMixin, abstract_views.AbstractCreateTicketMixin, UpdateView
):
    template_name = "helpdesk/ticket.html"
    form_class = TicketForm

    def get_initial(self):
        initial_data = super().get_initial()
        return initial_data

    def get_context_data(self, **kwargs):
        """
        补充 POST 提交后重新展示页面时可能丢失的视图上下文。
        """
        extra = get_form_extra_kwargs(self.request.user)
        kwargs.update(extra)
        # 将不属于表单已定义字段的提交数据复制到上下文
        form = kwargs.get("form")
        if form is not None and hasattr(form, "data") and form.data:
            form_fields = form.base_fields
            all_fields = form.data
            self.extra_context = {
                "xform": {
                    k: v
                    for k, v in all_fields.items()
                    if k != "csrfmiddlewaretoken" and k not in form_fields
                }
            }
        else:
            self.extra_context = {"xform": {}}
        context = super().get_context_data(**kwargs)
        ticket = self.get_object()
        context["queues"] = get_ticket_queue_choices(self.request.user, ticket)
        context["sla_summary"] = sla_summary(ticket)
        context["customfields_form"] = EditTicketCustomFieldForm(
            self.request.POST or None, instance=ticket
        )
        context["ticket_errors"] = _ticket_form_errors(form) if form is not None else []
        context["assignment_owner"] = self.request.POST.get(
            "owner", str(ticket.assigned_to_id or 0)
        )
        context["assignment_handoff_reason"] = self.request.POST.get(
            "handoff_reason", ""
        )
        context["followups"] = get_followups_for_ticket(ticket)
        context["ticket_attachments"] = get_attachments_for_ticket(ticket)
        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        # ModelFormMixin 会添加 instance 参数，此处需要移除以避免后续不兼容
        kwargs["queue_choices"] = get_ticket_queue_choices(
            self.request.user, self.get_object()
        )
        kwargs["body_reqd"] = False
        return kwargs

    def get_object(self, queryset=None):
        # 从已按权限筛选的查询集查找，而不是使用默认管理器，
        # 使范围之外的工单 ID 与其他相关路由一样返回 404。
        # 其他路由在查询后调用 ticket_perm_check()；本类直接通过查询集限制权限，
        # 避免另外遗漏一次权限检查。
        ticket_id = self.kwargs["ticket_id"]
        return get_object_or_404(
            HelpdeskUser(self.request.user).accessible_tickets(), id=ticket_id
        )

    def form_invalid(self, form):
        if _wants_ticket_json(self.request):
            return JsonResponse({"errors": _ticket_form_errors(form)}, status=400)
        return super().form_invalid(form)

    def form_valid(self, form):
        ticket_id = self.kwargs["ticket_id"]
        try:
            self.ticket = get_ticket_from_request_with_authorisation(
                self.request, ticket_id, False
            )
        except PermissionDenied:
            return redirect_to_login(self.request.path, settings.LOGIN_URL)
        # 不调用父类实现，避免它执行表单的 save() 方法
        try:
            save_ticket_update(form, self.ticket, self.request.user)
        except WorkflowConflict as error:
            form.add_error(None, error)
            response = self.form_invalid(form)
            response.status_code = 409
            return response
        except ValidationError as error:
            form.add_error(None, error)
            return self.form_invalid(form)
        return _ticket_action_success(self.request, self.ticket)


@helpdesk_staff_member_required
def raw_details(request, type_):
    # TODO：目前仅支持返回 PreSetReply 对象的文本内容，
    # 将来需要扩展以支持其他类型的对象。
    # 此视图仅返回对象的纯文本表示。

    if type_ not in ("preset",):
        raise Http404

    if type_ == "preset" and request.GET.get("id", False):
        # 仅允许读取全局预设回复，或关联到用户可访问队列的预设回复。
        # 应使用 accessible_queues()，而非 get_queues()；
        # 后者还会返回仅因允许公开提交而出现在选择器中的队列，
        # 这些队列不一定允许当前用户查看内容。
        queues = HelpdeskUser(request.user).accessible_queues()
        # distinct() 必不可少：筛选跨越队列的多对多关系，
        # 同一回复关联多个可访问队列时，连接查询会返回重复记录，
        # 导致 get() 抛出 MultipleObjectsReturned。
        try:
            preset = (
                PreSetReply.objects.filter(
                    Q(queues__in=queues) | Q(queues__isnull=True)
                )
                .distinct()
                .get(id=request.GET.get("id"))
            )
        except (PreSetReply.DoesNotExist, ValueError):
            raise Http404
        # 正文是用户提供、将回填到文本框中的内容，必须按纯文本返回，
        # 不能作为 HTML 提供，也不能允许浏览器将其嗅探为 HTML。
        response = HttpResponse(preset.body, content_type="text/plain; charset=utf-8")
        response["X-Content-Type-Options"] = "nosniff"
        return response

    raise Http404


@helpdesk_staff_member_required
@require_POST
@csrf_protect
def hold_ticket(request, ticket_id, unhold=False):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    try:
        set_ticket_hold(
            ticket, request.user, not unhold, request.POST.get("hold_reason", "")
        )
    except ValidationError as error:
        return HttpResponseBadRequest("; ".join(error.messages))
    return HttpResponseRedirect(ticket.get_absolute_url())


@helpdesk_staff_member_required
@require_POST
@csrf_protect
def unhold_ticket(request, ticket_id):
    return hold_ticket(request, ticket_id, unhold=True)


@helpdesk_staff_member_required
def rss_list(request):
    return render(request, "helpdesk/rss_list.html", {"queues": Queue.objects.all()})


@helpdesk_staff_member_required
def report_index(request: HttpRequest) -> HttpResponse:
    """
    报表入口页面，用于按用户或服务队列生成、查看不同类型的报表。
    """

    qs = Ticket.objects.select_related("queue", "assigned_to")

    number_tickets = qs.count()
    saved_query = request.GET.get("saved_query", None)

    user_queues = HelpdeskUser(request.user).get_queues()
    tickets = qs.filter(queue__in=user_queues)
    basic_ticket_stats = calc_basic_ticket_stats(tickets)
    customers = qs.values("submitter_email").distinct().count()

    # 下方查询构建按服务队列和工单状态划分的数量表，
    # 展示给用户，例如：
    #          待处理  已解决
    # 队列 1      10      4
    # 队列 2       4     12
    dash_tickets = []
    queues = user_queues or Queue.objects.all()
    for queue in queues:
        dash_ticket = {
            "queue": queue.id,
            "name": queue.title,
            "open": queue.ticket_set.filter(status__in=[1, 2]).count(),
            "resolved": queue.ticket_set.filter(status=3).count(),
            "closed": queue.ticket_set.filter(status=4).count(),
            "time_spent": format_time_spent(queue.time_spent),
            "dedicated_time": format_time_spent(queue.dedicated_time),
        }
        dash_tickets.append(dash_ticket)

    ctx = {
        "number_tickets": number_tickets,
        "saved_query": saved_query,
        "basic_ticket_stats": basic_ticket_stats,
        "dash_tickets": dash_tickets,
        "customers": customers,
    }

    return render(request, "helpdesk/report_index.html", ctx)


def get_report_table_and_totals(
    header1: list[str], summarytable: defaultdict, possible_options: list[str]
) -> tuple[list, dict]:
    table = []
    totals = {}
    for item in header1:
        data = []
        for hdr in possible_options:
            if hdr not in totals:
                totals[hdr] = summarytable[item, hdr]
            else:
                totals[hdr] += summarytable[item, hdr]
            data.append(summarytable[item, hdr])
        table.append([item] + data)
    return table, totals


def update_summary_tables(report_queryset, report, summarytable, summarytable2):
    metric3 = False
    for ticket in report_queryset:
        if report == "userpriority":
            metric1 = f"{ticket.get_assigned_to}"
            metric2 = f"{ticket.get_priority_display()}"

        elif report == "userqueue":
            metric1 = f"{ticket.get_assigned_to}"
            metric2 = f"{ticket.queue.title}"

        elif report == "userstatus":
            metric1 = f"{ticket.get_assigned_to}"
            metric2 = f"{ticket.get_status_display()}"

        elif report == "usermonth":
            metric1 = f"{ticket.get_assigned_to}"
            metric2 = f"{ticket.created.year}-{ticket.created.month}"

        elif report == "queuepriority":
            metric1 = f"{ticket.queue.title}"
            metric2 = f"{ticket.get_priority_display()}"

        elif report == "queuestatus":
            metric1 = f"{ticket.queue.title}"
            metric2 = f"{ticket.get_status_display()}"

        elif report == "queuemonth":
            metric1 = f"{ticket.queue.title}"
            metric2 = f"{ticket.created.year}-{ticket.created.month}"

        elif report == "daysuntilticketclosedbymonth":
            metric1 = f"{ticket.queue.title}"
            metric2 = f"{ticket.created.year}-{ticket.created.month}"
            metric3 = ticket.modified - ticket.created
            metric3 = metric3.days

        else:
            raise ValueError(f'report "{report}" is unrecognized.')

        summarytable[metric1, metric2] += 1
        if metric3 and report == "daysuntilticketclosedbymonth":
            summarytable2[metric1, metric2] += metric3


@helpdesk_staff_member_required
def run_report(request: HttpRequest, report: str) -> HttpResponse:
    """
    为指定用户或服务队列生成报表的通用视图。
    """
    ALLOWED_REPORTS = (
        "userstatus",
        "userpriority",
        "userqueue",
        "usermonth",
        "queuemonth",
        "queuestatus",
        "queuepriority",
        "daysuntilticketclosedbymonth",
    )

    index_url = reverse("helpdesk:report_index")
    qs = Ticket.objects.select_related("assigned_to", "queue")

    # 校验报表类型，并保存查询
    if not qs.exists() or report not in ALLOWED_REPORTS:
        return HttpResponseRedirect(index_url)

    try:
        saved_query, query_params = load_saved_query(request)
    except QueryLoadError:
        return HttpResponseRedirect(index_url)

    queues = HelpdeskUser(request.user).get_queues()
    report_queryset = qs.filter(queue__in=queues)

    if request.GET.get("saved_query", None):
        Query(report_queryset, query_to_base64(query_params))

    # 准备数据
    summarytable = defaultdict(int)
    # 使用第二张表处理更复杂的查询
    summarytable2 = defaultdict(int)

    first_ticket = Ticket.objects.all().order_by("created")[0]
    first_month = first_ticket.created.month
    first_year = first_ticket.created.year

    last_ticket = Ticket.objects.all().order_by("-created")[0]
    last_month = last_ticket.created.month
    last_year = last_ticket.created.year

    # 构建统计时间区间
    periods = []
    year, month = first_year, first_month
    working = True
    periods.append(f"{year}-{month}")

    while working:
        month += 1
        if month > 12:
            year += 1
            month = 1
        if (year > last_year) or (month > last_month and year >= last_year):
            working = False
        periods.append(f"{year}-{month}")

    priority_choices = [t[1].title() for t in Ticket.PRIORITY_CHOICES]
    status_choices = [s[1].title() for s in Ticket.STATUS_CHOICES]

    if report == "userpriority":
        title = _("User by Priority")
        desc = _("Total tickets assigned to each user segmented by priority")
        col1heading = _("User")
        possible_options = priority_choices
        charttype = "bar"

    elif report == "userqueue":
        title = _("User by Queue")
        desc = _("Queue wise count of each ticket assigned to each user")
        col1heading = _("User")
        possible_options = [q.title for q in queues]
        charttype = "bar"

    elif report == "userstatus":
        title = _("User by Status")
        desc = _("Count of tickets assigned to each user segmented by status")
        col1heading = _("User")
        possible_options = status_choices
        charttype = "bar"

    elif report == "usermonth":
        title = _("User by Month")
        desc = _("Monthwise count of tickets handled by each user")
        col1heading = _("User")
        possible_options = periods
        charttype = "line"

    elif report == "queuepriority":
        title = _("Queue by Priority")
        desc = _("Count of tickets in each queue segmented by priority")
        col1heading = _("Queue")
        possible_options = priority_choices
        charttype = "bar"

    elif report == "queuestatus":
        title = _("Queue by Status")
        desc = _("Count of tickets in each queue segmented by status")
        col1heading = _("Queue")
        possible_options = status_choices
        charttype = "bar"

    elif report == "queuemonth":
        title = _("Queue by Month")
        desc = _("Count of tickets in each queue shown monthwise")
        col1heading = _("Queue")
        possible_options = periods
        charttype = "line"

    elif report == "daysuntilticketclosedbymonth":
        title = _("Days until ticket closed by Month")
        desc = _("Average number of days it took to close a ticket monthwise")
        col1heading = _("Queue")
        possible_options = periods
        charttype = "line"

    update_summary_tables(report_queryset, report, summarytable, summarytable2)
    if report == "daysuntilticketclosedbymonth":
        for key in summarytable2:
            summarytable[key] = round(summarytable2[key] / summarytable[key], 2)

    header1 = sorted({i for i, _ in summarytable})

    column_headings = [col1heading] + possible_options

    # 用字典保存每个可选项的汇总值
    table, totals = get_report_table_and_totals(header1, summarytable, possible_options)
    # 对数据进行透视，将 header1 字段放在每行第一列，
    # possible_options 对应各项依次放在第二列到最后一列。

    # 向表格添加合计行
    total_data = ["Total"]
    for hdr in possible_options:
        val = totals[hdr]
        if report == "daysuntilticketclosedbymonth":
            val = round(val, 2)
        total_data.append(str(val))

    # Chart.js 图表数据
    y_label = _("Number of tickets")
    labels = possible_options
    datasets = [{"label": row[0], "data": row[1:]} for row in table]
    chart_data = {
        "labels": labels,
        "datasets": datasets,
        "charttype": charttype,
        "y_label": y_label,
    }

    ctx = {
        "title": title,
        "desc": desc,
        "charttype": charttype,
        "headings": column_headings,
        "data": table,
        "total_data": total_data,
        "from_saved_query": saved_query is not None,
        "saved_query": saved_query,
        "chart_data": chart_data,
    }

    return render(request, "helpdesk/report_output.html", ctx)


@helpdesk_staff_member_required
def saved_searches_list(request):
    user = request.user
    saved_queries = SavedSearch.objects.filter(Q(user=user) | Q(shared=True)).distinct()

    return render(
        request,
        "helpdesk/saved_searches_list.html",
        {
            "saved_queries": saved_queries,
        },
    )


@helpdesk_staff_member_required
def save_query(request):
    title = request.POST.get("title", None)
    shared = request.POST.get("shared", False)
    if shared == "on":  # Django 仅将字符串 1、true、t 转换为 True
        shared = True
    query_encoded = request.POST.get("query_encoded", None)

    if not title or not query_encoded:
        return HttpResponseRedirect(reverse("helpdesk:list"))

    query = SavedSearch(
        title=title, shared=shared, query=query_encoded, user=request.user
    )
    query.save()

    return HttpResponseRedirect(
        "{}?saved_query={}".format(reverse("helpdesk:list"), query.id)
    )


@helpdesk_staff_member_required
def delete_saved_query(request, pk):
    query = get_object_or_404(SavedSearch, id=pk, user=request.user)

    if request.method == "POST":
        query.delete()
        return HttpResponseRedirect(reverse("helpdesk:list"))
    else:
        return render(
            request, "helpdesk/confirm_delete_saved_query.html", {"query": query}
        )


class EditUserSettingsView(MustBeStaffMixin, UpdateView):
    template_name = "helpdesk/user_settings.html"
    form_class = UserSettingsForm
    model = UserSettings
    success_url = reverse_lazy("helpdesk:dashboard")

    def get_object(self, queryset=None):
        return UserSettings.objects.get_or_create(user=self.request.user)[0]


@superuser_required
def email_ignore(request: HttpRequest) -> HttpResponse:
    """
    以表格形式显示并管理被忽略的邮箱地址。
    """

    ctx = {"ignore_list": IgnoreEmail.objects.prefetch_related("queues")}
    return render(request, "helpdesk/email_ignore_list.html", ctx)


@superuser_required
def email_ignore_add(request: HttpRequest) -> HttpResponse:
    """
    显示表单，将邮箱地址添加到忽略列表。
    """

    if request.method == "POST":
        form = EmailIgnoreForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, _("Email added to ignore list successfully."))
            return HttpResponseRedirect(reverse("helpdesk:email_ignore"))
    else:
        form = EmailIgnoreForm(request.GET)

    return render(request, "helpdesk/email_ignore_add.html", {"form": form})


@superuser_required
def email_ignore_del(request: HttpRequest, item_id: int) -> HttpResponse:
    """
    从忽略列表中移除一个邮箱地址。
    """

    ignore = get_object_or_404(IgnoreEmail, id=item_id)

    if request.method == "POST":
        ignore.delete()
        messages.success(request, _("Email removed from ignore list successfully."))
        return HttpResponseRedirect(reverse("helpdesk:email_ignore"))

    return render(request, "helpdesk/email_ignore_del.html", {"ignore": ignore})


@helpdesk_staff_member_required
def ticket_cc(request, ticket_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)

    copies_to = ticket.ticketcc_set.all()
    return render(
        request,
        "helpdesk/ticket_cc_list.html",
        {
            "copies_to": copies_to,
            "ticket": ticket,
        },
    )


@helpdesk_staff_member_required
def ticket_cc_add(request, ticket_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)

    form = None
    if request.method == "POST":
        form = TicketCCForm(request.POST)
        if form.is_valid():
            user = form.cleaned_data.get("user")
            email = form.cleaned_data.get("email")
            if user and ticket.ticketcc_set.filter(user=user).exists():
                form.add_error("user", _("Impossible to add twice the same user"))
            elif email and ticket.ticketcc_set.filter(email=email).exists():
                form.add_error(
                    "email", _("Impossible to add twice the same email address")
                )
            else:
                ticketcc = form.save(commit=False)
                ticketcc.ticket = ticket
                ticketcc.save()
                return HttpResponseRedirect(
                    reverse("helpdesk:ticket_cc", kwargs={"ticket_id": ticket.id})
                )

    return render(
        request,
        "helpdesk/ticket_cc_add.html",
        {
            "ticket": ticket,
            "form": form,
            "form_email": TicketCCEmailForm(),
            "form_user": TicketCCUserForm(),
        },
    )


@helpdesk_staff_member_required
def ticket_cc_del(request, ticket_id, cc_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    cc = get_object_or_404(TicketCC, ticket__id=ticket_id, id=cc_id)

    if request.method == "POST":
        cc.delete()
        return HttpResponseRedirect(
            reverse("helpdesk:ticket_cc", kwargs={"ticket_id": cc.ticket.id})
        )

    return render(request, "helpdesk/ticket_cc_del.html", {"ticket": ticket, "cc": cc})


@helpdesk_staff_member_required
def ticket_dependency_add(request, ticket_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    if request.method == "POST":
        form = TicketDependencyForm(ticket, request.POST)
        if form.is_valid():
            ticketdependency = form.save(commit=False)
            ticketdependency.ticket = ticket
            if ticketdependency.ticket != ticketdependency.depends_on:
                ticketdependency.save()
            return redirect(ticket.get_absolute_url())
    else:
        form = TicketDependencyForm(ticket)
    return render(
        request,
        "helpdesk/ticket_dependency_add.html",
        {
            "ticket": ticket,
            "form": form,
        },
    )


@helpdesk_staff_member_required
def ticket_dependency_del(request, ticket_id, dependency_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    dependency = get_object_or_404(
        TicketDependency, ticket__id=ticket_id, id=dependency_id
    )
    if request.method == "POST":
        dependency.delete()
        return HttpResponseRedirect(reverse("helpdesk:view", args=[ticket_id]))
    return render(
        request, "helpdesk/ticket_dependency_del.html", {"dependency": dependency}
    )


@helpdesk_staff_member_required
def ticket_resolves_add(request, ticket_id):
    depends_on = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, depends_on)
    if request.method == "POST":
        form = TicketResolvesForm(depends_on, request.POST)
        if form.is_valid():
            ticketdependency = form.save(commit=False)
            ticketdependency.depends_on = depends_on
            if ticketdependency.ticket != ticketdependency.depends_on:
                ticketdependency.save()
            return redirect(depends_on.get_absolute_url())
    else:
        form = TicketResolvesForm(depends_on)
    return render(
        request,
        "helpdesk/ticket_resolves_add.html",
        {
            "depends_on": depends_on,
            "form": form,
        },
    )


@helpdesk_staff_member_required
def ticket_resolves_del(request, ticket_id, dependency_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)
    dependency = get_object_or_404(
        TicketDependency, ticket__id=ticket_id, id=dependency_id
    )
    depends_on_id = dependency.depends_on.id
    if request.method == "POST":
        dependency.delete()
        return HttpResponseRedirect(reverse("helpdesk:view", args=[depends_on_id]))
    return render(
        request, "helpdesk/ticket_dependency_del.html", {"dependency": dependency}
    )


@helpdesk_staff_member_required
def attachment_preview(request, ticket_id, attachment_id):
    """
    预览包含 HTML 的附件，并使其中的不安全标记失效。

    通常附件直接链接到 MEDIA_ROOT，由 Web 服务器根据扩展名决定内容类型。
    因此，收到的邮件 HTML 正文保存为 .txt，使直接访问的链接不会执行 HTML。
    本视图是唯一将这些字节重新渲染为文档的入口，因此在这里实施三层防护。
    各层防护的作用，以及为何在预览时而非上传时清理内容，参见 helpdesk.sanitize。

    通过视图访问还有一个好处：会执行下方的队列和工单权限检查，原始媒体链接没有此检查。
    """
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)

    attachment = get_object_or_404(
        FollowUpAttachment, id=attachment_id, followup__ticket=ticket
    )
    if attachment.mime_type != "text/html":
        raise Http404("This attachment has no HTML rendering.")

    if not sanitizer_available():
        # 防护组件不可用时拒绝预览；若在这里直接按 text/html 返回原始字节，
        # 就会给邮件发送者留下本视图原本要防止的 XSS 攻击机会。
        return HttpResponse(
            "HTML previews are unavailable because the nh3 package is not "
            "installed. Download the attachment to read its source instead.",
            content_type="text/plain; charset=utf-8",
            status=503,
        )

    attachment.file.open("rb")
    try:
        raw = attachment.file.read()
    finally:
        attachment.file.close()

    response = HttpResponse(
        sanitize_email_html(raw.decode("utf-8", errors="replace")),
        content_type="text/html; charset=utf-8",
    )
    response["Content-Security-Policy"] = preview_csp()
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    return response


@helpdesk_staff_member_required
def attachment_del(request, ticket_id, attachment_id):
    ticket = get_object_or_404(Ticket, id=ticket_id)
    ticket_perm_check(request, ticket)

    attachment = get_object_or_404(
        FollowUpAttachment, id=attachment_id, followup__ticket=ticket
    )
    if request.method == "POST":
        attachment.delete()
        return HttpResponseRedirect(reverse("helpdesk:view", args=[ticket_id]))
    return render(
        request,
        "helpdesk/ticket_attachment_del.html",
        {
            "attachment": attachment,
            "filename": attachment.filename,
        },
    )


def calc_average_nbr_days_until_ticket_resolved(Tickets):
    nbr_closed_tickets = len(Tickets)
    days_per_ticket = 0
    days_each_ticket = []

    for ticket in Tickets:
        time_ticket_open = ticket.modified - ticket.created
        days_this_ticket = time_ticket_open.days
        days_per_ticket += days_this_ticket
        days_each_ticket.append(days_this_ticket)

    if nbr_closed_tickets > 0:
        mean_per_ticket = days_per_ticket / nbr_closed_tickets
    else:
        mean_per_ticket = 0

    return mean_per_ticket


def calc_basic_ticket_stats(Tickets):
    # 所有未关闭工单（待处理、重新打开、已解决），不区分用户
    all_open_tickets = Tickets.exclude(status=Ticket.CLOSED_STATUS)
    today = timezone.now()

    date_30 = date_rel_to_today(today, 30)
    date_60 = date_rel_to_today(today, 60)
    date_30_str = date_30.strftime(CUSTOMFIELD_DATE_FORMAT)
    date_60_str = date_60.strftime(CUSTOMFIELD_DATE_FORMAT)

    # 大于 0 天且不超过 30 天
    ota_le_30 = all_open_tickets.filter(created__gte=date_30_str)
    N_ota_le_30 = len(ota_le_30)

    # 30 至 60 天的区间，具体边界以筛选表达式为准
    ota_le_60_ge_30 = all_open_tickets.filter(
        created__gte=date_60_str, created__lte=date_30_str
    )
    N_ota_le_60_ge_30 = len(ota_le_60_ge_30)

    # 60 天以上区间，具体边界以筛选表达式为准
    ota_ge_60 = all_open_tickets.filter(created__lte=date_60_str)
    N_ota_ge_60 = len(ota_ge_60)

    # OTS：未关闭工单统计（Open Ticket Stats）
    ots = []
    # 标签、记录数量、颜色、排序字符串
    ots.append(
        [
            "Tickets < 30 days",
            N_ota_le_30,
            "success",
            sort_string(date_30_str, ""),
        ]
    )
    ots.append(
        [
            "Tickets 30 - 60 days",
            N_ota_le_60_ge_30,
            "success" if N_ota_le_60_ge_30 == 0 else "warning",
            sort_string(date_60_str, date_30_str),
        ]
    )
    ots.append(
        [
            "Tickets > 60 days",
            N_ota_ge_60,
            "success" if N_ota_ge_60 == 0 else "danger",
            sort_string("", date_60_str),
        ]
    )

    # 所有已关闭工单，不区分用户
    all_closed_tickets = Tickets.filter(status=Ticket.CLOSED_STATUS)
    average_nbr_days_until_ticket_closed = calc_average_nbr_days_until_ticket_resolved(
        all_closed_tickets
    )
    # 最近 60 天内创建、目前已关闭的工单
    all_closed_last_60_days = all_closed_tickets.filter(created__gte=date_60_str)
    average_nbr_days_until_ticket_closed_last_60_days = (
        calc_average_nbr_days_until_ticket_resolved(all_closed_last_60_days)
    )

    # 汇总基本统计数据
    basic_ticket_stats = {
        "average_nbr_days_until_ticket_closed": average_nbr_days_until_ticket_closed,
        "average_nbr_days_until_ticket_closed_last_60_days": average_nbr_days_until_ticket_closed_last_60_days,
        "open_ticket_stats": ots,
    }

    return basic_ticket_stats


def get_color_for_nbr_days(nbr_days):
    if nbr_days < 5:
        color_string = "green"
    elif nbr_days < 10:
        color_string = "orange"
    else:  # 超过 10 天
        color_string = "red"

    return color_string


def days_since_created(today, ticket):
    return (today - ticket.created).days


def date_rel_to_today(today, offset):
    return today - timedelta(days=offset)


def sort_string(begin, end):
    return f"sort=created&date_from={begin}&date_to={end}&status={Ticket.OPEN_STATUS}&status={Ticket.REOPENED_STATUS}&status={Ticket.RESOLVED_STATUS}"


@helpdesk_staff_member_required
def checklist_templates(request, checklist_template_id=None):
    checklist_template = None
    if checklist_template_id:
        checklist_template = get_object_or_404(
            ChecklistTemplate, id=checklist_template_id
        )
    form = ChecklistTemplateForm(request.POST or None, instance=checklist_template)
    if form.is_valid():
        form.save()
        return redirect("helpdesk:checklist_templates")
    return render(
        request,
        "helpdesk/checklist_templates.html",
        {
            "checklists": ChecklistTemplate.objects.all(),
            "checklist_template": checklist_template,
            "form": form,
        },
    )


@helpdesk_staff_member_required
def delete_checklist_template(request, checklist_template_id):
    checklist_template = get_object_or_404(ChecklistTemplate, id=checklist_template_id)
    if request.method == "POST":
        checklist_template.delete()
        return redirect("helpdesk:checklist_templates")
    return render(
        request,
        "helpdesk/checklist_template_confirm_delete.html",
        {
            "checklist_template": checklist_template,
        },
    )


@helpdesk_staff_member_required
def kanban_board(request):
    huser = HelpdeskUser(request.user)
    base_qs = Ticket.objects.select_related("queue", "assigned_to").only(
        "id",
        "title",
        "priority",
        "status",
        "due_date",
        "modified",
        "queue__title",
        "assigned_to__username",
    )

    # 可公开提交不是查看已有工单的授权；保留本人被分派的单张访问资格。
    tickets = base_qs.filter(huser.accessible_tickets_q())

    now = timezone.now()
    default_due_weeks = helpdesk_settings.HELPDESK_KANBAN_DEFAULT_DUE_WEEKS
    exclude_overdue = request.GET.get("exclude_overdue") == "1"
    raw_weeks = request.GET.get("due_weeks", "").strip()
    try:
        parsed = int(raw_weeks) if raw_weeks else None
        if parsed is None:
            due_weeks = default_due_weeks  # 未传参数时使用默认值
        elif parsed <= 0:
            due_weeks = None  # 明确传入 0 表示显示全部
        else:
            due_weeks = parsed
    except ValueError:
        due_weeks = default_due_weeks

    if due_weeks:
        cutoff = now + timedelta(weeks=due_weeks)
        upcoming_q = Q(due_date__isnull=False, due_date__gte=now, due_date__lte=cutoff)
        overdue_q = Q(
            due_date__isnull=False, due_date__lt=now, status__in=Ticket.OPEN_STATUSES
        )
        tickets = tickets.filter(
            upcoming_q if exclude_overdue else upcoming_q | overdue_q
        )

    closed_weeks = (
        helpdesk_settings.HELPDESK_KANBAN_DEFAULT_RENDER_CLOSED_TICKETS_WEEKS or None
    )
    include_archived = request.GET.get("include_archived") == "1"
    if closed_weeks and not include_archived:
        closed_cutoff = now - timedelta(weeks=closed_weeks)
        closed_statuses = [Ticket.CLOSED_STATUS, Ticket.DUPLICATE_STATUS]
        tickets = tickets.exclude(
            status__in=closed_statuses, modified__lt=closed_cutoff
        )

    tickets = tickets.order_by(F("due_date").asc(nulls_last=True), "-modified")

    bucket = {}
    for t in tickets:
        bucket.setdefault(t.status, []).append(t)

    columns = [
        {
            "status": status_value,
            "label": status_label,
            "tickets": bucket.get(status_value, []),
        }
        for status_value, status_label in Ticket.STATUS_CHOICES
    ]

    return render(
        request,
        "helpdesk/kanban.html",
        {
            "columns": columns,
            "due_weeks": due_weeks,
            "default_due_weeks": default_due_weeks,
            "include_archived": include_archived,
            "closed_weeks": closed_weeks,
            "exclude_overdue": exclude_overdue,
            "now": now,
        },
    )


@helpdesk_staff_member_required
@csrf_protect
@transaction.atomic
def kanban_update_ticket(request, ticket_id):
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)
    ticket = get_object_or_404(Ticket.objects.select_for_update(), id=ticket_id)
    huser = HelpdeskUser(request.user)
    if not huser.can_access_ticket(ticket):
        return JsonResponse({"error": "无权修改此工单。"}, status=403)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise TypeError
        new_status = int(data["status"])
        if "expected_status" in data and int(data["expected_status"]) != ticket.status:
            return JsonResponse(
                {"error": "工单状态已被其他人修改，请刷新看板后重试。"}, status=409
            )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid data"}, status=400)
    valid_statuses = [s for s, _ in Ticket.STATUS_CHOICES]
    if new_status not in valid_statuses:
        return JsonResponse({"error": "Invalid status"}, status=400)
    if new_status == ticket.status:
        return JsonResponse({"status": "ok", "new_status": new_status})
    try:
        update_ticket(
            request.user,
            ticket,
            new_status=new_status,
            comment=(
                data.get("resolution", data.get("comment", ""))
                if new_status == Ticket.RESOLVED_STATUS
                else data.get("comment") or _("Status updated from kanban")
            ),
            public=False,
            sla_event_kind="system",
        )
    except ValidationError as error:
        return JsonResponse({"error": "; ".join(error.messages)}, status=400)
    return JsonResponse({"status": "ok", "new_status": new_status})
