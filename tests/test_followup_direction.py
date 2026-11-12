from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from helpdesk.models import FollowUp, Queue, Ticket

User = get_user_model()


class FollowUpDirectionTests(TestCase):
    """
    测试处理记录颜色标记所依赖的 direction 属性。
    """

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="staffuser", password="testpass123", is_staff=True
        )
        self.submitter = User.objects.create_user(
            username="submitter", password="testpass123"
        )
        self.queue = Queue.objects.create(title="Products", slug="products")
        self.ticket = Ticket.objects.create(
            title="Product not received",
            submitter_email="test@example.com",
            queue=self.queue,
        )

    def _followup(self, **kwargs):
        kwargs.setdefault("title", "Followup")
        return FollowUp.objects.create(ticket=self.ticket, **kwargs)

    def test_private_followup_is_internal(self):
        followup = self._followup(public=False, user=self.staff_user)

        self.assertEqual(followup.direction, FollowUp.DIRECTION_INTERNAL)

    def test_private_followup_stays_internal_even_when_received_by_email(self):
        # 可见性优先于作者身份：私有备注不向外部发送。
        followup = self._followup(public=False, message_id="<abc@example.com>")

        self.assertEqual(followup.direction, FollowUp.DIRECTION_INTERNAL)

    def test_public_followup_by_staff_is_outbound(self):
        followup = self._followup(public=True, user=self.staff_user)

        self.assertEqual(followup.direction, FollowUp.DIRECTION_OUTBOUND)

    def test_public_followup_from_email_is_inbound(self):
        followup = self._followup(public=True, message_id="<abc@example.com>")

        self.assertEqual(followup.direction, FollowUp.DIRECTION_INBOUND)

    def test_public_followup_by_non_staff_user_is_inbound(self):
        followup = self._followup(public=True, user=self.submitter)

        self.assertEqual(followup.direction, FollowUp.DIRECTION_INBOUND)

    def test_public_followup_generated_by_helpdesk_is_outbound(self):
        # 既无作者也无消息 ID 的记录由系统产生，例如自动提升优先级；若提交人可见，则显示为出站。
        followup = self._followup(public=True)

        self.assertEqual(followup.direction, FollowUp.DIRECTION_OUTBOUND)


class FollowUpDirectionRenderingTests(TestCase):
    """
    工作人员工单页面应按流向标记每条处理记录。
    """

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="staffuser", password="testpass123", is_staff=True
        )
        self.queue = Queue.objects.create(title="Products", slug="products")
        self.ticket = Ticket.objects.create(
            title="Product not received",
            submitter_email="test@example.com",
            queue=self.queue,
        )
        self.url = reverse("helpdesk:view", kwargs={"ticket_id": self.ticket.id})
        self.client.force_login(self.staff_user)

    def test_internal_followup_is_labeled_private(self):
        FollowUp.objects.create(
            ticket=self.ticket, title="Note", public=False, user=self.staff_user
        )

        r = self.client.get(self.url)

        self.assertContains(r, "Private")

    def test_outbound_followup_is_labeled_to_submitter(self):
        FollowUp.objects.create(
            ticket=self.ticket, title="Reply", public=True, user=self.staff_user
        )

        r = self.client.get(self.url)

        self.assertContains(r, "To submitter")

    def test_inbound_followup_is_labeled_from_submitter(self):
        FollowUp.objects.create(
            ticket=self.ticket,
            title="E-Mail Received",
            public=True,
            message_id="<abc@example.com>",
        )

        r = self.client.get(self.url)

        self.assertContains(r, "From submitter")
