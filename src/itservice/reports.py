"""只读运营统计：创建日期选取工单，统一权限和同一观察时刻。"""

from datetime import date, datetime, time, timedelta

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Avg, Count, F, Q
from django.db.models.functions import Coalesce, TruncDate
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from helpdesk.decorators import is_helpdesk_staff
from helpdesk.models import Queue, Ticket
from helpdesk.user import HelpdeskUser

from .models import SlaCycle, TicketSLA


class ReportFilterForm(forms.Form):
    start = forms.DateField(
        label="创建日期起",
        required=False,
        error_messages={"invalid": "请输入有效日期。"},
        widget=forms.DateInput(
            format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}
        ),
    )
    end = forms.DateField(
        label="创建日期止",
        required=False,
        error_messages={"invalid": "请输入有效日期。"},
        widget=forms.DateInput(
            format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}
        ),
    )
    queue = forms.ModelChoiceField(
        label="服务队列",
        queryset=Queue.objects.none(),
        required=False,
        empty_label="全部可访问队列",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, data=None, *args, queues, **kwargs):
        if data is not None:
            data = data.copy()
            today = timezone.localdate()
            if not str(data.get("end") or "").strip():
                data["end"] = today.isoformat()
            if not str(data.get("start") or "").strip():
                try:
                    end = self.base_fields["end"].clean(data["end"])
                except forms.ValidationError:
                    # 保留非法输入，由正式字段校验展示错误，不静默替换。
                    end = today
                data["start"] = date.fromordinal(
                    max(1, end.toordinal() - 29)
                ).isoformat()
        super().__init__(data, *args, **kwargs)
        self.fields["queue"].queryset = queues

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start"), cleaned.get("end")
        if start and end:
            if start > end:
                raise forms.ValidationError("开始日期不能晚于结束日期。")
            if (end - start).days > 365:
                raise forms.ValidationError("一次最多查询366个自然日，请缩小日期范围。")
            if end > timezone.localdate():
                raise forms.ValidationError("结束日期不能晚于今天。")
        return cleaned


def _duration(value):
    if value is None:
        return "暂无样本"
    minutes = max(value.total_seconds() / 60, 0)
    return f"{minutes:.1f} 分钟" if minutes < 60 else f"{minutes / 60:.1f} 小时"


def _ratio(breached, denominator):
    return f"{breached / denominator * 100:.1f}%" if denominator else "暂无样本"


def build_report(tickets, at):
    """不调用SLA刷新/保存；即时判断超时并保留已固化的历史违约。"""
    summary = tickets.aggregate(
        total=Count("pk"),
        active=Count("pk", filter=Q(status__in=Ticket.OPEN_STATUSES)),
        missing_sla=Count("pk", filter=Q(sla__isnull=True)),
    )
    responses = TicketSLA.objects.filter(
        ticket__in=tickets, response_applicable=True, response_due_at__isnull=False
    ).annotate(endpoint=Coalesce("first_response_at", "response_wait_ended_at", at))
    response_stats = responses.aggregate(
        samples=Count(
            "pk",
            filter=Q(first_response_at__gte=F("started_at"), first_response_at__lte=at),
        ),
        average=Avg(
            F("first_response_at") - F("started_at"),
            filter=Q(first_response_at__gte=F("started_at"), first_response_at__lte=at),
        ),
        denominator=Count(
            "pk",
            filter=Q(first_response_at__isnull=False)
            | Q(response_wait_ended_at__isnull=False)
            | Q(response_due_at__lt=at)
            | Q(response_breached_at__isnull=False),
        ),
        breached=Count(
            "pk",
            filter=Q(response_breached_at__isnull=False)
            | Q(endpoint__gt=F("response_due_at")),
        ),
        ended_without_response=Count(
            "pk",
            filter=Q(
                first_response_at__isnull=True, response_wait_ended_at__isnull=False
            ),
        ),
    )
    cycles = (
        SlaCycle.objects.filter(ticket_sla__ticket__in=tickets)
        .exclude(completion_kind=SlaCycle.CompletionKind.DUPLICATE)
        .annotate(endpoint=Coalesce("completed_at", at))
    )
    valid_solution = Q(
        completion_kind=SlaCycle.CompletionKind.RESOLVED,
        completed_at__gte=F("started_at"),
        completed_at__lte=at,
    )
    resolution_stats = cycles.aggregate(
        samples=Count("pk", filter=valid_solution),
        average=Avg(F("completed_at") - F("started_at"), filter=valid_solution),
        denominator=Count(
            "pk",
            filter=Q(completed_at__isnull=False)
            | Q(resolution_due_at__lt=at)
            | Q(resolution_breached_at__isnull=False),
        ),
        breached=Count(
            "pk",
            filter=Q(resolution_breached_at__isnull=False)
            | Q(endpoint__gt=F("resolution_due_at")),
        ),
    )
    for stats in (response_stats, resolution_stats):
        stats["average_label"] = _duration(stats["average"])
        stats["rate"] = _ratio(stats["breached"], stats["denominator"])
    statuses = []
    counts = dict(tickets.order_by().values_list("status").annotate(total=Count("pk")))
    for value, label in Ticket.STATUS_CHOICES:
        count = counts.get(value, 0)
        statuses.append(
            {
                "label": label,
                "count": count,
                "percent": round(count / summary["total"] * 100, 1)
                if summary["total"]
                else 0,
            }
        )
    queues = list(
        tickets.order_by()
        .values("queue_id", "queue__title")
        .annotate(
            total=Count("pk"),
            active=Count("pk", filter=Q(status__in=Ticket.OPEN_STATUSES)),
        )
        .order_by("-total", "queue_id")
    )
    days = list(
        tickets.order_by()
        .annotate(day=TruncDate("created"))
        .values("day")
        .annotate(total=Count("pk"))
        .order_by("day")
    )
    return {
        "summary": summary,
        "response": response_stats,
        "resolution": resolution_stats,
        "statuses": statuses,
        "queues": queues,
        "days": days,
        "day_max": max((row["total"] for row in days), default=1),
        "as_of": at,
    }


@login_required
@require_GET
def service_report(request):
    if not request.user.is_active or not is_helpdesk_staff(request.user):
        raise PermissionDenied
    tickets = HelpdeskUser(request.user).accessible_tickets()
    queues = Queue.objects.filter(
        pk__in=tickets.order_by().values("queue_id")
    ).order_by("title", "pk")
    form = ReportFilterForm(request.GET, queues=queues)
    report = None
    if form.is_valid():
        start = timezone.make_aware(
            datetime.combine(form.cleaned_data["start"], time.min)
        )
        stop = timezone.make_aware(
            datetime.combine(form.cleaned_data["end"] + timedelta(days=1), time.min)
        )
        tickets = tickets.filter(created__gte=start, created__lt=stop)
        if form.cleaned_data["queue"]:
            tickets = tickets.filter(queue=form.cleaned_data["queue"])
        report = build_report(tickets, timezone.now())
    return render(
        request,
        "itservice/service_report.html",
        {"filter_form": form, "report": report},
    )
