import sys
from importlib import reload

from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue

from .helpers import User, create_ticket, get_staff_user, reload_urlconf


class KBDisabledTestCase(TestCase):
    def setUp(self):
        self.HELPDESK_KB_ENABLED = helpdesk_settings.HELPDESK_KB_ENABLED
        if self.HELPDESK_KB_ENABLED:
            helpdesk_settings.HELPDESK_KB_ENABLED = False
            reload_urlconf()

    def tearDown(self):
        if self.HELPDESK_KB_ENABLED:
            helpdesk_settings.HELPDESK_KB_ENABLED = True
            reload_urlconf()

    def test_navigation(self):
        """
        通过访问仪表盘验证 navigation.html 正确渲染。
        """
        from django.urls import NoReverseMatch

        self.client.login(username=get_staff_user().get_username(), password="password")
        self.assertRaises(NoReverseMatch, reverse, "helpdesk:kb_index")
        try:
            response = self.client.get(reverse("helpdesk:dashboard"))
        except NoReverseMatch as e:
            if "helpdesk:kb_index" in e.message:
                self.fail(
                    "Please verify any unchecked references to helpdesk_kb_index (start with navigation.html)"
                )
            else:
                raise
        else:
            self.assertEqual(response.status_code, 200)


class StaffUserTestCaseMixin:
    HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE = False

    def setUp(self):
        self.original_setting = helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE
        helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE = (
            self.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE
        )
        self.reload_views()

    def tearDown(self):
        helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE = self.original_setting
        self.reload_views()

    def reload_views(self):
        try:
            reload(sys.modules["helpdesk.decorators"])
            reload(sys.modules["helpdesk.views.staff"])
            reload_urlconf()
        except KeyError:
            pass

    def test_anonymous_user(self):
        """
        访问仪表盘始终要求登录。
        """
        response = self.client.get(reverse("helpdesk:dashboard"), follow=True)
        self.assertTemplateUsed(response, "helpdesk/registration/login.html")


class NonStaffUsersAllowedTestCase(StaffUserTestCaseMixin, TestCase):
    HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE = True

    def test_non_staff_allowed(self):
        """
        允许非工作人员更新工单的配置为 True 时，已登录普通用户应可访问仪表盘。
        """
        from helpdesk.decorators import is_helpdesk_staff

        user = User.objects.create_user(
            username="henry.wensleydale",
            password="gouda",
            email="wensleydale@example.com",
        )

        self.assertTrue(is_helpdesk_staff(user))

        self.client.login(username=user.username, password="gouda")
        response = self.client.get(reverse("helpdesk:dashboard"), follow=True)
        self.assertTemplateUsed(response, "helpdesk/dashboard.html")


class StaffUsersOnlyTestCase(StaffUserTestCaseMixin, TestCase):
    # 使用默认值。
    HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE = False

    def setUp(self):
        super().setUp()
        self.non_staff_user_password = "gouda"
        self.non_staff_user = User.objects.create_user(
            username="henry.wensleydale",
            password=self.non_staff_user_password,
            email="wensleydale@example.com",
        )

    def test_staff_user_detection(self):
        """
        正确识别工作人员与普通用户。
        """
        from helpdesk.decorators import is_helpdesk_staff

        self.assertFalse(is_helpdesk_staff(self.non_staff_user))
        self.assertTrue(is_helpdesk_staff(get_staff_user()))

    def test_staff_can_access_dashboard(self):
        """
        允许非工作人员更新的配置为 False 时，工作人员仍可访问仪表盘。
        """

        user = get_staff_user()
        self.client.login(username=user.username, password="password")
        response = self.client.get(reverse("helpdesk:dashboard"), follow=True)
        self.assertTemplateUsed(response, "helpdesk/dashboard.html")

    def test_non_staff_cannot_access_dashboard(self):
        """
        允许非工作人员更新的配置为 False 时，普通用户不可访问仪表盘。
        """
        user = self.non_staff_user
        self.client.login(username=user.username, password=self.non_staff_user_password)
        response = self.client.get(reverse("helpdesk:dashboard"), follow=True)
        self.assertTemplateUsed(response, "helpdesk/registration/login.html")

    def test_staff_rss(self):
        """
        允许非工作人员更新的配置为 False 时，工作人员可访问 RSS。
        """
        user = get_staff_user()
        self.client.login(username=user.username, password="password")
        response = self.client.get(reverse("helpdesk:rss_unassigned"), follow=True)
        self.assertContains(response, "Unassigned Open and Reopened tickets")

    @override_settings(HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE=False)
    def test_non_staff_cannot_rss(self):
        """
        允许非工作人员更新的配置为 False 时，普通用户不可访问 RSS。
        """
        user = self.non_staff_user
        self.client.login(username=user.username, password=self.non_staff_user_password)
        Queue.objects.create(
            title="Foo",
            slug="test_queue",
        )
        rss_urls = [
            reverse("helpdesk:rss_user", args=[user.username]),
            reverse("helpdesk:rss_user_queue", args=[user.username, "test_queue"]),
            reverse("helpdesk:rss_queue", args=["test_queue"]),
            reverse("helpdesk:rss_unassigned"),
            reverse("helpdesk:rss_activity"),
        ]
        for rss_url in rss_urls:
            response = self.client.get(rss_url, follow=True)
            self.assertTemplateUsed(response, "helpdesk/registration/login.html")


