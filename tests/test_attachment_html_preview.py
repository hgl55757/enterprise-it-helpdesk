"""
测试安全清理后的 HTML 邮件预览：工作人员能阅读格式化内容，同时不以服务台来源执行发件人标记。必须验证 sanitize 中的三层防护都出现在响应上；不能只依赖可能被绕过的清理器，还要验证 CSP 与 sandbox。
"""

import logging

from django.test import TestCase, override_settings
from django.urls import reverse

from helpdesk.email import extract_email_metadata
from helpdesk.models import FollowUpAttachment, Queue, Ticket

from .helpers import get_staff_user, get_user

logger = logging.getLogger("helpdesk")

PAYLOAD = (
    "<html><body>"
    "<p style='color:red'>Dear customer</p>"
    "<table><tr><td>Invoice</td><td>42 EUR</td></tr></table>"
    "<a href='https://example.com/ok'>legitimate link</a>"
    "<a href='javascript:alert(1)'>bad link</a>"
    "<div onmouseover='alert(1)'>hover me</div>"
    "<script>alert(document.cookie)</script>"
    "<iframe src='//evil.example'></iframe>"
    "</body></html>"
)


def build_email(html_body):
    from email.message import EmailMessage

    message = EmailMessage()
    message["Subject"] = "Formatted email"
    message["From"] = "customer@example.com"
    message["To"] = "helpdesk@example.com"
    message.set_content("plain text body")
    message.add_alternative(html_body, subtype="html")
    return message.as_string()


class HTMLPreviewTestCase(TestCase):
    def setUp(self):
        self.queue = Queue.objects.create(
            title="Email queue",
            slug="mail",
            email_address="helpdesk@example.com",
            allow_email_submission=True,
        )
        extract_email_metadata(build_email(PAYLOAD), self.queue, logger=logger)
        self.ticket = Ticket.objects.get()
        self.attachment = FollowUpAttachment.objects.get()
        self.user = get_staff_user()
        self.client.login(username=self.user.username, password="password")

    def preview_url(self, ticket=None, attachment=None):
        return reverse(
            "helpdesk:attachment_preview",
            args=[(ticket or self.ticket).id, (attachment or self.attachment).id],
        )

    def test_stored_file_stays_inert_while_mime_type_records_the_truth(self):
        """
        扩展名决定 Web 服务器如何提供文件；mime_type 仅记录实际内容并驱动预览。
        """
        self.assertTrue(self.attachment.file.name.endswith(".txt"))
        self.assertEqual(self.attachment.mime_type, "text/html")

    def test_preview_strips_everything_executable(self):
        response = self.client.get(self.preview_url())
        self.assertEqual(response.status_code, 200)
        body = response.content.decode("utf-8")
        self.assertNotIn("<script", body.lower())
        self.assertNotIn("onmouseover", body.lower())
        self.assertNotIn("javascript:", body.lower())
        self.assertNotIn("<iframe", body.lower())

    def test_preview_keeps_the_message_readable(self):
        """
        验证功能目标：非技术用户仍能阅读格式化邮件。
        """
        body = self.client.get(self.preview_url()).content.decode("utf-8")
        self.assertIn("Dear customer", body)
        self.assertIn("42 EUR", body)
        self.assertIn("<table", body)
        self.assertIn("color:red", body)
        self.assertIn("https://example.com/ok", body)

    def test_preview_is_sandboxed_and_locked_down(self):
        """
        清理器最可能出现遗漏，因此同时断言不依赖清理器的另外两层防护。
        """
        response = self.client.get(self.preview_url())
        csp = response["Content-Security-Policy"]
        self.assertIn("default-src 'none'", csp)
        self.assertIn("sandbox", csp)
        self.assertIn("img-src 'none'", csp)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["Referrer-Policy"], "no-referrer")

    @override_settings(HELPDESK_HTML_PREVIEW_ALLOW_REMOTE_IMAGES=True)
    def test_remote_images_can_be_opted_into(self):
        # 配置在导入 helpdesk.settings 时读取，因此参照其他配置测试重新加载模块。
        from importlib import reload

        from helpdesk import sanitize
        from helpdesk import settings as helpdesk_settings

        reload(helpdesk_settings)
        reload(sanitize)
        try:
            self.assertIn("img-src https: http:", sanitize.preview_csp())
        finally:
            reload(helpdesk_settings)
            reload(sanitize)

    def test_preview_refuses_non_html_attachments(self):
        self.attachment.mime_type = "application/pdf"
        self.attachment.save()
        response = self.client.get(self.preview_url())
        self.assertEqual(response.status_code, 404)

    def test_preview_requires_staff(self):
        self.client.logout()
        response = self.client.get(self.preview_url())
        self.assertNotEqual(response.status_code, 200)

    def test_preview_enforces_queue_permissions(self):
        """
        通过视图才能检查权限，原始媒体链接没有此保护。测试仅在按队列授权开启时有意义，因为默认工作人员可访问全部队列。
        """
        from helpdesk import settings as helpdesk_settings

        original = helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
        helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = True
        try:
            get_user(username="outsider", is_staff=True)
            self.client.logout()
            self.client.login(username="outsider", password="password")
            response = self.client.get(self.preview_url())
            self.assertIn(response.status_code, (403, 404))
        finally:
            helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = original

    def test_attachment_id_must_belong_to_the_ticket(self):
        other_ticket = Ticket.objects.create(
            title="Unrelated", queue=self.queue, description="x"
        )
        response = self.client.get(self.preview_url(ticket=other_ticket))
        self.assertEqual(response.status_code, 404)
