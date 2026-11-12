from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test.client import Client
from django.urls import reverse
from django.utils import timezone

from helpdesk import settings
from helpdesk.models import (
    FollowUp,
    FollowUpAttachment,
    Queue,
    Ticket,
    TicketCC,
    TicketDependency,
)
from helpdesk.query import __Query__
from helpdesk.user import HelpdeskUser


class PerQueueStaffMembershipTestCase(TestCase):
    IDENTIFIERS = (1, 2)

    def setUp(self):
        """
        创建 user_1 与含两张工单的 queue_1、user_2 与含四张工单的 queue_2，以及可访问两队列的超级用户。
        """
        self.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = (
            settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
        )
        settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = True
        self.client = Client()
        User = get_user_model()

        self.superuser = User.objects.create(
            username="superuser",
            is_staff=True,
            is_superuser=True,
        )
        self.superuser.set_password("superuser")
        self.superuser.save()

        self.identifier_users = {}

        for identifier in self.IDENTIFIERS:
            queue = self.__dict__[f"queue_{identifier}"] = Queue.objects.create(
                title=f"Queue {identifier}",
                slug=f"q{identifier}",
            )

            user = self.__dict__[f"user_{identifier}"] = User.objects.create(
                username=f"User_{identifier}",
                is_staff=True,
                email=f"foo{identifier}@example.com",
            )
            user.set_password(str(identifier))
            user.save()
            self.identifier_users[identifier] = user

            # 查找权限前应去掉 helpdesk. 前缀。
            p = Permission.objects.get(codename=queue.permission_name[9:])
            user.user_permissions.add(p)

            for ticket_number in range(1, identifier + 1):
                Ticket.objects.create(
                    title=f"Unassigned Ticket {ticket_number} in Queue {identifier}",
                    queue=queue,
                )
                Ticket.objects.create(
                    title=f"Ticket {ticket_number} in Queue {identifier} Assigned to User_{identifier}",
                    queue=queue,
                    assigned_to=user,
                )

    def tearDown(self):
        """
        恢复 HELPDESK_ENABLE_PER_QUEUE_STAFF_MEMBERSHIP 原值。
        """
        settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = (
            self.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
        )

    def test_public_submission_queue_does_not_expose_unassigned_tickets(self):
        """
        允许公开提交不应授予工作人员访问队列内工单的权限。
        """
        public_queue = Queue.objects.create(
            title="Confidential Public Queue",
            slug="confidential-public",
            allow_public_submission=True,
        )
        secret_ticket = Ticket.objects.create(
            title="Confidential ticket",
            queue=public_queue,
        )

        self.assertFalse(
            HelpdeskUser(self.user_1).can_access_queue(public_queue),
            "User_1 must not have staff access to the public-submission queue",
        )

        self.client.login(username="User_1", password="1")

        response = self.client.get(reverse("helpdesk:dashboard"))

        self.assertEqual(response.status_code, 200)

        visible_ticket_ids = [
            ticket.id for ticket in response.context["unassigned_tickets"]
        ]

        self.assertNotIn(secret_ticket.id, visible_ticket_ids)

        self.assertEqual(
            response.context["basic_ticket_stats"]["open_ticket_stats"][0][1],
            2,
            "Dashboard statistics must exclude unauthorized public-queue tickets",
        )

    def test_dashboard_ticket_counts(self):
        """
        普通用户仪表盘仅显示各自队列：user_1 两张工单，user_2 四张；超级用户显示全部队列和工单。
        """

        # 受限的普通工作人员账号。
        for identifier in self.IDENTIFIERS:
            self.client.login(username=f"User_{identifier}", password=str(identifier))
            response = self.client.get(reverse("helpdesk:dashboard"))
            self.assertEqual(
                len(response.context["unassigned_tickets"]),
                identifier,
                "Unassigned tickets were not properly limited by queue membership",
            )
            self.assertEqual(
                response.context["basic_ticket_stats"]["open_ticket_stats"][0][1],
                identifier * 2,
                "Basic ticket stats were not properly limited by queue membership",
            )

        # 超级用户。
        self.client.login(username="superuser", password="superuser")
        response = self.client.get(reverse("helpdesk:dashboard"))
        self.assertEqual(
            len(response.context["unassigned_tickets"]),
            3,
            "Unassigned tickets were limited by queue membership for a superuser",
        )
        self.assertEqual(
            response.context["basic_ticket_stats"]["open_ticket_stats"][0][1]
            + response.context["basic_ticket_stats"]["open_ticket_stats"][1][1],
            6,
            "Basic ticket stats were limited by queue membership for a superuser",
        )

    def test_report_ticket_counts(self):
        """
        普通用户报表仅显示各自队列和工单，超级用户显示全部。
        """

        # 受限的普通工作人员账号。
        for identifier in self.IDENTIFIERS:
            self.client.login(username=f"User_{identifier}", password=str(identifier))
            response = self.client.get(reverse("helpdesk:report_index"))
            self.assertEqual(
                len(response.context["dash_tickets"]),
                1,
                "The queues in dash_tickets were not properly limited by queue membership",
            )
            self.assertEqual(
                response.context["dash_tickets"][0]["open"],
                identifier * 2,
                "The tickets in dash_tickets were not properly limited by queue membership",
            )
            self.assertEqual(
                response.context["basic_ticket_stats"]["open_ticket_stats"][0][1],
                identifier * 2,
                "Basic ticket stats were not properly limited by queue membership",
            )

        # 超级用户。
        self.client.login(username="superuser", password="superuser")
        response = self.client.get(reverse("helpdesk:report_index"))
        self.assertEqual(
            len(response.context["dash_tickets"]),
            2,
            "The queues in dash_tickets were limited by queue membership for a superuser",
        )
        self.assertEqual(
            response.context["dash_tickets"][0]["open"]
            + response.context["dash_tickets"][1]["open"],
            6,
            "The tickets in dash_tickets were limited by queue membership for a superuser",
        )
        self.assertEqual(
            response.context["basic_ticket_stats"]["open_ticket_stats"][0][1]
            + response.context["basic_ticket_stats"]["open_ticket_stats"][1][1],
            6,
            "Basic ticket stats were limited by queue membership for a superuser",
        )

    def test_ticket_list_per_queue_user_restrictions(self):
        """
        超级用户可列出全部工单，user_1 仅列出两张，user_2 仅列出四张。
        """
        # 受限的普通工作人员账号。
        for identifier in self.IDENTIFIERS:
            self.client.login(username=f"User_{identifier}", password=str(identifier))
            response = self.client.get(reverse("helpdesk:list"))
            tickets = __Query__(
                HelpdeskUser(self.identifier_users[identifier]),
                base64query=response.context["urlsafe_query"],
            ).get()
            self.assertEqual(
                len(tickets),
                identifier * 2,
                "Ticket list was not properly limited by queue membership",
            )
            self.assertEqual(
                len(response.context["queue_choices"]),
                1,
                "Queue choices were not properly limited by queue membership",
            )
            self.assertEqual(
                response.context["queue_choices"][0],
                Queue.objects.get(title=f"Queue {identifier}"),
                "Queue choices were not properly limited by queue membership",
            )

        # 超级用户。
        self.client.login(username="superuser", password="superuser")
        response = self.client.get(reverse("helpdesk:list"))
        tickets = __Query__(
            HelpdeskUser(self.superuser), base64query=response.context["urlsafe_query"]
        ).get()
        self.assertEqual(
            len(tickets),
            6,
            "Ticket list was limited by queue membership for a superuser",
        )

    def test_ticket_reports_per_queue_user_restrictions(self):
        """
        超级用户可为全部队列生成报表，user_1 仅可为队列一生成，user_2 仅可为队列二生成。
        """
        # 受限的普通工作人员账号。
        for identifier in self.IDENTIFIERS:
            self.client.login(username=f"User_{identifier}", password=str(identifier))
            response = self.client.get(
                reverse("helpdesk:run_report", kwargs={"report": "userqueue"})
            )
            # 数据仅应有两列：未分配和当前用户的工单数量。
            self.assertEqual(
                len(response.context["data"]),
                2,
                "Queues in report were not properly limited by queue membership",
            )
            # 每位用户看到的工单总数应为其 ID 的两倍。
            self.assertEqual(
                sum(
                    [sum(user_tickets[1:]) for user_tickets in response.context["data"]]
                ),
                identifier * 2,
                "Tickets in report were not properly limited by queue membership",
            )
            # 每位用户仅能选择一个队列。
            self.assertEqual(
                len(response.context["headings"]),
                2,
                "Queue choices were not properly limited by queue membership",
            )
            # 可选队列应为以该用户 ID 命名的队列。
            self.assertEqual(
                response.context["headings"][1],
                f"Queue {identifier}",
                "Queue choices were not properly limited by queue membership",
            )

        # 超级用户。
        self.client.login(username="superuser", password="superuser")
        response = self.client.get(
            reverse("helpdesk:run_report", kwargs={"report": "userqueue"})
        )
        # 超级用户应看到两个队列的统计，共三列：未分配、用户一、用户二。
        self.assertEqual(
            len(response.context["data"][0]),
            3,
            "Queues in report were improperly limited by queue membership for a superuser",
        )
        # 超级用户应看到合计三张工单。
        self.assertEqual(
            sum([sum(user_tickets[1:]) for user_tickets in response.context["data"]]),
            6,
            "Tickets in report were improperly limited by queue membership for a superuser",
        )
        self.assertEqual(
            len(response.context["headings"]),
            3,
            "Queue choices were improperly limited by queue membership for a superuser",
        )


