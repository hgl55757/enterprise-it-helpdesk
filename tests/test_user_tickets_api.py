"""
/api/user_tickets/ 不得把缺失邮箱当作身份。接口将 Ticket.submitter_email 与 User.email 匹配，两者均未验证且可为空，过去无邮箱账号会匹配全部无邮箱工单。模型默认 NULL 不冲突，但普通表单会保存空字符串，实际流程确实可触发此问题。
"""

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
        body = response.json()
        return sorted(t["title"] for t in body.get("results", body))

    def test_an_account_without_an_address_gets_nothing(self):
        """
        即使工单提交人邮箱为空字符串，也要正确处理；这是表单留空时保存的值。
        """
        Ticket.objects.create(
            title="submitted anonymously through the form",
            queue=self.queue,
            description="d",
            submitter_email="",
        )
        Ticket.objects.create(
            title="created without a submitter at all",
            queue=self.queue,
            description="d",
        )
        self.assertEqual(self.titles_for(self.no_address), [])

    def test_an_account_with_an_address_still_gets_its_own_tickets(self):
        """
        正向对照：接口对其他用户仍正常工作。
        """
        Ticket.objects.create(
            title="mine",
            queue=self.queue,
            description="d",
            submitter_email="owner@example.com",
        )
        Ticket.objects.create(
            title="someone else's",
            queue=self.queue,
            description="d",
            submitter_email="other@example.com",
        )
        Ticket.objects.create(
            title="no submitter", queue=self.queue, description="d", submitter_email=""
        )
        self.assertEqual(self.titles_for(self.owner), ["mine"])

    def test_the_match_stays_case_sensitive(self):
        """
        刻意使用精确匹配。两边邮箱均未验证，大小写不同的地址在此接口中不可视为同一身份；改为 __iexact 虽看似改善体验，却可能让更多账号匹配到并非自己提交的工单。
        """
        Ticket.objects.create(
            title="lower case submitter",
            queue=self.queue,
            description="d",
            submitter_email="owner@example.com",
        )
        User = get_user_model()
        mixed_case = User.objects.create(
            username="mixed-case", email="Owner@Example.com"
        )
        self.assertEqual(self.titles_for(mixed_case), [])


class SubmitterEmailStorageTestCase(TestCase):
    """
    验证上项前提：表单空值存为空字符串而非 NULL，因此冲突可通过正常操作触发，不仅限于直接写数据库。
    """

    def test_the_submit_form_stores_an_empty_string(self):
        User = get_user_model()
        queue = Queue.objects.create(
            title="Queue", slug="queue", allow_public_submission=True
        )
        staff = User.objects.create(username="staff", is_staff=True, is_superuser=True)
        staff.set_password("pass")
        staff.save()
        self.client.login(username="staff", password="pass")
        self.client.post(
            "/tickets/submit/",
            {
                "queue": queue.id,
                "title": "no address given",
                "body": "body",
                "priority": 3,
                "submitter_email": "",
            },
            follow=True,
        )
        ticket = Ticket.objects.get(title="no address given")
        self.assertEqual(ticket.submitter_email, "")
