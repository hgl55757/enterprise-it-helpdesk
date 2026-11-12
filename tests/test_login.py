from django.test import TestCase, override_settings
from django.urls import reverse


class TestLoginRedirect(TestCase):
    @override_settings(LOGIN_URL="/custom/login/")
    def test_custom_login_view_with_url(self):
        """
        LOGIN_URL 为自定义地址时，验证登录重定向。
        """
        response = self.client.get(reverse("helpdesk:login"))
        # 期望将 helpdesk:home 地址作为 next 参数传递，使自定义登录成功后返回服务台。
        home_url = reverse("helpdesk:home")
        expected = f"/custom/login/?next={home_url}"
        self.assertRedirects(response, expected, fetch_redirect_response=False)

    @override_settings(LOGIN_URL="/custom/login/")
    def test_custom_login_next_param(self):
        """
        验证 next 参数正确传递给自定义登录页。
        """
        next_param = "/redirect/back"
        url = reverse("helpdesk:login") + "?next=" + next_param
        response = self.client.get(url)
        expected = f"/custom/login/?next={next_param}"
        self.assertRedirects(response, expected, fetch_redirect_response=False)

    @override_settings(LOGIN_URL="helpdesk:login", SITE_ID=1)
    def test_default_login_view(self):
        """
        LOGIN_URL 为 helpdesk:login 时使用默认登录视图。
        """
        response = self.client.get(reverse("helpdesk:login"))
        self.assertTemplateUsed(response, "helpdesk/registration/login.html")

    @override_settings(LOGIN_URL=None, SITE_ID=1)
    def test_login_url_none(self):
        """
        LOGIN_URL 为 None 时使用默认登录视图。
        """
        response = self.client.get(reverse("helpdesk:login"))
        self.assertTemplateUsed(response, "helpdesk/registration/login.html")

    @override_settings(LOGIN_URL="admin:login", SITE_ID=1)
    def test_custom_login_view_with_name(self):
        """
        验证 LOGIN_URL 支持视图名称。
        """
        response = self.client.get(reverse("helpdesk:login"))
        home_url = reverse("helpdesk:home")
        expected = reverse("admin:login") + "?next=" + home_url
        self.assertRedirects(response, expected)
