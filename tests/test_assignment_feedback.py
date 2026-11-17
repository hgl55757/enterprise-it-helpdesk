"""分派与直接接手在原工单页面统一显示校验反馈。"""

from html import unescape
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from helpdesk.models import Queue, Ticket


class ErrorSummaryParser(HTMLParser):
    VOID = frozenset(
        {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }
    )

    def __init__(self):
        super().__init__()
        self.summaries = 0
        self.depth = 0
        self.text = []
        self.errorlists_outside = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id") == "ticket-error-summary":
            self.summaries += 1
            self.depth = 1
        elif self.depth and tag not in self.VOID:
            self.depth += 1
        if "errorlist" in attrs.get("class", "").split() and not self.depth:
            self.errorlists_outside += 1

    def handle_endtag(self, tag):
        if self.depth and tag not in self.VOID:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.text.append(data)


class AssignmentFeedbackTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.worker = User.objects.create_user(username="new-handler", is_staff=True)
        self.old = User.objects.create_user(username="old-handler", is_staff=True)
        self.third = User.objects.create_user(username="third-handler", is_staff=True)
        self.queue = Queue.objects.create(title="Support", slug="assignment-feedback")
        self.ticket = Ticket.objects.create(
            title="Assignment feedback ticket", queue=self.queue, assigned_to=self.old
        )
        self.take = reverse("helpdesk:take", args=[self.ticket.pk])
        self.update = reverse("helpdesk:update", args=[self.ticket.pk])
        self.client.force_login(self.worker)

    def data(self, **kwargs):
        return {
            "title": self.ticket.title,
            "queue": self.queue.pk,
            "priority": self.ticket.priority,
            "owner": self.worker.pk,
            "expected_owner": self.old.pk,
            "handoff_reason": "",
            **kwargs,
        }

    def unchanged(self):
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.old.pk)
        self.assertFalse(self.ticket.followup_set.exists())
        self.assertIsNone(self.ticket.sla.first_response_at)

    def parsed(self, response):
        parser = ErrorSummaryParser()
        parser.feed(response.content.decode())
        return parser

    def test_take_and_save_assignment_return_same_json_reason_validation(self):
        payloads = []
        for endpoint in (self.take, self.update):
            response = self.client.post(
                endpoint, self.data(), HTTP_ACCEPT="application/json"
            )
            self.assertEqual(response.status_code, 400, response.content)
            errors = response.json()["errors"]
            self.assertTrue(errors)
            self.assertTrue(all(isinstance(error, str) for error in errors))
            self.assertNotIn("__all__", " ".join(errors))
            payloads.append(errors)
            self.unchanged()
        self.assertEqual(payloads[0], payloads[1])

    def test_take_without_javascript_returns_full_ticket_page_and_one_summary(self):
        response = self.client.post(self.take, self.data(handoff_reason="  "))
        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(response, "helpdesk/ticket.html")
        self.assertContains(response, self.ticket.title, status_code=400)
        parser = self.parsed(response)
        self.assertEqual(parser.summaries, 1)
        self.assertTrue("".join(parser.text).strip())
        self.assertEqual(parser.errorlists_outside, 0)
        self.assertNotContains(response, "__all__", status_code=400)
        self.unchanged()

    def test_update_page_shows_non_field_error_only_inside_one_summary(self):
        response = self.client.post(self.update, self.data())
        self.assertIn(response.status_code, (200, 400))
        form = response.context["form"]
        self.assertTrue(form.non_field_errors())
        parser = self.parsed(response)
        self.assertEqual(parser.summaries, 1)
        self.assertEqual(parser.errorlists_outside, 0)
        for error in form.non_field_errors():
            self.assertIn(str(error), "".join(parser.text))
            self.assertEqual(unescape(response.content.decode()).count(str(error)), 1)
        self.unchanged()

    def test_field_errors_are_named_and_contained_in_summary(self):
        data = self.data()
        data.pop("title")
        response = self.client.post(self.update, data)
        self.assertIn(response.status_code, (200, 400))
        form = response.context["form"]
        self.assertIn("title", form.errors)
        parser = self.parsed(response)
        summary = "".join(parser.text)
        self.assertEqual(parser.summaries, 1)
        self.assertEqual(parser.errorlists_outside, 0)
        self.assertIn(str(form.fields["title"].label), summary)
        for error in form.errors["title"]:
            self.assertIn(str(error), summary)
        self.unchanged()

    def test_json_field_errors_include_actual_validation_messages(self):
        data = self.data()
        data.pop("title")
        response = self.client.post(self.update, data, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertTrue(response.json()["errors"])
        self.assertNotIn("__all__", " ".join(response.json()["errors"]))
        self.unchanged()

    def test_stale_owner_returns_json_conflict_without_changes_for_both_buttons(self):
        for endpoint in (self.take, self.update):
            response = self.client.post(
                endpoint,
                self.data(expected_owner=0, handoff_reason="Evening shift"),
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(response.status_code, 409, response.content)
            self.assertTrue(response.json()["errors"])
            self.unchanged()

    def test_both_buttons_success_return_redirect_and_audited_handoff(self):
        for endpoint in (self.take, self.update):
            self.ticket.assigned_to = self.old
            self.ticket.save()
            previous = self.ticket.followup_set.count()
            response = self.client.post(
                endpoint,
                self.data(handoff_reason="Evening shift"),
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(
                response.json()["redirect"], str(self.ticket.get_absolute_url())
            )
            self.ticket.refresh_from_db()
            self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
            self.assertEqual(self.ticket.followup_set.count(), previous + 1)
            self.assertIn(
                "Evening shift", self.ticket.followup_set.latest("id").comment
            )
            self.assertIsNone(self.ticket.sla.first_response_at)

    def test_third_party_assignment_preserves_original_no_reason_requirement(self):
        response = self.client.post(
            self.update, self.data(owner=self.third.pk), HTTP_ACCEPT="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.third.pk)
        self.assertEqual(self.ticket.followup_set.count(), 1)

    def test_csrf_is_still_required_for_both_json_actions(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.worker)
        for endpoint in (self.take, self.update):
            response = client.post(
                endpoint,
                self.data(handoff_reason="Evening shift"),
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(response.status_code, 403)
        self.unchanged()

    def test_failed_take_fallback_cannot_create_checklist_or_subscribe(self):
        response = self.client.post(
            self.take + "?subscribe=1",
            self.data(name="Must not create a checklist", checklist_template=""),
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(self.ticket.checklists.exists())
        self.assertFalse(self.ticket.ticketcc_set.exists())
        self.assertTemplateUsed(response, "helpdesk/ticket.html")
        self.unchanged()
