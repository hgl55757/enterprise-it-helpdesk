from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import resolve, reverse

from helpdesk.forms import EmailIgnoreForm
from helpdesk.models import IgnoreEmail
from helpdesk.views.staff import email_ignore, email_ignore_add, email_ignore_del

CustomUser = get_user_model()


class EmailIgnoreListTests(TestCase):
    """
    忽略邮箱列表页面的测试。
    """

    @classmethod
    def setUpTestData(cls):
        cls.template = "helpdesk/email_ignore_list.html"
        cls.url = reverse("helpdesk:email_ignore")
        cls.alice = CustomUser.objects.create(
            username="alice", password="testpass123", is_superuser=True
        )
        # 创建两个需要忽略的邮箱地址。
        IgnoreEmail.objects.create(name="Charlie", email_address="charlie@example.com")

        IgnoreEmail.objects.create(name="Dimple", email_address="dimple@example.com")

    def test_url_resolves_correct_view(self):
        match = resolve(self.url)
        self.assertEqual(match.url_name, "email_ignore")
        self.assertEqual(match.route, "ignore/")
        self.assertEqual(match.func, email_ignore)

    def test_normal_users_cannot_access(self):
        # 准备：Bob 是普通用户。
        bob = CustomUser.objects.create(username="bob", password="testpass123")
        self.client.force_login(bob)

        # 操作：Bob 尝试访问忽略邮箱列表。
        r = self.client.get(self.url)

        # 断言：Bob 应被拒绝访问。
        self.assertEqual(r.status_code, HTTPStatus.FORBIDDEN)
        self.assertTemplateNotUsed(r, self.template)

    def test_super_user_can_access(self):
        # 准备：超级用户 Alice 登录。
        self.client.force_login(self.alice)

        # 操作：Alice 访问忽略邮箱列表。
        r = self.client.get(self.url)

        # 断言：允许访问。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)
        self.assertContains(r, "Ignored E-Mail Addresses")
        self.assertNotContains(r, "Hi I should not be here")

        # 确认两个忽略邮箱均存在。
        self.assertEqual(len(r.context["ignore_list"]), 2)
        self.assertContains(r, "charlie@example.com")
        self.assertContains(r, "dimple@example.com")


class EmailIgnoreAddTests(TestCase):
    """
    向忽略列表添加邮箱的测试。
    """

    @classmethod
    def setUpTestData(cls):
        cls.template = "helpdesk/email_ignore_add.html"
        cls.url = reverse("helpdesk:email_ignore_add")
        cls.alice = CustomUser.objects.create(
            username="alice", password="testpass123", is_superuser=True
        )

    def test_url_resolves_correct_view(self):
        match = resolve(self.url)
        self.assertEqual(match.func, email_ignore_add)
        self.assertEqual(match.route, "ignore/add/")
        self.assertEqual(match.url_name, "email_ignore_add")

    def test_normal_users_cannot_access(self):
        # 准备：Bob 是普通用户。
        bob = CustomUser.objects.create(username="bob", password="testpass123")
        self.client.force_login(bob)

        # 操作：Bob 尝试访问忽略邮箱列表。
        r = self.client.get(self.url)

        # 断言：Bob 应被拒绝访问。
        self.assertEqual(r.status_code, HTTPStatus.FORBIDDEN)
        self.assertTemplateNotUsed(r, self.template)

    def test_privileged_user_can_access(self):
        # 准备：超级用户 Alice 登录。
        self.client.force_login(self.alice)

        # 操作：Alice 访问忽略邮箱列表。
        r = self.client.get(self.url)

        # 断言：允许访问。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)
        self.assertContains(r, "Ignore E-Mail Address")
        self.assertNotContains(r, "Hi I should not be here")

        self.assertIsInstance(r.context["form"], EmailIgnoreForm)

    def test_email_ignore_creation_via_post_works(self):
        # 准备：超级用户 Alice 登录。
        self.client.force_login(self.alice)
        data = {"name": "Ethan", "email_address": "ethan@example.com"}

        # 操作：通过 POST 提交表单。
        r = self.client.post(self.url, data=data, follow=True)

        # 断言：重定向到忽略邮箱列表。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertRedirects(r, reverse("helpdesk:email_ignore"))

        # Alice 还应看到成功提示。
        messages = list(r.context["messages"])

        self.assertEqual(len(messages), 1)
        self.assertEqual(str(messages[0]), "Email added to ignore list successfully.")


class EmailIgnoreDeleteTests(TestCase):
    """
    验证从忽略列表删除邮箱。
    """

    @classmethod
    def setUpTestData(cls):
        cls.email_to_ignore = IgnoreEmail.objects.create(
            name="Federico", email_address="fede@example.com"
        )
        cls.template = "helpdesk/email_ignore_del.html"
        cls.url = reverse("helpdesk:email_ignore_del", args=[cls.email_to_ignore.id])
        cls.alice = CustomUser.objects.create(
            username="alice", password="testpass123", is_superuser=True
        )

    def test_url_resolves_correct_view(self):
        match = resolve(self.url)
        self.assertEqual(match.func, email_ignore_del)
        self.assertEqual(match.url_name, "email_ignore_del")

    def test_normal_users_cannot_access(self):
        # 准备：Bob 是普通用户。
        bob = CustomUser.objects.create(username="bob", password="testpass123")
        self.client.force_login(bob)

        # 操作：Bob 尝试访问忽略邮箱列表。
        r = self.client.get(self.url)

        # 断言：Bob 应被拒绝访问。
        self.assertEqual(r.status_code, HTTPStatus.FORBIDDEN)
        self.assertTemplateNotUsed(r, self.template)

    def test_privileged_user_can_access(self):
        # 准备：超级用户 Alice 登录。
        self.client.force_login(self.alice)

        # 操作：Alice 访问忽略邮箱删除页。
        r = self.client.get(self.url)

        # 断言：可看到确认页面。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)
        self.assertContains(r, "Delete Ignored E-Mail Address")
        self.assertNotContains(r, "Hi I should not be here")

    def test_deletion_of_ignored_email_works_via_post(self):
        # 准备：超级用户 Alice 登录。
        self.client.force_login(self.alice)

        # 操作：点击删除按钮确认删除。
        r = self.client.post(self.url, follow=True)
        # 断言：重定向到忽略邮箱列表。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertRedirects(r, reverse("helpdesk:email_ignore"))

        # Alice 还应看到删除成功提示。
        messages = list(r.context["messages"])

        self.assertEqual(len(messages), 1)
        self.assertEqual(
            str(messages[0]), "Email removed from ignore list successfully."
        )
