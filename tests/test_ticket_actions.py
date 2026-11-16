from typing import ClassVar

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test.client import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from helpdesk import settings as helpdesk_settings
from helpdesk.models import CustomField, Queue, Ticket
from helpdesk.templatetags.ticket_to_link import num_to_link
from helpdesk.user import HelpdeskUser

try:  # Python 3 分支。
    from urllib.parse import urlparse
except ImportError:  # Python 2 分支。
    from urlparse import urlparse


class TicketActionsTestCase(TestCase):
    fixtures: ClassVar[list] = ["emailtemplate.json"]

    def setUp(self):
        self.queue_public = Queue.objects.create(
            title="Queue 1",
            slug="q1",
            allow_public_submission=True,
            new_ticket_cc="new.public@example.com",
            updated_ticket_cc="update.public@example.com",
        )

        self.queue_private = Queue.objects.create(
            title="Queue 2",
            slug="q2",
            allow_public_submission=False,
            new_ticket_cc="new.private@example.com",
            updated_ticket_cc="update.private@example.com",
        )

        self.ticket_data = {
            "queue": self.queue_public,
            "title": "Test Ticket",
            "description": "Some Test Ticket",
        }

        self.client = Client()
        helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = False

    def loginUser(self, is_staff=True):
        """
        创建工作人员账号并登录。
        """
        User = get_user_model()
        self.user = User.objects.create(
            username="User_1",
            is_staff=is_staff,
        )
        self.user.set_password("pass")
        self.user.save()
        self.client.login(username="User_1", password="pass")

    def test_ticket_markdown(self):
        ticket_data = {
            "queue": self.queue_public,
            "title": "Test Ticket",
            "description": "*bold*",
        }

        ticket = Ticket.objects.create(**ticket_data)
        self.assertEqual(ticket.get_markdown(), "<p><em>bold</em></p>")

    def test_delete_ticket_staff(self):
        # 创建工作人员账号。
        self.loginUser()

        """Tests whether staff can delete tickets"""
        ticket = Ticket.objects.create(**self.ticket_data)
        ticket_id = ticket.id

        response = self.client.get(
            reverse("helpdesk:delete", kwargs={"ticket_id": ticket_id}), follow=True
        )
        self.assertContains(response, "Are you sure you want to delete this ticket")

        response = self.client.post(
            reverse("helpdesk:delete", kwargs={"ticket_id": ticket_id}), follow=True
        )
        first_redirect = response.redirect_chain[0]
        first_redirect_url = first_redirect[0]

        # 确认跳转到详情页，使用兼容 Django 1.9 的测试方式。
        # https://docs.djangoproject.com/en/1.9/releases/1.9/#http-redirects-no-longer-forced-to-absolute-uris
        urlparts = urlparse(first_redirect_url)
        self.assertEqual(urlparts.path, reverse("helpdesk:home"))

        # 验证工单已删除。
        with self.assertRaises(Ticket.DoesNotExist):
            Ticket.objects.get(pk=ticket_id)

    def test_update_ticket_staff(self):
        """
        验证工作人员可更新工单详情。
        """

        # 创建工作人员账号。
        self.loginUser()

        # 创建第二个用户。
        User = get_user_model()
        self.user2 = User.objects.create(
            username="User_2",
            is_staff=True,
        )

        initial_data = {
            "title": "Private ticket test",
            "queue": self.queue_public,
            "assigned_to": self.user,
            "status": Ticket.OPEN_STATUS,
        }

        # 创建工单。
        ticket = Ticket.objects.create(**initial_data)
        ticket_id = ticket.id

        default_post_data = {
            "title": ticket.title,
            "priority": ticket.priority,
            "queue": ticket.queue_id,
        }
        # 分配新的处理人。
        post_data = {
            "owner": self.user2.id,
            **default_post_data,
        }
        response = self.client.post(
            reverse("helpdesk:update", kwargs={"ticket_id": ticket_id}),
            post_data,
            follow=True,
        )
        self.assertContains(response, "Changed Owner from User_1 to User_2")

        # 在已设置处理人邮箱和提交人邮箱的情况下修改状态，触发邮件发送。
        ticket.assigned_to = self.user2
        ticket.submitter_email = "submitter@test.com"
        ticket.save()
        self.user2.email = "user2@test.com"
        self.user2.save()
        self.user.email = "user1@test.com"
        self.user.save()
        post_data = {
            "new_status": Ticket.CLOSED_STATUS,
            "public": True,
            **default_post_data,
        }

        # 对新分配且不同于当前登录者的处理人重复测试。
        ticket.assigned_to = self.user
        response = self.client.post(
            reverse("helpdesk:update", kwargs={"ticket_id": ticket_id}),
            post_data,
            follow=True,
        )
        self.assertContains(response, "Changed Status from Open to Closed")
        post_data = {
            "new_status": Ticket.OPEN_STATUS,
            "owner": self.user2.id,
            "public": True,
            **default_post_data,
        }
        response = self.client.post(
            reverse("helpdesk:update", kwargs={"ticket_id": ticket_id}),
            post_data,
            follow=True,
        )
        self.assertContains(response, "Changed Status from Open to Closed")

    def _assert_resolution_visibility(
        self, *, public, initial_status, initial_resolution, new_status
    ):
        """通过真实更新入口提交，再检查数据库与提交人页面。"""
        self.loginUser()
        ticket = Ticket.objects.create(
            **self.ticket_data,
            submitter_email="employee@example.com",
            status=initial_status,
            resolution=initial_resolution,
        )
        comment = (
            "Public solution from engineer"
            if public
            else "Private diagnostic detail for staff only"
        )
        post_data = {
            "title": ticket.title,
            "priority": ticket.priority,
            "queue": ticket.queue_id,
            "new_status": new_status,
            "comment": comment,
        }
        if public:
            post_data["public"] = "1"
        # 私有更新不提交 public，模拟浏览器未勾选复选框的行为。
        response = self.client.post(
            reverse("helpdesk:update", kwargs={"ticket_id": ticket.id}),
            post_data,
        )
        self.assertEqual(response.status_code, 302)

        # 重新查询数据库，避免只验证内存对象而遗漏实际保存结果。
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, new_status)
        self.assertEqual(ticket.followup_set.count(), 1)
        followup = ticket.followup_set.get()
        self.assertEqual(followup.comment, comment)
        self.assertEqual(followup.public, public)
        self.assertEqual(followup.new_status, new_status)
        expected_resolution = comment if public else initial_resolution
        self.assertEqual(ticket.resolution, expected_resolution)

        # 使用独立的未登录客户端和工单密钥，验证提交人端而非工作人员页面。
        public_response = Client().get(
            reverse("helpdesk:public_view"),
            {
                "ticket": ticket.ticket_for_url,
                "email": ticket.submitter_email,
                "key": ticket.secret_key,
            },
        )
        self.assertTemplateUsed(public_response, "helpdesk/public_view_ticket.html")
        if public:
            self.assertContains(public_response, comment)
        else:
            self.assertNotContains(public_response, comment)
            if initial_resolution:
                self.assertContains(public_response, initial_resolution)

    def test_private_resolve_does_not_publish_comment(self):
        """私有评论仍保存到处理记录，但不新增公开解决方案。"""
        self._assert_resolution_visibility(
            public=False,
            initial_status=Ticket.OPEN_STATUS,
            initial_resolution=None,
            new_status=Ticket.RESOLVED_STATUS,
        )

    def test_public_resolve_publishes_solution(self):
        """公开评论解决工单时，解决方案与公开处理记录正常显示。"""
        self._assert_resolution_visibility(
            public=True,
            initial_status=Ticket.OPEN_STATUS,
            initial_resolution=None,
            new_status=Ticket.RESOLVED_STATUS,
        )

    def test_private_resolve_preserves_existing_solution(self):
        """工单重新打开后，私有解决评论不能覆盖原有公开方案。"""
        self._assert_resolution_visibility(
            public=False,
            initial_status=Ticket.REOPENED_STATUS,
            initial_resolution="Existing public solution",
            new_status=Ticket.RESOLVED_STATUS,
        )

    def test_private_close_does_not_publish_comment(self):
        """直接关闭且原解决方案为 NULL 时，也不能发布私有评论。"""
        self._assert_resolution_visibility(
            public=False,
            initial_status=Ticket.OPEN_STATUS,
            initial_resolution=None,
            new_status=Ticket.CLOSED_STATUS,
        )

    def test_private_reopened_close_preserves_existing_solution(self):
        """重新打开后再私有关闭，不能覆盖已有公开方案。"""
        self._assert_resolution_visibility(
            public=False,
            initial_status=Ticket.REOPENED_STATUS,
            initial_resolution="Existing public solution",
            new_status=Ticket.CLOSED_STATUS,
        )

    def test_public_close_publishes_solution_when_missing(self):
        """原解决方案为 NULL 时，公开关闭仍能正常写入解决方案。"""
        self._assert_resolution_visibility(
            public=True,
            initial_status=Ticket.OPEN_STATUS,
            initial_resolution=None,
            new_status=Ticket.CLOSED_STATUS,
        )

    def test_can_access_ticket(self):
        """
        验证非工作人员但被分配工单的用户仍视为处理人。
        """

        # 创建非工作人员账号。
        self.loginUser(is_staff=False)

        # 创建第二个用户。
        User = get_user_model()
        self.user2 = User.objects.create(
            username="User_2",
            is_staff=False,
        )

        initial_data = {
            "title": "Private ticket test",
            "queue": self.queue_private,
            "assigned_to": self.user,
            "status": Ticket.OPEN_STATUS,
        }

        # 创建工单。
        helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = True
        ticket = Ticket.objects.create(**initial_data)
        self.assertEqual(HelpdeskUser(self.user).can_access_ticket(ticket), True)
        self.assertEqual(HelpdeskUser(self.user2).can_access_ticket(ticket), False)

    def test_num_to_link(self):
        """
        验证工单 ID 引用正确展开为链接。
        """

        # 创建工作人员账号。
        self.loginUser()

        initial_data = {
            "title": "Some private ticket",
            "queue": self.queue_public,
            "assigned_to": self.user,
            "status": Ticket.OPEN_STATUS,
        }

        # 创建工单。
        ticket = Ticket.objects.create(**initial_data)
        ticket_id = ticket.id

        # 生成链接文字。
        result = num_to_link(f"this is ticket#{ticket_id}")
        self.assertEqual(
            result,
            f"this is ticket <a href='/tickets/{ticket_id}/' class='ticket_link_status ticket_link_status_Open'>#{ticket_id}</a>",
        )

        result2 = num_to_link(f"whoa another ticket is here #{ticket_id} huh")
        self.assertEqual(
            result2,
            f"whoa another ticket is here  <a href='/tickets/{ticket_id}/' class='ticket_link_status ticket_link_status_Open'>#{ticket_id}</a> huh",
        )

    def test_create_ticket_getform(self):
        self.loginUser()
        response = self.client.get(reverse("helpdesk:submit"), follow=True)
        self.assertEqual(response.status_code, 200)

        # TODO：这里需要进一步检查。

    def test_merge_tickets(self):
        self.loginUser()

        # 创建两张工单。
        ticket_1 = Ticket.objects.create(
            queue=self.queue_public,
            title="Ticket 1",
            description="Description from ticket 1",
            submitter_email="user1@mail.com",
            status=Ticket.RESOLVED_STATUS,
            resolution="Awesome resolution for ticket 1",
        )
        ticket_1_follow_up = ticket_1.followup_set.create(title="Ticket 1 creation")
        ticket_1_cc = ticket_1.ticketcc_set.create(user=self.user)
        ticket_1_created = ticket_1.created
        due_date = timezone.now()
        ticket_2 = Ticket.objects.create(
            queue=self.queue_public,
            title="Ticket 2",
            description="Description from ticket 2",
            submitter_email="user2@mail.com",
            due_date=due_date,
            assigned_to=self.user,
        )
        ticket_2_follow_up = ticket_1.followup_set.create(title="Ticket 2 creation")
        ticket_2_cc = ticket_2.ticketcc_set.create(email="random@mail.com")

        # 创建自定义字段并为工单设置值。
        custom_field_1 = CustomField.objects.create(
            name="test",
            label="Test",
            data_type="varchar",
        )
        ticket_1_field_1 = "This is for the test field"
        ticket_1.ticketcustomfieldvalue_set.create(
            field=custom_field_1, value=ticket_1_field_1
        )
        ticket_2_field_1 = "Another test text"
        ticket_2.ticketcustomfieldvalue_set.create(
            field=custom_field_1, value=ticket_2_field_1
        )
        custom_field_2 = CustomField.objects.create(
            name="number",
            label="Number",
            data_type="integer",
        )
        ticket_2_field_2 = "444"
        ticket_2.ticketcustomfieldvalue_set.create(
            field=custom_field_2, value=ticket_2_field_2
        )

        # 确认正确跳转到合并中间页面。
        response = self.client.post(
            reverse("helpdesk:mass_update"),
            data={"ticket_id": [str(ticket_1.id), str(ticket_2.id)], "action": "merge"},
            follow=True,
        )
        redirect_url = "{}?tickets={}&tickets={}".format(
            reverse("helpdesk:merge_tickets"),
            ticket_1.id,
            ticket_2.id,
        )
        self.assertRedirects(response, redirect_url)
        self.assertContains(response, ticket_1.description)
        self.assertContains(response, ticket_1.resolution)
        self.assertContains(response, ticket_1.submitter_email)
        self.assertContains(response, ticket_1_field_1)
        self.assertContains(response, ticket_2.description)
        self.assertContains(response, ticket_2.submitter_email)
        self.assertContains(response, ticket_2_field_1)
        self.assertContains(response, ticket_2_field_2)

        # 确认合并正确完成。
        response = self.client.post(
            redirect_url,
            data={
                "chosen_ticket": str(ticket_1.id),
                "due_date": str(ticket_2.id),
                "status": str(ticket_1.id),
                "submitter_email": str(ticket_2.id),
                "description": str(ticket_2.id),
                "assigned_to": str(ticket_2.id),
                custom_field_1.name: str(ticket_1.id),
                custom_field_2.name: str(ticket_2.id),
            },
            follow=True,
        )
        self.assertRedirects(response, ticket_1.get_absolute_url())
        ticket_2.refresh_from_db()
        self.assertEqual(ticket_2.merged_to, ticket_1)
        self.assertEqual(ticket_2.followup_set.count(), 0)
        self.assertEqual(ticket_2.ticketcc_set.count(), 0)
        ticket_1.refresh_from_db()
        self.assertEqual(ticket_1.created, ticket_1_created)
        self.assertEqual(ticket_1.due_date, due_date)
        self.assertEqual(ticket_1.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(ticket_1.submitter_email, ticket_2.submitter_email)
        self.assertEqual(ticket_1.description, ticket_2.description)
        self.assertEqual(ticket_1.assigned_to, ticket_2.assigned_to)
        self.assertEqual(
            ticket_1.ticketcustomfieldvalue_set.get(field=custom_field_1).value,
            ticket_1_field_1,
        )
        self.assertEqual(
            ticket_1.ticketcustomfieldvalue_set.get(field=custom_field_2).value,
            ticket_2_field_2,
        )
        self.assertEqual(
            list(ticket_1.followup_set.all()), [ticket_1_follow_up, ticket_2_follow_up]
        )
        self.assertEqual(list(ticket_1.ticketcc_set.all()), [ticket_1_cc, ticket_2_cc])

    def test_update_ticket_queue(self):
        """
        验证用户可在回复区域修改所属队列。
        """

        # 用户登录。
        self.loginUser()

        # 创建工单。
        initial_data = {
            "title": "Queue change ticket test",
            "queue": self.queue_public,
            "assigned_to": self.user,
            "status": Ticket.OPEN_STATUS,
        }
        ticket = Ticket.objects.create(**initial_data)
        ticket_id = ticket.id

        # 初始队列。
        self.assertEqual(ticket.queue, self.queue_public)

        # 通过 POST 提交首条处理记录，并指定新队列。
        new_queue = Queue.objects.create(
            title="New Queue",
            slug="newqueue",
        )
        comment_string = "first follow-up in new queue"
        post_data = {
            "title": ticket.title,
            "priority": ticket.priority,
            "comment": comment_string,
            "queue": str(new_queue.id),
            "queue_change_reason": "Specialist queue required",
        }
        self.client.post(
            reverse("helpdesk:update", kwargs={"ticket_id": ticket_id}), post_data
        )

        # 队列已正确修改。
        ticket.refresh_from_db()
        self.assertEqual(ticket.queue, new_queue)

        # 工单变更记录已保存。
        audit = ticket.followup_set.get(title="工单转队列")
        latest_ticketchange = audit.ticketchange_set.get(field=_("Queue"))
        self.assertEqual(int(latest_ticketchange.old_value), self.queue_public.id)
        self.assertEqual(int(latest_ticketchange.new_value), new_queue.id)
        self.assertFalse(audit.public)
        self.assertEqual(audit.comment, "Specialist queue required")
        self.assertTrue(ticket.followup_set.filter(comment=comment_string).exists())

    def test_update_ticket_with_custom_fields(self):
        """
        含自定义字段的工单应同时正确更新普通字段与自定义字段。
        """

        # 用户登录。
        self.loginUser()

        # 创建工单。
        initial_data = {
            "title": "Queue change ticket test",
            "queue": self.queue_public,
            "assigned_to": self.user,
            "status": Ticket.OPEN_STATUS,
        }
        ticket = Ticket.objects.create(**initial_data)
        ticket_id = ticket.id
        # 创建自定义字段并为工单设置值。
        custom_field_1 = CustomField.objects.create(
            name="my_custom_field",
            label="My Custom Field",
            data_type="varchar",
            required=True,
        )
        custom_field_1_value = "This is my custom field value"

        comment_string = "FollowUp.comment field string"
        post_data = {
            "title": ticket.title,
            "priority": ticket.priority,
            "comment": comment_string,
            "queue": str(self.queue_public.id),
            "custom_" + custom_field_1.name: custom_field_1_value,
        }
        self.client.post(
            reverse("helpdesk:update", kwargs={"ticket_id": ticket_id}), post_data
        )

        # 队列已正确修改。
        ticket.refresh_from_db()
        self.assertEqual(ticket.queue_id, self.queue_public.id)

        # 工单变更记录已保存。
        latest_fup = ticket.followup_set.latest("date")
        self.assertEqual(latest_fup.comment, comment_string)
        self.assertEqual(
            ticket.ticketcustomfieldvalue_set.get(field=custom_field_1).value,
            custom_field_1_value,
        )
