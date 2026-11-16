"""转组区分提交资格与实际访问权，原因只保留在内部审计。"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase

from helpdesk import settings as helpdesk_settings
from helpdesk.forms import EditTicketForm
from helpdesk.models import Queue, Ticket
from helpdesk.update_ticket import update_ticket
from helpdesk.workflow import WorkflowConflict


@patch.object(helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True)
class QueueTransferTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        self.worker = get_user_model().objects.create_user(
            username="queue-worker", is_staff=True
        )
        self.source = Queue.objects.create(
            title="Source", slug="transfer-source", allow_public_submission=False
        )
        self.target = Queue.objects.create(
            title="Target", slug="transfer-target", allow_public_submission=False
        )
        self.public = Queue.objects.create(
            title="Public submission only",
            slug="transfer-public",
            allow_public_submission=True,
        )
        for queue in (self.source, self.target):
            self.worker.user_permissions.add(
                Permission.objects.get(codename=queue.permission_name.split(".", 1)[1])
            )
        self.ticket = Ticket.objects.create(
            title="Queue transfer", queue=self.source, assigned_to=self.worker
        )
        self.client.force_login(self.worker)

    def test_core_rejects_transfer_without_reason(self):
        with self.assertRaises(ValidationError):
            update_ticket(self.worker, self.ticket, queue=self.target.pk)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.queue, self.source)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_core_rejects_public_submission_only_destination(self):
        with self.assertRaises(ValidationError):
            update_ticket(
                self.worker,
                self.ticket,
                queue=self.public.pk,
                queue_change_reason="Transfer",
            )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.queue, self.source)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_api_rejects_public_submission_only_destination(self):
        response = self.client.patch(
            f"/api/tickets/{self.ticket.pk}/",
            {"queue": self.public.pk, "queue_change_reason": "Transfer"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.queue, self.source)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_api_transfer_is_audited_and_handler_retained(self):
        response = self.client.patch(
            f"/api/tickets/{self.ticket.pk}/",
            {"queue": self.target.pk, "queue_change_reason": "Specialist team needed"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.queue, self.target)
        self.assertEqual(self.ticket.assigned_to, self.worker)
        audit = self.ticket.followup_set.get(comment="Specialist team needed")
        self.assertFalse(audit.public)
        self.assertEqual(audit.user, self.worker)
        change = audit.ticketchange_set.get()
        self.assertEqual(change.old_value, str(self.source.pk))
        self.assertEqual(change.new_value, str(self.target.pk))

    def test_public_resolution_cannot_publish_private_transfer_reason(self):
        update_ticket(
            self.worker,
            self.ticket,
            queue=self.target.pk,
            queue_change_reason="INTERNAL-TEAM-REASON",
            comment="Public repair result",
            public=True,
            new_status=Ticket.RESOLVED_STATUS,
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.resolution, "Public repair result")
        public_note = self.ticket.followup_set.get(public=True)
        self.assertEqual(public_note.comment, "Public repair result")
        self.assertFalse(public_note.ticketchange_set.filter(field="Queue").exists())
        self.assertTrue(
            self.ticket.followup_set.filter(
                public=False, comment="INTERNAL-TEAM-REASON"
            ).exists()
        )

    def test_assigned_only_worker_can_keep_current_queue(self):
        self.worker.user_permissions.clear()
        # 重新加载以丢弃权限缓存；仍因本人分派有权访问当前工单。
        worker = get_user_model().objects.get(pk=self.worker.pk)
        update_ticket(worker, self.ticket, comment="Progress", queue=self.source.pk)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.queue, self.source)

    def test_stale_queue_instance_is_rejected(self):
        Ticket.objects.filter(pk=self.ticket.pk).update(queue=self.target)
        with self.assertRaises(WorkflowConflict):
            update_ticket(self.worker, self.ticket, comment="Old page")
        self.assertFalse(self.ticket.followup_set.exists())

    def test_metadata_edit_queue_is_readonly_and_does_not_list_other_queues(self):
        form = EditTicketForm(instance=self.ticket)
        self.assertTrue(form.fields["queue"].disabled)
        self.assertEqual(list(form.fields["queue"].queryset), [self.source])

    def test_api_creation_still_accepts_public_submission_destination(self):
        response = self.client.post(
            "/api/tickets/",
            {
                "title": "New public request",
                "description": "Description",
                "queue": self.public.pk,
                "priority": 3,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(
            Ticket.objects.get(pk=response.json()["id"]).queue, self.public
        )

    def test_api_assigned_only_worker_can_explicitly_keep_current_queue(self):
        self.worker.user_permissions.clear()
        response = self.client.patch(
            f"/api/tickets/{self.ticket.pk}/",
            {"queue": self.source.pk, "title": "Progress update"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.queue, self.source)
