"""统计口径、授权范围、日期边界与只读回归。"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue, Ticket
from itservice.models import SlaCycle, TicketSLA
from itservice.reports import build_report


class ServiceReportTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username="report-worker", is_staff=True
        )
        self.employee = get_user_model().objects.create_user(
            username="report-requester"
        )
        self.queue = Queue.objects.create(title="Allowed queue", slug="report-allowed")
        self.other = Queue.objects.create(title="Hidden queue", slug="report-hidden")
        self.at = timezone.now().replace(microsecond=0)
        self.url = reverse("helpdesk:itservice:service_report")
        self.client.force_login(self.staff)

    def ticket(self, **kwargs):
        return Ticket.objects.create(title="Sample", queue=self.queue, **kwargs)

    def test_anonymous_employee_and_inactive_cannot_read_reports(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.employee)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.staff.is_active = False
        self.staff.save()
        self.client.force_login(self.staff)
        self.assertNotEqual(self.client.get(self.url).status_code, 200)

    def test_staff_default_scope_and_empty_samples(self):
        self.ticket()
        result = self.client.get(self.url)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.context["report"]["summary"]["total"], 1)
        self.assertContains(result, "暂无样本")
        self.assertContains(result, "服务运营报表")

    def test_queue_permissions_and_personal_assignment_are_both_preserved(self):
        self.ticket()
        Ticket.objects.create(
            title="Private assigned", queue=self.other, assigned_to=self.staff
        )
        Ticket.objects.create(title="Must remain hidden", queue=self.other)
        self.staff.user_permissions.add(
            Permission.objects.get(codename=self.queue.permission_name.split(".")[1])
        )
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            result = self.client.get(self.url)
        self.assertEqual(result.context["report"]["summary"]["total"], 2)

    def test_hidden_queue_is_not_a_filter_option_and_cannot_be_injected(self):
        self.ticket()
        Ticket.objects.create(title="Hidden", queue=self.other)
        today = timezone.localdate().isoformat()
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            result = self.client.get(
                self.url, {"start": today, "end": today, "queue": self.other.pk}
            )
        self.assertIsNone(result.context["report"])
        self.assertNotContains(result, "Hidden queue")
        self.assertContains(result, "请检查筛选条件")

    def test_metric_samples_denominators_and_missing_history(self):
        solved = self.ticket()
        late = self.ticket()
        waiting = self.ticket()
        history = self.ticket()
        TicketSLA.objects.filter(ticket=history).delete()
        started = self.at - timedelta(hours=6)
        Ticket.objects.filter(pk=solved.pk).update(status=Ticket.RESOLVED_STATUS)
        TicketSLA.objects.filter(ticket=solved).update(
            started_at=started,
            first_response_at=started + timedelta(minutes=30),
            response_due_at=started + timedelta(hours=2),
            response_wait_ended_at=started + timedelta(hours=4),
        )
        SlaCycle.objects.filter(ticket_sla__ticket=solved).update(
            started_at=started,
            completed_at=started + timedelta(hours=4),
            completion_kind="resolved",
            resolution_due_at=started + timedelta(days=1),
        )
        TicketSLA.objects.filter(ticket=late).update(
            started_at=started, response_due_at=self.at - timedelta(hours=1)
        )
        SlaCycle.objects.filter(ticket_sla__ticket=late).update(
            resolution_due_at=self.at - timedelta(hours=1)
        )
        TicketSLA.objects.filter(ticket=waiting).update(
            response_due_at=self.at + timedelta(hours=1)
        )
        SlaCycle.objects.filter(ticket_sla__ticket=waiting).update(
            resolution_due_at=self.at + timedelta(hours=1)
        )
        report = build_report(Ticket.objects.all(), self.at)
        self.assertEqual(report["summary"], {"total": 4, "active": 3, "missing_sla": 1})
        self.assertEqual(report["response"]["samples"], 1)
        self.assertEqual(report["response"]["average"], timedelta(minutes=30))
        self.assertEqual(report["resolution"]["average"], timedelta(hours=4))
        for name in ("response", "resolution"):
            self.assertEqual(report[name]["denominator"], 2)
            self.assertEqual(report[name]["breached"], 1)
            self.assertEqual(report[name]["rate"], "50.0%")

    def test_closed_and_duplicate_are_not_successful_solution_duration_samples(self):
        closed, duplicate = self.ticket(), self.ticket()
        for ticket, kind in ((closed, "closed"), (duplicate, "duplicate")):
            SlaCycle.objects.filter(ticket_sla__ticket=ticket).update(
                completed_at=self.at,
                completion_kind=kind,
                resolution_due_at=self.at - timedelta(seconds=1),
            )
        report = build_report(Ticket.objects.all(), self.at)
        self.assertEqual(report["resolution"]["samples"], 0)
        self.assertEqual(report["resolution"]["denominator"], 1)
        self.assertEqual(report["resolution"]["breached"], 1)

    def test_reopen_counts_each_cycle_and_keeps_historical_breach(self):
        ticket = self.ticket()
        start = self.at - timedelta(hours=8)
        first = SlaCycle.objects.get(ticket_sla__ticket=ticket)
        SlaCycle.objects.filter(pk=first.pk).update(
            started_at=start,
            completed_at=start + timedelta(hours=2),
            resolution_due_at=start + timedelta(hours=1),
            completion_kind="resolved",
            resolution_breached_at=start + timedelta(hours=1),
        )
        SlaCycle.objects.create(
            ticket_sla=ticket.sla,
            number=2,
            started_at=start + timedelta(hours=3),
            priority=3,
            resolution_minutes=1440,
            resolution_due_at=self.at + timedelta(hours=1),
        )
        report = build_report(Ticket.objects.all(), self.at)
        self.assertEqual(report["resolution"]["average"], timedelta(hours=2))
        self.assertEqual(report["resolution"]["denominator"], 1)
        self.assertEqual(report["resolution"]["breached"], 1)

    def test_exact_deadline_is_not_breached_and_read_does_not_write(self):
        ticket = self.ticket()
        due = ticket.sla.response_due_at
        before = list(TicketSLA.objects.values())
        self.assertEqual(
            build_report(Ticket.objects.all(), due)["response"]["denominator"], 0
        )
        self.assertEqual(
            build_report(Ticket.objects.all(), due + timedelta(microseconds=1))[
                "response"
            ]["breached"],
            1,
        )
        self.assertEqual(before, list(TicketSLA.objects.values()))

    def test_historical_response_not_applicable_and_ended_without_reply(self):
        historical, ended = self.ticket(), self.ticket()
        TicketSLA.objects.filter(ticket=historical).update(
            response_applicable=False, response_due_at=None
        )
        TicketSLA.objects.filter(ticket=ended).update(response_wait_ended_at=self.at)
        report = build_report(Ticket.objects.all(), self.at)
        self.assertEqual(report["response"]["denominator"], 1)
        self.assertEqual(report["response"]["ended_without_response"], 1)
        self.assertEqual(report["response"]["samples"], 0)

    def test_creation_date_boundaries_are_local_and_end_is_inclusive(self):
        from datetime import datetime, time

        today = timezone.localdate()
        midnight = timezone.make_aware(datetime.combine(today, time.min))
        tickets = [self.ticket() for _ in range(4)]
        for ticket, at in zip(
            tickets,
            [
                midnight - timedelta(microseconds=1),
                midnight,
                midnight + timedelta(days=1) - timedelta(microseconds=1),
                midnight + timedelta(days=1),
            ],
            strict=True,
        ):
            Ticket.objects.filter(pk=ticket.pk).update(created=at)
        result = self.client.get(self.url, {"start": today, "end": today})
        self.assertEqual(result.context["report"]["summary"]["total"], 2)

    def test_invalid_dates_produce_single_error_area_and_no_statistics(self):
        today = timezone.localdate()
        cases = [
            (today, today - timedelta(days=1)),
            ("bad", today),
            (today - timedelta(days=366), today),
            (today, today + timedelta(days=1)),
        ]
        for start, end in cases:
            with self.subTest(start=start, end=end):
                response = self.client.get(self.url, {"start": start, "end": end})
                self.assertIsNone(response.context["report"])
                self.assertContains(response, 'role="alert"', count=1)

    def test_grouping_does_not_multiply_tickets_by_followups_or_cycles(self):
        ticket = self.ticket()
        SlaCycle.objects.filter(ticket_sla__ticket=ticket).update(
            completed_at=self.at, completion_kind="closed"
        )
        SlaCycle.objects.create(
            ticket_sla=ticket.sla,
            number=2,
            priority=3,
            started_at=self.at,
            resolution_minutes=1440,
            resolution_due_at=self.at + timedelta(days=1),
        )
        report = build_report(Ticket.objects.all(), self.at)
        self.assertEqual(report["summary"]["total"], 1)
        self.assertEqual(report["queues"][0]["total"], 1)
        self.assertEqual(sum(row["count"] for row in report["statuses"]), 1)

    def test_report_service_query_count_does_not_grow_with_ticket_count(self):
        for _ in range(12):
            self.ticket()
        with CaptureQueriesContext(connection) as queries:
            build_report(Ticket.objects.all(), self.at)
        self.assertLessEqual(len(queries), 6)

    @override_settings(LANGUAGE_CODE="zh-hans")
    def test_default_dates_render_as_iso_values_in_browser_date_inputs(self):
        today = timezone.localdate()
        response = self.client.get(self.url)
        self.assertContains(
            response,
            'name="start" value="' + (today - timedelta(days=29)).isoformat() + '"',
        )
        self.assertContains(response, 'name="end" value="' + today.isoformat() + '"')
        self.assertNotIn(
            "required", response.context["filter_form"]["start"].field.widget.attrs
        )
        self.assertFalse(response.context["filter_form"].fields["start"].required)

    def test_selecting_only_queue_applies_default_dates(self):
        self.ticket()
        response = self.client.get(self.url, {"queue": self.queue.pk})
        self.assertEqual(response.context["report"]["summary"]["total"], 1)
        form = response.context["filter_form"]
        self.assertEqual(form.cleaned_data["end"], timezone.localdate())
        self.assertEqual(
            form.cleaned_data["start"], timezone.localdate() - timedelta(days=29)
        )

    def test_only_end_date_selects_thirty_days_ending_on_that_date(self):
        end = timezone.localdate() - timedelta(days=45)
        response = self.client.get(self.url, {"end": end.isoformat()})
        self.assertIsNotNone(response.context["report"])
        form = response.context["filter_form"]
        self.assertEqual(form.cleaned_data["end"], end)
        self.assertEqual(form.cleaned_data["start"], end - timedelta(days=29))

    def test_only_start_date_defaults_end_to_today(self):
        start = timezone.localdate() - timedelta(days=5)
        response = self.client.get(self.url, {"start": start.isoformat()})
        self.assertIsNotNone(response.context["report"])
        form = response.context["filter_form"]
        self.assertEqual(form.cleaned_data["start"], start)
        self.assertEqual(form.cleaned_data["end"], timezone.localdate())

    def test_cleared_dates_are_filled_but_invalid_date_is_not_hidden(self):
        response = self.client.get(self.url, {"start": " ", "end": ""})
        self.assertIsNotNone(response.context["report"])
        self.assertEqual(
            response.context["filter_form"].cleaned_data["end"], timezone.localdate()
        )
        invalid = self.client.get(self.url, {"end": "bad"})
        self.assertIsNone(invalid.context["report"])
        self.assertContains(invalid, "请输入有效日期。")
