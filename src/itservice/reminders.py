"""SLA提醒的数据库队列、条件领取及有限重试；不依赖Redis。"""

from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from helpdesk.decorators import is_helpdesk_staff
from helpdesk.models import Ticket

from .models import SlaCycle, SlaReminder, TicketSLA
from .sla import refresh_breaches


def enqueue_sla_reminders(at=None):
    at = at or timezone.now()
    refresh_breaches(at)
    created = 0
    candidates = TicketSLA.objects.filter(
        response_applicable=True,
        first_response_at=None,
        response_wait_ended_at=None,
        response_breached_at__isnull=False,
    )
    for sla in candidates.iterator():
        with transaction.atomic():
            Ticket.objects.select_for_update().get(pk=sla.ticket_id)
            sla.refresh_from_db()
            if sla.first_response_at or sla.response_wait_ended_at:
                continue
            _, new = SlaReminder.objects.get_or_create(
                ticket_sla=sla,
                kind=SlaReminder.Kind.RESPONSE,
                defaults={"due_at": sla.response_due_at, "next_attempt_at": at},
            )
            created += new
    for cycle in (
        SlaCycle.objects.filter(completed_at=None, resolution_breached_at__isnull=False)
        .select_related("ticket_sla")
        .iterator()
    ):
        with transaction.atomic():
            Ticket.objects.select_for_update().get(pk=cycle.ticket_sla.ticket_id)
            cycle.refresh_from_db()
            if cycle.completed_at:
                continue
            _, new = SlaReminder.objects.get_or_create(
                cycle=cycle,
                kind=SlaReminder.Kind.RESOLUTION,
                defaults={
                    "ticket_sla_id": cycle.ticket_sla_id,
                    "due_at": cycle.resolution_due_at,
                    "next_attempt_at": at,
                },
            )
            created += new
    return created


def _eligible(reminder):
    sla = reminder.ticket_sla
    if reminder.kind == SlaReminder.Kind.RESPONSE:
        return (
            sla.response_applicable
            and sla.first_response_at is None
            and sla.response_wait_ended_at is None
        )
    return (
        reminder.cycle is not None
        and reminder.cycle.completed_at is None
        and reminder.cycle.ticket_sla_id == sla.pk
    )


def _recipients(ticket):
    recipients = list(getattr(settings, "ITSERVICE_SLA_MANAGER_EMAILS", ()))
    owner = ticket.assigned_to
    if owner and is_helpdesk_staff(owner) and owner.is_active and owner.email:
        recipients.append(owner.email)
    result = {}
    for address in recipients:
        address = address.strip()
        validate_email(address)
        result.setdefault(address.casefold(), address)
    if not result:
        raise ValueError("No configured recipient")
    return list(result.values())


@transaction.atomic
def _claim(pk, at):
    ticket_id = (
        SlaReminder.objects.filter(pk=pk)
        .values_list("ticket_sla__ticket_id", flat=True)
        .first()
    )
    if ticket_id is None:
        return None
    ticket = (
        Ticket.objects.select_for_update(of=("self",))
        .select_related("assigned_to")
        .get(pk=ticket_id)
    )
    reminder = (
        SlaReminder.objects.select_for_update(of=("self",))
        .select_related("ticket_sla", "cycle")
        .get(pk=pk)
    )
    if (
        reminder.status not in (SlaReminder.Status.PENDING, SlaReminder.Status.FAILED)
        or reminder.next_attempt_at is None
        or reminder.next_attempt_at > at
    ):
        return None
    if not _eligible(reminder):
        reminder.status = SlaReminder.Status.SKIPPED
        reminder.next_attempt_at = None
        reminder.last_error = "首响等待或本轮处理已结束，不发送过期提醒。"
        reminder.save(update_fields=("status", "next_attempt_at", "last_error"))
        return None
    # 即使SQLite不提供行锁，条件更新也只有一个领取者能成功。
    claimed = SlaReminder.objects.filter(
        pk=pk, status=reminder.status, attempts=reminder.attempts
    ).update(
        status=SlaReminder.Status.SENDING,
        attempts=reminder.attempts + 1,
        claimed_at=at,
        next_attempt_at=None,
        recipients=[],
    )
    if not claimed:
        return None
    reminder.status = SlaReminder.Status.SENDING
    reminder.attempts += 1
    return reminder, ticket


def dispatch_sla_reminders(at=None, limit=50):
    at = at or timezone.now()
    result = {"sent": 0, "failed": 0}
    ids = list(
        SlaReminder.objects.filter(
            status__in=(SlaReminder.Status.PENDING, SlaReminder.Status.FAILED),
            next_attempt_at__lte=at,
        )
        .order_by("next_attempt_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    for pk in ids:
        claim = _claim(pk, at)
        if claim is None:
            continue
        reminder, ticket = claim
        try:
            recipients = _recipients(ticket)
            if not SlaReminder.objects.filter(
                pk=pk, status=SlaReminder.Status.SENDING, attempts=reminder.attempts
            ).update(recipients=recipients):
                continue
            subject = f"[SLA] 工单 #{ticket.pk} {reminder.get_kind_display()}"
            body = f"工单：#{ticket.pk} {ticket.title}\n提醒：{reminder.get_kind_display()}\n截止时间（UTC）：{reminder.due_at.isoformat()}\n请登录服务台核对当前状态并处理。\n提醒编号：{reminder.pk}"
            if (
                send_mail(
                    subject,
                    body,
                    settings.DEFAULT_FROM_EMAIL,
                    recipients,
                    fail_silently=False,
                )
                != 1
            ):
                raise RuntimeError("Mail backend did not accept message")
        except (
            OSError,
            ValueError,
            RuntimeError,
            ValidationError,
            ImproperlyConfigured,
        ) as error:
            # 不把SMTP凭据/完整异常内容保存进业务记录。
            retry_at = (
                at
                + timedelta(seconds=min(60 * 2 ** min(reminder.attempts - 1, 6), 3600))
                if reminder.attempts < 5
                else None
            )
            SlaReminder.objects.filter(
                pk=pk, status=SlaReminder.Status.SENDING, attempts=reminder.attempts
            ).update(
                status=SlaReminder.Status.FAILED,
                next_attempt_at=retry_at,
                last_error=f"{type(error).__name__}：未能提交邮件，请检查收件人和邮件后端配置。",
            )
            result["failed"] += 1
        else:
            SlaReminder.objects.filter(
                pk=pk, status=SlaReminder.Status.SENDING, attempts=reminder.attempts
            ).update(
                status=SlaReminder.Status.SENT, sent_at=timezone.now(), last_error=""
            )
            result["sent"] += 1
    return result
