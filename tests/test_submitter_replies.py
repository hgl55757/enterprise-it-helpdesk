"""提交人回复权限与管理字段隔离的回归测试。"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from helpdesk.models import FollowUp, Queue, Ticket


@override_settings(HELPDESK_VIEW_A_TICKET_PUBLIC=True)
class SubmitterReplyTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="owner", email="same@example.com"
        )
        self.other = User.objects.create_user(
            username="other", email="same@example.com"
        )
        self.staff = User.objects.create_user(username="staff", is_staff=True)
        self.queue = Queue.objects.create(
            title="Queue", slug="reply", allow_public_submission=True
        )
        self.ticket = Ticket.objects.create(
            title="Original title",
            description="Original description",
            queue=self.queue,
            submitter=self.owner,
            submitter_email=self.owner.email,
            assigned_to=self.staff,
            resolution="Existing resolution",
        )
        self.url = reverse("helpdesk:submitter_reply", args=[self.ticket.pk])
        self.detail = reverse("helpdesk:public_view") + f"?ticket={self.ticket.pk}"
        self.client.force_login(self.owner)

    def test_owner_reply_records_author_and_calls_notifications(self):
        with patch(
            "helpdesk.update_ticket.process_email_notifications_for_ticket_update"
        ) as notify:
            response = self.client.post(self.url, {"comment": "Employee reply"})
        self.assertRedirects(response, self.detail)
        followup = self.ticket.followup_set.get()
        self.assertEqual(followup.user, self.owner)
        self.assertEqual(followup.comment, "Employee reply")
        self.assertTrue(followup.public)
        self.assertIsNone(followup.new_status)
        notify.assert_called_once()
        self.assertTrue(notify.call_args.args[0])

    def test_spoofed_management_fields_are_ignored(self):
        old = Ticket.objects.values().get(pk=self.ticket.pk)
        response = self.client.post(
            self.url,
            {
                "comment": "Supplement only",
                "owner": self.other.pk,
                "assigned_to": self.other.pk,
                "queue": "999999",
                "priority": "1",
                "new_status": Ticket.CLOSED_STATUS,
                "title": "Spoofed title",
                "resolution": "Spoofed resolution",
                "submitter": self.other.pk,
                "submitter_email": "changed@example.com",
                "public": "0",
                "time_spent": "10:00",
            },
        )
        self.assertEqual(response.status_code, 302)
        new = Ticket.objects.values().get(pk=self.ticket.pk)
        # 合法回复只允许更新 modified；不能修改工单业务字段。
        old.pop("modified")
        new.pop("modified")
        self.assertEqual(old, new)
        self.assertTrue(self.ticket.followup_set.get().public)
        self.assertFalse(self.ticket.followup_set.get().ticketchange_set.exists())

    def test_resolved_and_closed_replies_preserve_resolution_and_status(self):
        for status in (Ticket.RESOLVED_STATUS, Ticket.CLOSED_STATUS):
            with self.subTest(status=status):
                self.ticket.status = status
                self.ticket.save()
                response = self.client.post(self.url, {"comment": "More information"})
                self.assertEqual(response.status_code, 302)
                self.ticket.refresh_from_db()
                self.assertEqual(self.ticket.status, status)
                self.assertEqual(self.ticket.resolution, "Existing resolution")

    def test_same_email_other_account_cannot_reply_even_with_secret(self):
        self.client.force_login(self.other)
        response = self.client.post(
            self.url,
            {
                "comment": "Not mine",
                "mail": self.ticket.submitter_email,
                "key": self.ticket.secret_key,
            },
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_anonymous_cannot_reply(self):
        self.client.logout()
        response = self.client.post(self.url, {"comment": "Anonymous"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_unlinked_legacy_ticket_cannot_be_claimed_by_email(self):
        self.ticket.submitter = None
        self.ticket.save()
        response = self.client.post(self.url, {"comment": "Legacy"})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_changed_or_empty_account_email_does_not_block_reply(self):
        for email in ("changed@example.com", ""):
            with self.subTest(email=email):
                self.owner.email = email
                self.owner.save()
                response = self.client.post(self.url, {"comment": "Still mine"})
                self.assertEqual(response.status_code, 302)
        self.assertEqual(self.ticket.followup_set.count(), 2)

    def test_empty_reply_shows_error_without_creating_followup(self):
        response = self.client.post(self.url, {"comment": "   "})
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.context["reply_form"].errors)
        self.assertContains(response, f'action="{self.url}"', status_code=400)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_form_uses_reply_endpoint_and_does_not_offer_status_controls(self):
        self.ticket.status = Ticket.OPEN_STATUS
        self.ticket.save()
        response = self.client.get(self.detail)
        self.assertContains(response, f'action="{self.url}"')
        self.assertNotContains(response, 'name="new_status"')
        self.assertNotContains(response, 'name="owner"')

    def test_get_does_not_create_reply(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 405)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_csrf_token_is_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        response = client.post(self.url, {"comment": "Missing token"})
        self.assertEqual(response.status_code, 403)
        client.get(self.detail)
        response = client.post(
            self.url,
            {
                "comment": "Valid token",
                "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.ticket.followup_set.count(), 1)

    def test_private_records_remain_hidden_after_reply(self):
        FollowUp.objects.create(
            ticket=self.ticket, public=False, comment="PRIVATE-MARKER"
        )
        response = self.client.post(self.url, {"comment": "PUBLIC-MARKER"}, follow=True)
        self.assertContains(response, "PUBLIC-MARKER")
        self.assertNotContains(response, "PRIVATE-MARKER")

    def test_invalid_attachment_rolls_back_reply_and_shows_validation_error(self):
        with patch(
            "helpdesk.update_ticket.process_attachments",
            side_effect=ValidationError("Invalid attachment"),
        ):
            response = self.client.post(
                self.url,
                {
                    "comment": "With attachment",
                    "attachment": SimpleUploadedFile("test.txt", b"test"),
                },
            )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "With attachment", status_code=400)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_staff_update_endpoint_remains_forbidden_for_employee(self):
        response = self.client.post(
            reverse("helpdesk:update", args=[self.ticket.pk]),
            {"comment": "Do not bypass staff permissions"},
        )
        self.assertIn(response.status_code, (302, 403))
        self.assertFalse(self.ticket.followup_set.exists())
