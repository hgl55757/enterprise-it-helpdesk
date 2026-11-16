"""从表单、API和设备页面验证自助报修、代报及数据范围。"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from helpdesk.models import Queue, Ticket
from itservice.models import Asset, Department, EmployeeProfile


class BusinessWorkflowTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="owner", email="owner@example.com"
        )
        self.other = User.objects.create_user(
            username="other", email="other@example.com"
        )
        self.staff = User.objects.create_user(username="staff", is_staff=True)
        self.admin = User.objects.create_superuser(
            username="admin", email="admin@example.com", password="test"
        )
        self.fin = Department.objects.create(code="FIN", name="财务部")
        self.it = Department.objects.create(code="IT", name="IT部")
        EmployeeProfile.objects.create(user=self.owner, department=self.fin)
        EmployeeProfile.objects.create(user=self.other, department=self.it)
        self.own = Asset.objects.create(
            asset_code="OWN",
            name="本人电脑",
            department=self.fin,
            assigned_to=self.owner,
            status=Asset.Status.IN_USE,
            notes="ADMIN-NOTES",
        )
        self.shared = Asset.objects.create(
            asset_code="SHARED",
            name="部门打印机",
            department=self.fin,
            usage_type=Asset.UsageType.SHARED,
        )
        self.foreign = Asset.objects.create(
            asset_code="FOREIGN",
            name="他人电脑",
            department=self.it,
            assigned_to=self.other,
            status=Asset.Status.IN_USE,
        )
        self.queue = Queue.objects.create(
            title="Support", slug="flows", allow_public_submission=True
        )

    def data(self, **kwargs):
        return {
            "title": "Workflow",
            "queue": self.queue.pk,
            "body": "Issue",
            "submitter_email": self.owner.email,
            "priority": 3,
            **kwargs,
        }

    def test_employee_can_create_ticket_with_own_or_department_shared_asset(self):
        self.client.force_login(self.owner)
        for asset in (self.own, self.shared):
            response = self.client.post(
                reverse("helpdesk:submit"),
                self.data(title=asset.asset_code, asset=asset.pk),
            )
            self.assertEqual(response.status_code, 302)
            ticket = Ticket.objects.get(title=asset.asset_code)
            self.assertEqual(ticket.asset_id, asset.pk)
            self.assertEqual(ticket.submitter_id, self.owner.pk)
            self.assertEqual(ticket.created_by_id, self.owner.pk)
            self.assertEqual(ticket.requester_department_id, self.fin.pk)

    def test_iframe_does_not_expand_to_device_or_requester_submission(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("helpdesk:submit_iframe"),
            self.data(asset=self.own.pk, requester=self.other.pk),
        )
        self.assertEqual(response.status_code, 302)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.submitter_id, self.owner.pk)
        self.assertIsNone(ticket.asset_id)

    def test_employee_foreign_asset_post_is_rejected(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("helpdesk:submit"), self.data(asset=self.foreign.pk)
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("asset", response.context["form"].errors)
        self.assertFalse(Ticket.objects.exists())

    def test_employee_requester_spoof_does_not_change_ownership(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("helpdesk:submit"),
            self.data(
                asset=self.own.pk, requester=self.other.pk, created_by=self.other.pk
            ),
        )
        self.assertEqual(response.status_code, 302)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.submitter_id, self.owner.pk)
        self.assertEqual(ticket.created_by_id, self.owner.pk)

    def test_employee_cannot_spoof_requester_to_gain_foreign_asset(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("helpdesk:submit"),
            self.data(asset=self.foreign.pk, requester=self.other.pk),
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertFalse(Ticket.objects.exists())

    def test_staff_can_report_for_employee_and_employee_sees_ticket(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("helpdesk:submit"),
            self.data(requester=self.owner.pk, asset=self.own.pk),
        )
        self.assertEqual(response.status_code, 302)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.submitter_id, self.owner.pk)
        self.assertEqual(ticket.created_by_id, self.staff.pk)
        self.assertEqual(ticket.requester_department_id, self.fin.pk)
        self.assertEqual(ticket.followup_set.first().user_id, self.staff.pk)
        self.client.force_login(self.owner)
        response = self.client.get("/api/user_tickets/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["id"], ticket.pk)

    def test_staff_must_select_asset_within_actual_requester_scope(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("helpdesk:submit"),
            self.data(requester=self.owner.pk, asset=self.foreign.pk),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("asset", response.context["form"].errors)
        self.assertFalse(Ticket.objects.exists())

    def test_inactive_requester_cannot_be_selected(self):
        self.other.is_active = False
        self.other.save()
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("helpdesk:submit"), self.data(requester=self.other.pk)
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("requester", response.context["form"].errors)

    def test_asset_report_button_prefills_reportable_asset(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("helpdesk:submit"), {"asset": self.own.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            str(response.context["form"].initial["asset"]), str(self.own.pk)
        )

    def test_asset_choices_endpoint_has_same_scope_and_no_employee_spoof(self):
        url = reverse("helpdesk:itservice:asset_options")
        self.client.force_login(self.owner)
        response = self.client.get(url)
        self.assertEqual(
            {a["id"] for a in response.json()["assets"]}, {self.own.pk, self.shared.pk}
        )
        self.assertEqual(
            self.client.get(url, {"requester": self.other.pk}).status_code, 403
        )
        self.client.force_login(self.staff)
        response = self.client.get(url, {"requester": self.owner.pk})
        self.assertEqual(
            {a["id"] for a in response.json()["assets"]}, {self.own.pk, self.shared.pk}
        )

    def test_anonymous_has_no_inventory_or_options_access(self):
        for url in (
            reverse("helpdesk:itservice:asset_list"),
            reverse("helpdesk:itservice:asset_options"),
            reverse("helpdesk:itservice:asset_detail", args=[self.own.pk]),
        ):
            self.assertEqual(self.client.get(url).status_code, 302)

    def test_foreign_asset_detail_and_private_notes_not_exposed(self):
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(
                reverse("helpdesk:itservice:asset_detail", args=[self.foreign.pk])
            ).status_code,
            404,
        )
        response = self.client.get(
            reverse("helpdesk:itservice:asset_detail", args=[self.own.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "ADMIN-NOTES")
        self.assertContains(response, "为此设备报修")

    def test_shared_device_history_does_not_expose_other_requesters(self):
        Ticket.objects.create(
            title="MY-REPAIR", queue=self.queue, asset=self.shared, submitter=self.owner
        )
        Ticket.objects.create(
            title="OTHER-PRIVATE-REPAIR",
            queue=self.queue,
            asset=self.shared,
            submitter=self.other,
        )
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("helpdesk:itservice:asset_detail", args=[self.shared.pk])
        )
        self.assertContains(response, "MY-REPAIR")
        self.assertNotContains(response, "OTHER-PRIVATE-REPAIR")

    def test_retired_asset_preserves_history_but_no_new_report_button(self):
        Ticket.objects.create(
            title="Historical repair",
            queue=self.queue,
            asset=self.own,
            submitter=self.owner,
        )
        self.own.status = Asset.Status.RETIRED
        self.own.save()
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("helpdesk:itservice:asset_detail", args=[self.own.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Historical repair")
        self.assertNotContains(response, "为此设备报修")
        response = self.client.post(
            reverse("helpdesk:submit"), self.data(asset=self.own.pk)
        )
        self.assertIn("asset", response.context["form"].errors)

    def test_cross_queue_assigned_staff_sees_linked_asset_but_not_other_inventory(self):
        from unittest.mock import patch

        from helpdesk import settings as helpdesk_settings

        ticket = Ticket.objects.create(
            title="Cross queue",
            queue=self.queue,
            asset=self.own,
            submitter=self.owner,
            assigned_to=self.staff,
        )
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            self.client.force_login(self.staff)
            response = self.client.get(
                reverse("helpdesk:itservice:asset_detail", args=[self.own.pk])
            )
            self.assertContains(response, ticket.title)
            self.assertEqual(
                self.client.get(
                    reverse("helpdesk:itservice:asset_detail", args=[self.foreign.pk])
                ).status_code,
                404,
            )

    def test_api_supports_controlled_requester_and_asset(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            "/api/tickets/",
            {
                "title": "API on behalf",
                "priority": 3,
                "description": "Issue",
                "queue": self.queue.pk,
                "submitter_email": self.owner.email,
                "requester": self.owner.pk,
                "asset": self.own.pk,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.submitter_id, self.owner.pk)
        self.assertEqual(ticket.created_by_id, self.staff.pk)
        self.assertEqual(ticket.asset_id, self.own.pk)

    def test_api_rejects_foreign_asset_and_changing_requester(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            "/api/tickets/",
            {
                "title": "Bad API",
                "priority": 3,
                "description": "Issue",
                "queue": self.queue.pk,
                "requester": self.owner.pk,
                "asset": self.foreign.pk,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("asset", response.json())
        ticket = Ticket.objects.create(
            title="Existing", queue=self.queue, submitter=self.owner, asset=self.own
        )
        response = self.client.patch(
            f"/api/tickets/{ticket.pk}/",
            {"requester": self.other.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.patch(
            f"/api/tickets/{ticket.pk}/",
            {"asset": self.foreign.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        ticket.refresh_from_db()
        self.assertEqual(ticket.submitter_id, self.owner.pk)
        self.assertEqual(ticket.asset_id, self.own.pk)
