from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from helpdesk.models import CustomField, Queue, Ticket

User = get_user_model()


class UpdateTicketViewTests(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(title="Test Queue", slug="test")
        self.user = User.objects.create_user(
            username="testuser", password="pass123", is_staff=True
        )

        # 创建示例工单。
        self.ticket = Ticket.objects.create(
            title="Sample ticket", queue=self.queue, submitter_email="test@example.com"
        )

    def test_redirect_after_login_does_not_crash(self):
        """
        匿名用户尝试更新工单时应跳转登录；登录后再次访问不得崩溃。
        """
        url = reverse("helpdesk:update", kwargs={"ticket_id": self.ticket.id})

        # 未登录时尝试访问更新页面。
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)  # 重定向到登录页。

        # 登录。
        self.client.login(username="testuser", password="pass123")

        # 再次访问，模拟登录后的重定向。
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sample ticket")


class UpdateTicketCustomFieldsTests(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(title="Test Queue", slug="test")
        self.user = User.objects.create_user(
            username="testuser",
            password="pass123",
            is_staff=True,
        )

        self.ticket = Ticket.objects.create(
            title="Sample ticket", queue=self.queue, submitter_email="test@example.com"
        )

        self.custom_field = CustomField.objects.create(
            name="extra_info",
            label="Extra Info",
            data_type="varchar",
            max_length=50,
            required=False,
        )

    def test_custom_field_persists_after_invalid_post(self):
        """
        表单校验出错后，自定义字段仍应显示。
        """

        url = reverse("helpdesk:update", kwargs={"ticket_id": self.ticket.id})

        self.client.login(username="testuser", password="pass123")

        response = self.client.get(url)
        self.assertContains(response, "Extra Info")

        response = self.client.post(
            url,
            {
                "queue": self.queue.id,
                # 缺少 title 字段。
                "body": "Test body",
                "priority": 3,
                # custom_ 前缀来自 CustomFieldMixin。
                "custom_extra_info": "My custom text",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "There are errors in the form")
        self.assertContains(response, "Extra Info")
        self.assertContains(response, "My custom text")
