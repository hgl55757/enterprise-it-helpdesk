"""看板筛选、权限、确认入口和过期状态保护。"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue, Ticket


class KanbanExperienceTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        self.worker = get_user_model().objects.create_user(
            username="worker", is_staff=True
        )
        self.queue = Queue.objects.create(
            title="Public queue", slug="kanban-experience", allow_public_submission=True
        )
        self.ticket = Ticket.objects.create(title="No due date", queue=self.queue)
        self.client.force_login(self.worker)
        self.board = reverse("helpdesk:kanban")
        self.update = reverse("helpdesk:kanban_update", args=[self.ticket.pk])

    def test_no_default_due_filter_includes_undated_tickets_and_confirmation_form(self):
        with patch.object(helpdesk_settings, "HELPDESK_KANBAN_DEFAULT_DUE_WEEKS", None):
            response = self.client.get(self.board)
        self.assertContains(response, self.ticket.title)
        self.assertIsNone(response.context["due_weeks"])
        self.assertContains(response, 'id="kanban-status-modal"')
        self.assertContains(response, 'id="kanban-status-form"')
        self.assertNotContains(response, "window.prompt")

    def test_public_submission_does_not_grant_board_access_but_assigned_ticket_does(
        self,
    ):
        assigned = Ticket.objects.create(
            title="Assigned-only", queue=self.queue, assigned_to=self.worker
        )
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            response = self.client.get(self.board, {"due_weeks": 0})
            self.assertNotContains(response, self.ticket.title)
            self.assertContains(response, assigned.title)
            response = self.client.post(
                self.update, {"status": 4}, content_type="application/json"
            )
            self.assertEqual(response.status_code, 403)
            response = self.client.post(
                reverse("helpdesk:kanban_update", args=[assigned.pk]),
                {"status": 4, "expected_status": 1},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, 1)

    def test_show_all_includes_old_terminal_tickets_without_setting_a_due_date(self):
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.save()
        Ticket.objects.filter(pk=self.ticket.pk).update(
            modified=timezone.now() - timedelta(weeks=20)
        )
        with (
            patch.object(helpdesk_settings, "HELPDESK_KANBAN_DEFAULT_DUE_WEEKS", None),
            patch.object(
                helpdesk_settings,
                "HELPDESK_KANBAN_DEFAULT_RENDER_CLOSED_TICKETS_WEEKS",
                6,
            ),
        ):
            self.assertNotContains(self.client.get(self.board), self.ticket.title)
            self.assertContains(
                self.client.get(self.board, {"due_weeks": 0, "include_archived": 1}),
                self.ticket.title,
            )

    def test_stale_board_cannot_overwrite_new_status(self):
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.save()
        response = self.client.post(
            self.update,
            {"status": 2, "expected_status": 1},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 409)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, 4)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_invalid_json_shape_is_rejected_without_writes(self):
        for data in ([], None, {"status": None}):
            response = self.client.post(
                self.update,
                data if data is not None else "null",
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(self.ticket.followup_set.exists())
