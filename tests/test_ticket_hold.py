"""挂起入口的权限、CSRF、原因、原子性和幂等回归。"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue, Ticket
from helpdesk.ticket_hold import set_ticket_hold


class TicketHoldTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        self.worker = get_user_model().objects.create_user(
            username="worker", is_staff=True
        )
        self.employee = get_user_model().objects.create_user(username="employee")
        self.queue = Queue.objects.create(title="Support", slug="hold-regressions")
        self.ticket = Ticket.objects.create(
            title="Hold ticket", queue=self.queue, submitter=self.employee
        )
        self.url = reverse("helpdesk:hold", args=[self.ticket.pk])
        self.resume = reverse("helpdesk:unhold", args=[self.ticket.pk])
        self.client.force_login(self.worker)

    def test_get_never_changes_hold_flag(self):
        for url in (self.url, self.resume):
            self.assertEqual(self.client.get(url).status_code, 405)
        self.ticket.refresh_from_db()
        self.assertFalse(self.ticket.on_hold)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_hold_requires_nonblank_reason(self):
        for reason in ("", " "):
            response = self.client.post(self.url, {"hold_reason": reason})
            self.assertEqual(response.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertFalse(self.ticket.on_hold)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_hold_and_resume_are_private_audited_and_idempotent(self):
        self.assertEqual(
            self.client.post(
                self.url, {"hold_reason": "Waiting for replacement"}
            ).status_code,
            302,
        )
        self.assertEqual(
            self.client.post(self.url, {"hold_reason": "Duplicate"}).status_code, 302
        )
        self.ticket.refresh_from_db()
        self.assertTrue(self.ticket.on_hold)
        followup = self.ticket.followup_set.get()
        self.assertEqual(followup.comment, "Waiting for replacement")
        self.assertFalse(followup.public)
        self.assertEqual(followup.user_id, self.worker.pk)
        self.assertEqual(followup.ticketchange_set.get().old_value, "False")
        self.assertEqual(followup.ticketchange_set.get().new_value, "True")
        self.assertEqual(self.client.post(self.resume).status_code, 302)
        self.assertEqual(self.client.post(self.resume).status_code, 302)
        self.ticket.refresh_from_db()
        self.assertFalse(self.ticket.on_hold)
        self.assertEqual(self.ticket.followup_set.count(), 2)
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)

    def test_closed_or_resolved_or_duplicate_cannot_newly_hold(self):
        for status in (
            Ticket.RESOLVED_STATUS,
            Ticket.CLOSED_STATUS,
            Ticket.DUPLICATE_STATUS,
        ):
            self.ticket.status = status
            self.ticket.save()
            self.assertEqual(
                self.client.post(self.url, {"hold_reason": "Wait"}).status_code, 400
            )
            self.ticket.refresh_from_db()
            self.assertFalse(self.ticket.on_hold)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_can_clear_legacy_closed_hold(self):
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.on_hold = True
        self.ticket.save()
        self.assertEqual(self.client.post(self.resume).status_code, 302)
        self.ticket.refresh_from_db()
        self.assertFalse(self.ticket.on_hold)
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)

    def test_csrf_required_for_both_actions(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.worker)
        for url in (self.url, self.resume):
            self.assertEqual(client.post(url, {"hold_reason": "Wait"}).status_code, 403)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_employee_and_foreign_staff_cannot_use_service(self):
        with self.assertRaises(PermissionDenied):
            set_ticket_hold(self.ticket, self.employee, True, "Wait")
        with (
            patch.object(
                helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
            ),
            self.assertRaises(PermissionDenied),
        ):
            set_ticket_hold(self.ticket, self.worker, True, "Wait")
        self.assertFalse(self.ticket.followup_set.exists())

    def test_audit_failure_rolls_back_flag(self):
        with (
            patch(
                "helpdesk.ticket_hold.TicketChange.objects.create",
                side_effect=ValidationError("Failure"),
            ),
            self.assertRaises(ValidationError),
        ):
            set_ticket_hold(self.ticket, self.worker, True, "Wait")
        self.ticket.refresh_from_db()
        self.assertFalse(self.ticket.on_hold)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_api_rejects_missing_hold_reason_then_audits_private_reason(self):
        url = f"/api/tickets/{self.ticket.pk}/"
        response = self.client.patch(
            url,
            {"on_hold": True, "title": "Must not save"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.title, "Hold ticket")
        self.assertFalse(self.ticket.on_hold)
        response = self.client.patch(
            url,
            {"on_hold": True, "hold_reason": "Internal waiting"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.ticket.refresh_from_db()
        self.assertTrue(self.ticket.on_hold)
        self.assertFalse(self.ticket.followup_set.get().public)
        self.assertEqual(self.ticket.followup_set.get().comment, "Internal waiting")
        self.assertEqual(
            self.client.patch(
                url, {"on_hold": False}, content_type="application/json"
            ).status_code,
            200,
        )
        self.assertEqual(self.ticket.followup_set.count(), 2)

    def test_api_cannot_newly_hold_when_resolving(self):
        response = self.client.patch(
            f"/api/tickets/{self.ticket.pk}/",
            {
                "status": Ticket.RESOLVED_STATUS,
                "resolution": "Fixed",
                "on_hold": True,
                "hold_reason": "Wait",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.ticket.refresh_from_db()
        self.assertFalse(self.ticket.on_hold)
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_admin_cannot_create_ticket_around_readonly_workflow_fields(self):
        admin = get_user_model().objects.create_superuser(
            username="system-admin", email="admin@example.com", password="test"
        )
        self.client.force_login(admin)
        self.assertEqual(
            self.client.get(reverse("admin:helpdesk_ticket_add")).status_code, 403
        )
