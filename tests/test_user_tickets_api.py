"""本人工单以提交账号外键为准，不按未经验证的通知邮箱认领。"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APITestCase

from helpdesk.models import Queue, Ticket


class UserTicketsIdentityTestCase(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.queue = Queue.objects.create(title="Queue", slug="queue")
        self.no_address = User.objects.create(username="no-address")
        self.owner = User.objects.create(username="owner", email="owner@example.com")

    def titles_for(self, user):
        self.client.force_authenticate(user)
        response = self.client.get("/api/user_tickets/")
        self.assertEqual(response.status_code, 200)
        return sorted(t["title"] for t in response.json()["results"])

    def ticket(self, title, **kwargs):
        return Ticket.objects.create(
            title=title, queue=self.queue, description="d", **kwargs
        )

    def test_unlinked_blank_addresses_do_not_grant_ownership(self):
        self.ticket("anonymous", submitter_email="")
        self.ticket("no submitter")
        self.assertEqual(self.titles_for(self.no_address), [])

    def test_account_without_email_can_see_linked_ticket(self):
        self.ticket("mine", submitter=self.no_address, submitter_email="")
        self.assertEqual(self.titles_for(self.no_address), ["mine"])

    def test_only_linked_tickets_are_returned(self):
        self.ticket("mine", submitter=self.owner, submitter_email="contact@example.com")
        self.ticket("unverified legacy", submitter_email=self.owner.email)
        self.ticket(
            "someone else", submitter=self.no_address, submitter_email=self.owner.email
        )
        self.assertEqual(self.titles_for(self.owner), ["mine"])

    def test_changing_account_email_keeps_ownership(self):
        self.ticket("mine", submitter=self.owner, submitter_email=self.owner.email)
        self.owner.email = "changed@example.com"
        self.owner.save(update_fields=["email"])
        self.assertEqual(self.titles_for(self.owner), ["mine"])

    def test_duplicate_email_does_not_grant_ownership(self):
        other = get_user_model().objects.create(
            username="other", email=self.owner.email
        )
        self.ticket("mine", submitter=self.owner, submitter_email=self.owner.email)
        self.assertEqual(self.titles_for(other), [])

    def test_assignee_is_not_the_submitter(self):
        self.ticket("assigned only", submitter=self.owner, assigned_to=self.no_address)
        self.assertEqual(self.titles_for(self.no_address), [])

    def test_case_variant_email_does_not_claim_legacy_tickets(self):
        self.ticket("legacy", submitter_email="owner@example.com")
        other = get_user_model().objects.create(
            username="mixed-case", email="Owner@Example.com"
        )
        self.assertEqual(self.titles_for(other), [])


class SubmitterEmailStorageTestCase(TestCase):
    def test_submit_form_binds_account_even_with_blank_notification_email(self):
        User = get_user_model()
        queue = Queue.objects.create(
            title="Queue", slug="queue", allow_public_submission=True
        )
        staff = User.objects.create(username="staff", is_staff=True, is_superuser=True)
        self.client.force_login(staff)
        response = self.client.post(
            "/tickets/submit/",
            {
                "queue": queue.id,
                "title": "no address given",
                "body": "body",
                "priority": 3,
                "submitter_email": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        ticket = Ticket.objects.get(title="no address given")
        self.assertEqual(ticket.submitter_email, "")
        self.assertEqual(ticket.submitter, staff)
