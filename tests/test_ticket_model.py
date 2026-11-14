import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models import ProtectedError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from helpdesk.models import FollowUp, Queue, Ticket, TicketCC, TicketDependency

User = get_user_model()


class TicketModelTests(TestCase):
    """
    Ticket 模型测试。
    """

    @classmethod
    def setUpTestData(cls):
        # Alice 是负责解决工单的支持人员。
        cls.user = User.objects.create_user(
            email="alice@example.com",
            username="alice",
            password="testpass123",
            is_staff=True,
        )
        cls.queue = Queue.objects.create(title="Products", slug="products")
        cls.ticket = Ticket.objects.create(
            title="Product not received",
            submitter_email="bob@example.com",
            queue=cls.queue,
        )

    def test_str_representation(self):
        actual = str(self.ticket)
        expected = f"{self.ticket.id} {self.ticket.title}"

        self.assertEqual(actual, expected)

    def test_meta_options(self):
        meta = self.ticket._meta

        self.assertEqual(meta.ordering, ("id",))
        self.assertEqual(meta.verbose_name, "Ticket")
        self.assertEqual(meta.verbose_name_plural, "Tickets")
        self.assertEqual(meta.get_latest_by, "created")

    def test_get_absolute_url(self):
        actual = self.ticket.get_absolute_url()
        expected = reverse("helpdesk:view", kwargs={"ticket_id": self.ticket.id})

        self.assertEqual(actual, expected)

    def test_default_fields_generated_correctly(self):
        # 基本属性。
        self.assertEqual(self.ticket.title, "Product not received")
        self.assertEqual(self.ticket.submitter_email, "bob@example.com")
        self.assertEqual(self.ticket.queue, self.queue)

        # 默认工单为未分配、待处理。
        self.assertIsNone(self.ticket.assigned_to)
        self.assertEqual(self.ticket.status, Ticket.OPEN_STATUS)
        self.assertFalse(self.ticket.on_hold)

        # 优先级。
        self.assertEqual(self.ticket.priority, 3)  # 默认使用普通优先级。

        # 访问密钥字段。
        self.assertIsNotNone(self.ticket.secret_key)
        self.assertEqual(len(self.ticket.secret_key), len(str(uuid.uuid4())))

        # 创建和修改时间。
        now = timezone.now()
        created, modified = self.ticket.created, self.ticket.modified

        self.assertIsNotNone(self.ticket.created)
        self.assertEqual(created.day, now.day)
        self.assertEqual(created.hour, now.hour)
        self.assertEqual(created.minute, now.minute)

        self.assertIsNotNone(self.ticket.modified)
        self.assertEqual(modified.day, now.day)
        self.assertEqual(modified.hour, now.hour)
        self.assertEqual(modified.minute, now.minute)

    def test_created_and_modified_fields_update_correctly(self):
        # 准备：添加工单描述，并分配给 Alice。
        self.ticket.assigned_to = self.user
        self.ticket.description = "Still awaiting my product"
        created, modified = self.ticket.created, self.ticket.modified

        # 明确推进时间，避免 Windows 时钟精度导致两次保存时间偶然相同。
        next_time = modified + timedelta(seconds=1)
        with patch("django.utils.timezone.now", return_value=next_time):
            self.ticket.save()
        self.ticket.refresh_from_db()

        # 断言：创建时间保持不变。
        self.assertEqual(self.ticket.created, created)

        # 修改时间应更新。
        self.assertEqual(self.ticket.modified, next_time)
        self.assertTrue(self.ticket.modified > self.ticket.created)

    def test_very_long_title_is_truncated(self):
        # 准备：为工单设置较长标题。
        self.ticket.title = "ABC" * 100
        self.ticket.save()

        self.ticket.refresh_from_db()

        self.assertEqual(self.ticket.title[-3:], "...")
        self.assertEqual(len(self.ticket.title), 200)

    def test_get_assigned_to_property(self):
        # 当前工单未分配。
        self.assertEqual(self.ticket.get_assigned_to, "Unassigned")

        # Alice 领取工单。
        self.ticket.assigned_to = self.user
        self.ticket.save()
        self.ticket.refresh_from_db()

        self.assertEqual(self.ticket.get_assigned_to, self.user.get_username())

        # Alice 更新自己的全名。
        self.user.first_name = "Alice"
        self.user.last_name = "Wonderland"
        self.user.save()
        self.user.refresh_from_db()
        self.ticket.refresh_from_db()

        self.assertEqual(self.ticket.get_assigned_to, self.user.get_full_name())

    def test_ticket_subject_line_property(self):
        actual = self.ticket.ticket
        expected = f"[{self.ticket.queue.slug}-{self.ticket.id}]"

        self.assertEqual(actual, expected)

    def test_ticket_url_property(self):
        actual = self.ticket.ticket_for_url
        expected = f"{self.ticket.queue.slug}-{self.ticket.id}"

        self.assertEqual(actual, expected)

    def test_priority_css_class_property(self):
        # 默认优先级为 3。
        self.assertEqual(self.ticket.get_priority_css_class, "")

        # 将工单设为高优先级。
        self.ticket.priority = 1
        self.ticket.save()
        self.ticket.refresh_from_db()

        self.assertEqual(self.ticket.get_priority_css_class, "danger")

    def test_status_badge_class_property(self):
        # 默认状态为待处理，编号 1。
        self.assertEqual(self.ticket.get_status_badge_class, "danger")

    def test_priority_badge_class_property(self):
        # 默认优先级为 3。
        actual = self.ticket.get_priority_badge_class
        expected = self.ticket.PRIORITY_CSS_CLASSES.get(self.ticket.priority)

        self.assertEqual(actual, expected)

    def test_status_message(self):
        self.assertEqual(self.ticket.get_status, "Open")

    def test_full_domain_ticket_url_property(self):
        # 准备测试数据。
        from django.contrib.sites.models import Site

        domain = Site.objects.get_current().domain

        ticket_for_url = self.ticket.ticket_for_url
        email = self.ticket.submitter_email
        key = self.ticket.secret_key

        url = reverse("helpdesk:public_view")

        actual = self.ticket.ticket_url
        expected = (
            f"http://{domain}{url}?ticket={ticket_for_url}&email={email}&key={key}"
        )
        self.assertEqual(actual, expected)

    def test_staff_url_property(self):
        # 准备测试数据。
        from django.contrib.sites.models import Site

        domain = Site.objects.get_current().domain
        expected = f"http://{domain}{self.ticket.get_absolute_url()}"
        actual = self.ticket.staff_url

        self.assertEqual(actual, expected)

    def test_ticket_can_be_resolved_with_resolved_dependencies(self):
        # 准备：创建一张已解决工单。
        resolved_ticket = Ticket.objects.create(
            title="All settled",
            submitter_email="bob@example.com",
            queue=self.queue,
            status=Ticket.RESOLVED_STATUS,
        )

        # 将它添加为当前工单的依赖。
        _ = TicketDependency.objects.create(
            ticket=self.ticket, depends_on=resolved_ticket
        )

        # 断言：当前工单应允许解决。
        self.assertTrue(self.ticket.can_be_resolved)

    def test_ticket_cannot_be_resolved_with_unresolved_dependencies(self):
        # 准备：Bob 重新打开已关闭工单。
        reopened_ticket = Ticket.objects.create(
            title="My card got charged twice.",
            submitter_email="bob@example.com",
            queue=self.queue,
            status=Ticket.REOPENED_STATUS,  # 注意此处。
        )

        # 将它添加为当前工单的依赖。
        _ = TicketDependency.objects.create(
            ticket=self.ticket, depends_on=reopened_ticket
        )

        # 断言：当前工单不应允许解决。
        self.assertFalse(self.ticket.can_be_resolved)

    def test_get_user_profile_of_ticket_submitter(self):
        # 准备：工作人员 Alice 再提交一张工单。
        alice_ticket = Ticket.objects.create(
            title="Client called and she is upset",
            submitter=self.user,
            submitter_email=self.user.email,  # 此处为 Alice 的邮箱。
            queue=self.queue,
        )

        # 检查结果。
        self.assertEqual(alice_ticket.get_submitter_userprofile(), self.user)

        # 提交人 Bob 没有系统账号。
        self.assertIsNone(self.ticket.get_submitter_userprofile())

    def test_queue_and_id_from_query_method(self):
        # 准备三种变体，依次测试。

        # 一：普通 slug。
        slug, expected = "payments-orders-339", ("payments-orders", "339")
        actual = Ticket.queue_and_id_from_query(slug)

        self.assertEqual(actual, expected)

        # 二：以数字开头。
        slug, expected = "123-accounts-456", ("123-accounts", "456")
        actual = Ticket.queue_and_id_from_query(slug)

        self.assertEqual(actual, expected)

        # 三：以数字结尾。
        slug, expected = "accounts-123-456", ("accounts-123", "456")
        actual = Ticket.queue_and_id_from_query(slug)

        self.assertEqual(actual, expected)

    def test_add_email_to_ticket_cc_via_email_is_idempotent(self):
        # 先确认没有抄送关注记录。
        qs = self.ticket.ticketcc_set.all()
        self.assertFalse(qs.exists())

        # 准备：Charlie 希望收到此工单通知。
        charlies_email = "charlie@example.com"

        # 操作：重复添加三次。
        self.ticket.add_email_to_ticketcc_if_not_in(email=charlies_email)
        self.ticket.add_email_to_ticketcc_if_not_in(email=charlies_email)
        self.ticket.add_email_to_ticketcc_if_not_in(email=charlies_email)

        # 断言：Charlie 只被添加一次。
        qs = self.ticket.ticketcc_set.all()
        ticket_cc = qs.first()

        self.assertEqual(len(qs), 1)
        self.assertEqual(ticket_cc.email, charlies_email)

    def test_add_email_to_ticket_cc_via_user_is_idempotent(self):
        # 先确认没有抄送关注记录。
        qs = self.ticket.ticketcc_set.all()
        self.assertFalse(qs.exists())

        # 准备：Alice 希望收到 Bob 工单的通知。
        alice = self.user

        # 操作：重复添加三次。
        self.ticket.add_email_to_ticketcc_if_not_in(user=alice)
        self.ticket.add_email_to_ticketcc_if_not_in(user=alice)
        self.ticket.add_email_to_ticketcc_if_not_in(user=alice)

        # 断言：Alice 只被添加一次。
        qs = self.ticket.ticketcc_set.all()
        ticket_cc = qs.first()

        self.assertEqual(len(qs), 1)
        self.assertEqual(ticket_cc.user, alice)

    def test_adding_submitter_email_to_ticket_is_idempotent(self):
        # 先确认没有抄送关注记录。
        qs = self.ticket.ticketcc_set.all()
        self.assertFalse(qs.exists())

        # 准备测试数据。
        email = self.ticket.submitter_email

        # 操作：将已经是提交人的 Bob 重复添加为抄送关注者三次。
        self.ticket.add_email_to_ticketcc_if_not_in(email=email)
        self.ticket.add_email_to_ticketcc_if_not_in(email=email)
        self.ticket.add_email_to_ticketcc_if_not_in(email=email)

        # 断言：没有变化，也不创建抄送记录。
        qs = self.ticket.ticketcc_set.all()
        self.assertFalse(qs.exists())

    def test_adding_assigned_to_email_to_ticket_is_idempotent(self):
        # 先确认没有抄送关注记录。
        qs = self.ticket.ticketcc_set.all()
        self.assertFalse(qs.exists())

        # 准备：Alice 决定领取工单。
        self.ticket.assigned_to = self.user
        self.ticket.save()
        self.ticket.refresh_from_db()

        # 操作：将已经是处理人的 Alice 重复添加为抄送关注者三次。
        email = self.user.email
        self.ticket.add_email_to_ticketcc_if_not_in(email=email)
        self.ticket.add_email_to_ticketcc_if_not_in(email=email)
        self.ticket.add_email_to_ticketcc_if_not_in(email=email)

        # 断言：没有变化，也不创建抄送记录。
        qs = self.ticket.ticketcc_set.all()
        self.assertFalse(qs.exists())
        self.assertEqual(self.ticket.assigned_to, self.user)

    def test_get_notification_recipients_includes_submitter(self):
        recipients = self.ticket.get_notification_recipients()
        self.assertIn("bob@example.com", recipients)

    def test_get_notification_recipients_returns_sorted_list(self):
        self.queue.enable_notifications_on_email_events = True
        self.queue.save()
        TicketCC.objects.create(ticket=self.ticket, email="david.vadnais@example.com")
        TicketCC.objects.create(ticket=self.ticket, email="jules@example.com")
        recipients = self.ticket.get_notification_recipients()
        self.assertEqual(recipients, sorted(recipients))

    def test_deleting_assigned_user_is_protected(self):
        technician = User.objects.create_user(
            username="technician",
            password="testpass123",
        )
        self.ticket.assigned_to = technician
        self.ticket.save()

        with self.assertRaises(ProtectedError):
            technician.delete()

        self.assertTrue(Ticket.objects.filter(pk=self.ticket.pk).exists())

    def test_deleting_followup_author_is_protected(self):
        author = User.objects.create_user(
            username="author",
            password="testpass123",
        )
        followup = FollowUp.objects.create(
            ticket=self.ticket,
            user=author,
            title="Reply",
            comment="We are looking into it.",
        )

        with self.assertRaises(ProtectedError):
            author.delete()

        self.assertTrue(FollowUp.objects.filter(pk=followup.pk).exists())

    def test_deleting_merge_target_keeps_merged_ticket(self):
        target = Ticket.objects.create(
            title="Product still not received",
            submitter_email="bob@example.com",
            queue=self.queue,
        )
        self.ticket.merged_to = target
        self.ticket.save()

        target.delete()

        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.merged_to)
