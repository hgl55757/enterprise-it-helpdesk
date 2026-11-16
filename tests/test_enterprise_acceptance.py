"""企业报修完整网页流程验收；仅运行在Django临时测试数据库。"""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from helpdesk.models import Queue, Ticket
from itservice.models import Asset, Department, EmployeeProfile


@override_settings(HELPDESK_VIEW_A_TICKET_PUBLIC=True)
class EnterpriseAcceptanceTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        users = get_user_model()
        self.employee = users.objects.create_user(
            username="employee", email="employee@example.com"
        )
        self.peer = users.objects.create_user(username="peer", email="peer@example.com")
        self.worker = users.objects.create_user(username="engineer", is_staff=True)
        self.department = Department.objects.create(code="FIN", name="财务部")
        self.next_department = Department.objects.create(code="HR", name="人事部")
        self.profile = EmployeeProfile.objects.create(
            user=self.employee, department=self.department
        )
        EmployeeProfile.objects.create(user=self.peer, department=self.department)
        self.asset = Asset.objects.create(
            asset_code="FIN-PC-001",
            name="财务电脑",
            department=self.department,
            assigned_to=self.employee,
            status=Asset.Status.IN_USE,
        )
        self.shared = Asset.objects.create(
            asset_code="FIN-PRINTER-001",
            name="财务打印机",
            department=self.department,
            usage_type=Asset.UsageType.SHARED,
        )
        self.queue = Queue.objects.create(
            title="IT支持", slug="it-acceptance", allow_public_submission=True
        )

    def submit(self, *, creator, asset, title):
        self.client.force_login(creator)
        data = {
            "title": title,
            "body": "设备反复故障，影响工作",
            "queue": self.queue.pk,
            "priority": 3,
            "submitter_email": self.employee.email,
            "asset": asset.pk,
        }
        if creator != self.employee:
            data["requester"] = self.employee.pk
        response = self.client.post(reverse("helpdesk:submit"), data)
        self.assertEqual(
            response.status_code,
            302,
            response.context["form"].errors
            if response.status_code != 302 and response.context
            else "",
        )
        ticket = Ticket.objects.get(title=title)
        self.assertEqual(
            (
                ticket.submitter_id,
                ticket.created_by_id,
                ticket.requester_department_id,
                ticket.asset_id,
            ),
            (self.employee.pk, creator.pk, self.department.pk, asset.pk),
        )
        return ticket

    def detail(self, ticket):
        return reverse("helpdesk:public_view") + f"?ticket={ticket.pk}"

    def staff_update(self, ticket, *, comment, status, public=False):
        self.client.force_login(self.worker)
        response = self.client.post(
            reverse("helpdesk:update", args=[ticket.pk]),
            {
                "title": ticket.title,
                "queue": self.queue.pk,
                "priority": ticket.priority,
                "comment": comment,
                "new_status": status,
                **({"public": "1"} if public else {}),
            },
        )
        self.assertEqual(
            response.status_code,
            302,
            response.context["form"].errors
            if response.status_code != 302 and response.context
            else "",
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, status)

    def complete_lifecycle(self, *, creator):
        ticket = self.submit(
            creator=creator, asset=self.asset, title=f"{creator.username}-完整报修"
        )
        origin = (
            ticket.submitter_id,
            ticket.created_by_id,
            ticket.requester_department_id,
            ticket.asset_id,
        )
        self.client.force_login(self.worker)
        self.assertEqual(
            self.client.post(
                reverse("helpdesk:take", args=[ticket.pk]), {"expected_owner": 0}
            ).status_code,
            302,
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to_id, self.worker.pk)
        self.staff_update(
            ticket, comment="INTERNAL-DIAGNOSIS-SECRET", status=Ticket.OPEN_STATUS
        )
        self.staff_update(
            ticket,
            comment="已更换电源并通过开机测试",
            status=Ticket.RESOLVED_STATUS,
            public=True,
        )
        self.assertEqual(ticket.resolution, "已更换电源并通过开机测试")
        self.client.force_login(self.employee)
        response = self.client.get(self.detail(ticket))
        self.assertContains(response, "已更换电源并通过开机测试")
        self.assertNotContains(response, "INTERNAL-DIAGNOSIS-SECRET")
        self.assertEqual(
            self.client.post(
                reverse("helpdesk:public_close", args=[ticket.pk])
            ).status_code,
            302,
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Ticket.CLOSED_STATUS)
        self.assertEqual(
            self.client.post(
                reverse("helpdesk:submitter_reopen", args=[ticket.pk]),
                {"reason": "重启后故障复发", "expected_status": Ticket.CLOSED_STATUS},
            ).status_code,
            302,
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Ticket.REOPENED_STATUS)
        self.assertEqual(ticket.resolution, "已更换电源并通过开机测试")
        self.assertEqual(ticket.assigned_to_id, self.worker.pk)
        self.staff_update(
            ticket,
            comment="更换主板后连续测试正常",
            status=Ticket.RESOLVED_STATUS,
            public=True,
        )
        self.assertEqual(ticket.resolution, "更换主板后连续测试正常")
        self.assertEqual(
            (
                ticket.submitter_id,
                ticket.created_by_id,
                ticket.requester_department_id,
                ticket.asset_id,
            ),
            origin,
        )
        self.assertEqual(
            list(
                ticket.followup_set.exclude(new_status=None)
                .order_by("id")
                .values_list("new_status", flat=True)
            ),
            [
                Ticket.RESOLVED_STATUS,
                Ticket.CLOSED_STATUS,
                Ticket.REOPENED_STATUS,
                Ticket.RESOLVED_STATUS,
            ],
        )
        self.client.force_login(self.employee)
        response = self.client.get(
            reverse("helpdesk:itservice:asset_detail", args=[self.asset.pk])
        )
        self.assertContains(response, ticket.title)
        self.assertNotContains(response, "INTERNAL-DIAGNOSIS-SECRET")
        response = self.client.get(self.detail(ticket))
        self.assertContains(response, "更换主板后连续测试正常")
        self.assertNotContains(response, "INTERNAL-DIAGNOSIS-SECRET")
        self.client.force_login(self.peer)
        self.assertEqual(
            self.client.get(
                reverse("helpdesk:itservice:asset_detail", args=[self.asset.pk])
            ).status_code,
            404,
        )
        # 即使同部门，也不能从账号入口读取他人的工单。
        response = self.client.get(self.detail(ticket))
        self.assertNotContains(response, ticket.title, status_code=response.status_code)

    def test_employee_self_service_full_lifecycle(self):
        self.complete_lifecycle(creator=self.employee)

    def test_staff_on_behalf_full_lifecycle_preserves_actual_requester(self):
        self.complete_lifecycle(creator=self.worker)

    def test_department_move_preserves_old_ticket_and_limits_new_shared_reports(self):
        ticket = self.submit(
            creator=self.worker, asset=self.shared, title="旧部门打印机故障"
        )
        self.profile.department = self.next_department
        self.profile.save()
        self.client.force_login(self.employee)
        response = self.client.get(
            reverse("helpdesk:itservice:asset_detail", args=[self.shared.pk])
        )
        self.assertContains(response, ticket.title)
        self.assertFalse(response.context["can_report"])
        response = self.client.get(reverse("helpdesk:itservice:asset_options"))
        self.assertNotIn(
            self.shared.pk, {row["id"] for row in response.json()["assets"]}
        )
        self.assertIn(self.asset.pk, {row["id"] for row in response.json()["assets"]})
        response = self.client.post(
            reverse("helpdesk:submit"),
            {
                "title": "越界新报修",
                "body": "已调岗",
                "queue": self.queue.pk,
                "priority": 3,
                "submitter_email": self.employee.email,
                "asset": self.shared.pk,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("asset", response.context["form"].errors)
        ticket.refresh_from_db()
        self.assertEqual(ticket.requester_department_id, self.department.pk)
        self.assertEqual(ticket.created_by_id, self.worker.pk)
        self.assertEqual(Ticket.objects.count(), 1)
