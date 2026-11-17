"""设备历史的全量工作人员、按队列工作人员和普通员工权限回归。"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue, Ticket
from itservice.models import Asset, Department, EmployeeProfile
from itservice.views import visible_tickets


class DeviceVisibilityRegressionTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.employee = User.objects.create_user(
            username="employee", email="employee@example.com"
        )
        self.colleague = User.objects.create_user(
            username="colleague", email="colleague@example.com"
        )
        self.worker = User.objects.create_user(
            username="worker", is_staff=True, email="worker@example.com"
        )
        self.admin = User.objects.create_superuser(
            username="admin", email="admin@example.com", password="test"
        )
        self.department = Department.objects.create(code="FIN", name="Finance")
        for user in (self.employee, self.colleague, self.worker):
            EmployeeProfile.objects.create(user=user, department=self.department)
        self.shared = Asset.objects.create(
            asset_code="PUBLIC",
            name="Shared printer",
            department=self.department,
            usage_type=Asset.UsageType.SHARED,
        )
        self.own = Asset.objects.create(
            asset_code="OWN",
            name="Own laptop",
            department=self.department,
            assigned_to=self.employee,
            status=Asset.Status.IN_USE,
        )
        self.colleague_asset = Asset.objects.create(
            asset_code="COLLEAGUE",
            name="Colleague laptop",
            department=self.department,
            assigned_to=self.colleague,
            status=Asset.Status.IN_USE,
        )
        self.queue = Queue.objects.create(
            title="Support", slug="device-vis", allow_public_submission=True
        )
        self.foreign_queue = Queue.objects.create(
            title="Restricted", slug="device-vis-foreign"
        )

    def ticket(self, title, submitter, **kwargs):
        return Ticket.objects.create(
            title=title,
            queue=kwargs.pop("queue", self.queue),
            submitter=submitter,
            asset=self.shared,
            **kwargs,
        )

    def detail(self, user):
        self.client.force_login(user)
        return self.client.get(
            reverse("helpdesk:itservice:asset_detail", args=[self.shared.pk])
        )

    def assert_rows(self, response, tickets):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {ticket.pk for ticket, _url in response.context["ticket_rows"]},
            {ticket.pk for ticket in tickets},
        )

    def test_full_access_staff_sees_other_first_and_own_later_history(self):
        first = self.ticket("Employee first", self.employee)
        later = self.ticket("Worker later", self.worker)
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", False
        ):
            self.assert_rows(self.detail(self.worker), [first, later])

    def test_full_access_staff_sees_others_history_even_without_self_submitted_ticket(
        self,
    ):
        first = self.ticket("Employee first", self.employee)
        reported = self.ticket("On behalf", self.employee, created_by=self.worker)
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", False
        ):
            self.assert_rows(self.detail(self.worker), [first, reported])

    def test_superuser_sees_all_asset_history(self):
        first = self.ticket("Employee first", self.employee)
        second = self.ticket("Other queue", self.colleague, queue=self.foreign_queue)
        self.assert_rows(self.detail(self.admin), [first, second])

    def test_restricted_staff_combines_authorized_assigned_and_own_without_foreign(
        self,
    ):
        permitted = self.ticket("Allowed queue", self.employee)
        assigned = self.ticket(
            "Assigned only",
            self.colleague,
            queue=self.foreign_queue,
            assigned_to=self.worker,
        )
        own = self.ticket("Own submitted", self.worker, queue=self.foreign_queue)
        foreign = self.ticket("Forbidden", self.colleague, queue=self.foreign_queue)
        self.worker.user_permissions.add(
            Permission.objects.get(codename=self.queue.permission_name[9:])
        )
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", True
        ):
            self.assert_rows(self.detail(self.worker), [permitted, assigned, own])
            self.assertFalse(
                visible_tickets(self.worker).filter(pk=foreign.pk).exists()
            )

    def test_employee_sees_own_later_record_but_not_first_other_record(self):
        first = self.ticket("Colleague first", self.colleague)
        own = self.ticket("Employee later", self.employee)
        response = self.detail(self.employee)
        self.assert_rows(response, [own])
        self.assertNotContains(response, first.title)

    def test_employee_options_and_list_show_own_personal_and_shared_not_colleague_personal(
        self,
    ):
        self.client.force_login(self.employee)
        options = self.client.get(reverse("helpdesk:itservice:asset_options"))
        ids = {item["id"] for item in options.json()["assets"]}
        self.assertEqual(ids, {self.own.pk, self.shared.pk})
        response = self.client.get(reverse("helpdesk:itservice:asset_list"))
        self.assertEqual({asset.pk for asset in response.context["assets"]}, ids)
        data = {
            "title": "Cannot report colleague",
            "queue": self.queue.pk,
            "body": "Issue",
            "priority": 3,
            "submitter_email": self.employee.email,
            "asset": self.colleague_asset.pk,
        }
        response = self.client.post(reverse("helpdesk:submit"), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("asset", response.context["form"].errors)
        self.assertFalse(Ticket.objects.filter(title=data["title"]).exists())

    def test_staff_can_report_colleague_asset_only_with_actual_requester_selected(self):
        self.client.force_login(self.worker)
        own_options = self.client.get(reverse("helpdesk:itservice:asset_options"))
        self.assertNotIn(
            self.colleague_asset.pk,
            {item["id"] for item in own_options.json()["assets"]},
        )
        colleague_options = self.client.get(
            reverse("helpdesk:itservice:asset_options"),
            {"requester": self.colleague.pk},
        )
        self.assertIn(
            self.colleague_asset.pk,
            {item["id"] for item in colleague_options.json()["assets"]},
        )
        data = {
            "title": "On behalf personal device",
            "queue": self.queue.pk,
            "body": "Issue",
            "priority": 3,
            "submitter_email": self.colleague.email,
            "asset": self.colleague_asset.pk,
            "requester": self.colleague.pk,
        }
        response = self.client.post(reverse("helpdesk:submit"), data)
        self.assertEqual(response.status_code, 302)
        ticket = Ticket.objects.get(title=data["title"])
        self.assertEqual(ticket.submitter_id, self.colleague.pk)
        self.assertEqual(ticket.created_by_id, self.worker.pk)
        self.assertEqual(ticket.asset_id, self.colleague_asset.pk)

    def test_full_access_staff_list_includes_asset_from_others_authorized_ticket(self):
        Ticket.objects.create(
            title="Colleague personal repair",
            queue=self.queue,
            submitter=self.colleague,
            asset=self.colleague_asset,
        )
        self.client.force_login(self.worker)
        with patch.object(
            helpdesk_settings, "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION", False
        ):
            response = self.client.get(reverse("helpdesk:itservice:asset_list"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            self.colleague_asset.pk, {asset.pk for asset in response.context["assets"]}
        )
