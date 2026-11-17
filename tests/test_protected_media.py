"""下载权限、私有附件、邮件密钥与最小就绪探针。"""

from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.template import Context
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.models import (
    FollowUp,
    FollowUpAttachment,
    KBCategory,
    KBIAttachment,
    KBItem,
    Queue,
    Ticket,
)
from itservice.media import SafeAccessLogMiddleware
from itservice.templatetags.attachment_urls import attachment_download_url


class ProtectedMediaTests(TestCase):
    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(
            MEDIA_ROOT=self.media.name,
            MEDIA_URL="/media/",
            ITSERVICE_PROTECTED_MEDIA=True,
            MIDDLEWARE=[
                *settings.MIDDLEWARE,
                "itservice.media.ProtectedMediaMiddleware",
            ],
        )
        override.enable()
        self.addCleanup(override.disable)
        self.staff = get_user_model().objects.create_user(
            username="media-staff", is_staff=True
        )
        self.owner = get_user_model().objects.create_user(username="media-owner")
        self.stranger = get_user_model().objects.create_user(username="media-stranger")
        self.queue = Queue.objects.create(title="Media", slug="media")
        self.ticket = Ticket.objects.create(
            title="Media proof",
            queue=self.queue,
            submitter=self.owner,
            submitter_email="owner@example.com",
        )
        public = FollowUp.objects.create(
            ticket=self.ticket, user=self.staff, public=True, comment="Public"
        )
        private = FollowUp.objects.create(
            ticket=self.ticket, user=self.staff, public=False, comment="Private"
        )
        self.public = FollowUpAttachment.objects.create(
            followup=public, file=SimpleUploadedFile("public.txt", b"public data")
        )
        self.private = FollowUpAttachment.objects.create(
            followup=private, file=SimpleUploadedFile("private.txt", b"private data")
        )
        self.key = {"key": self.ticket.secret_key, "email": self.ticket.submitter_email}

    def assert_download(self, attachment, content):
        response = self.client.get(attachment.file.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), content)
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_authorized_staff_downloads_public_and_internal_attachments(self):
        self.client.force_login(self.staff)
        self.assert_download(self.public, b"public data")
        self.assert_download(self.private, b"private data")

    def test_requester_only_downloads_public_followup(self):
        self.client.force_login(self.owner)
        self.assert_download(self.public, b"public data")
        self.assertEqual(self.client.get(self.private.file.url).status_code, 404)

    def test_anonymous_and_unrelated_account_cannot_guess_storage_urls(self):
        self.assertEqual(self.client.get(self.public.file.url).status_code, 404)
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(self.public.file.url).status_code, 404)
        self.assertEqual(self.client.get(self.private.file.url).status_code, 404)

    def test_valid_email_capability_only_opens_public_attachment(self):
        response = self.client.get(self.public.file.url, self.key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"public data")
        self.assertEqual(
            self.client.get(self.private.file.url, self.key).status_code, 404
        )

    def test_invalid_email_key_and_other_ticket_key_are_denied(self):
        other = Ticket.objects.create(
            title="Other", queue=self.queue, submitter_email=self.ticket.submitter_email
        )
        for key in (
            {**self.key, "email": "wrong@example.com"},
            {**self.key, "key": "wrong"},
            {**self.key, "key": other.secret_key},
        ):
            self.assertEqual(
                self.client.get(self.public.file.url, key).status_code, 404
            )

    def test_per_queue_staff_still_requires_access_or_personal_assignment(self):
        self.client.force_login(self.staff)
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            self.assertEqual(self.client.get(self.private.file.url).status_code, 404)
            Ticket.objects.filter(pk=self.ticket.pk).update(assigned_to=self.staff)
            self.assert_download(self.private, b"private data")

    def test_inactive_staff_has_no_account_download_right(self):
        self.staff.is_active = False
        self.staff.save()
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.private.file.url).status_code, 404)

    def test_unknown_file_and_traversal_return_not_found(self):
        self.client.force_login(self.staff)
        for path in (
            "/media/unknown.txt",
            "/media/../manage.py",
            "/media/folder\\secret.txt",
        ):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_deleted_file_is_not_an_internal_server_error(self):
        self.client.force_login(self.staff)
        self.public.file.storage.delete(self.public.file.name)
        self.assertEqual(self.client.get(self.public.file.url).status_code, 404)

    def test_download_endpoint_rejects_write_methods(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(self.public.file.url).status_code, 405)

    def test_kb_download_matches_public_enabled_category_rules(self):
        category = KBCategory.objects.create(
            name="Media KB", title="Media KB", slug="media-kb", public=True
        )
        item = KBItem.objects.create(
            category=category, title="Guide", question="Question", answer="Answer"
        )
        attachment = KBIAttachment.objects.create(
            kbitem=item, file=SimpleUploadedFile("guide.txt", b"guide")
        )
        self.assert_download(attachment, b"guide")
        category.public = False
        category.save()
        self.assertEqual(self.client.get(attachment.file.url).status_code, 404)
        self.client.force_login(self.staff)
        self.assert_download(attachment, b"guide")
        item.enabled = False
        item.save()
        self.assertEqual(self.client.get(attachment.file.url).status_code, 404)

    def test_access_log_masks_storage_secret_and_does_not_include_query(self):
        middleware = SafeAccessLogMiddleware(lambda request: None)
        request = RequestFactory().get(self.public.file.url, self.key)
        middleware(request)
        self.assertEqual(request.META["itservice_log_path"], "/media/[protected]")
        self.assertNotIn(self.ticket.secret_key, request.META["itservice_log_path"])
        request = RequestFactory().get("/view/", self.key)
        middleware(request)
        self.assertEqual(request.META["itservice_log_path"], "/view/")

    def test_public_link_carries_existing_email_key_and_dev_url_is_unchanged(self):
        url = attachment_download_url(
            Context(
                {"key": self.ticket.secret_key, "mail": self.ticket.submitter_email}
            ),
            self.public,
        )
        self.assertEqual(
            parse_qs(urlsplit(url).query), {k: [v] for k, v in self.key.items()}
        )
        with override_settings(ITSERVICE_PROTECTED_MEDIA=False):
            self.assertEqual(
                attachment_download_url(Context(self.key), self.public),
                self.public.file.url,
            )


class ReadinessTests(TestCase):
    def test_minimal_readiness_response(self):
        response = self.client.get(reverse("helpdesk:itservice:readiness"))
        self.assertEqual(response.json(), {"ready": True})
        self.assertEqual(
            self.client.post(reverse("helpdesk:itservice:readiness")).status_code, 405
        )

    def test_database_failure_is_service_unavailable_without_exception_details(self):
        with patch(
            "itservice.health.connection.cursor",
            side_effect=DatabaseError("private database error"),
        ):
            response = self.client.get(reverse("helpdesk:itservice:readiness"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"ready": False})
