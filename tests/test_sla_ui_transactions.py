"""SLA展示不写库，SLA失败与工单操作一起回滚。"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from helpdesk.models import Queue, Ticket
from helpdesk.update_ticket import update_ticket
from itservice.models import TicketSLA


class SlaUiAndTransactionTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        self.employee = get_user_model().objects.create_user(
            username="employee", email="employee@example.com"
        )
        self.worker = get_user_model().objects.create_user(
            username="worker", is_staff=True
        )
        self.queue = Queue.objects.create(title="Support", slug="sla-ui")
        self.ticket = Ticket.objects.create(
            title="Tracked", queue=self.queue, submitter=self.employee
        )

    def test_staff_reads_live_overdue_without_mutating_sla_or_exposing_panel_to_employee(
        self,
    ):
        sla = self.ticket.sla
        later = sla.response_due_at + timedelta(seconds=1)
        self.client.force_login(self.worker)
        with patch("itservice.sla_display.timezone.now", return_value=later):
            response = self.client.get(reverse("helpdesk:view", args=[self.ticket.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SLA 服务时限")
        self.assertContains(response, "等待响应（已超时）")
        sla.refresh_from_db()
        self.assertIsNone(sla.response_breached_at)
        self.client.force_login(self.employee)
        response = self.client.get(
            reverse("helpdesk:public_view"), {"ticket": self.ticket.pk}
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "SLA 服务时限")

    def test_initialization_failure_rolls_back_new_ticket(self):
        with (
            patch(
                "itservice.signals.start_sla",
                side_effect=RuntimeError("SLA storage failure"),
            ),
            self.assertRaises(RuntimeError),
        ):
            Ticket.objects.create(title="Must not persist", queue=self.queue)
        self.assertFalse(Ticket.objects.filter(title="Must not persist").exists())
        self.assertEqual(TicketSLA.objects.count(), 1)

    def test_update_failure_rolls_back_followup_and_ticket_change(self):
        with (
            patch(
                "itservice.sla.record_update",
                side_effect=RuntimeError("SLA storage failure"),
            ),
            self.assertRaises(RuntimeError),
        ):
            update_ticket(
                self.worker,
                self.ticket,
                comment="Fixed",
                public=True,
                new_status=Ticket.RESOLVED_STATUS,
            )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertIsNone(self.ticket.sla.first_response_at)
        self.assertFalse(self.ticket.followup_set.exists())
