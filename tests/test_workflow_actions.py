"""直接重开、带原因的接手与乐观并发检查；仅使用临时测试数据库。"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.translation import gettext as _

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue, Ticket
from helpdesk.update_ticket import update_ticket


@override_settings(HELPDESK_VIEW_A_TICKET_PUBLIC=True)
class SubmitterReopenTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="requester", email="same@example.com"
        )
        self.other = User.objects.create_user(
            username="other", email="same@example.com"
        )
        self.worker = User.objects.create_user(username="worker", is_staff=True)
        self.queue = Queue.objects.create(
            title="Support", slug="reopen", allow_public_submission=True
        )
        self.ticket = Ticket.objects.create(
            title="Ticket",
            queue=self.queue,
            submitter=self.owner,
            submitter_email=self.owner.email,
            assigned_to=self.worker,
            status=Ticket.RESOLVED_STATUS,
            resolution="Previous verified solution",
        )
        self.url = reverse("helpdesk:submitter_reopen", args=[self.ticket.pk])
        self.detail = reverse("helpdesk:public_view") + f"?ticket={self.ticket.pk}"
        self.client.force_login(self.owner)

    def data(self, status=None, **kwargs):
        return {
            "reason": "The same failure recurred after restarting.",
            "expected_status": self.ticket.status if status is None else status,
            **kwargs,
        }

    def test_owner_can_reopen_resolved_or_closed_ticket_and_preserve_solution(self):
        for status in (Ticket.RESOLVED_STATUS, Ticket.CLOSED_STATUS):
            with self.subTest(status=status):
                self.ticket.status = status
                self.ticket.save()
                old_count = self.ticket.followup_set.count()
                response = self.client.post(self.url, self.data(status))
                self.assertRedirects(response, self.detail)
                self.ticket.refresh_from_db()
                self.assertEqual(self.ticket.status, Ticket.REOPENED_STATUS)
                self.assertEqual(self.ticket.resolution, "Previous verified solution")
                self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
                self.assertEqual(self.ticket.followup_set.count(), old_count + 1)
                followup = self.ticket.followup_set.latest("id")
                self.assertEqual(followup.user_id, self.owner.pk)
                self.assertTrue(followup.public)
                self.assertEqual(followup.new_status, Ticket.REOPENED_STATUS)
                self.assertIn("same failure", followup.comment)
                self.assertTrue(
                    followup.ticketchange_set.filter(field=_("Status")).exists()
                )

    def test_reason_must_not_be_empty_or_whitespace(self):
        for reason in ("", "   "):
            with self.subTest(reason=reason):
                response = self.client.post(self.url, self.data(reason=reason))
                self.assertEqual(response.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_expected_status_is_required_and_must_be_numeric(self):
        for data in ({"reason": "Still broken"}, self.data(expected_status="invalid")):
            response = self.client.post(self.url, data)
            self.assertEqual(response.status_code, 400)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_stale_expected_status_rejects_without_modification(self):
        response = self.client.post(self.url, self.data(Ticket.CLOSED_STATUS))
        self.assertEqual(response.status_code, 409)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_open_or_duplicate_ticket_cannot_be_reopened_by_submitter(self):
        for status in (
            Ticket.OPEN_STATUS,
            Ticket.REOPENED_STATUS,
            Ticket.DUPLICATE_STATUS,
        ):
            self.ticket.status = status
            self.ticket.save()
            response = self.client.post(self.url, self.data(status))
            self.assertEqual(response.status_code, 409)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_same_email_other_user_cannot_reopen_even_with_secret(self):
        self.client.force_login(self.other)
        response = self.client.post(
            self.url,
            self.data(
                key=self.ticket.secret_key,
                mail=self.ticket.submitter_email,
                submitter=self.owner.pk,
            ),
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_anonymous_secret_link_does_not_grant_reopen(self):
        self.client.logout()
        response = self.client.post(
            self.url,
            self.data(
                key=self.ticket.secret_key,
                mail=self.ticket.submitter_email,
            ),
        )
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)

    def test_get_is_rejected_and_has_no_side_effect(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_csrf_is_required_and_valid_token_allows_reopen(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertEqual(client.post(self.url, self.data()).status_code, 403)
        client.get(self.detail)
        data = self.data(csrfmiddlewaretoken=client.cookies["csrftoken"].value)
        self.assertEqual(client.post(self.url, data).status_code, 302)
        self.assertEqual(self.ticket.followup_set.count(), 1)

    def test_repeated_submission_cannot_create_duplicate_reopen_event(self):
        data = self.data()
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(self.client.post(self.url, data).status_code, 409)
        self.assertEqual(self.ticket.followup_set.count(), 1)

    def test_spoofed_management_fields_do_not_change_ticket(self):
        response = self.client.post(
            self.url,
            self.data(
                owner=self.other.pk,
                queue=999999,
                priority=1,
                new_status=Ticket.CLOSED_STATUS,
                resolution="Forged solution",
                public="0",
                created_by=self.other.pk,
                submitter=self.other.pk,
            ),
        )
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.REOPENED_STATUS)
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
        self.assertEqual(self.ticket.queue_id, self.queue.pk)
        self.assertEqual(self.ticket.priority, 3)
        self.assertEqual(self.ticket.submitter_id, self.owner.pk)
        self.assertEqual(self.ticket.resolution, "Previous verified solution")
        self.assertTrue(self.ticket.followup_set.get().public)

    def test_inactive_or_ineligible_handler_is_cleared_when_reopening(self):
        with patch.object(helpdesk_settings, "HELPDESK_STAFF_ONLY_TICKET_OWNERS", True):
            for active, staff in ((False, True), (True, False)):
                with self.subTest(active=active, staff=staff):
                    self.worker.is_active = active
                    self.worker.is_staff = staff
                    self.worker.save()
                    self.ticket.status = Ticket.RESOLVED_STATUS
                    self.ticket.assigned_to = self.worker
                    self.ticket.save()
                    response = self.client.post(
                        self.url, self.data(Ticket.RESOLVED_STATUS)
                    )
                    self.assertEqual(response.status_code, 302)
                    self.ticket.refresh_from_db()
                    self.assertIsNone(self.ticket.assigned_to_id)
                    followup = self.ticket.followup_set.latest("id")
                    self.assertTrue(
                        followup.ticketchange_set.filter(field=_("Owner")).exists()
                    )

    def test_setting_off_keeps_active_nonstaff_historical_handler(self):
        self.worker.is_staff = False
        self.worker.save()
        with patch.object(
            helpdesk_settings, "HELPDESK_STAFF_ONLY_TICKET_OWNERS", False
        ):
            response = self.client.post(self.url, self.data())
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)


class TicketTakeoverTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.worker = User.objects.create_user(username="new_worker", is_staff=True)
        self.old_worker = User.objects.create_user(username="old_worker", is_staff=True)
        self.employee = User.objects.create_user(username="employee")
        self.queue = Queue.objects.create(title="Support", slug="handoff")
        self.ticket = Ticket.objects.create(title="Ticket", queue=self.queue)
        self.url = reverse("helpdesk:take", args=[self.ticket.pk])
        self.client.force_login(self.worker)

    def test_unassigned_ticket_can_be_taken_without_reason(self):
        response = self.client.post(self.url, {"expected_owner": "0"})
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertEqual(self.ticket.followup_set.count(), 1)

    def test_existing_handler_requires_nonblank_handoff_reason(self):
        self.ticket.assigned_to = self.old_worker
        self.ticket.save()
        for reason in ("", "  "):
            response = self.client.post(
                self.url, {"expected_owner": str(self.old_worker.pk), "reason": reason}
            )
            self.assertEqual(response.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.old_worker.pk)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_handoff_records_actual_actor_reason_and_owner_change(self):
        self.ticket.assigned_to = self.old_worker
        self.ticket.save()
        reason = "Taking over the evening shift"
        response = self.client.post(
            self.url, {"expected_owner": str(self.old_worker.pk), "reason": reason}
        )
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        followup = self.ticket.followup_set.get()
        self.assertEqual(followup.user_id, self.worker.pk)
        self.assertIn(reason, followup.comment)
        self.assertTrue(followup.ticketchange_set.filter(field=_("Owner")).exists())

    def test_stale_expected_owner_prevents_silent_overwrite(self):
        self.ticket.assigned_to = self.old_worker
        self.ticket.save()
        response = self.client.post(
            self.url, {"expected_owner": "0", "reason": "Old page"}
        )
        self.assertEqual(response.status_code, 409)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.old_worker.pk)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_missing_expected_owner_cannot_take_over_someone_else(self):
        self.ticket.assigned_to = self.old_worker
        self.ticket.save()
        response = self.client.post(
            self.url, {"reason": "Must not infer current handler"}
        )
        self.assertEqual(response.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.old_worker.pk)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_repeated_take_by_current_handler_is_noop(self):
        self.assertEqual(
            self.client.post(self.url, {"expected_owner": "0"}).status_code, 302
        )
        count = self.ticket.followup_set.count()
        response = self.client.post(self.url, {"expected_owner": str(self.worker.pk)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.ticket.followup_set.count(), count)

    def test_employee_cannot_take_ticket(self):
        self.client.force_login(self.employee)
        response = self.client.post(self.url, {"expected_owner": "0"})
        self.assertIn(response.status_code, (302, 403))
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assigned_to_id)

    def test_cross_queue_assigned_staff_keeps_existing_access(self):
        self.ticket.assigned_to = self.worker
        self.ticket.save()
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            response = self.client.post(
                self.url, {"expected_owner": str(self.worker.pk)}
            )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_ungranted_unassigned_ticket_cannot_be_taken(self):
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            response = self.client.post(self.url, {"expected_owner": "0"})
        self.assertEqual(response.status_code, 404)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assigned_to_id)

    def test_get_and_missing_csrf_cannot_take_ticket(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.worker)
        self.assertEqual(
            client.post(self.url, {"expected_owner": "0"}).status_code, 403
        )
        self.assertFalse(self.ticket.followup_set.exists())


class ResolutionUpdateIntentTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def test_plain_public_staff_comment_does_not_replace_existing_solution(self):
        worker = get_user_model().objects.create_user(username="worker", is_staff=True)
        queue = Queue.objects.create(title="Support", slug="resolution-intent")
        ticket = Ticket.objects.create(
            title="Ticket",
            queue=queue,
            status=Ticket.RESOLVED_STATUS,
            resolution="Verified solution",
        )
        followup = update_ticket(
            worker, ticket, comment="Additional follow-up", public=True
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.resolution, "Verified solution")
        self.assertEqual(ticket.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(followup.comment, "Additional follow-up")
        self.assertIsNone(followup.new_status)


class HandoffNotificationPrivacyTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def test_internal_reason_is_recorded_but_not_inserted_into_notification_comment(
        self,
    ):
        User = get_user_model()
        worker = User.objects.create_user(username="new", is_staff=True)
        previous = User.objects.create_user(username="old", is_staff=True)
        queue = Queue.objects.create(title="Support", slug="private-handoff")
        ticket = Ticket.objects.create(
            title="Ticket", queue=queue, assigned_to=previous
        )
        with patch(
            "helpdesk.update_ticket.process_email_notifications_for_ticket_update"
        ) as notify:
            followup = update_ticket(
                worker,
                ticket,
                owner=worker.pk,
                expected_owner=previous.pk,
                handoff_reason="INTERNAL-HANDOFF-DETAIL",
                public=False,
            )
        self.assertIn("INTERNAL-HANDOFF-DETAIL", followup.comment)
        self.assertFalse(followup.public)
        self.assertNotIn("INTERNAL-HANDOFF-DETAIL", notify.call_args.args[3]["comment"])
