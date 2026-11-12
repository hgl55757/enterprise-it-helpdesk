from http import HTTPStatus

from django.test import TestCase
from django.urls import resolve, reverse

from helpdesk.models import Queue, Ticket

from .helpers import get_staff_user


class ReportIndexViewTests(TestCase):
    """
    报表主页测试：显示基本 KPI 统计和生成报表的选项。
    """

    @classmethod
    def setUpTestData(cls):
        cls.template = "helpdesk/report_index.html"
        cls.url = reverse("helpdesk:report_index")
        cls.user = get_staff_user()
        # 创建一个队列和一张工单。
        cls.queue = Queue.objects.create(title="Accounts", slug="accounts")
        cls.open_ticket = Ticket.objects.create(
            title="Account locked",
            status=Ticket.OPEN_STATUS,
            queue=cls.queue,
        )

    def test_url_resolves_correct_view(self):
        match = resolve(self.url)
        self.assertEqual(match.url_name, "report_index")

    def test_anonymous_user_cannot_access(self):
        # 执行操作。
        r = self.client.get(self.url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.FOUND)
        self.assertRedirects(r, reverse("helpdesk:login") + "?next=/reports/")

    def test_report_index_url_works(self):
        # 操作：支持人员 Alice 登录。
        self.client.force_login(self.user)

        r = self.client.get(self.url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)
        self.assertContains(r, "Reports")
        self.assertNotContains(r, "Hi I shouldn't be on this page")