class PerQueuePermissionSecurityTestCase(TestCase):
    """
    验证有修改或删除影响的端点实施队列权限检查：user_1 仅可访问 queue_1，不得访问 queue_2 的资源。
    """

    def setUp(self):
        self.original_setting = settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
        settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = True
        self.client = Client()
        User = get_user_model()

        self.queue_1 = Queue.objects.create(title="Queue 1", slug="q1")
        self.queue_2 = Queue.objects.create(title="Queue 2", slug="q2")

        self.user_1 = User.objects.create(
            username="user_1", is_staff=True, email="u1@example.com"
        )
        self.user_1.set_password("pass")
        self.user_1.save()
        p1 = Permission.objects.get(codename=self.queue_1.permission_name[9:])
        self.user_1.user_permissions.add(p1)

        self.ticket_1 = Ticket.objects.create(title="Ticket in Q1", queue=self.queue_1)
        self.ticket_2 = Ticket.objects.create(title="Ticket in Q2", queue=self.queue_2)
        self.ticket_2b = Ticket.objects.create(
            title="Ticket 2b in Q2", queue=self.queue_2
        )

        followup_2 = FollowUp.objects.create(
            ticket=self.ticket_2, title="FU", date=timezone.now()
        )
        self.attachment_2 = FollowUpAttachment.objects.create(
            followup=followup_2,
            file=SimpleUploadedFile(
                "secret.txt", b"content", content_type="text/plain"
            ),
        )

        self.cc_2 = TicketCC.objects.create(
            ticket=self.ticket_2, email="cc@example.com"
        )

        self.dep_2 = TicketDependency.objects.create(
            ticket=self.ticket_2, depends_on=self.ticket_1
        )

    def tearDown(self):
        settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = self.original_setting

    def _login_user_1(self):
        self.client.login(username="user_1", password="pass")

    def test_attachment_del_idor_blocked(self):
        """
        user_1 不得将可访问的 ticket_1 ID 与 queue_2 的附件 ID 配对以删除外部附件。
        """
        self._login_user_1()
        url = reverse(
            "helpdesk:attachment_del",
            kwargs={
                "ticket_id": self.ticket_1.id,
                "attachment_id": self.attachment_2.id,
            },
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 404)
        self.assertTrue(
            FollowUpAttachment.objects.filter(id=self.attachment_2.id).exists()
        )

    def test_ticket_cc_del_blocked(self):
        """
        user_1 不得删除 queue_2 工单的抄送记录。
        """
        self._login_user_1()
        url = reverse(
            "helpdesk:ticket_cc_del",
            kwargs={"ticket_id": self.ticket_2.id, "cc_id": self.cc_2.id},
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(TicketCC.objects.filter(id=self.cc_2.id).exists())

    def test_ticket_dependency_del_blocked(self):
        """
        user_1 不得删除 queue_2 工单的依赖关系。
        """
        self._login_user_1()
        url = reverse(
            "helpdesk:ticket_dependency_del",
            kwargs={"ticket_id": self.ticket_2.id, "dependency_id": self.dep_2.id},
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(TicketDependency.objects.filter(id=self.dep_2.id).exists())

    def test_ticket_resolves_del_blocked(self):
        """
        user_1 不得删除 queue_2 工单的被依赖关系。
        """
        self._login_user_1()
        url = reverse(
            "helpdesk:ticket_resolves_del",
            kwargs={"ticket_id": self.ticket_2.id, "dependency_id": self.dep_2.id},
        )
        response = self.client.post(url)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(TicketDependency.objects.filter(id=self.dep_2.id).exists())

    def test_merge_tickets_blocked_for_inaccessible_queue(self):
        """
        user_1 不得合并含 queue_2 工单的组合。断言合并未发生且未泄露标题，而不限定状态码；表单查询集限制后，外部 ID 可能在到达视图权限异常前就被校验拒绝，两种方式均有效。
        """
        self._login_user_1()
        url = (
            reverse("helpdesk:merge_tickets")
            + f"?tickets={self.ticket_2.id}&tickets={self.ticket_2b.id}"
        )
        response = self.client.post(url, {"chosen_ticket": self.ticket_2.id})
        self.assertIn(response.status_code, (200, 403))
        if response.status_code == 200:
            self.assertNotContains(response, self.ticket_2.title)
        self.ticket_2.refresh_from_db()
        self.ticket_2b.refresh_from_db()
        self.assertIsNone(self.ticket_2.merged_to_id)
        self.assertIsNone(self.ticket_2b.merged_to_id)

    def test_rss_queue_blocked_for_inaccessible_queue(self):
        """
        user_1 不得读取 queue_2 的 RSS。
        """
        self._login_user_1()
        url = reverse("helpdesk:rss_queue", kwargs={"queue_slug": self.queue_2.slug})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_view_ticket_redirects_with_error_for_inaccessible_queue(self):
        """
        user_1 查看 queue_2 工单时，应带错误提示跳回列表，而非直接显示空白 403 页面。
        """
        self._login_user_1()
        url = reverse("helpdesk:view", kwargs={"ticket_id": self.ticket_2.id})
        response = self.client.get(url, follow=True)
        self.assertRedirects(response, reverse("helpdesk:list"))
        stored_messages = list(response.context["messages"])
        self.assertEqual(len(stored_messages), 1)
        self.assertEqual(stored_messages[0].level, messages.ERROR)
        # 只显示 ID，避免字符串化工单时泄露刚被拒绝访问的标题。
        self.assertEqual(
            str(stored_messages[0]),
            f"You don't have permission to view ticket {self.ticket_2.id}.",
        )
        self.assertNotIn(self.ticket_2.title, str(stored_messages[0]))

    def test_view_ticket_allowed_for_accessible_queue(self):
        """
        仅拒绝访问时重定向；用户仍可查看自己队列的工单。
        """
        self._login_user_1()
        url = reverse("helpdesk:view", kwargs={"ticket_id": self.ticket_1.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["ticket"].id, self.ticket_1.id)
        self.assertEqual(len(list(response.context["messages"])), 0)


class PerQueueApiAuthorizationTestCase(TestCase):
    """
    REST API 应与工作人员界面遵守相同队列边界。GHSA-g9r9-54m2-m6g5 与问题 #1335 曾指出 API 未检查 can_access_queue()，PR #1338 只修复用户、RSS 和工作人员视图，API 漏洞持续存在。将测试与界面权限测试放在一起，防止再次遗漏。对外部对象返回 404 而非 403 可以接受，既拒绝访问又不证实其存在。
    """

    def setUp(self):
        self.original_setting = settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
        settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = True
        User = get_user_model()

        self.queue_a = Queue.objects.create(title="Queue A", slug="qa")
        self.queue_b = Queue.objects.create(title="Queue B", slug="qb")

        self.staff = User.objects.create(
            username="restricted_staff", is_staff=True, email="staff@example.com"
        )
        self.staff.set_password("pass")
        self.staff.save()
        self.staff.user_permissions.add(
            Permission.objects.get(codename=self.queue_a.permission_name[9:])
        )

        self.superuser = User.objects.create(
            username="root", is_staff=True, is_superuser=True, email="r@example.com"
        )
        self.superuser.set_password("pass")
        self.superuser.save()

        self.ticket_a = Ticket.objects.create(title="Ticket in A", queue=self.queue_a)
        self.ticket_b = Ticket.objects.create(
            title="Ticket in B", queue=self.queue_b, description="CONFIDENTIAL"
        )

        self.followup_b = FollowUp.objects.create(
            ticket=self.ticket_b,
            title="Internal note",
            comment="not for you",
            public=False,
            date=timezone.now(),
        )
        self.attachment_b = FollowUpAttachment.objects.create(
            followup=self.followup_b,
            file=SimpleUploadedFile("secret.txt", b"secret", content_type="text/plain"),
            filename="secret.txt",
        )

    def tearDown(self):
        settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = self.original_setting

    def login_staff(self):
        self.client.login(username="restricted_staff", password="pass")

    # 读取操作。

    def test_ticket_list_only_shows_permitted_queues(self):
        self.login_staff()
        response = self.client.get("/api/tickets/")
        self.assertEqual(response.status_code, 200)
        ids = [t["id"] for t in response.json()["results"]]
        self.assertIn(self.ticket_a.id, ids)
        self.assertNotIn(self.ticket_b.id, ids)

    def test_foreign_ticket_cannot_be_retrieved(self):
        self.login_staff()
        response = self.client.get(f"/api/tickets/{self.ticket_b.id}/")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"CONFIDENTIAL", response.content)

    def test_foreign_internal_followup_cannot_be_retrieved(self):
        self.login_staff()
        response = self.client.get(f"/api/followups/{self.followup_b.id}/")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"not for you", response.content)

    def test_foreign_attachment_cannot_be_retrieved(self):
        self.login_staff()
        response = self.client.get(
            f"/api/followups-attachments/{self.attachment_b.id}/"
        )
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"secret.txt", response.content)

    # 写入操作。

    def test_foreign_ticket_cannot_be_modified(self):
        self.login_staff()
        response = self.client.patch(
            f"/api/tickets/{self.ticket_b.id}/",
            {"title": "hijacked"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)
        self.ticket_b.refresh_from_db()
        self.assertEqual(self.ticket_b.title, "Ticket in B")

    def test_followup_cannot_be_created_against_a_foreign_ticket(self):
        self.login_staff()
        response = self.client.post(
            "/api/followups/",
            {"ticket": self.ticket_b.id, "title": "intrusion", "comment": "x"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("ticket", response.json())
        self.assertFalse(
            FollowUp.objects.filter(ticket=self.ticket_b, title="intrusion").exists()
        )

    def test_ticket_creation_in_a_foreign_queue_is_rejected_by_the_serializer(self):
        """
        创建原本已由 TicketForm 的队列选项限制拒绝，此处作为对照。序列化器现在也直接限制关联，避免 API 权限依赖偶然复用的表单。
        """
        self.login_staff()
        response = self.client.post(
            "/api/tickets/",
            {
                "queue": self.queue_b.id,
                "title": "planted",
                "description": "x",
                "submitter_email": "a@example.com",
                "priority": 3,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("queue", response.json())
        self.assertFalse(Ticket.objects.filter(title="planted").exists())

    def test_ticket_cannot_be_merged_into_a_foreign_ticket(self):
        """
        merged_to 也是 Ticket 关联，仅限制 queue 不够；否则仍可向不可访问队列写入工单引用并确认其存在。
        """
        self.login_staff()
        response = self.client.patch(
            f"/api/tickets/{self.ticket_a.id}/",
            {"merged_to": self.ticket_b.id},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("merged_to", response.json())
        self.ticket_a.refresh_from_db()
        self.assertIsNone(self.ticket_a.merged_to_id)

    # 允许访问的正向对照。

    def test_permitted_queue_is_still_reachable(self):
        self.login_staff()
        self.assertEqual(
            self.client.get(f"/api/tickets/{self.ticket_a.id}/").status_code, 200
        )

    def test_followup_can_be_created_on_a_permitted_ticket(self):
        self.login_staff()
        response = self.client.post(
            "/api/followups/",
            {"ticket": self.ticket_a.id, "title": "legitimate", "comment": "x"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)

    def test_api_and_ui_agree_on_a_ticket_assigned_outside_the_user_queues(self):
        """
        分配给当前用户的工单应可访问，不受所属队列影响，界面与 API 必须一致。过去 ticket_perm_check() 先检查队列，导致 can_access_ticket() 的分配分支无效；现在统一遵循同一规则。
        """
        self.ticket_b.assigned_to = self.staff
        self.ticket_b.save()
        self.login_staff()
        ui = self.client.get(
            reverse("helpdesk:view", kwargs={"ticket_id": self.ticket_b.id})
        )
        self.assertEqual(ui.status_code, 200)
        self.assertEqual(
            self.client.get(f"/api/tickets/{self.ticket_b.id}/").status_code, 200
        )

    def test_an_unassigned_ticket_outside_the_user_queues_is_still_refused(self):
        """
        上项测试的对照：访问资格来自分配关系，而不是不受控的范围扩大。
        """
        self.login_staff()
        ui = self.client.get(
            reverse("helpdesk:view", kwargs={"ticket_id": self.ticket_b.id}),
            follow=True,
        )
        self.assertRedirects(ui, reverse("helpdesk:list"))
        self.assertEqual(
            self.client.get(f"/api/tickets/{self.ticket_b.id}/").status_code, 404
        )

    def test_superuser_can_retrieve_the_followup_and_attachment(self):
        """
        使用无限制账号访问相同地址应返回 200，证明上方 404 来自权限判断，而非地址写错。
        """
        self.client.login(username="root", password="pass")
        self.assertEqual(
            self.client.get(f"/api/followups/{self.followup_b.id}/").status_code, 200
        )
        self.assertEqual(
            self.client.get(
                f"/api/followups-attachments/{self.attachment_b.id}/"
            ).status_code,
            200,
        )

    def test_ticket_can_be_merged_into_a_permitted_ticket(self):
        self.login_staff()
        other_a = Ticket.objects.create(title="Other in A", queue=self.queue_a)
        response = self.client.patch(
            f"/api/tickets/{self.ticket_a.id}/",
            {"merged_to": other_a.id},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_api_and_ui_agree_on_a_public_submission_queue(self):
        """
        get_queues() 包含允许公开提交的队列，can_access_queue() 则不会自动允许查看。工作人员界面与 API 必须遵循同一边界，因此同时断言两侧行为，而不只检查单个状态码。
        """
        public_queue = Queue.objects.create(
            title="Public", slug="pub", allow_public_submission=True
        )
        public_ticket = Ticket.objects.create(title="Public one", queue=public_queue)
        self.login_staff()
        ui = self.client.get(
            reverse("helpdesk:view", kwargs={"ticket_id": public_ticket.id}),
            follow=True,
        )
        self.assertRedirects(ui, reverse("helpdesk:list"))
        api = self.client.get(f"/api/tickets/{public_ticket.id}/")
        self.assertEqual(api.status_code, 404)

    def test_restricting_an_unknown_relation_raises(self):
        """
        字段重命名不得静默丢失关联限制，否则会无提示地移除权限检查。
        """
        from django.core.exceptions import ImproperlyConfigured

        from helpdesk.serializers import TicketSerializer
        from helpdesk.views.api import restrict_relation

        with self.assertRaises(ImproperlyConfigured):
            restrict_relation(TicketSerializer(), "queue_renamed", Queue.objects.none())
        with self.assertRaises(ImproperlyConfigured):
            restrict_relation(TicketSerializer(), "title", Queue.objects.none())

    def test_superuser_sees_every_queue(self):
        self.client.login(username="root", password="pass")
        response = self.client.get("/api/tickets/")
        ids = [t["id"] for t in response.json()["results"]]
        self.assertIn(self.ticket_a.id, ids)
        self.assertIn(self.ticket_b.id, ids)

    def test_nothing_changes_when_per_queue_permissions_are_disabled(self):
        """
        默认配置允许所有工作人员访问全部内容，修复不应意外收紧这一预期行为。
        """
        settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = False
        self.login_staff()
        response = self.client.get("/api/tickets/")
        ids = [t["id"] for t in response.json()["results"]]
        self.assertIn(self.ticket_a.id, ids)
        self.assertIn(self.ticket_b.id, ids)
