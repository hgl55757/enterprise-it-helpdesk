from http import HTTPStatus

from django.test import TestCase
from django.urls import resolve, reverse

from helpdesk.models import Queue, Ticket

from .helpers import get_staff_user


class RunReportViewTests(TestCase):
    """
    测试能够渲染不同报表类型的报表执行视图。
    """

    @classmethod
    def setUpTestData(cls):
        cls.template = "helpdesk/report_output.html"
        cls.user = get_staff_user()
        cls.url = reverse("helpdesk:run_report", args=["userpriority"])
        cls.queue = Queue.objects.create(title="Accounts", slug="accounts")
        cls.open_ticket = Ticket.objects.create(
            title="Account locked",
            status=Ticket.OPEN_STATUS,
            queue=cls.queue,
        )

    def test_url_resolves_correct_view(self):
        match = resolve(self.url)
        self.assertEqual(match.url_name, "run_report")

    def test_anonymous_user_cannot_access(self):
        # 执行操作。
        r = self.client.get(self.url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.FOUND)
        self.assertRedirects(r, reverse("helpdesk:login") + f"?next={self.url}")

    def test_report_generation_works(self):
        # 操作：支持人员 Alice 登录。
        self.client.force_login(self.user)

        r = self.client.get(self.url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)
        self.assertContains(r, "Reports")
        self.assertNotContains(r, "Hi I shouldn't be on this page")
