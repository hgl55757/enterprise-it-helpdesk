import logging

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase

from helpdesk import settings as helpdesk_settings
from helpdesk.forms import TicketForm
from helpdesk.models import Queue, Ticket
from helpdesk.update_ticket import update_ticket
from helpdesk.views.staff import get_user_queues

User = get_user_model()


class TicketEmailNotificationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()

    def setUp(self):
        # 至少需要两个公开队列，使 queue_choices 首项为空。
        self.queue_public_1 = Queue.objects.create(
            title="Public Queue 1",
            slug="public_queue_1",
            allow_public_submission=True,
        )
        self.queue_public_2 = Queue.objects.create(
            title="Public Queue 2",
            slug="public_queue_2",
            allow_public_submission=True,
        )
        self.queue_not_public_1 = Queue.objects.create(
            title="Not Public Queue",
            slug="not_public_queue",
            allow_public_submission=False,
        )
        self.logger = logging.getLogger("helpdesk")
        self.assigned_user = User.objects.create(
            username="asgnd_user",
            email="asgnd@djangohelpdesk.com",
        )
        self.creator_user = User.objects.create(
            username="create_user",
            email="create@djangohelpdesk.com",
        )
        self.new_ticket_cc_user = User.objects.create(
            username="new_ticket_cc_user",
            email="new_cc@djangohelpdesk.com",
        )
        self.update_ticket_cc_user = User.objects.create(
            username="update_ticket_cc_user",
            email="update_cc@djangohelpdesk.com",
        )
        self.update_user = User.objects.create(
            username="update_user",
            email="update@djangohelpdesk.com",
        )
        self.non_user_submitter_email = "submit@random.email"
        self.queue_choices = get_user_queues(self.creator_user)
        form = TicketForm(
            queue_choices=self.queue_choices,
            data={
                "title": "Existing Test Ticket",
                "body": "Test ticket update email notifications",
                "queue": self.queue_public_2.id,
                "submitter_email": self.non_user_submitter_email,
            },
        )
        form.full_clean()
        self.existing_ticket: Ticket = form.save(user=self.creator_user)
        self.outbox = mail.outbox  # @UndefinedVariable
        self.outbox.clear()  # 每个测试前清空发件箱。

    def test_create_ticket_assigned(self):
        """
        确保创建工单时向适当角色发送邮件通知。
        """
        form = TicketForm(
            queue_choices=self.queue_choices,
            data={
                "title": "Test Ticket",
                "body": "Test email notifications",
                "queue": self.queue_public_2.id,
                "assigned_to": self.assigned_user.id,
                "submitter_email": self.non_user_submitter_email,
            },
        )
        form.full_clean()
        ticket: Ticket = form.save(user=self.creator_user)
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            2,
            f"Expected to send 2 email notifications. {email_cnt} were sent.",
        )
        self.assertTrue(
            ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "Ticket assigned user email not found in email notifications sent.",
        )

    def test_create_ticket_not_assigned(self):
        """
        未显式指定处理人，系统应分配给工单创建者；使用真实账号作为提交人。
        """
        form = TicketForm(
            queue_choices=self.queue_choices,
            data={
                "title": "Test Ticket",
                "body": "Test email notifications",
                "queue": self.queue_public_2.id,
                "submitter_email": self.creator_user.email,
            },
        )
        form.full_clean()
        ticket: Ticket = form.save(user=self.creator_user)
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            1,
            f"Expected to send 1 email notification. {email_cnt} were sent.",
        )
        self.assertTrue(
            ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )

    def test_update_ticket_default_behaviour(self):
        """
        工单初始未分配，分配前不发送分配通知；修改不同字段，检查何时应通知提交人。
        """
        # 此属性不会在每个测试时重置，因此确认其值正确。
        helpdesk_settings.HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES = False
        update_ticket(
            self.update_user,
            self.existing_ticket,
            comment="Should get a submitter email with this in update.",
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            1,
            f"1. Expected to send 1 email notification. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.existing_ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )

        # 仅分配处理人，不修改其他字段，提交人应收到邮件。
        self.outbox.clear()  # 清除之前的邮件。
        update_ticket(
            self.update_user,
            self.existing_ticket,
            owner=self.assigned_user.id,
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            1,
            f"2. Expected to send 1 email notification. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "Ticket assigned user email not found in email notifications sent.",
        )

        # 将状态改为重新打开，提交人不应收到邮件。
        self.outbox.clear()  # 清除之前的邮件。
        update_ticket(
            self.update_user,
            self.existing_ticket,
            new_status=Ticket.REOPENED_STATUS,
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            1,
            f"3. Expected to send 1 email notification. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "Ticket assigned user email not found in email notifications sent.",
        )

        # 将状态改为已关闭，提交人应收到邮件。
        self.outbox.clear()  # 清除之前的邮件。
        update_ticket(
            self.update_user,
            self.existing_ticket,
            new_status=Ticket.CLOSED_STATUS,
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            2,
            f"4. Expected to send 2 email notifications. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.existing_ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "Ticket assigned user email not found in email notifications sent.",
        )

    def test_closing_reopened_ticket_uses_latest_resolution(self):
        update_ticket(
            self.update_user,
            self.existing_ticket,
            comment="Initial resolution",
            new_status=Ticket.CLOSED_STATUS,
            public=True,
        )
        update_ticket(
            self.update_user,
            self.existing_ticket,
            new_status=Ticket.REOPENED_STATUS,
            public=True,
        )
        self.outbox.clear()

        update_ticket(
            self.update_user,
            self.existing_ticket,
            comment="Updated resolution",
            new_status=Ticket.CLOSED_STATUS,
            public=True,
        )

        self.existing_ticket.refresh_from_db()
        self.assertEqual(self.existing_ticket.resolution, "Updated resolution")
        submitter_email = next(
            email
            for email in self.outbox
            if self.existing_ticket.submitter_email in email.to
        )
        self.assertIn("Updated resolution", submitter_email.body)

    def test_update_ticket_always_notify_submitter(self):
        """
        工单初始未分配，分配前不发送分配通知；验证提交人始终收到通知。
        """
        # 此属性不会在每个测试时重置，因此确认其值正确。
        helpdesk_settings.HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES = True
        update_ticket(
            self.update_user,
            self.existing_ticket,
            comment="Should get a submitter email with this in update.",
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            1,
            f"1. Expected to send 1 email notification. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.existing_ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )

        # 仅分配处理人，不修改其他字段，提交人不应收到邮件。
        self.outbox.clear()  # 清除之前的邮件。
        update_ticket(
            self.update_user,
            self.existing_ticket,
            owner=self.assigned_user.id,
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            2,
            f"2. Expected to send 2 email notifications. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.existing_ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "Ticket assigned user email not found in email notifications sent.",
        )

        # 将状态改为重新打开，提交人应收到邮件。
        self.outbox.clear()  # 清除之前的邮件。
        update_ticket(
            self.update_user,
            self.existing_ticket,
            new_status=Ticket.REOPENED_STATUS,
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            2,
            f"3. Expected to send 2 email notifications. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.existing_ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "Ticket assigned user email not found in email notifications sent.",
        )

        # 将状态改为已关闭，提交人应收到邮件。
        self.outbox.clear()  # 清除之前的邮件。
        update_ticket(
            self.update_user,
            self.existing_ticket,
            new_status=Ticket.CLOSED_STATUS,
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            2,
            f"4. Expected to send 2 email notifications. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.existing_ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "Ticket assigned user email not found in email notifications sent.",
        )

    def test_ticket_notifiy_cc(self):
        """
        为队列添加新建和更新通知的抄送用户。注意：更新抄送用户在创建时也会收到邮件。
        """
        # 此属性不会在每个测试时重置，因此确认其值正确。
        helpdesk_settings.HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES = False
        queue_id = self.queue_public_2.id
        queue = Queue.objects.get(id=queue_id)
        queue.enable_notifications_on_email_events = True
        queue.new_ticket_cc = self.new_ticket_cc_user.email
        queue.updated_ticket_cc = self.update_ticket_cc_user.email
        queue.save()
        form = TicketForm(
            queue_choices=self.queue_choices,
            data={
                "title": "Test Ticket",
                "body": "Test email notifications",
                "queue": self.queue_public_2.id,
                "assigned_to": self.assigned_user.id,
                "submitter_email": self.non_user_submitter_email,
            },
        )
        form.full_clean()
        ticket: Ticket = form.save(user=self.creator_user)
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertEqual(
            email_cnt,
            4,
            f"New ticket CC Notifications test expected to send 4 email notifications. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.new_ticket_cc_user.email in recipient_list,
            "New ticket CC user email not found in email notifications sent.",
        )
        self.assertTrue(
            self.update_ticket_cc_user.email in recipient_list,
            "Update ticket CC user email not found in email notifications sent.",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "New ticket assigned user email not found in email notifications sent.",
        )
        self.assertTrue(
            ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )

        # 将工单状态改为已关闭。
        self.outbox.clear()  # 清除之前的邮件。
        update_ticket(
            self.update_user,
            ticket,
            new_status=Ticket.CLOSED_STATUS,
            public=True,
        )
        email_cnt = len(self.outbox)
        recipient_list = [email.to[0] for email in self.outbox]
        self.assertTrue(
            self.update_ticket_cc_user.email in recipient_list,
            "Updated ticket CC user email not found in email notifications sent.",
        )
        self.assertEqual(
            email_cnt,
            3,
            f"Updated CC Ticket test expected to send 3 email notifications. {email_cnt} were sent: {recipient_list}",
        )
        self.assertTrue(
            self.update_ticket_cc_user.email in recipient_list,
            "Update ticket CC user email not found in email notifications sent.",
        )
        self.assertTrue(
            self.assigned_user.email in recipient_list,
            "Ticket assigned user email not found in email notifications sent.",
        )
        self.assertTrue(
            ticket.submitter_email in recipient_list,
            "Submitter email not found in email notifications sent.",
        )

    def test_private_followup_default_behavior_no_submitter_emails(self):
        """
        验证现有行为：私有处理记录通常不向提交人发送邮件。
        """
        # 确保新配置关闭，且 HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES 为 False，验证默认行为。
        original_setting = getattr(
            helpdesk_settings, "HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS", False
        )
        original_notify_all = getattr(
            helpdesk_settings, "HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES", False
        )
        helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = False
        helpdesk_settings.HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES = False

        try:
            self.outbox.clear()  # 清空已有邮件。
            update_ticket(
                user=self.update_user,
                ticket=self.existing_ticket,
                comment="This is a private comment",
                public=False,  # 添加私有处理记录。
            )

            email_cnt = len(self.outbox)
            # 默认私有处理记录不通知提交人；若处理人开启邮件通知则可能通知处理人。本测试工单未分配，因此不应发任何邮件。
            self.assertEqual(
                email_cnt,
                0,
                f"Expected 0 email notifications for private followup (existing behavior). {email_cnt} were sent.",
            )
        finally:
            # 恢复原配置。
            helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = (
                original_setting
            )
            helpdesk_settings.HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES = (
                original_notify_all
            )

    def test_private_followup_no_emails_setting_enabled(self):
        """
        开启 HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS 时，私有处理记录不发邮件。
        """
        # 启用配置。
        original_setting = getattr(
            helpdesk_settings, "HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS", False
        )
        helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = True

        try:
            self.outbox.clear()  # 清空已有邮件。
            update_ticket(
                user=self.update_user,
                ticket=self.existing_ticket,
                comment="This is a private comment",
                public=False,  # 添加私有处理记录。
            )

            email_cnt = len(self.outbox)
            self.assertEqual(
                email_cnt,
                0,
                f"Expected 0 email notifications for private followup when setting is enabled. {email_cnt} were sent.",
            )
        finally:
            # 恢复原配置项。
            helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = (
                original_setting
            )

    def test_private_followup_setting_does_not_affect_public_followups(self):
        """
        开启私有记录禁邮配置后，公开处理记录仍发送邮件。
        """
        # 启用配置。
        original_setting = getattr(
            helpdesk_settings, "HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS", False
        )
        helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = True

        try:
            self.outbox.clear()  # 清空已有邮件。
            update_ticket(
                user=self.update_user,
                ticket=self.existing_ticket,
                comment="This is a public comment",
                public=True,  # 添加公开处理记录。
            )

            email_cnt = len(self.outbox)
            self.assertGreater(
                email_cnt,
                0,
                "Expected email notifications for public followup even when private followup setting is enabled.",
            )

            # 确认提交人收到邮件。
            recipient_list = [email.to[0] for email in self.outbox]
            self.assertIn(
                self.existing_ticket.submitter_email,
                recipient_list,
                "Submitter should receive email for public followup.",
            )
        finally:
            # 恢复原配置项。
            helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = (
                original_setting
            )

    def test_private_followup_setting_blocks_assigned_user_emails(self):
        """
        验证私有记录禁邮配置也阻止向处理人发邮件。
        """
        # 启用配置，并为工单分配处理人。
        original_setting = getattr(
            helpdesk_settings, "HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS", False
        )
        helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = True

        try:
            # 先将工单分配给用户。
            update_ticket(
                user=self.update_user,
                ticket=self.existing_ticket,
                owner=self.assigned_user.id,
                public=True,
            )
            self.outbox.clear()  # 清空分配产生的邮件。

            # 添加私有评论；通常这会通知处理人。
            update_ticket(
                user=self.update_user,
                ticket=self.existing_ticket,
                comment="This is a private comment for assigned user",
                public=False,  # 添加私有处理记录。
            )

            email_cnt = len(self.outbox)
            self.assertEqual(
                email_cnt,
                0,
                f"Expected 0 email notifications for private followup when setting is enabled. {email_cnt} were sent.",
            )
        finally:
            # 恢复原配置项。
            helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = (
                original_setting
            )

    def test_private_followup_setting_blocks_notify_all_submitter_emails(self):
        """
        即使开启所有变更通知提交人，私有记录禁邮配置仍阻止邮件。
        """
        # 同时启用两项配置。
        original_setting = getattr(
            helpdesk_settings, "HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS", False
        )
        original_notify_all = getattr(
            helpdesk_settings, "HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES", False
        )
        helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = True
        helpdesk_settings.HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES = True

        try:
            self.outbox.clear()  # 清空已有邮件。
            update_ticket(
                user=self.update_user,
                ticket=self.existing_ticket,
                comment="This is a private comment",
                public=False,  # 添加私有处理记录。
            )

            email_cnt = len(self.outbox)
            # 即使所有变更通知提交人的配置为 True，私有记录禁邮配置也应优先。
            self.assertEqual(
                email_cnt,
                0,
                f"Expected 0 email notifications for private followup when setting is enabled, even with notify all enabled. {email_cnt} were sent.",
            )
        finally:
            # 恢复原配置。
            helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = (
                original_setting
            )
            helpdesk_settings.HELPDESK_NOTIFY_SUBMITTER_FOR_ALL_TICKET_CHANGES = (
                original_notify_all
            )

    def test_private_followup_setting_blocks_cc_user_emails(self):
        """
        验证私有记录禁邮配置也阻止向抄送用户发邮件。
        """
        from helpdesk.update_ticket import subscribe_to_ticket_updates

        # 启用配置。
        original_setting = getattr(
            helpdesk_settings, "HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS", False
        )
        helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = True

        try:
            # 为工单添加抄送用户。
            cc_user = User.objects.create(
                username="cc_user",
                email="cc@djangohelpdesk.com",
            )
            subscribe_to_ticket_updates(
                ticket=self.existing_ticket, user_id=cc_user.id, can_view=True
            )

            self.outbox.clear()  # 清空已有邮件。

            # 添加私有评论；通常这会通知抄送用户。
            update_ticket(
                user=self.update_user,
                ticket=self.existing_ticket,
                comment="This is a private comment that CC users should not see",
                public=False,  # 添加私有处理记录。
            )

            email_cnt = len(self.outbox)
            self.assertEqual(
                email_cnt,
                0,
                f"Expected 0 email notifications for private followup when setting is enabled (including CC users). {email_cnt} were sent.",
            )
        finally:
            # 恢复原配置项。
            helpdesk_settings.HELPDESK_PRIVATE_FOLLOWUP_MEANS_NO_EMAILS = (
                original_setting
            )
