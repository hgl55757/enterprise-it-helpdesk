"""后端分派资格、真实附件失败与安全状态操作的回归测试。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.admin import QueueAdmin, TicketAdmin
from helpdesk.forms import PublicTicketForm
from helpdesk.lib import process_attachments
from helpdesk.models import FollowUp, FollowUpAttachment, Queue, Ticket
from helpdesk.update_ticket import update_ticket


class ReviewHardeningTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user(
            username="staff", is_staff=True, is_superuser=True
        )
        self.worker = User.objects.create_user(username="worker", is_staff=True)
        self.employee = User.objects.create_user(
            username="employee", email="employee@example.com"
        )
        self.inactive = User.objects.create_user(
            username="inactive", is_staff=True, is_active=False
        )
        self.queue = Queue.objects.create(
            title="Support", slug="hardening", allow_public_submission=True
        )
        self.ticket = Ticket.objects.create(
            title="Ticket",
            queue=self.queue,
            submitter=self.employee,
            submitter_email=self.employee.email,
        )
        self.client.force_login(self.staff)
        patcher = patch.object(
            helpdesk_settings, "HELPDESK_STAFF_ONLY_TICKET_OWNERS", True
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def assignment_data(self, owner):
        return {
            "title": self.ticket.title,
            "queue": self.queue.pk,
            "priority": 3,
            "owner": owner,
        }

    def test_quick_assignment_rejects_employee_inactive_and_missing_user(self):
        for owner in (self.employee.pk, self.inactive.pk, 999999, "not-an-id"):
            with self.subTest(owner=owner):
                response = self.client.post(
                    reverse("helpdesk:update", args=[self.ticket.pk]),
                    self.assignment_data(owner),
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].errors)
                self.ticket.refresh_from_db()
                self.assertIsNone(self.ticket.assigned_to_id)
                self.assertFalse(self.ticket.followup_set.exists())

    def test_quick_assignment_accepts_active_staff(self):
        response = self.client.post(
            reverse("helpdesk:update", args=[self.ticket.pk]),
            self.assignment_data(self.worker.pk),
        )
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)

    def test_setting_off_preserves_nonstaff_assignment_compatibility(self):
        with patch.object(
            helpdesk_settings, "HELPDESK_STAFF_ONLY_TICKET_OWNERS", False
        ):
            response = self.client.post(
                reverse("helpdesk:update", args=[self.ticket.pk]),
                self.assignment_data(self.employee.pk),
            )
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.employee.pk)

    def test_core_rejects_ineligible_owner_before_any_changes(self):
        with self.assertRaises(ValidationError):
            update_ticket(
                self.staff,
                self.ticket,
                owner=self.employee.pk,
                new_status=Ticket.RESOLVED_STATUS,
                comment="Invalid",
            )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_legacy_inactive_owner_does_not_block_unrelated_comment(self):
        self.ticket.assigned_to = self.inactive
        self.ticket.save()
        followup = update_ticket(
            self.staff, self.ticket, comment="Legacy assignment unchanged"
        )
        self.assertEqual(followup.comment, "Legacy assignment unchanged")
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.inactive.pk)

    def test_api_create_and_update_reject_ineligible_owner(self):
        for user in (self.employee, self.inactive):
            with self.subTest(user=user.username):
                response = self.client.patch(
                    f"/api/tickets/{self.ticket.pk}/",
                    {"assigned_to": user.pk},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400)
                response = self.client.post(
                    "/api/tickets/",
                    {
                        "queue": self.queue.pk,
                        "title": "Invalid API creation",
                        "description": "Description",
                        "assigned_to": user.pk,
                    },
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assigned_to_id)
        self.assertFalse(Ticket.objects.filter(title="Invalid API creation").exists())

    def test_api_can_assign_and_clear_valid_owner(self):
        url = f"/api/tickets/{self.ticket.pk}/"
        response = self.client.patch(
            url, {"assigned_to": self.worker.pk}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
        response = self.client.patch(
            url, {"assigned_to": None}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assigned_to_id)

    def test_bulk_assignment_rejects_employee_and_inactive_before_changes(self):
        for user in (self.employee, self.inactive):
            response = self.client.post(
                reverse("helpdesk:mass_update"),
                {"ticket_id": [self.ticket.pk], "action": f"assign_{user.pk}"},
            )
            self.assertEqual(response.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.assigned_to_id)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_admin_assignment_and_queue_default_options_are_filtered(self):
        request = RequestFactory().get("/")
        request.user = self.staff
        for admin, field in (
            (TicketAdmin(Ticket, AdminSite()), "assigned_to"),
            (QueueAdmin(Queue, AdminSite()), "default_owner"),
        ):
            form = admin.get_form(request)
            users = form.base_fields[field].queryset
            self.assertTrue(users.filter(pk=self.worker.pk).exists())
            self.assertFalse(
                users.filter(pk__in=[self.employee.pk, self.inactive.pk]).exists()
            )

    def test_public_submission_rejects_invalid_queue_default_before_creating_ticket(
        self,
    ):
        self.queue.default_owner = self.employee
        self.queue.save()
        form = PublicTicketForm(
            data={
                "queue": self.queue.pk,
                "title": "Bad default",
                "body": "Description",
                "submitter_email": "employee@example.com",
                "priority": 3,
            }
        )
        self.assertFalse(form.is_valid())
        self.assertTrue(form.non_field_errors())
        self.assertFalse(Ticket.objects.filter(title="Bad default").exists())

    def test_mixed_upload_is_validated_before_any_file_is_saved(self):
        self.client.force_login(self.employee)
        with (
            TemporaryDirectory() as media,
            override_settings(MEDIA_ROOT=media),
            patch.object(helpdesk_settings, "HELPDESK_VALIDATE_ATTACHMENT_TYPES", True),
            patch.object(helpdesk_settings, "HELPDESK_VALID_EXTENSIONS", [".txt"]),
        ):
            response = self.client.post(
                reverse("helpdesk:submitter_reply", args=[self.ticket.pk]),
                {
                    "comment": "Mixed upload",
                    "attachment": [
                        SimpleUploadedFile("good.txt", b"good"),
                        SimpleUploadedFile("bad.exe", b"bad"),
                    ],
                },
            )
            self.assertEqual(response.status_code, 400)
            self.assertFalse(any(p.is_file() for p in Path(media).rglob("*")))
            self.assertFalse(self.ticket.followup_set.exists())
            self.assertFalse(FollowUpAttachment.objects.exists())

    def test_save_failure_cleans_files_and_rolls_back_attachment_rows(self):
        followup = FollowUp.objects.create(
            ticket=self.ticket, comment="Keep this existing record"
        )
        original = FollowUpAttachment.save

        def fail_after_storage_save(instance, *args, **kwargs):
            result = original(instance, *args, **kwargs)
            if instance.filename == "second.txt":
                raise RuntimeError("Simulated database failure after file save")
            return result

        with (
            TemporaryDirectory() as media,
            override_settings(MEDIA_ROOT=media),
            patch.object(FollowUpAttachment, "save", fail_after_storage_save),
        ):
            with self.assertRaises(RuntimeError):
                process_attachments(
                    followup,
                    [
                        SimpleUploadedFile("first.txt", b"one"),
                        SimpleUploadedFile("second.txt", b"two"),
                    ],
                )
            self.assertFalse(any(p.is_file() for p in Path(media).rglob("*")))
            self.assertFalse(FollowUpAttachment.objects.exists())
            self.assertTrue(FollowUp.objects.filter(pk=followup.pk).exists())

    def test_storage_error_preserves_existing_files(self):
        followup = FollowUp.objects.create(ticket=self.ticket)
        storage = FollowUpAttachment._meta.get_field("file").storage
        original = storage.save
        count = 0

        def fail_on_second_save(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError("Simulated storage failure")
            return original(*args, **kwargs)

        with TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            existing = Path(media) / "keep.txt"
            existing.write_bytes(b"existing file")
            with (
                patch.object(storage, "save", side_effect=fail_on_second_save),
                self.assertRaises(OSError),
            ):
                process_attachments(
                    followup,
                    [
                        SimpleUploadedFile("one.txt", b"one"),
                        SimpleUploadedFile("two.txt", b"two"),
                    ],
                )
            self.assertEqual(
                [p for p in Path(media).rglob("*") if p.is_file()], [existing]
            )
            self.assertFalse(FollowUpAttachment.objects.exists())

    def test_reply_storage_error_is_reported_without_creating_followup(self):
        self.client.force_login(self.employee)
        with (
            self.assertLogs("helpdesk.views.public", level="ERROR"),
            patch(
                "helpdesk.update_ticket.process_attachments",
                side_effect=OSError("Disk unavailable"),
            ),
        ):
            response = self.client.post(
                reverse("helpdesk:submitter_reply", args=[self.ticket.pk]),
                {
                    "comment": "Keep my text",
                    "attachment": SimpleUploadedFile("one.txt", b"one"),
                },
            )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.context["reply_form"].non_field_errors())
        self.assertContains(response, "Keep my text", status_code=400)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_successful_multi_upload_keeps_files_and_rows(self):
        followup = FollowUp.objects.create(ticket=self.ticket)
        with TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            files = process_attachments(
                followup,
                [
                    SimpleUploadedFile("first.txt", b"one"),
                    SimpleUploadedFile("second.txt", b"two"),
                ],
            )
            self.assertEqual(len(files), 2)
            self.assertEqual(FollowUpAttachment.objects.count(), 2)
            self.assertEqual(sum(p.is_file() for p in Path(media).rglob("*")), 2)


@override_settings(HELPDESK_VIEW_A_TICKET_PUBLIC=True)
class TicketPostActionTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user(username="staff", is_staff=True)
        self.owner = User.objects.create_user(
            username="owner", email="owner@example.com"
        )
        self.other = User.objects.create_user(username="other", email=self.owner.email)
        self.queue = Queue.objects.create(
            title="Actions", slug="actions", allow_public_submission=True
        )
        self.ticket = Ticket.objects.create(
            title="Resolved",
            queue=self.queue,
            submitter=self.owner,
            submitter_email=self.owner.email,
            status=Ticket.RESOLVED_STATUS,
            resolution="Original solution",
        )
        self.detail = reverse("helpdesk:public_view") + f"?ticket={self.ticket.pk}"

    def test_legacy_get_flags_do_not_take_or_close(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.detail + "&close=yes").status_code, 200)
        self.client.force_login(self.staff)
        for flag in ("take", "close"):
            self.assertEqual(
                self.client.get(
                    reverse("helpdesk:view", args=[self.ticket.pk]) + f"?{flag}"
                ).status_code,
                200,
            )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertIsNone(self.ticket.assigned_to_id)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_action_endpoints_reject_get(self):
        self.client.force_login(self.staff)
        for name in ("take", "close", "public_close"):
            self.assertEqual(
                self.client.get(
                    reverse("helpdesk:" + name, args=[self.ticket.pk])
                ).status_code,
                405,
            )
        self.assertFalse(self.ticket.followup_set.exists())

    def test_staff_take_requires_csrf_and_accepts_valid_post(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        url = reverse("helpdesk:take", args=[self.ticket.pk])
        self.assertEqual(client.post(url).status_code, 403)
        client.get(reverse("helpdesk:view", args=[self.ticket.pk]))
        response = client.post(
            url, {"csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        )
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.staff.pk)

    def test_owner_can_close_with_csrf_and_duplicate_post_is_idempotent(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        url = reverse("helpdesk:public_close", args=[self.ticket.pk])
        self.assertEqual(client.post(url).status_code, 403)
        response = client.get(self.detail)
        self.assertContains(response, f'action="{url}"')
        data = {"csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        self.assertEqual(client.post(url, data).status_code, 302)
        self.assertEqual(client.post(url, data).status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)
        self.assertEqual(self.ticket.resolution, "Original solution")
        self.assertEqual(self.ticket.followup_set.count(), 1)

    def test_secret_link_close_preserves_anonymous_workflow_with_csrf(self):
        client = Client(enforce_csrf_checks=True)
        credentials = {
            "mail": self.ticket.submitter_email,
            "key": self.ticket.secret_key,
        }
        url = reverse("helpdesk:public_close", args=[self.ticket.pk])
        client.get(
            reverse("helpdesk:public_view"),
            {
                "ticket": self.ticket.pk,
                "email": self.ticket.submitter_email,
                "key": self.ticket.secret_key,
            },
        )
        self.assertEqual(client.post(url, credentials).status_code, 403)
        credentials["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        self.assertEqual(client.post(url, credentials).status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)

    def test_other_account_without_secret_cannot_close(self):
        self.client.force_login(self.other)
        self.assertEqual(
            self.client.post(
                reverse("helpdesk:public_close", args=[self.ticket.pk])
            ).status_code,
            404,
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)

    def test_staff_close_changes_status_and_preserves_solution(self):
        self.client.force_login(self.staff)
        response = self.client.post(reverse("helpdesk:close", args=[self.ticket.pk]))
        self.assertEqual(response.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)
        self.assertEqual(self.ticket.resolution, "Original solution")

    def test_cross_queue_assignment_still_authorizes_only_assigned_staff(self):
        self.ticket.assigned_to = self.staff
        self.ticket.save()
        self.other.is_staff = True
        self.other.save()
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            self.client.force_login(self.other)
            self.assertEqual(
                self.client.post(
                    reverse("helpdesk:take", args=[self.ticket.pk])
                ).status_code,
                404,
            )
            self.assertEqual(
                self.client.post(
                    reverse("helpdesk:close", args=[self.ticket.pk])
                ).status_code,
                404,
            )
            self.client.force_login(self.staff)
            self.assertEqual(
                self.client.post(
                    reverse("helpdesk:close", args=[self.ticket.pk])
                ).status_code,
                302,
            )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)

    def test_unresolved_dependency_blocks_owner_and_staff_close(self):
        from helpdesk.models import TicketDependency

        dependency = Ticket.objects.create(title="Still unresolved", queue=self.queue)
        TicketDependency.objects.create(ticket=self.ticket, depends_on=dependency)
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(
                reverse("helpdesk:public_close", args=[self.ticket.pk])
            ).status_code,
            409,
        )
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.post(
                reverse("helpdesk:close", args=[self.ticket.pk])
            ).status_code,
            409,
        )
        self.assertFalse(self.ticket.followup_set.exists())

    def test_invalid_state_cannot_be_closed(self):
        self.ticket.status = Ticket.OPEN_STATUS
        self.ticket.save()
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(
                reverse("helpdesk:public_close", args=[self.ticket.pk])
            ).status_code,
            409,
        )
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.post(
                reverse("helpdesk:close", args=[self.ticket.pk])
            ).status_code,
            409,
        )
        self.assertFalse(self.ticket.followup_set.exists())
