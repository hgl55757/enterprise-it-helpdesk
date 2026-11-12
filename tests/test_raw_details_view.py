from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.test.client import Client
from django.urls import reverse

from helpdesk import settings as helpdesk_settings
from helpdesk.models import PreSetReply, Queue
from helpdesk.user import HelpdeskUser


class RawDetailsPreSetReplyTestCase(TestCase):
    """
    测试用于填充评论框的 /raw/preset/ 接口。
    """

    XSS_BODY = "<script>alert('xss')</script>"

    def setUp(self):
        self.original_per_queue_permission = (
            helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
        )
        helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = True

        User = get_user_model()
        self.queue_allowed = Queue.objects.create(title="Allowed", slug="allowed")
        self.queue_denied = Queue.objects.create(title="Denied", slug="denied")

        self.user = User.objects.create_user(
            username="staff", password="password", email="staff@example.com"
        )
        self.user.is_staff = True
        self.user.save()
        # 查找权限前应移除 helpdesk. 前缀。
        self.user.user_permissions.add(
            Permission.objects.get(codename=self.queue_allowed.permission_name[9:])
        )

        self.allowed_preset = PreSetReply.objects.create(
            name="Allowed reply", body=self.XSS_BODY
        )
        self.allowed_preset.queues.add(self.queue_allowed)

        self.denied_preset = PreSetReply.objects.create(
            name="Denied reply", body="Secret body"
        )
        self.denied_preset.queues.add(self.queue_denied)

        self.global_preset = PreSetReply.objects.create(
            name="Global reply", body="Anyone may read this"
        )

        # 公开提交队列会出现在队列选择器中，但不代表用户有权查看。
        self.queue_public = Queue.objects.create(
            title="Public", slug="public", allow_public_submission=True
        )
        self.public_preset = PreSetReply.objects.create(
            name="Public queue reply", body="Secret body"
        )
        self.public_preset.queues.add(self.queue_public)

        self.client = Client()
        self.client.login(username="staff", password="password")

    def tearDown(self):
        helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = (
            self.original_per_queue_permission
        )

    def _get(self, preset):
        return self.client.get(
            reverse("helpdesk:raw", kwargs={"type_": "preset"}), {"id": preset.id}
        )

    def test_body_is_not_served_as_html(self):
        """
        存储的正文原样返回，因此不得按 HTML 提供。
        """
        response = self._get(self.allowed_preset)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.content.decode(), self.XSS_BODY)

    def test_preset_of_an_inaccessible_queue_is_not_disclosed(self):
        response = self._get(self.denied_preset)
        self.assertEqual(response.status_code, 404)

    def test_preset_of_a_public_submission_queue_is_not_disclosed(self):
        """
        允许公开提交不代表队列内容可读。
        """
        self.assertFalse(
            HelpdeskUser(self.user).can_access_queue(self.queue_public),
        )
        response = self._get(self.public_preset)
        self.assertEqual(response.status_code, 404)

    def test_preset_of_an_accessible_queue_is_served(self):
        response = self._get(self.allowed_preset)
        self.assertEqual(response.status_code, 200)

    def test_preset_without_queue_is_served(self):
        response = self._get(self.global_preset)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), "Anyone may read this")

    def test_preset_shared_between_queues_is_served_once(self):
        """
        同一回复关联多个可读队列时，不应出现重复结果。
        """
        second_allowed = Queue.objects.create(title="Allowed 2", slug="allowed2")
        self.user.user_permissions.add(
            Permission.objects.get(codename=second_allowed.permission_name[9:])
        )
        self.allowed_preset.queues.add(second_allowed)

        response = self._get(self.allowed_preset)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), self.XSS_BODY)

    def test_unknown_preset_returns_404(self):
        response = self.client.get(
            reverse("helpdesk:raw", kwargs={"type_": "preset"}), {"id": 999999}
        )
        self.assertEqual(response.status_code, 404)

    def test_non_numeric_id_returns_404(self):
        response = self.client.get(
            reverse("helpdesk:raw", kwargs={"type_": "preset"}), {"id": "abc"}
        )
        self.assertEqual(response.status_code, 404)

    def test_every_preset_is_served_without_per_queue_permission(self):
        """
        关闭按队列授权时，所有工作人员均可读取全部预设回复。
        """
        helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = False

        for preset in (self.allowed_preset, self.denied_preset, self.global_preset):
            with self.subTest(preset=preset.name):
                self.assertEqual(self._get(preset).status_code, 200)
