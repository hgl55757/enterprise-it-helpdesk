"""自然时间SLA计算；不发送通知、不改变上游人工截止日期或挂起标记。"""

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from helpdesk.decorators import is_helpdesk_staff
from helpdesk.models import Ticket

from .models import SlaCycle, SlaPolicy, TicketSLA

DEFAULT_POLICIES = {
    1: (15, 240),
    2: (30, 480),
    3: (120, 1440),
    4: (240, 4320),
    5: (480, 7200),
}
TERMINAL_STATUSES = {
    Ticket.RESOLVED_STATUS: SlaCycle.CompletionKind.RESOLVED,
    Ticket.CLOSED_STATUS: SlaCycle.CompletionKind.CLOSED,
    Ticket.DUPLICATE_STATUS: SlaCycle.CompletionKind.DUPLICATE,
}


def _event_time(at):
    # 上游允许测试/导入传入naive时间；统一比较口径但不改写原工单时间。
    if settings.USE_TZ and timezone.is_naive(at):
        return timezone.make_aware(at, timezone.get_current_timezone())
    if not settings.USE_TZ and timezone.is_aware(at):
        return timezone.make_naive(at, timezone.get_current_timezone())
    return at


def _policy(priority):
    """政策暂缺时采用已确认默认值，不让工单因缺一条配置保存失败。"""
    priority = int(priority)
    if priority not in DEFAULT_POLICIES:
        priority = 3
    policy = SlaPolicy.objects.filter(priority=priority).first()
    if policy:
        return priority, policy.response_minutes, policy.resolution_minutes
    response, resolution = DEFAULT_POLICIES[priority]
    return priority, response, resolution


def _new_cycle(sla, ticket, at):
    previous = sla.cycles.order_by("-number").first()
    priority, _response, resolution = _policy(ticket.priority)
    return SlaCycle.objects.create(
        ticket_sla=sla,
        number=previous.number + 1 if previous else 1,
        started_at=at,
        priority=priority,
        resolution_minutes=resolution,
        resolution_due_at=at + timedelta(minutes=resolution),
    )


def _refresh_locked(sla, at):
    counts = {"response": 0, "resolution": 0}
    response_end = sla.first_response_at or sla.response_wait_ended_at or at
    if (
        sla.response_applicable
        and sla.response_due_at is not None
        and sla.response_breached_at is None
        and response_end > sla.response_due_at
    ):
        sla.response_breached_at = sla.response_due_at
        sla.save(update_fields=("response_breached_at",))
        counts["response"] = 1
    for cycle in sla.cycles.filter(resolution_breached_at__isnull=True):
        endpoint = cycle.completed_at or at
        if endpoint > cycle.resolution_due_at:
            cycle.resolution_breached_at = cycle.resolution_due_at
            cycle.save(update_fields=("resolution_breached_at",))
            counts["resolution"] += 1
    return counts


def _sync_locked(sla, ticket, at):
    previous_status = sla.observed_status
    active = sla.cycles.filter(completed_at__isnull=True).first()
    if ticket.status in TERMINAL_STATUSES:
        if active:
            active.completed_at = at
            active.completion_kind = TERMINAL_STATUSES[ticket.status]
            active.save(update_fields=("completed_at", "completion_kind"))
        if sla.response_wait_ended_at is None:
            sla.response_wait_ended_at = at
            sla.save(update_fields=("response_wait_ended_at",))
    elif (
        ticket.status in Ticket.OPEN_STATUSES
        and previous_status in TERMINAL_STATUSES
        and active is None
    ):
        _new_cycle(sla, ticket, at)
    if previous_status != ticket.status:
        sla.observed_status = ticket.status
        sla.save(update_fields=("observed_status",))
    _refresh_locked(sla, at)
    return sla


def _start_locked(ticket, at, response_applicable=True):
    sla = TicketSLA.objects.select_for_update().filter(ticket_id=ticket.pk).first()
    if sla is not None:
        return sla
    priority, response, _resolution = _policy(ticket.priority)
    sla = TicketSLA.objects.create(
        ticket_id=ticket.pk,
        started_at=at,
        priority=priority,
        response_minutes=response if response_applicable else None,
        response_applicable=response_applicable,
        response_due_at=at + timedelta(minutes=response)
        if response_applicable
        else None,
        observed_status=ticket.status,
    )
    _new_cycle(sla, ticket, at)
    return _sync_locked(sla, ticket, at)


@transaction.atomic
def start_sla(ticket, at=None):
    """只在新票创建时初始化；显式重复调用不追改期限。"""
    Ticket.objects.select_for_update().get(pk=ticket.pk)
    return _start_locked(ticket, _event_time(at or ticket.created or timezone.now()))


@transaction.atomic
def record_update(
    ticket,
    followup=None,
    actor=None,
    comment="",
    public=False,
    event_kind="reply",
    at=None,
    old_status=None,
):
    """受控更新在保存当前工单前调用，传入对象的新状态才是本次动作目标。"""
    at = _event_time(
        at or (followup.date if followup is not None else None) or timezone.now()
    )
    # 锁定数据库行以建立全入口一致锁序；不能以其旧状态覆盖传入的新状态。
    Ticket.objects.select_for_update().get(pk=ticket.pk)
    sla = TicketSLA.objects.select_for_update().filter(ticket_id=ticket.pk).first()
    if sla is None:
        # 启用前旧票不猜测原首响；仅在真实重开时从本轮开始。
        if old_status in TERMINAL_STATUSES and ticket.status in Ticket.OPEN_STATUSES:
            return _start_locked(ticket, at, response_applicable=False)
        return None
    if (
        sla.response_applicable
        and sla.first_response_at is None
        and sla.response_wait_ended_at is None
        and event_kind == "reply"
        and public is True
        and isinstance(comment, str)
        and comment.strip()
        and actor is not None
        and is_helpdesk_staff(actor)
        and actor.pk != ticket.submitter_id
        and followup is not None
        and followup.pk is not None
        and followup.ticket_id == ticket.pk
        and at >= sla.started_at
    ):
        sla.first_response_at = at
        sla.first_response_followup = followup
        sla.save(update_fields=("first_response_at", "first_response_followup"))
    return _sync_locked(sla, ticket, at)


def refresh_breaches(at=None):
    """仅固化首次越界事实；重复扫描不新增，不派发尚未实现的通知任务。"""
    at = _event_time(at or timezone.now())
    counts = {"response": 0, "resolution": 0}
    ids = TicketSLA.objects.order_by("ticket_id").values_list("ticket_id", flat=True)
    for ticket_id in ids.iterator(chunk_size=200):
        with transaction.atomic():
            if not Ticket.objects.select_for_update().filter(pk=ticket_id).exists():
                continue
            sla = (
                TicketSLA.objects.select_for_update()
                .filter(ticket_id=ticket_id)
                .first()
            )
            if sla is None:
                continue
            changed = _refresh_locked(sla, at)
            for kind in counts:
                counts[kind] += changed[kind]
    return counts
