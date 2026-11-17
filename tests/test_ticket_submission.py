import email
import logging
import uuid
from http import HTTPStatus
from typing import ClassVar
from urllib.parse import urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse

from helpdesk.email import MULTIPLE_USERS_SAME_EMAIL_MSG, extract_email_metadata
from helpdesk.models import (
    CustomField,
    FollowUp,
    KBCategory,
    KBItem,
    Queue,
    Ticket,
    TicketCC,
)

from . import utils

User = get_user_model()

logger = logging.getLogger("helpdesk")


class TicketSubmitTestCase(TestCase):
    fixtures: ClassVar[list] = ["emailtemplate.json"]

    @classmethod
    def setUpTestData(cls):
        cls.queue_public = Queue.objects.create(
            title="Public Customer Accounts Queue",
            slug="q1",
            allow_public_submission=True,
            new_ticket_cc="new.public@example.com",
            updated_ticket_cc="update.public@example.com",
        )
        cls.queue_private = Queue.objects.create(
            title="Private Payments Queue",
            slug="q2",
            allow_public_submission=False,
            new_ticket_cc="new.private@example.com",
            updated_ticket_cc="update.private@example.com",
        )

        cls.ticket_data = {
            "title": "My account is locked",
            "description": "Can you reset my password?",
        }

        cls.user = User.objects.create_user(username="User_1")
        cls.url = reverse("helpdesk:submit")

    def test_create_ticket_instance_from_payload(self):

        ticket_data = dict(queue=self.queue_public, **self.ticket_data)
        ticket = Ticket.objects.create(**ticket_data)

        self.assertEqual(ticket.ticket_for_url, f"q1-{ticket.id}")

    def test_creating_a_ticket_via_post_works(self):
        email_count = len(mail.outbox)
        # 准备测试数据。
        post_data = {
            "title": "Test ticket title",
            "queue": self.queue_public.id,
            "submitter_email": "ticket1.submitter@example.com",
            "body": "Test ticket body",
            "priority": 3,
        }

        # 执行操作。
        r = self.client.post(self.url, post_data, follow=True)

        # 检查结果。
        ticket = Ticket.objects.last()
        view_url = reverse(
            "helpdesk:public_view",
            query={
                "email": post_data["submitter_email"],
                "key": ticket.secret_key,
                "ticket": ticket.ticket_for_url,
            },
        )

        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertRedirects(r, view_url)
        # 确认提交人、新工单通知地址及更新通知地址均收到邮件。
        self.assertEqual(email_count + 3, len(mail.outbox))
        self.assertEqual(ticket.followup_set.count(), 1)
        self.assertIsNone(ticket.followup_set.first().user)

    def test_create_ticket_public_with_hidden_fields(self):
        # 准备测试数据。
        post_data = {
            "title": "Test ticket title",
            "queue": self.queue_public.id,
            "submitter_email": "ticket1.submitter@example.com",
            "body": "Test ticket body",
            "priority": 4,
        }

        # 执行操作。
        _ = self.client.post(
            self.url + "?_hide_fields_=priority", post_data, follow=True
        )
        ticket = Ticket.objects.last()
        self.assertEqual(ticket.priority, 4)

    def test_create_ticket_authorized(self):
        # 准备测试数据。
        email_count = len(mail.outbox)
        self.client.force_login(self.user)
        post_data = {
            "title": "Test ticket title",
            "queue": self.queue_public.id,
            "submitter_email": "ticket1.submitter@example.com",
            "body": "Test ticket body",
            "priority": 3,
        }

        # 执行操作。
        response = self.client.post(self.url, post_data, follow=True)
        last_redirect = response.redirect_chain[-1]
        last_redirect_url = last_redirect[0]

        urlparts = urlparse(last_redirect_url)

        # 检查结果。
        self.assertEqual(urlparts.path, reverse("helpdesk:public_view"))

        # 确认提交人、新工单通知地址及更新通知地址均收到邮件。
        self.assertEqual(email_count + 3, len(mail.outbox))

        ticket = Ticket.objects.last()
        self.assertEqual(ticket.followup_set.count(), 1)
        # 此处理记录来自注册用户。
        self.assertEqual(ticket.followup_set.first().user, self.user)

    def test_ticket_cannot_be_created_on_private_queue(self):
        email_count = len(mail.outbox)
        post_data = {
            "title": "Private ticket test",
            "queue": self.queue_private.id,
            "submitter_email": "ticket2.submitter@example.com",
            "body": "Test ticket body",
            "priority": 3,
        }

        # 执行操作。
        r = self.client.post(self.url, post_data)
        self.assertEqual(r.status_code, HTTPStatus.OK)

        # 不发送邮件。
        self.assertEqual(email_count, len(mail.outbox))
        self.assertContains(r, "Select a valid choice.")

    def test_create_ticket_customfields(self):
        email_count = len(mail.outbox)
        queue_custom = Queue.objects.create(
            title="Queue 3",
            slug="q3",
            allow_public_submission=True,
            updated_ticket_cc="update.custom@example.com",
        )
        custom_field_1 = CustomField.objects.create(
            name="textfield",
            label="Text Field",
            data_type="varchar",
            max_length=100,
            ordering=10,
            required=False,
            staff_only=False,
        )
        post_data = {
            "queue": queue_custom.id,
            "title": "Ticket with custom text field",
            "submitter_email": "ticket3.submitter@example.com",
            "body": "Test ticket body",
            "priority": 3,
            "custom_textfield": "This is my custom text.",
        }

        response = self.client.post(self.url, post_data, follow=True)

        custom_field_1.delete()
        last_redirect = response.redirect_chain[-1]
        last_redirect_url = last_redirect[0]
        urlparts = urlparse(last_redirect_url)
        self.assertEqual(urlparts.path, reverse("helpdesk:public_view"))
        # 确认仅发出两封邮件：提交人和更新通知地址各一封。
        self.assertEqual(email_count + 2, len(mail.outbox))

    def test_create_ticket_public_no_loopback(self):
        """
        不要向队列自身收件箱发邮件，以免产生邮件循环。
        """
        email_count = len(mail.outbox)

        self.queue_public.email_address = "queue@example.com"
        self.queue_public.save()

        post_data = {
            "title": "Test ticket title",
            "queue": self.queue_public.id,
            "submitter_email": "queue@example.com",
            "body": "Test ticket body",
            "priority": 3,
        }

        response = self.client.post(self.url, post_data, follow=True)
        last_redirect = response.redirect_chain[-1]
        last_redirect_url = last_redirect[0]
        urlparts = urlparse(last_redirect_url)
        self.assertEqual(urlparts.path, reverse("helpdesk:public_view"))

        # 确认提交人、新工单通知地址及更新通知地址均收到邮件。
        self.assertEqual(email_count + 2, len(mail.outbox))


