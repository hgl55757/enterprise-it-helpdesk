from django.contrib.sites.models import Site
from django.test import TestCase

from helpdesk.lib import build_base_url


class HelperTests(TestCase):
    """
    验证 lib.py 辅助方法功能正确。
    """

    def test_build_base_url_for_pre_configured_site(self):
        # 准备：Django 测试默认建立主键为 1、域名为 example.com 的站点。

        domain = Site.objects.get_current().domain

        # 执行操作。
        actual = build_base_url()
        expected = f"http://{domain}"

        # 检查结果。
        self.assertEqual(actual, expected)

    def test_build_base_url_for_no_configured_site(self):
        # 准备：删除 Django 预配置站点。
        Site.objects.all().delete()

        # 执行操作。
        actual = build_base_url()

        # 检查结果。
        expected = "http://configure-django-sites.com"
        self.assertEqual(actual, expected)
