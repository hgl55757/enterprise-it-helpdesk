"""验证核心校验在详情、看板、API与批量入口一致执行，保留上游宽状态流转。"""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import gettext as _

from helpdesk.models import Queue, Ticket, TicketDependency
from helpdesk.update_ticket import update_ticket


class SharedStatusValidationTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        self.worker = get_user_model().objects.create_user(
            username="worker", is_staff=True
        )
        self.queue = Queue.objects.create(title="Support", slug="shared-status")
        self.ticket = Ticket.objects.create(title="Ticket", queue=self.queue)
        self.dependency = Ticket.objects.create(
            title="Unfinished dependency", queue=self.queue
        )

    def add_dependency(self):
        TicketDependency.objects.create(ticket=self.ticket, depends_on=self.dependency)

    def test_invalid_target_status_is_rejected_before_writes(self):
        with self.assertRaises(ValidationError):
            update_ticket(
                self.worker, self.ticket, new_status=999999, comment="Invalid status"
            )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_actual_transition_to_resolved_or_closed_checks_dependencies(self):
        self.add_dependency()
        for target in (Ticket.RESOLVED_STATUS, Ticket.CLOSED_STATUS):
            with self.subTest(target=target), self.assertRaises(ValidationError):
                update_ticket(
                    self.worker, self.ticket, new_status=target, comment="Must wait"
                )
            self.ticket.refresh_from_db()
            self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
            self.assertFalse(self.ticket.followup_set.exists())

    def test_same_state_comment_is_allowed_even_if_dependency_later_reopened(self):
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.resolution = "Original solution"
        self.ticket.save()
        self.add_dependency()
        followup = update_ticket(
            self.worker, self.ticket, comment="Adding historical details", public=True
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)
        self.assertEqual(self.ticket.resolution, "Original solution")
        self.assertEqual(followup.comment, "Adding historical details")
        self.assertIsNone(followup.new_status)

    def test_validation_does_not_turn_display_flow_into_new_business_restrictions(self):
        # 原页面选项不提供 Duplicate→Resolved，但共享校验不擅自禁止合法状态值间的原有操作。
        self.ticket.status = Ticket.DUPLICATE_STATUS
        self.ticket.save()
        followup = update_ticket(
            self.worker,
            self.ticket,
            new_status=Ticket.RESOLVED_STATUS,
            comment="Duplicate classification corrected",
            public=True,
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(followup.new_status, Ticket.RESOLVED_STATUS)


class WorkflowEntrypointTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.worker = User.objects.create_user(username="worker", is_staff=True)
        self.old_worker = User.objects.create_user(username="old_worker", is_staff=True)
        self.queue = Queue.objects.create(title="Support", slug="entrypoints")
        self.ticket = Ticket.objects.create(title="Ticket", queue=self.queue)
        self.client.force_login(self.worker)

    def detail_data(self, **kwargs):
        return {
            "queue": self.queue.pk,
            "title": self.ticket.title,
            "priority": 3,
            **kwargs,
        }

    def test_followup_api_dependency_error_is_validation_response(self):
        dependency = Ticket.objects.create(title="Open dependency", queue=self.queue)
        TicketDependency.objects.create(ticket=self.ticket, depends_on=dependency)
        response = self.client.post(
            "/api/followups/",
            {
                "ticket": self.ticket.pk,
                "comment": "Cannot finish",
                "new_status": Ticket.RESOLVED_STATUS,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_detail_non_numeric_status_is_form_error_not_server_error(self):
        response = self.client.post(
            reverse("helpdesk:update", args=[self.ticket.pk]),
            self.detail_data(new_status="not-a-status", comment="Bad status input"),
        )
        self.assertIn(response.status_code, (200, 400))
        self.assertTrue(response.context["form"].errors)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_detail_dependency_blocks_closing_without_changing_other_fields(self):
        dependency = Ticket.objects.create(title="Unfinished", queue=self.queue)
        TicketDependency.objects.create(ticket=self.ticket, depends_on=dependency)
        response = self.client.post(
            reverse("helpdesk:update", args=[self.ticket.pk]),
            self.detail_data(
                new_status=Ticket.CLOSED_STATUS,
                title="Must not persist",
                comment="Must wait",
            ),
        )
        self.assertIn(response.status_code, (200, 400))
        self.assertTrue(response.context["form"].errors)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.title, "Ticket")
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_kanban_transition_creates_followup_and_field_change(self):
        response = self.client.post(
            reverse("helpdesk:kanban_update", args=[self.ticket.pk]),
            {"status": Ticket.RESOLVED_STATUS, "comment": "Repair complete"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        followup = self.ticket.followup_set.get()
        self.assertEqual(followup.user_id, self.worker.pk)
        self.assertEqual(followup.new_status, Ticket.RESOLVED_STATUS)
        self.assertTrue(followup.ticketchange_set.filter(field=_("Status")).exists())

    def test_kanban_dependency_validation_prevents_state_and_audit_writes(self):
        dependency = Ticket.objects.create(title="Unfinished", queue=self.queue)
        TicketDependency.objects.create(ticket=self.ticket, depends_on=dependency)
        response = self.client.post(
            reverse("helpdesk:kanban_update", args=[self.ticket.pk]),
            {"status": Ticket.CLOSED_STATUS},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_api_patch_dependency_rejection_is_atomic(self):
        dependency = Ticket.objects.create(title="Unfinished", queue=self.queue)
        TicketDependency.objects.create(ticket=self.ticket, depends_on=dependency)
        response = self.client.patch(
            f"/api/tickets/{self.ticket.pk}/",
            {"status": Ticket.CLOSED_STATUS, "title": "Must not persist"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertEqual(self.ticket.title, "Ticket")
        self.assertFalse(self.ticket.followup_set.exists())

    def test_api_patch_same_state_comment_context_is_not_blocked_by_dependency(self):
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.save()
        dependency = Ticket.objects.create(title="Unfinished", queue=self.queue)
        TicketDependency.objects.create(ticket=self.ticket, depends_on=dependency)
        response = self.client.patch(
            f"/api/tickets/{self.ticket.pk}/",
            {"status": Ticket.CLOSED_STATUS, "title": "Metadata correction"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)
        self.assertEqual(self.ticket.title, "Metadata correction")

    def test_api_takeover_requires_reason_and_expected_owner(self):
        self.ticket.assigned_to = self.old_worker
        self.ticket.save()
        url = f"/api/tickets/{self.ticket.pk}/"
        for data in (
            {"assigned_to": self.worker.pk},
            {"assigned_to": self.worker.pk, "expected_owner": self.old_worker.pk},
            {"assigned_to": self.worker.pk, "handoff_reason": "Shift handover"},
        ):
            with self.subTest(data=data):
                self.assertEqual(
                    self.client.patch(
                        url, data, content_type="application/json"
                    ).status_code,
                    400,
                )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.old_worker.pk)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_api_takeover_rejects_stale_owner_then_accepts_current_owner(self):
        self.ticket.assigned_to = self.old_worker
        self.ticket.save()
        url = f"/api/tickets/{self.ticket.pk}/"
        data = {
            "assigned_to": self.worker.pk,
            "handoff_reason": "Shift handover",
            "expected_owner": 0,
        }
        self.assertEqual(
            self.client.patch(url, data, content_type="application/json").status_code,
            409,
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.old_worker.pk)
        self.assertFalse(self.ticket.followup_set.exists())
        data["expected_owner"] = self.old_worker.pk
        response = self.client.patch(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("handoff_reason", response.json())
        self.assertNotIn("expected_owner", response.json())
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
        followup = self.ticket.followup_set.get()
        self.assertEqual(followup.user_id, self.worker.pk)
        self.assertIn("Shift handover", followup.comment)
        self.assertTrue(followup.ticketchange_set.filter(field=_("Owner")).exists())

    def test_detail_owner_self_cannot_bypass_handoff_reason(self):
        self.ticket.assigned_to = self.old_worker
        self.ticket.save()
        response = self.client.post(
            reverse("helpdesk:update", args=[self.ticket.pk]),
            self.detail_data(owner=self.worker.pk, expected_owner=self.old_worker.pk),
        )
        self.assertIn(response.status_code, (200, 400))
        self.assertTrue(response.context["form"].errors)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.old_worker.pk)
        self.assertFalse(self.ticket.followup_set.exists())

    def test_detail_self_handoff_rejects_stale_owner_and_records_valid_reason(self):
        self.ticket.assigned_to = self.old_worker
        self.ticket.save()
        url = reverse("helpdesk:update", args=[self.ticket.pk])
        data = self.detail_data(
            owner=self.worker.pk,
            expected_owner=0,
            handoff_reason="Night shift handover",
        )
        self.assertEqual(self.client.post(url, data).status_code, 409)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.old_worker.pk)
        self.assertFalse(self.ticket.followup_set.exists())
        data["expected_owner"] = self.old_worker.pk
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
        self.assertIn("Night shift handover", self.ticket.followup_set.get().comment)

    def test_bulk_take_and_assign_self_reject_entire_batch_with_handoff(self):
        other = Ticket.objects.create(
            title="Already owned", queue=self.queue, assigned_to=self.old_worker
        )
        url = reverse("helpdesk:mass_update")
        for action in ("take", f"assign_{self.worker.pk}"):
            with self.subTest(action=action):
                response = self.client.post(
                    url,
                    {
                        "ticket_id": [self.ticket.pk, other.pk],
                        "action": action,
                        "handoff_reason": "Bulk must not skip per-ticket checks",
                    },
                )
                self.assertIn(response.status_code, (400, 409))
                self.ticket.refresh_from_db()
                other.refresh_from_db()
                self.assertIsNone(self.ticket.assigned_to_id)
                self.assertEqual(other.assigned_to_id, self.old_worker.pk)
                self.assertFalse(self.ticket.followup_set.exists())
                self.assertFalse(other.followup_set.exists())

    def test_bulk_close_dependency_rejects_batch_without_partial_closing(self):
        self.ticket.status = Ticket.RESOLVED_STATUS
        self.ticket.resolution = "Ready to close"
        self.ticket.save()
        blocked = Ticket.objects.create(
            title="Blocked",
            queue=self.queue,
            status=Ticket.RESOLVED_STATUS,
            resolution="Wait for dependency",
        )
        dependency = Ticket.objects.create(title="Unfinished", queue=self.queue)
        TicketDependency.objects.create(ticket=blocked, depends_on=dependency)
        for action in ("close", "close_public"):
            with self.subTest(action=action):
                response = self.client.post(
                    reverse("helpdesk:mass_update"),
                    {"ticket_id": [self.ticket.pk, blocked.pk], "action": action},
                )
                self.assertIn(response.status_code, (400, 409))
                self.ticket.refresh_from_db()
                blocked.refresh_from_db()
                self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
                self.assertEqual(blocked.status, Ticket.RESOLVED_STATUS)
                self.assertFalse(self.ticket.followup_set.exists())
                self.assertFalse(blocked.followup_set.exists())
