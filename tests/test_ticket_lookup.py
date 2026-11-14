from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse

from helpdesk.models import Queue, Ticket

User = get_user_model()


@override_settings(HELPDESK_VIEW_A_TICKET_PUBLIC=True)
class TestTicketLookupPublicEnabled(TestCase):
    def setUp(self):
        q = Queue(title="Q1", slug="q1")
        q.save()
        t = Ticket(title="Test Ticket", submitter_email="test@domain.com")
        t.queue = q
        t.save()
        self.ticket = t

    def test_ticket_by_id(self):
        """
        验证能否按 ID 查找工单。
        """
        # 从模型中获取工单。
        t = Ticket.objects.get(id=self.ticket.id)
        self.assertEqual(t.title, self.ticket.title)

    def test_ticket_by_link(self):
        """
        验证通过邮件等提供的链接查找工单。
        """
        # 不直接使用 ticket_for_url，而是根据已有工单信息通过 reverse 查找或构建 URL。
        # http://example.com/helpdesk/view/?ticket=q1-1&email=None&key=...
        response = self.client.get(
            reverse("helpdesk:public_view"),
            {
                "ticket": self.ticket.ticket_for_url,
                "email": self.ticket.submitter_email,
                "key": self.ticket.secret_key,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "helpdesk/public_view_ticket.html")

    def test_anonymous_lookup_without_key_is_refused(self):
        """
        即使启用公开查询表单，匿名请求未提供工单访问密钥时也不得暴露工单。
        """
        response = self.client.get(
            reverse("helpdesk:public_view"),
            {
                "ticket": self.ticket.ticket_for_url,
                "email": self.ticket.submitter_email,
            },
        )
        self.assertTemplateNotUsed(response, "helpdesk/public_view_ticket.html")
        self.assertTemplateUsed(response, "helpdesk/public_view_form.html")
        self.assertNotContains(response, self.ticket.title)

    def test_anonymous_lookup_with_wrong_key_is_refused(self):
        response = self.client.get(
            reverse("helpdesk:public_view"),
            {
                "ticket": self.ticket.ticket_for_url,
                "email": self.ticket.submitter_email,
                "key": "wrong-key",
            },
        )
        self.assertTemplateNotUsed(response, "helpdesk/public_view_ticket.html")
        self.assertTemplateUsed(response, "helpdesk/public_view_form.html")
        self.assertNotContains(response, self.ticket.title)

    def test_anonymous_close_without_key_leaves_ticket_resolved(self):
        self.ticket.status = Ticket.RESOLVED_STATUS
        self.ticket.save()
        self.client.get(
            reverse("helpdesk:public_view"),
            {
                "ticket": self.ticket.ticket_for_url,
                "email": self.ticket.submitter_email,
                "close": "1",
            },
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)

    def test_authenticated_submitter_can_view_without_key(self):
        user = User.objects.create_user(
            username="submitter", email=self.ticket.submitter_email
        )
        self.ticket.submitter = user
        self.ticket.save(update_fields=["submitter"])
        self.client.force_login(user)
        response = self.client.get(
            reverse("helpdesk:public_view"),
            {
                "ticket": self.ticket.ticket_for_url,
                "email": self.ticket.submitter_email,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "helpdesk/public_view_ticket.html")

    def test_ticket_with_changed_queue(self):
        # setup() 已创建工单，现在再创建一个队列。
        q2 = Queue(title="Q2", slug="q2")
        q2.save()
        # 获取原本会通过邮件发送给提交人的地址及参数。
        url = reverse("helpdesk:public_view")
        params = {
            "ticket": self.ticket.ticket_for_url,
            "email": self.ticket.submitter_email,
            "key": self.ticket.secret_key,
        }
        # 获取 setup() 创建的工单，并修改队列。
        self.ticket.queue = q2
        self.ticket.save()

        # 确认先前发出的邮件链接仍可访问。
        response = self.client.get(url, params)
        self.assertNotContains(response, "Invalid ticket ID")

    def test_add_email_to_ticketcc_if_not_in(self):
        staff_email = "staff@mail.com"
        staff_user = User.objects.create(
            username="staff", email=staff_email, is_staff=True
        )
        self.ticket.assigned_to = staff_user
        self.ticket.save()
        email_1 = "user1@mail.com"
        ticketcc_1 = self.ticket.ticketcc_set.create(email=email_1)

        # 添加新邮箱为抄送关注者。
        email_2 = "user2@mail.com"
        ticketcc_2 = self.ticket.add_email_to_ticketcc_if_not_in(email=email_2)
        self.assertEqual(list(self.ticket.ticketcc_set.all()), [ticketcc_1, ticketcc_2])

        # 添加已存在的邮箱，不应产生变化。
        self.ticket.add_email_to_ticketcc_if_not_in(email=email_1)
        self.assertEqual(list(self.ticket.ticketcc_set.all()), [ticketcc_1, ticketcc_2])

        # 添加处理人的邮箱，不应产生变化。
        self.ticket.add_email_to_ticketcc_if_not_in(email=staff_email)
        self.assertEqual(list(self.ticket.ticketcc_set.all()), [ticketcc_1, ticketcc_2])
        self.ticket.add_email_to_ticketcc_if_not_in(user=staff_user)
        self.assertEqual(list(self.ticket.ticketcc_set.all()), [ticketcc_1, ticketcc_2])

        # 将 TicketCC 从工单一移动到工单二。
        ticket_2 = Ticket.objects.create(
            queue=self.ticket.queue, title="Ticket 2", submitter_email=email_2
        )
        self.assertEqual(ticket_2.ticketcc_set.count(), 0)
        ticket_2.add_email_to_ticketcc_if_not_in(ticketcc=ticketcc_1)
        self.assertEqual(ticketcc_1.ticket, ticket_2)
        self.assertEqual(ticket_2.ticketcc_set.count(), 1)

        # email_2 已是提交人邮箱，再添加不应产生变化。
        ticket_2.add_email_to_ticketcc_if_not_in(email=email_2)
        self.assertEqual(ticket_2.ticketcc_set.get(), ticketcc_1)
        ticket_2.add_email_to_ticketcc_if_not_in(ticketcc=ticketcc_2)
        self.assertEqual(ticket_2.ticketcc_set.get(), ticketcc_1)

        # 最后验证未传参数时抛出 ValueError。
        self.assertRaises(ValueError, ticket_2.add_email_to_ticketcc_if_not_in)