class EmailInteractionsTestCase(TestCase):
    fixtures: ClassVar[list] = ["emailtemplate.json"]

    def setUp(self):
        self.queue_public = Queue.objects.create(
            title="Mail Queue 1",
            slug="mq1",
            email_address="queue-1@example.com",
            allow_public_submission=True,
            new_ticket_cc="new.public.with.notifications@example.com",
            updated_ticket_cc="update.public.with.notifications@example.com",
            enable_notifications_on_email_events=True,
        )

        self.queue_public_with_notifications_disabled = Queue.objects.create(
            title="Mail Queue 2",
            slug="mq2",
            email_address="queue-2@example.com",
            allow_public_submission=True,
            new_ticket_cc="new.public.without.notifications@example.com",
            updated_ticket_cc="update.public.without.notifications@example.com",
            enable_notifications_on_email_events=False,
        )

        self.ticket_data = {
            "title": "Test Ticket",
            "description": "Some Test Ticket",
        }

    def test_create_ticket_from_email_with_message_id(self):
        """
        向公开队列发邮件时应创建 Ticket，并将 RFC 2822 的 message-id 保存到 Ticket.submitter_email_id。
        """

        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)

        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 通过邮件创建工单后，通知发送者一封，并向新建和更新通知地址各发一封。
        self.assertEqual(email_count + 1 + 2, len(mail.outbox))

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

    def test_create_ticket_from_email_without_message_id(self):
        """
        向公开队列发邮件时应创建 Ticket，并将 RFC 2822 的 message-id 保存到 Ticket.submitter_email_id。
        """

        msg = email.message.Message()
        submitter_email = "foo@bar.py"

        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        ticket = Ticket.objects.get(
            title=self.ticket_data["title"],
            queue=self.queue_public,
            submitter_email=submitter_email,
        )

        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 通过邮件创建工单后，通知发送者一封，并向新建和更新通知地址各发一封。
        self.assertEqual(email_count + 1 + 2, len(mail.outbox))

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

    def test_create_ticket_from_email_with_carbon_copy(self):
        """
        创建 Ticket 时，为 rfc_2822_cc 中每个有效地址创建 TicketCC。
        """

        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Cc", ",".join(cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 邮件创建工单后，通知发送者一封、抄送联系人两封、新建及更新通知地址两封。
        self.assertEqual(email_count + 1 + 2 + 2, len(mail.outbox))

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

        for cc_email in cc_list:
            # 确认抄送联系人通过同一封邮件收到通知，索引为 0。
            # self.assertIn(cc_email, mail.outbox[0].to)

            # 确认 TicketCC 存在。
            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

    def test_create_ticket_from_email_to_multiple_emails(self):
        """
        创建 Ticket 时，为 rfc_2822_cc 中每个有效地址创建 TicketCC。
        """

        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        to_list = [self.queue_public.email_address]
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", ",".join(to_list + cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 邮件创建工单后，通知发送者一封、抄送联系人两封、新建及更新通知地址两封。
        self.assertEqual(email_count + 1 + 2 + 2, len(mail.outbox))

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

        # 确认队列自身邮箱未被添加为事件通知关注者。
        self.assertRaises(
            TicketCC.DoesNotExist, TicketCC.objects.get, ticket=ticket, email=to_list[0]
        )

        for cc_email in cc_list:
            # 确认抄送联系人通过同一封邮件收到通知，索引为 0。
            # self.assertIn(cc_email, mail.outbox[0].to)

            # 确认 TicketCC 存在。
            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

    def test_create_ticket_from_email_with_invalid_carbon_copy(self):
        """
        创建 Ticket 时，不应为 rfc_2822_cc 中的无效元素创建 TicketCC。
        """

        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["null@example", "invalid@foobar"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Cc", ",".join(cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 邮件创建工单后，通知提交人一封、抄送联系人两封、新建及更新通知地址两封。
        self.assertEqual(email_count + 1 + 2 + 2, len(mail.outbox))

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

        for cc_email in cc_list:
            # 确认抄送联系人通过同一封邮件收到通知，索引为 0。
            # self.assertIn(cc_email, mail.outbox[0].to)

            # 确认 TicketCC 存在，即使邮箱地址无效。
            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

    def test_create_ticket_from_email_with_cc_duplicate_users_same_email(self):
        """
        验证记录重复邮件地址的警告日志。
        """
        dup_email = "dup@helpdesk.test"
        User.objects.create(
            username="User_dup1",
            email=dup_email,
        )
        User.objects.create(
            username="User_dup2",
            email=dup_email,
        )
        message, _, _ = utils.generate_text_email(locale="fr_FR")

        cc_list = [dup_email, "alpha@acme.test", "beta@acme.test", "gamma@delta.test"]
        message_id = uuid.uuid4().hex

        message["Message-ID"] = message_id
        message["Cc"] = ",".join(cc_list)

        with self.assertLogs("helpdesk", level="WARNING") as dup_warn:
            extract_email_metadata(str(message), self.queue_public, logger=logger)
            self.assertTrue(
                MULTIPLE_USERS_SAME_EMAIL_MSG in dup_warn.output[0],
                "The duplicated email across user ID's was was not logged.",
            )
        # 检查重复抄送地址仍收到通知邮件。
        email_count = len(mail.outbox)
        found = any(dup_email in email.to for email in mail.outbox[: email_count - 1])
        self.assertTrue(
            found, "The duplicated email across user ID's was not sent a notification."
        )

    def test_create_followup_from_email_with_valid_message_id_with_no_initial_cc_list(
        self,
    ):
        """
        收到含有效 In-Reply-To ID 的邮件时，即使此前没有抄送记录，也创建预期的 TicketCC。
        """
        # 创建 Ticket 与 TicketCC 的测试部分。
        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)

        # 通过邮件创建工单后，向发送者和抄送列表共同发送一封，再向新建和更新通知地址各发一封。

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

        # 通过邮件创建工单后，通知发送者一封，并向新建和更新通知地址各发一封。
        expected_email_count = 1 + 2
        self.assertEqual(expected_email_count, len(mail.outbox))
        # Ticket 与 TicketCC 创建部分结束。

        # 构造回复邮件。
        reply = email.message.Message()

        reply_message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        reply.__setitem__("Message-ID", reply_message_id)
        reply.__setitem__("In-Reply-To", message_id)
        reply.__setitem__("Subject", self.ticket_data["title"])
        reply.__setitem__("From", submitter_email)
        reply.__setitem__("To", self.queue_public.email_address)
        reply.__setitem__("Cc", ",".join(cc_list))
        reply.__setitem__("Content-Type", "text/plain;")
        reply.set_payload(self.ticket_data["description"])

        extract_email_metadata(str(reply), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 确认已创建 TicketCC。
        for cc_email in cc_list:
            # 即使收到两封抄送列表相同的邮件，get 也必须只返回一个对象。
            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

        # 更新后增加预期邮件数：提交人一封，抄送列表两封，公开更新队列一封。
        expected_email_count += 1 + 2 + 1
        self.assertEqual(expected_email_count, len(mail.outbox))

        # 通过邮件创建处理记录后，通知发送者一封、抄送联系人两封、新建及更新通知地址两封。

        # 确认提交人收到通知。
        # self.assertIn(submitter_email, mail.outbox[expected_email_count - 3].to)

        # 确认抄送联系人通过同一封邮件收到通知，索引为 0。
        # for cc_email in cc_list:
        # self.assertIn(cc_email, mail.outbox[expected_email_count - 1].to)

    def test_create_followup_from_email_with_valid_message_id_with_original_cc_list_included(
        self,
    ):
        """
        收到含有效 In-Reply-To ID 的邮件时创建所需 TicketCC，但与此前抄送列表重叠的地址不重复创建。
        """
        # 创建 Ticket 与 TicketCC 的测试部分。
        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Cc", ",".join(cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)

        # 确认已创建 TicketCC。
        for cc_email in cc_list:
            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)
            self.assertTrue(ticket_cc.can_view, True)

        # 通过邮件创建工单后，向发送者和抄送列表共同发一封，另向新建和更新通知地址各发一封；每位抄送者可能再单独收到邮件两封。TODO：核实此计数是否正确。

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

        # 通过邮件创建工单后，通知发送者一封、新建及更新通知地址两封，随后每位抄送者可能再收到单独邮件两封。
        expected_email_count = 1 + 2 + 2
        self.assertEqual(expected_email_count, len(mail.outbox))
        # Ticket 与 TicketCC 创建部分结束。

        # 构造回复邮件。
        reply = email.message.Message()

        reply_message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        reply.__setitem__("Message-ID", reply_message_id)
        reply.__setitem__("In-Reply-To", message_id)
        reply.__setitem__("Subject", self.ticket_data["title"])
        reply.__setitem__("From", submitter_email)
        reply.__setitem__("To", self.queue_public.email_address)
        reply.__setitem__("Cc", ",".join(cc_list))
        reply.__setitem__("Content-Type", "text/plain;")
        reply.set_payload(self.ticket_data["description"])

        extract_email_metadata(str(reply), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 更新后，预期邮件数量增加公开更新队列的一封；提交人及两位抄送用户分别收到邮件。
        expected_email_count += 1 + 3
        self.assertEqual(expected_email_count, len(mail.outbox))

        # 邮件创建处理记录后，向发送者和抄送列表共同发送一封，再向新建、更新通知地址各发一封。

        # 确认提交人收到通知；此断言已禁用，因为不能直接用抄送列表与邮箱消息列表迭代比较。
        # self.assertIn(submitter_email, mail.outbox[expected_email_count - 1].to)
        #
        # 确认抄送联系人通过同一封邮件收到通知，索引为 0；此处为停用的说明。
        # for cc_email in cc_list:
        #     self.assertIn(cc_email, mail.outbox[expected_email_count - 1].to)
        #
        # 即使两封邮件的抄送列表相同，get 也必须只返回一个对象；此处为停用的说明。
        #     ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
        #     self.assertTrue(ticket_cc.ticket, ticket)
        #     self.assertTrue(ticket_cc.email, cc_email)

    def test_create_followup_from_email_with_invalid_message_id(self):
        """
        In-Reply-To 无效但可从主题推断工单 ID 时，仍创建预期 TicketCC。
        """

        # 创建 Ticket 与 TicketCC 的测试部分。
        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Cc", ",".join(cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)

        # 确认已创建 TicketCC。
        for cc_email in cc_list:
            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)
            self.assertTrue(ticket_cc.can_view, True)

        # 邮件创建工单后，通知发送者一封、抄送联系人两封、新建及更新通知地址两封。
        expected_email_count = 1 + 2 + 2
        self.assertEqual(expected_email_count, len(mail.outbox))

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

        # 确认已创建 TicketCC。
        for cc_email in cc_list:
            # 确认抄送联系人通过同一封邮件收到通知，索引为 0。
            # self.assertIn(cc_email, mail.outbox[0].to)

            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

        # Ticket 与 TicketCC 创建部分结束。

        # 构造回复邮件。
        reply = email.message.Message()

        reply_message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        invalid_message_id = "INVALID"
        reply_subject = "Re: " + self.ticket_data["title"]

        reply.__setitem__("Message-ID", reply_message_id)
        reply.__setitem__("In-Reply-To", invalid_message_id)
        reply.__setitem__("Subject", reply_subject)
        reply.__setitem__("From", submitter_email)
        reply.__setitem__("To", self.queue_public.email_address)
        reply.__setitem__("Cc", ",".join(cc_list))
        reply.__setitem__("Content-Type", "text/plain;")
        reply.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(str(reply), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 确认已创建 TicketCC。
        for cc_email in cc_list:
            # 即使收到两封抄送列表相同的邮件，get 也必须只返回一个对象。
            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

        # 邮件创建工单后，通知发送者一封、抄送联系人两封、新建及更新通知地址两封。
        self.assertEqual(email_count + 1 + 2 + 2, len(mail.outbox))

    def test_create_ticket_from_email_to_a_notification_enabled_queue(self):
        """
        队列启用 notifications_enabled 时，通过邮件创建工单应通知全部 TicketCC 联系人。
        """

        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Cc", ",".join(cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)
        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 邮件创建工单后，通知发送者一封、抄送联系人两封、新建及更新通知地址两封。
        self.assertEqual(email_count + 1 + 2 + 2, len(mail.outbox))

        # 确认提交人收到通知。
        self.assertIn(submitter_email, mail.outbox[0].to)

        # 确认 TicketCC 存在。
        for cc_email in cc_list:
            # 确认抄送联系人通过同一封邮件收到通知，索引为 0。
            # self.assertIn(cc_email, mail.outbox[0].to)

            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

    def test_create_ticket_from_email_to_a_notification_disabled_queue(self):
        """
        队列关闭 notifications_enabled 时，仅通知已配置的 new_ticket_cc 和 updated_ticket_cc，不通知 TicketCC 列表。
        """

        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__(
            "To", self.queue_public_with_notifications_disabled.email_address
        )
        msg.__setitem__("Cc", ",".join(cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(
            str(msg), self.queue_public_with_notifications_disabled, logger=logger
        )

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq2-{ticket.id}")

        # 通过邮件创建工单后，通知发送者一封、新建和更新通知地址两封；队列通知已关闭，因此不再额外通知。
        self.assertEqual(email_count + 1 + 2, len(mail.outbox))

        # 即使队列通知关闭也应创建 TicketCC，以便后续工作人员操作工单时关注者收到通知。
        for cc_email in cc_list:
            # 确认抄送列表中的联系人没有收到通知。
            self.assertNotIn(cc_email, mail.outbox[0].to)

            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

    def test_create_followup_from_email_to_a_notification_enabled_queue(self):
        """
        队列启用 notifications_enabled 时，通过邮件创建处理记录应通知全部 TicketCC 联系人。
        """
        # 创建 Ticket 与 TicketCC 的测试部分。
        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Cc", ",".join(cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 邮件创建工单后，通知发送者一封、抄送联系人两封、新建及更新通知地址两封。
        expected_email_count = email_count + 1 + 2 + 2
        self.assertEqual(expected_email_count, len(mail.outbox))

        # 确认已创建 TicketCC。
        for cc_email in cc_list:
            # 确认抄送联系人通过同一封邮件收到通知，索引为 0。
            # self.assertIn(cc_email, mail.outbox[0].to)

            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)
        # Ticket 与 TicketCC 创建部分结束。

        # 构造回复邮件。
        reply = email.message.Message()

        reply_message_id = uuid.uuid4().hex
        submitter_email = "bravo@example.net"

        reply.__setitem__("Message-ID", reply_message_id)
        reply.__setitem__("In-Reply-To", message_id)
        reply.__setitem__("Subject", self.ticket_data["title"])
        reply.__setitem__("From", submitter_email)
        reply.__setitem__("To", self.queue_public.email_address)
        reply.__setitem__("Content-Type", "text/plain;")
        reply.set_payload(self.ticket_data["description"])

        extract_email_metadata(str(reply), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 更新后增加预期邮件数：提交人一封、全部 TicketCC 关注者两封、公开更新队列一封。
        expected_email_count += 1 + 2 + 1
        self.assertEqual(expected_email_count, len(mail.outbox))

        # 确认 TicketCC 存在。
        for cc_email in cc_list:
            # 确认抄送联系人通过同一封邮件收到通知，索引为 0。
            # self.assertIn(cc_email, mail.outbox[expected_email_count - 1].to)

            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

    def test_create_followup_from_email_to_a_notification_disabled_queue(self):
        """
        队列关闭 notifications_enabled 时，通过邮件创建处理记录不通知 TicketCC。
        """
        # 创建 Ticket 与 TicketCC 的测试部分。
        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"
        cc_list = ["bravo@example.net", "charlie@foobar.com"]

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__(
            "To", self.queue_public_with_notifications_disabled.email_address
        )
        msg.__setitem__("Cc", ",".join(cc_list))
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        email_count = len(mail.outbox)

        extract_email_metadata(
            str(msg), self.queue_public_with_notifications_disabled, logger=logger
        )

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq2-{ticket.id}")

        # 通过邮件创建工单后，通知发送者一封、新建及更新通知地址两封。
        expected_email_count = email_count + 1 + 2
        self.assertEqual(expected_email_count, len(mail.outbox))

        # 确认已创建 TicketCC。
        for cc_email in cc_list:
            # 确认抄送联系人不会收到通知。
            self.assertNotIn(cc_email, mail.outbox[0].to)

            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)
        # Ticket 与 TicketCC 创建部分结束。

        # 构造回复邮件。
        reply = email.message.Message()

        reply_message_id = uuid.uuid4().hex
        submitter_email = "bravo@example.net"

        reply.__setitem__("Message-ID", reply_message_id)
        reply.__setitem__("In-Reply-To", message_id)
        reply.__setitem__("Subject", self.ticket_data["title"])
        reply.__setitem__("From", submitter_email)
        reply.__setitem__(
            "To", self.queue_public_with_notifications_disabled.email_address
        )
        reply.__setitem__("Content-Type", "text/plain;")
        reply.set_payload(self.ticket_data["description"])

        extract_email_metadata(
            str(reply), self.queue_public_with_notifications_disabled, logger=logger
        )

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq2-{ticket.id}")

        # 发生更新后，预期邮件数增加公开更新队列的一封。
        expected_email_count += 1
        self.assertEqual(expected_email_count, len(mail.outbox))

    def test_create_followup_from_email_with_valid_message_id_with_expected_cc(self):
        """
        收到含有效 In-Reply-To ID 的邮件时，即使此前没有抄送记录，也创建预期的 TicketCC。
        """

        # 创建 Ticket 与 TicketCC 的测试部分。
        msg = email.message.Message()

        message_id = uuid.uuid4().hex
        submitter_email = "foo@bar.py"

        msg.__setitem__("Message-ID", message_id)
        msg.__setitem__("Subject", self.ticket_data["title"])
        msg.__setitem__("From", submitter_email)
        msg.__setitem__("To", self.queue_public.email_address)
        msg.__setitem__("Content-Type", "text/plain;")
        msg.set_payload(self.ticket_data["description"])

        extract_email_metadata(str(msg), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        # Ticket 与 TicketCC 创建部分结束。

        # 构造回复邮件。
        reply = email.message.Message()

        reply_message_id = uuid.uuid4().hex
        submitter_email = "bravo@example.net"
        cc_list = ["foo@bar.py", "charlie@foobar.com"]

        reply.__setitem__("Message-ID", reply_message_id)
        reply.__setitem__("In-Reply-To", message_id)
        reply.__setitem__("Subject", self.ticket_data["title"])
        reply.__setitem__("From", submitter_email)
        reply.__setitem__("To", self.queue_public.email_address)
        reply.__setitem__("Cc", ",".join(cc_list))
        reply.__setitem__("Content-Type", "text/plain;")
        reply.set_payload(self.ticket_data["description"])

        extract_email_metadata(str(reply), self.queue_public, logger=logger)

        followup = FollowUp.objects.get(message_id=message_id)
        ticket = Ticket.objects.get(id=followup.ticket.id)
        self.assertEqual(ticket.ticket_for_url, f"mq1-{ticket.id}")

        # 确认已创建 TicketCC。
        for cc_email in cc_list:
            # 即使收到两封抄送列表相同的邮件，get 也必须只返回一个对象。
            ticket_cc = TicketCC.objects.get(ticket=ticket, email=cc_email)
            self.assertTrue(ticket_cc.ticket, ticket)
            self.assertTrue(ticket_cc.email, cc_email)

        # 通过邮件创建工单后，通知发送者一封，并向新建和更新通知地址各发一封。
        expected_email_count = 1 + 2

        # 更新后增加预期邮件数：提交人一封，抄送列表两封，公开更新队列一封。
        expected_email_count += 1 + 2 + 1
        self.assertEqual(expected_email_count, len(mail.outbox))

    def test_ticket_field_autofill(self):
        cat = KBCategory.objects.create(
            title="Test Cat",
            slug="test_cat",
            description="This is a test category",
            queue=self.queue_public,
        )
        cat.save()
        attr_list = {
            "f1_field_title": "KBItem 1",
            "f1_attr": "kbitem",
            "f1_attr_value": "1",
            "f2_attr": "submitter_email",
            "f2_attr_value": "foo@bar.cz",
            "f3_attr": "title",
            "f3_attr_value": "lol",
        }
        self.kbitem1 = KBItem.objects.create(
            category=cat,
            title=attr_list["f1_field_title"],
            question="What?",
            answer="A KB Item",
        )
        self.kbitem1.save()
        attr_list["f1_attr_value"] = str(self.kbitem1.pk)
        cat_url = (
            reverse("helpdesk:submit")
            + "?"
            + attr_list["f1_attr"]
            + "="
            + attr_list["f1_attr_value"]
            + "&"
            + attr_list["f2_attr"]
            + "="
            + attr_list["f2_attr_value"]
            + "&"
            + attr_list["f3_attr"]
            + "="
            + attr_list["f3_attr_value"]
        )
        response = self.client.get(cat_url)
        # 读取渲染后的响应，便于失败时排查。
        if (
            hasattr(response, "render")
            and callable(response.render)
            and not response.is_rendered
        ):
            response.render()
        if response.streaming:
            content = b"".join(response.streaming_content)
        else:
            content = response.content

        msg_prefix = content.decode(response.charset)
        self.assertContains(
            response,
            '<option value="'
            + attr_list["f1_attr_value"]
            + '" selected>'
            + attr_list["f1_field_title"]
            + "</option>",
            msg_prefix=msg_prefix,
        )
        self.assertContains(
            response,
            '<input type="email" name="'
            + attr_list["f2_attr"]
            + '" value="'
            + attr_list["f2_attr_value"],
            msg_prefix=msg_prefix,
        )
        self.assertContains(
            response,
            '<input type="text" name="'
            + attr_list["f3_attr"]
            + '" value="'
            + attr_list["f3_attr_value"],
            msg_prefix=msg_prefix,
        )
