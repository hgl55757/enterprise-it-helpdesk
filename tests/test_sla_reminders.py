"""SLA提醒去重、失效判断、有限重试和人工恢复。"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.admin import AdminSite
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase, override_settings

from helpdesk.models import Queue, Ticket
from itservice.admin import SlaReminderAdmin
from itservice.models import SlaReminder
from itservice.reminders import _claim, dispatch_sla_reminders, enqueue_sla_reminders


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ITSERVICE_SLA_MANAGER_EMAILS=(),
)
class SlaReminderTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(
            username="owner", is_staff=True, email="worker@example.com"
        )
        self.queue = Queue.objects.create(title="Support", slug="reminders")
        self.ticket = Ticket.objects.create(
            title="Repair", queue=self.queue, assigned_to=self.owner
        )
        self.at = self.ticket.sla.response_due_at + timedelta(seconds=1)

    def prepare(self):
        self.assertEqual(enqueue_sla_reminders(self.at), 1)
        return SlaReminder.objects.get()

    def test_repeated_scan_and_database_constraint_prevent_duplicate_response(self):
        reminder = self.prepare()
        self.assertEqual(enqueue_sla_reminders(self.at), 0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SlaReminder.objects.create(
                ticket_sla=self.ticket.sla, kind="response", due_at=reminder.due_at
            )
        self.assertEqual(SlaReminder.objects.count(), 1)

    def test_delivery_is_not_repeated_and_contains_no_private_comment(self):
        reminder = self.prepare()
        result = dispatch_sla_reminders(self.at)
        self.assertEqual(result, {"sent": 1, "failed": 0})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.owner.email])
        self.assertIn(str(self.ticket.pk), mail.outbox[0].subject)
        self.assertEqual(dispatch_sla_reminders(self.at), {"sent": 0, "failed": 0})
        reminder.refresh_from_db()
        self.assertEqual(reminder.status, "sent")
        self.assertEqual(reminder.attempts, 1)
        self.assertEqual(reminder.recipients, [self.owner.email])

    def test_response_completed_before_dispatch_is_skipped(self):
        reminder = self.prepare()
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.save()
        self.assertEqual(dispatch_sla_reminders(self.at), {"sent": 0, "failed": 0})
        reminder.refresh_from_db()
        self.assertEqual(reminder.status, "skipped")
        self.assertEqual(reminder.attempts, 0)

    def test_failure_backoff_then_success_preserves_attempt_count(self):
        reminder = self.prepare()
        with patch(
            "itservice.reminders.send_mail", side_effect=OSError("SMTP unavailable")
        ):
            self.assertEqual(dispatch_sla_reminders(self.at)["failed"], 1)
        reminder.refresh_from_db()
        self.assertEqual(reminder.attempts, 1)
        self.assertEqual(reminder.next_attempt_at, self.at + timedelta(seconds=60))
        self.assertEqual(dispatch_sla_reminders(self.at)["sent"], 0)
        self.assertEqual(dispatch_sla_reminders(reminder.next_attempt_at)["sent"], 1)
        reminder.refresh_from_db()
        self.assertEqual(reminder.attempts, 2)
        self.assertEqual(reminder.status, "sent")

    def test_automatic_retry_stops_after_five_attempts_and_manual_retry_keeps_count(
        self,
    ):
        reminder = self.prepare()
        at = self.at
        with patch("itservice.reminders.send_mail", side_effect=OSError("Unavailable")):
            for expected in range(1, 6):
                self.assertEqual(dispatch_sla_reminders(at)["failed"], 1)
                reminder.refresh_from_db()
                self.assertEqual(reminder.attempts, expected)
                at = reminder.next_attempt_at or at
        self.assertIsNone(reminder.next_attempt_at)
        self.assertEqual(dispatch_sla_reminders(at)["failed"], 0)
        SlaReminder.objects.filter(pk=reminder.pk).update(
            status="pending", next_attempt_at=at
        )
        self.assertEqual(dispatch_sla_reminders(at)["sent"], 1)
        reminder.refresh_from_db()
        self.assertEqual(reminder.attempts, 6)

    def test_claimed_reminder_is_not_claimed_or_resent_by_another_dispatch(self):
        reminder = self.prepare()
        self.assertIsNotNone(_claim(reminder.pk, self.at))
        self.assertIsNone(_claim(reminder.pk, self.at))
        self.assertEqual(dispatch_sla_reminders(self.at), {"sent": 0, "failed": 0})
        reminder.refresh_from_db()
        self.assertEqual(reminder.status, "sending")
        self.assertEqual(reminder.attempts, 1)

    def test_missing_recipient_is_visible_failure_not_silent_success(self):
        reminder = self.prepare()
        self.owner.email = ""
        self.owner.save()
        self.assertEqual(dispatch_sla_reminders(self.at)["failed"], 1)
        reminder.refresh_from_db()
        self.assertEqual(reminder.status, "failed")
        self.assertTrue(reminder.last_error)
        self.assertIsNone(reminder.sent_at)

    def test_manager_emails_are_explicit_and_deduplicated(self):
        self.prepare()
        with override_settings(
            ITSERVICE_SLA_MANAGER_EMAILS=("WORKER@example.com", "manager@example.com")
        ):
            dispatch_sla_reminders(self.at)
        self.assertEqual(
            {address.casefold() for address in mail.outbox[0].to},
            {"worker@example.com", "manager@example.com"},
        )
        self.assertEqual(len(mail.outbox[0].to), 2)

    def test_old_resolution_reminder_is_skipped_and_reopen_gets_distinct_cycle(self):
        self.at = self.ticket.sla.cycles.get().resolution_due_at + timedelta(seconds=1)
        enqueue_sla_reminders(self.at)
        old = SlaReminder.objects.get(kind="resolution")
        self.ticket.status = Ticket.RESOLVED_STATUS
        self.ticket.save()
        self.ticket.status = Ticket.REOPENED_STATUS
        self.ticket.save()
        new_cycle = self.ticket.sla.cycles.order_by("-number").first()
        new_at = new_cycle.resolution_due_at + timedelta(seconds=1)
        enqueue_sla_reminders(new_at)
        self.assertEqual(SlaReminder.objects.filter(kind="resolution").count(), 2)
        dispatch_sla_reminders(new_at)
        old.refresh_from_db()
        self.assertEqual(old.status, "skipped")
        self.assertEqual(SlaReminder.objects.get(cycle=new_cycle).status, "sent")

    def test_zero_mail_backend_result_is_failure(self):
        reminder = self.prepare()
        with patch("itservice.reminders.send_mail", return_value=0):
            self.assertEqual(dispatch_sla_reminders(self.at)["failed"], 1)
        reminder.refresh_from_db()
        self.assertEqual(reminder.status, "failed")

    def test_admin_recovery_actions_are_available_only_to_superuser(self):
        admin = get_user_model().objects.create_superuser(
            username="admin", email="admin@example.com", password="test"
        )
        model_admin = SlaReminderAdmin(SlaReminder, AdminSite())
        request = RequestFactory().get("/")
        request.user = admin
        self.assertIn("retry_failed", model_admin.get_actions(request))
        self.assertIn("mark_interrupted", model_admin.get_actions(request))
        request.user = self.owner
        self.assertNotIn("retry_failed", model_admin.get_actions(request))

    def test_old_sender_cannot_overwrite_a_new_claim_after_manual_recovery(self):
        reminder = self.prepare()

        def replaced_claim(*args, **kwargs):
            SlaReminder.objects.filter(pk=reminder.pk).update(
                status="sending", attempts=2
            )
            return 1

        with patch("itservice.reminders.send_mail", side_effect=replaced_claim):
            dispatch_sla_reminders(self.at)
        reminder.refresh_from_db()
        self.assertEqual(reminder.status, "sending")
        self.assertEqual(reminder.attempts, 2)
        self.assertIsNone(reminder.sent_at)
