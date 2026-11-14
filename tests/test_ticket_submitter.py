"""验证提交账号由后端绑定，兼容持密钥的旧工单访问。"""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from helpdesk.forms import EditTicketForm
from helpdesk.models import Queue, Ticket


@override_settings(HELPDESK_VIEW_A_TICKET_PUBLIC=True)
class TicketSubmitterTestCase(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="owner", email="same@example.com"
        )
        self.other = User.objects.create_user(
            username="other", email="same@example.com"
        )
        self.staff = User.objects.create_user(
            username="staff", is_staff=True, is_superuser=True
        )
        self.queue = Queue.objects.create(
            title="Queue", slug="q", allow_public_submission=True
        )

    def ticket(self, **kwargs):
        return Ticket.objects.create(
            queue=self.queue,
            title="Account-owned ticket",
            description="Description",
            **kwargs,
        )

    def submit(self, user, *, api=False, spoof=False):
        if user is not None:
            self.client.force_login(user)
        else:
            self.client.logout()
        data = {
            "title": "New account-owned ticket",
            "queue": self.queue.id,
            "submitter_email": "notification@example.com",
            "priority": 3,
        }
        if spoof:
            data.update(submitter=self.other.id, submitter_id=self.other.id)
        if api:
            data["description"] = "Created via API"
            response = self.client.post(
                "/api/tickets/", data, content_type="application/json"
            )
            self.assertEqual(response.status_code, 201, response.content)
        else:
            data["body"] = "Created via website"
            response = self.client.post(reverse("helpdesk:submit"), data)
            self.assertEqual(response.status_code, 302, response.content)
        return Ticket.objects.get(title=data["title"])

    def test_employee_submission_binds_authenticated_account(self):
        ticket = self.submit(self.owner)
        self.assertEqual(ticket.submitter, self.owner)
        self.assertEqual(ticket.submitter_email, "notification@example.com")
        self.assertIsNone(ticket.assigned_to)

    def test_staff_submission_binds_authenticated_account(self):
        self.assertEqual(self.submit(self.staff).submitter, self.staff)

    def test_anonymous_submission_does_not_claim_email_owner(self):
        self.assertIsNone(self.submit(None).submitter_id)

    def test_employee_cannot_spoof_submitter(self):
        self.assertEqual(self.submit(self.owner, spoof=True).submitter, self.owner)

    def test_api_creation_binds_account_and_ignores_spoofed_id(self):
        self.assertEqual(
            self.submit(self.staff, api=True, spoof=True).submitter, self.staff
        )

    def test_api_update_cannot_change_submitter(self):
        ticket = self.ticket(submitter=self.owner)
        self.client.force_login(self.staff)
        response = self.client.patch(
            f"/api/tickets/{ticket.id}/",
            {
                "title": "Edited",
                "submitter": self.other.id,
                "submitter_id": self.other.id,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "Edited")
        self.assertEqual(ticket.submitter, self.owner)

    def test_business_edit_form_does_not_expose_submitter(self):
        form = EditTicketForm(instance=self.ticket(submitter=self.owner))
        self.assertNotIn("submitter", form.fields)

    def test_owner_can_view_after_email_change_without_key(self):
        ticket = self.ticket(submitter=self.owner, submitter_email=self.owner.email)
        self.owner.email = "new@example.com"
        self.owner.save(update_fields=["email"])
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("helpdesk:public_view"), {"ticket": ticket.ticket_for_url}
        )
        self.assertContains(response, ticket.title)
        self.assertTemplateUsed(response, "helpdesk/public_view_ticket.html")

    def test_owner_without_email_can_open_detail(self):
        self.owner.email = ""
        self.owner.save(update_fields=["email"])
        ticket = self.ticket(submitter=self.owner, submitter_email="")
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("helpdesk:public_view"), {"ticket": ticket.ticket_for_url}
        )
        self.assertTemplateUsed(response, "helpdesk/public_view_ticket.html")

    def test_same_email_account_cannot_open_other_ticket_without_key(self):
        ticket = self.ticket(submitter=self.owner, submitter_email=self.owner.email)
        self.client.force_login(self.other)
        response = self.client.get(
            reverse("helpdesk:public_view"),
            {"ticket": ticket.ticket_for_url, "email": self.other.email},
        )
        self.assertTemplateNotUsed(response, "helpdesk/public_view_ticket.html")
        self.assertNotContains(response, ticket.title)

    def test_legacy_ticket_is_not_claimed_by_matching_email(self):
        ticket = self.ticket(submitter_email=self.owner.email)
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("helpdesk:public_view"),
            {"ticket": ticket.ticket_for_url, "email": self.owner.email},
        )
        self.assertTemplateNotUsed(response, "helpdesk/public_view_ticket.html")
        ticket.refresh_from_db()
        self.assertIsNone(ticket.submitter_id)

    def test_legacy_ticket_still_opens_with_email_and_key(self):
        ticket = self.ticket(submitter_email=self.owner.email)
        response = self.client.get(
            reverse("helpdesk:public_view"),
            {
                "ticket": ticket.ticket_for_url,
                "email": ticket.submitter_email,
                "key": ticket.secret_key,
            },
        )
        self.assertTemplateUsed(response, "helpdesk/public_view_ticket.html")

    def test_deleting_submitter_preserves_ticket(self):
        ticket = self.ticket(submitter=self.owner)
        self.owner.delete()
        ticket.refresh_from_db()
        self.assertIsNone(ticket.submitter_id)

    def test_reverse_relation_and_profile_use_account(self):
        ticket = self.ticket(
            submitter=self.owner, submitter_email="unrelated@example.com"
        )
        self.assertEqual(self.owner.submitted_tickets.get(), ticket)
        self.assertEqual(ticket.get_submitter_userprofile(), self.owner)
        self.assertIsNone(
            self.ticket(submitter_email=self.other.email).get_submitter_userprofile()
        )

    def test_staff_dashboard_uses_account_not_contact_email(self):
        mine = self.ticket(submitter=self.staff, submitter_email="another@example.com")
        self.ticket(submitter=self.owner, submitter_email=self.staff.email)
        self.client.force_login(self.staff)
        response = self.client.get(reverse("helpdesk:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["all_tickets_reported_by_current_user"]), [mine]
        )
