from http import HTTPStatus

from django.test import TestCase
from django.urls import resolve, reverse

from helpdesk.models import KBCategory, KBItem

from .helpers import get_staff_user


class KBCategoryViewTests(TestCase):
    """
    知识库分类详情测试：列出指定分类中的全部问答，可作为普通页面或嵌入其他网站的 iframe。
    """

    @classmethod
    def setUpTestData(cls):
        cls.user = get_staff_user()
        cls.kb_category = KBCategory.objects.create(
            title="Customer Accounts",
            slug="customer-accounts",
            description="Account access related problems",
        )
        # 为知识库分类创建两篇文章。
        cls.kbitem1 = KBItem.objects.create(
            category=cls.kb_category,
            title="Password",
            question="How to reset a password?",
            answer="Go to settings then click reset password.",
        )
        cls.kbitem2 = KBItem.objects.create(
            category=cls.kb_category,
            title="Account Blocked",
            question="How to unblock customer account?",
            answer="Go to settings then click unblock account.",
        )

        cls.template = "helpdesk/kb_category.html"
        cls.iframe_template = "helpdesk/kb_category_iframe.html"

        kwargs = {"slug": cls.kb_category.slug}
        cls.url = reverse("helpdesk:kb_category", kwargs=kwargs)
        cls.iframe_url = reverse("helpdesk:kb_category_iframe", kwargs=kwargs)

    def test_url_resolves_correct_view(self):
        match = resolve(self.url)
        self.assertEqual(match.url_name, "kb_category")

    def test_anonymous_user_cannot_access_private_kb_category(self):
        # 准备：将分类设为私有。
        self.kb_category.public = False
        self.kb_category.save(update_fields=["public"])
        self.kb_category.refresh_from_db()
        # 确认分类是私有的。
        self.assertFalse(self.kb_category.public)

        # 操作：匿名用户尝试访问。
        r = self.client.get(self.url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.NOT_FOUND)
        self.assertTemplateNotUsed(r, self.template)

    def test_kb_category_page_for_anonymous_user(self):
        # 执行操作。
        r = self.client.get(self.url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)
        self.assertContains(r, self.kb_category.title)
        self.assertContains(r, self.kb_category.description)
        self.assertContains(r, "Create New Ticket")

        # 检查页面包含全部知识库文章。
        self.assertEqual(len(r.context["items"]), 2)
        self.assertContains(r, self.kbitem1.title)
        self.assertContains(r, self.kbitem1.question)
        self.assertContains(r, self.kbitem1.answer)

        self.assertContains(r, self.kbitem2.title)
        self.assertContains(r, self.kbitem2.question)
        self.assertContains(r, self.kbitem2.answer)

    def test_kb_category_page_for_staff_user(self):
        # 准备：工作人员登录。
        self.client.force_login(self.user)

        # 执行操作。
        r = self.client.get(self.url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)
        self.assertContains(r, self.kb_category.title)
        self.assertContains(r, self.kb_category.description)
        self.assertContains(r, "Create New Ticket")

        # 工作人员应看到投票按钮。
        upvote_url = f"/kb/{self.kbitem1.id}/vote/up/"
        downvote_url = f"/kb/{self.kbitem1.id}/vote/down/"

        self.assertContains(r, upvote_url)
        self.assertContains(r, downvote_url)

    # 测试 iframe 展示。
    def test_kb_category_iframe_url_resolves_correct_view(self):
        match = resolve(self.iframe_url)
        self.assertEqual(match.url_name, "kb_category_iframe")

    def test_kb_category_iframe_render(self):
        # 执行操作。
        r = self.client.get(self.iframe_url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.iframe_template)
        self.assertContains(r, self.kb_category.title)
        self.assertContains(r, self.kb_category.description)
        self.assertContains(r, "Contact a human")
