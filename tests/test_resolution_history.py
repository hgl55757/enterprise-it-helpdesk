"""解决说明必须来自本次输入；编辑历史不能改写操作身份和历史状态。"""

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse

from helpdesk.admin import FollowUpAdmin
from helpdesk.forms import EditFollowUpForm
from helpdesk.models import FollowUp, Queue, Ticket
from helpdesk.update_ticket import update_ticket


class ResolutionRequiredTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        self.worker = get_user_model().objects.create_user(
            username="worker", is_staff=True
        )
        self.queue = Queue.objects.create(title="Support", slug="resolution-required")
        self.ticket = Ticket.objects.create(
            title="Original ticket",
            queue=self.queue,
            resolution="Previous attempt must not count as this update's explanation",
        )
        self.client.force_login(self.worker)

    def detail_data(self, **kwargs):
        return {
            "title": self.ticket.title,
            "queue": self.queue.pk,
            "priority": 3,
            **kwargs,
        }

    def assert_unchanged(self):
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertEqual(self.ticket.title, "Original ticket")
        self.assertEqual(
            self.ticket.resolution,
            "Previous attempt must not count as this update's explanation",
        )
        self.assertFalse(self.ticket.followup_set.exists())

    def test_core_transition_requires_this_updates_nonblank_comment(self):
        for comment in ("", "  \n\t ", "{{ missing_variable }}"):
            with self.subTest(comment=comment), self.assertRaises(ValidationError):
                update_ticket(
                    self.worker,
                    self.ticket,
                    new_status=Ticket.RESOLVED_STATUS,
                    comment=comment,
                    public=True,
                )
            self.assert_unchanged()

    def test_nonblank_private_resolution_is_still_allowed_without_publication(self):
        previous = self.ticket.resolution
        followup = update_ticket(
            self.worker,
            self.ticket,
            new_status=Ticket.RESOLVED_STATUS,
            comment="Private diagnosis confirms repair",
            public=False,
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(self.ticket.resolution, previous)
        self.assertFalse(followup.public)
        self.assertEqual(followup.comment, "Private diagnosis confirms repair")

    def test_same_resolved_status_empty_comment_is_not_new_resolution_transition(self):
        self.ticket.status = Ticket.RESOLVED_STATUS
        self.ticket.save()
        previous = self.ticket.resolution
        update_ticket(
            self.worker,
            self.ticket,
            new_status=Ticket.RESOLVED_STATUS,
            comment="",
            public=True,
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(self.ticket.resolution, previous)

    def test_direct_close_keeps_original_no_explanation_requirement(self):
        update_ticket(
            self.worker,
            self.ticket,
            new_status=Ticket.CLOSED_STATUS,
            comment="",
            public=False,
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)

    def test_detail_resolve_without_explanation_is_validation_error_without_writes(
        self,
    ):
        url = reverse("helpdesk:update", args=[self.ticket.pk])
        for comment in ("", "   "):
            response = self.client.post(
                url,
                self.detail_data(
                    new_status=Ticket.RESOLVED_STATUS,
                    comment=comment,
                    title="Must not persist",
                ),
            )
            self.assertIn(response.status_code, (200, 400))
            self.assertTrue(response.context["form"].errors)
            self.assert_unchanged()

    def test_ticket_api_resolve_requires_explicit_nonblank_resolution(self):
        url = f"/api/tickets/{self.ticket.pk}/"
        for data in (
            {"status": Ticket.RESOLVED_STATUS},
            {"status": Ticket.RESOLVED_STATUS, "resolution": "  "},
        ):
            response = self.client.patch(
                url,
                {**data, "title": "Must not persist"},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400)
            self.assert_unchanged()

    def test_ticket_api_resolve_accepts_explicit_resolution(self):
        response = self.client.patch(
            f"/api/tickets/{self.ticket.pk}/",
            {
                "status": Ticket.RESOLVED_STATUS,
                "resolution": "Restarted and verified the repair",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(self.ticket.resolution, "Restarted and verified the repair")

    def test_followup_api_resolve_requires_nonblank_comment(self):
        for comment in ("", "  "):
            response = self.client.post(
                "/api/followups/",
                {
                    "ticket": self.ticket.pk,
                    "new_status": Ticket.RESOLVED_STATUS,
                    "comment": comment,
                    "public": True,
                },
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400)
            self.assert_unchanged()

    def test_followup_api_can_resolve_privately_without_overwriting_public_solution(
        self,
    ):
        previous = self.ticket.resolution
        response = self.client.post(
            "/api/followups/",
            {
                "ticket": self.ticket.pk,
                "new_status": Ticket.RESOLVED_STATUS,
                "comment": "Internal repair evidence",
                "public": False,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(self.ticket.resolution, previous)
        self.assertFalse(self.ticket.followup_set.get().public)

    def test_kanban_resolve_cannot_use_generated_status_message_as_explanation(self):
        url = reverse("helpdesk:kanban_update", args=[self.ticket.pk])
        for data in (
            {"status": Ticket.RESOLVED_STATUS},
            {"status": Ticket.RESOLVED_STATUS, "resolution": "  "},
        ):
            response = self.client.post(url, data, content_type="application/json")
            self.assertEqual(response.status_code, 400)
            self.assert_unchanged()

    def test_kanban_resolve_accepts_explicit_resolution(self):
        response = self.client.post(
            reverse("helpdesk:kanban_update", args=[self.ticket.pk]),
            {
                "status": Ticket.RESOLVED_STATUS,
                "resolution": "Repair verified by a human",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(
            self.ticket.resolution,
            "Previous attempt must not count as this update's explanation",
        )
        followup = self.ticket.followup_set.get()
        self.assertEqual(followup.comment, "Repair verified by a human")
        self.assertFalse(followup.public)
        self.assertIn(
            "Repair verified by a human", self.ticket.followup_set.get().comment
        )


class HistoricalFollowUpProtectionTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.worker = User.objects.create_user(username="worker", is_staff=True)
        self.other = User.objects.create_user(username="other", is_staff=True)
        self.admin = User.objects.create_superuser(
            username="admin", email="admin@example.com", password="test"
        )
        self.queue = Queue.objects.create(title="Support", slug="history-protection")
        # 历史曾解决，当前已重新打开；编辑旧记录不得改变当前工单状态。
        self.ticket = Ticket.objects.create(
            title="Ticket", queue=self.queue, status=Ticket.REOPENED_STATUS
        )
        self.followup = FollowUp.objects.create(
            ticket=self.ticket,
            user=self.worker,
            title="Historical resolution",
            comment="Original diagnosis",
            public=True,
            new_status=Ticket.RESOLVED_STATUS,
            message_id="original-message@example.com",
        )
        self.original_date = self.followup.date
        self.client.force_login(self.worker)

    def posted_history(self):
        return {
            "ticket": self.ticket.pk,
            "title": "Corrected wording",
            "comment": "Corrected historical text",
            "public": False,
            "new_status": Ticket.CLOSED_STATUS,
            "user": self.other.pk,
            "date": "2001-01-01T00:00:00Z",
            "message_id": "forged-message@example.com",
            "time_spent": "",
        }

    def assert_metadata_preserved(self):
        self.followup.refresh_from_db()
        self.ticket.refresh_from_db()
        self.assertEqual(self.followup.new_status, Ticket.RESOLVED_STATUS)
        self.assertEqual(self.followup.user_id, self.worker.pk)
        self.assertEqual(self.followup.date, self.original_date)
        self.assertEqual(self.followup.message_id, "original-message@example.com")
        self.assertEqual(self.ticket.status, Ticket.REOPENED_STATUS)

    def test_bound_edit_form_uses_instance_state_even_when_post_forges_state(self):
        form = EditFollowUpForm(self.posted_history(), instance=self.followup)
        self.assertTrue(form.fields["new_status"].disabled)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["new_status"], Ticket.RESOLVED_STATUS)
        form.save()
        self.assert_metadata_preserved()
        self.assertEqual(self.followup.comment, "Corrected historical text")
        self.assertFalse(self.followup.public)

    def test_web_edit_ignores_forged_historical_metadata_but_allows_body_and_visibility(
        self,
    ):
        url = reverse("helpdesk:followup_edit", args=[self.ticket.pk, self.followup.pk])
        response = self.client.post(url, self.posted_history())
        self.assertEqual(response.status_code, 302, response.content)
        self.assert_metadata_preserved()
        self.assertEqual(self.followup.comment, "Corrected historical text")
        self.assertFalse(self.followup.public)

    def test_web_get_displays_history_state_as_disabled(self):
        response = self.client.get(
            reverse("helpdesk:followup_edit", args=[self.ticket.pk, self.followup.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].fields["new_status"].disabled)

    def test_followup_api_patch_cannot_change_status_actor_date_or_message_id(self):
        data = self.posted_history()
        data.pop("time_spent")  # 网页允许空文本，API DurationField 不把空文本当作空值。
        response = self.client.patch(
            f"/api/followups/{self.followup.pk}/",
            data,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_metadata_preserved()
        self.assertEqual(self.followup.comment, "Corrected historical text")
        self.assertFalse(self.followup.public)

    def test_admin_history_metadata_is_readonly(self):
        request = RequestFactory().get("/")
        request.user = self.admin
        model_admin = FollowUpAdmin(FollowUp, AdminSite())
        readonly = model_admin.get_readonly_fields(request, self.followup)
        for name in ("new_status", "user", "date", "message_id"):
            with self.subTest(field=name):
                self.assertIn(name, readonly)
