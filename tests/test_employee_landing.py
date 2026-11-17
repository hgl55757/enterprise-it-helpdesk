"""员工直接进入我的工单，导航与工作人员职责分流。"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from helpdesk import settings as helpdesk_settings


class EmployeeLandingTests(TestCase):
    def setUp(self):
        self.employee = get_user_model().objects.create_user(username="employee")
        self.worker = get_user_model().objects.create_user(
            username="worker", is_staff=True
        )

    def test_logged_employee_home_redirects_to_my_tickets_with_daily_actions(self):
        self.client.force_login(self.employee)
        response = self.client.get(reverse("helpdesk:home"), follow=True)
        self.assertEqual(
            response.redirect_chain, [(reverse("helpdesk:my-tickets"), 302)]
        )
        self.assertTemplateUsed(response, "helpdesk/my_tickets.html")
        self.assertContains(response, reverse("helpdesk:submit"))
        self.assertContains(response, reverse("helpdesk:itservice:asset_list"))
        self.assertContains(response, 'id="ticketsTable"')
        self.assertNotContains(response, 'href="' + reverse("helpdesk:list") + '"')
        self.assertNotContains(
            response, 'href="' + reverse("helpdesk:report_index") + '"'
        )

    def test_navigation_setting_cannot_show_staff_management_links_to_employee(self):
        self.client.force_login(self.employee)
        with patch.object(helpdesk_settings, "HELPDESK_NAVIGATION_ENABLED", True):
            response = self.client.get(reverse("helpdesk:my-tickets"))
        self.assertNotContains(response, 'href="' + reverse("helpdesk:list") + '"')
        self.assertNotContains(response, 'href="' + reverse("helpdesk:dashboard") + '"')
        self.assertNotContains(response, 'id="searchform"')
        self.assertContains(response, reverse("helpdesk:itservice:asset_list"))

    def test_anonymous_home_stays_public_landing(self):
        with (
            patch.object(
                helpdesk_settings, "HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT", False
            ),
            patch.object(helpdesk_settings, "HELPDESK_ANON_ACCESS_RAISES_404", False),
        ):
            response = self.client.get(reverse("helpdesk:home"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "helpdesk/public_homepage.html")

    def test_staff_home_keeps_saved_landing_preference(self):
        self.client.force_login(self.worker)
        preferences = self.worker.usersettings_helpdesk
        for use_list, route in ((True, "helpdesk:list"), (False, "helpdesk:dashboard")):
            preferences.login_view_ticketlist = use_list
            preferences.save()
            response = self.client.get(reverse("helpdesk:home"))
            self.assertRedirects(
                response, reverse(route), fetch_redirect_response=False
            )
