"""只读展示SLA，读取页面不固化超时，也不触发提醒。"""

from django.utils import timezone

from .models import TicketSLA


def sla_summary(ticket, at=None):
    tracker = TicketSLA.objects.filter(ticket=ticket).first()
    if tracker is None:
        return None
    at = at or timezone.now()
    rows = list(tracker.cycles.order_by("-number")[:20])
    if not tracker.response_applicable:
        response_label = "历史工单：首响不适用"
    elif tracker.first_response_at:
        response_label = "已响应（超时）" if tracker.response_breached_at else "已响应"
    elif tracker.response_wait_ended_at:
        response_label = (
            "首轮结束前未响应（超时）"
            if tracker.response_breached_at
            else "首轮结束前未响应"
        )
    else:
        response_label = (
            "等待响应（已超时）" if at > tracker.response_due_at else "等待响应"
        )
    cycles = []
    names = {"resolved": "已解决", "closed": "直接关闭", "duplicate": "重复标记"}
    for cycle in rows:
        overdue = bool(cycle.resolution_breached_at) or (
            not cycle.completed_at and at > cycle.resolution_due_at
        )
        label = names.get(cycle.completion_kind, "处理中")
        if overdue:
            label += "（已超时）"
        cycles.append({"record": cycle, "label": label})
    return {"tracker": tracker, "response_label": response_label, "cycles": cycles}
