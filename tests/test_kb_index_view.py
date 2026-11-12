from http import HTTPStatus

from django.test import TestCase
from django.urls import resolve, reverse

from helpdesk.models import KBCategory, Queue

from .helpers import get_staff_user


class KBIndexViewTests(TestCase):
    """
    知识库首页测试，首页列出可浏览的全部分类。
    """

    @classmethod
    def setUpTestData(cls):
        cls.template = "helpdesk/kb_index.html"
        cls.url = reverse("helpdesk:kb_index")
        cls.user = get_staff_user()
        # 创建队列及其公开、私有知识库分类。
        cls.queue = Queue.objects.create(
            title="Accounts",
            slug="accounts",
        )
        cls.kb_category1 = KBCategory.objects.create(
            title="Customer Accounts",
            slug="customer-accounts",
            description="Account access related problems",
            queue=cls.queue,
            public=True,
        )
        cls.kb_category2 = KBCategory.objects.create(
            title="Account blocked",
            slug="account-blocked",
            description="Account blocked related problems",
            queue=cls.queue,
            public=False,  # 注意此处。
        )

    def test_url_resolves_correct_view(self):
        match = resolve(self.url)
        self.assertEqual(match.url_name, "kb_index")

    def test_anonymous_user_can_access(self):
        # 执行操作。
        r = self.client.get(reverse("helpdesk:kb_index"))

        # 断言：检查访问结果。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)

        self.assertContains(r, self.kb_category1.title)
        self.assertNotContains(r, "Hi I shouldn't be on this page")
        self.assertContains(r, "View articles")

        # 断言：私有分类不可见。
        self.assertIn(self.kb_category1, r.context["kb_categories"])
        self.assertNotIn(self.kb_category2, r.context["kb_categories"])
        self.assertEqual(len(r.context["kb_categories"]), 1)