class CustomStaffUserTestCase(StaffUserTestCaseMixin, TestCase):
    @staticmethod
    def custom_staff_filter(user):
        """
        自定义用户验证函数。
        """
        return (
            user.is_authenticated
            and user.is_active
            and user.username.lower().endswith("wensleydale")
        )

    HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE = custom_staff_filter

    def test_custom_staff_pass(self):
        """
        允许非工作人员更新的配置为可调用对象时，应用自定义访问规则。
        """
        from helpdesk.decorators import is_helpdesk_staff

        user = User.objects.create_user(
            username="henry.wensleydale",
            password="gouda",
            email="wensleydale@example.com",
        )

        self.assertTrue(is_helpdesk_staff(user))

        self.client.login(username=user.username, password="gouda")
        response = self.client.get(reverse("helpdesk:dashboard"), follow=True)
        self.assertTemplateUsed(response, "helpdesk/dashboard.html")

    def test_custom_staff_fail(self):
        from helpdesk.decorators import is_helpdesk_staff

        user = User.objects.create_user(
            username="terry.milton", password="frog", email="milton@example.com"
        )

        self.assertFalse(is_helpdesk_staff(user))

        self.client.login(username=user.username, password="frog")
        response = self.client.get(reverse("helpdesk:dashboard"), follow=True)
        self.assertTemplateUsed(response, "helpdesk/registration/login.html")


class HomePageAnonymousUserTestCase(TestCase):
    def setUp(self):
        self.redirect_to_login = helpdesk_settings.HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT

    def tearDown(self):
        helpdesk_settings.HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT = self.redirect_to_login

    def test_homepage(self):
        helpdesk_settings.HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT = True
        self.client.get(reverse("helpdesk:home"))
        self.assertTemplateUsed("helpdesk/public_homepage.html")

    def test_redirect_to_login(self):
        """
        默认跳转登录配置开启时，匿名用户被重定向到登录页。
        """
        helpdesk_settings.HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT = True
        response = self.client.get(reverse("helpdesk:home"))
        self.assertRedirects(response, reverse("helpdesk:login"))


class HomePageTestCase(TestCase):
    def setUp(self):
        self.original_setting = helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE
        helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE = False
        try:
            reload(sys.modules["helpdesk.views.public"])
        except KeyError:
            pass

    def tearDown(self):
        helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE = self.original_setting
        reload(sys.modules["helpdesk.views.public"])

    def assertUserRedirectedToView(self, user, view_name):
        self.client.login(username=user.username, password="password")
        response = self.client.get(reverse("helpdesk:home"))
        self.assertRedirects(response, reverse(view_name))
        self.client.logout()

    def test_redirect_to_dashboard(self):
        """
        已登录用户被重定向到仪表盘。
        """
        user = get_staff_user()

        # login_view_ticketlist 为 False 的情况。
        user.usersettings_helpdesk.login_view_ticketlist = False
        user.usersettings_helpdesk.save()
        self.assertUserRedirectedToView(user, "helpdesk:dashboard")

    def test_no_user_settings_redirect_to_dashboard(self):
        """
        缺少用户设置时，已登录用户仍重定向到仪表盘。
        """
        from helpdesk.models import UserSettings

        user = get_staff_user()

        UserSettings.objects.filter(user=user).delete()
        self.assertUserRedirectedToView(user, "helpdesk:dashboard")

    def test_redirect_to_ticket_list(self):
        """
        根据个人设置，将已登录用户重定向到工单列表。
        """
        user = get_staff_user()
        user.usersettings_helpdesk.login_view_ticketlist = True
        user.usersettings_helpdesk.save()

        self.assertUserRedirectedToView(user, "helpdesk:list")


class ReturnToTicketTestCase(TestCase):
    def test_staff_user(self):
        from helpdesk.views.staff import return_to_ticket

        user = get_staff_user()
        ticket = create_ticket()
        response = return_to_ticket(user, ticket)
        self.assertEqual(response["location"], ticket.get_absolute_url())

    def test_non_staff_user(self):
        from helpdesk.views.staff import return_to_ticket

        user = User.objects.create_user(
            username="henry.wensleydale",
            password="gouda",
            email="wensleydale@example.com",
        )
        ticket = create_ticket()
        response = return_to_ticket(user, ticket)
        self.assertEqual(response["location"], ticket.ticket_url)
