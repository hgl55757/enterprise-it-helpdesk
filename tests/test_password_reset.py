from http import HTTPStatus

from django.contrib.auth.views import (
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.test import TestCase
from django.urls import resolve, reverse


class PasswordResetTests(TestCase):
    """
    密码重置使用 Django 内置认证视图、自定义地址及模板；不重复测试 Django 内部行为，只检查各入口可正常响应。
    """

    @classmethod
    def setUpTestData(cls):
        cls.uidb64 = "Nw"
        cls.token = "dew379-945dc641ba5ed9703cc3f35a557be9f7"

    # 密码重置入口。
    def test_password_reset_url_resolves_correct_view(self):
        match = resolve(reverse("helpdesk:password_reset"))

        self.assertEqual(match.url_name, "password_reset")
        self.assertEqual(match.route, "password-reset/")
        self.assertEqual(match.func.view_class, PasswordResetView)

    def test_password_reset_url_works(self):
        r = self.client.get(reverse("helpdesk:password_reset"))

        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, "helpdesk/registration/password_reset_form.html")

    # 密码重置邮件发送完成页。
    def test_password_reset_done_url_resolves_correct_view(self):
        match = resolve(reverse("helpdesk:password_reset_done"))

        self.assertEqual(match.url_name, "password_reset_done")
        self.assertEqual(match.route, "password-reset/done/")
        self.assertEqual(match.func.view_class, PasswordResetDoneView)

    def test_password_reset_done_page_works(self):
        r = self.client.get(reverse("helpdesk:password_reset_done"))

        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, "helpdesk/registration/password_reset_done.html")

    # 密码重置确认页。
    def test_password_reset_confirm_url_resolves_correct_view(self):
        match = resolve(
            reverse("helpdesk:password_reset_confirm", args=[self.uidb64, self.token])
        )

        self.assertEqual(match.url_name, "password_reset_confirm")
        self.assertEqual(match.func.view_class, PasswordResetConfirmView)

    def test_password_reset_confirm_page_works(self):
        r = self.client.get(
            reverse("helpdesk:password_reset_confirm", args=[self.uidb64, self.token])
        )

        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, "helpdesk/registration/password_reset_confirm.html")

    # 密码重置完成页。
    def test_password_reset_complete_url_resolves_correct_view(self):
        match = resolve(reverse("helpdesk:password_reset_complete"))

        self.assertEqual(match.url_name, "password_reset_complete")
        self.assertEqual(match.route, "password-reset-complete/")
        self.assertEqual(match.func.view_class, PasswordResetCompleteView)

    def test_password_reset_complete_page_works(self):
        r = self.client.get(reverse("helpdesk:password_reset_complete"))

        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, "helpdesk/registration/password_reset_complete.html")
