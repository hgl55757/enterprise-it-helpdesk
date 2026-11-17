import itertools
import logging
import os
import sys
import time
from email.mime.message import MIMEMessage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from shutil import rmtree
from tempfile import mkdtemp
from unittest import mock

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.color import no_style
from django.db import connection
from django.shortcuts import get_object_or_404
from django.test import TestCase, override_settings
from mock.mock import patch
from oauthlib.oauth2 import BackendApplicationClient

import helpdesk.email
from helpdesk.email import extract_email_metadata, process_as_attachment
from helpdesk.exceptions import DeleteIgnoredTicketException, IgnoreTicketException
from helpdesk.management.commands.get_email import Command
from helpdesk.models import (
    FollowUp,
    FollowUpAttachment,
    IgnoreEmail,
    Queue,
    Ticket,
    TicketCC,
)

from . import utils

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
# A 类地址的首个八位段不能为 0。
unrouted_socks_server = "0.0.0.1"
unrouted_email_server = "0.0.0.1"
# IANA 保留的用户端口范围最后一个端口。
unused_port = "49151"

fake_time = time.time()


class MailFixtureTestCase(TestCase):
    # 本组EML夹具正文含固定工单/抄送编号，显式恢复其空表起始编号前提。
    # PostgreSQL序列不随TestCase回滚；不得把这种夹具前提混入业务逻辑。
    @classmethod
    def _pre_setup(cls):
        super()._pre_setup()
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                for sql in connection.ops.sequence_reset_sql(
                    no_style(), [Ticket, FollowUp, TicketCC, FollowUpAttachment]
                ):
                    cursor.execute(sql)


class GetEmailCommonTests(MailFixtureTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()

    def setUp(self):
        self.queue_public = Queue.objects.create(title="Test", slug="test")
        self.logger = logging.getLogger("helpdesk")

    # 测试命令行选项语法正确。
    def test_get_email_quiet_option(self):
        """
        验证 quiet 选项被正确传递。
        """
        # 分别以 quiet=True 和 False 调用 get_email，确认 handle 正确收到选项。
        for quiet_test_value in [True, False]:
            with mock.patch.object(
                Command, "handle", return_value=None
            ) as mocked_handle:
                call_command("get_email", quiet=quiet_test_value)
                mocked_handle.assert_called_once()
                for _, kwargs in mocked_handle.call_args_list:
                    self.assertEqual(quiet_test_value, (kwargs["quiet"]))

    def test_email_with_blank_body_and_attachment(self):
        """
        验证无正文但有附件的邮件。关联问题：https://github.com/django-helpdesk/django-helpdesk/issues/700
        """
        with open(
            os.path.join(THIS_DIR, "test_files/blank-body-with-attachment.eml"),
            encoding="utf-8",
        ) as fd:
            test_email = fd.read()
            ticket = helpdesk.email.extract_email_metadata(
                test_email, self.queue_public, self.logger
            )
        # 标题因模型字段 max_length 限制而被截断。
        assert ticket.title == (
            "Attachment without body - and a loooooooooooooooooooooooooooooooooo"
            "ooooooooooooooooooooooooooooooooooooooooooooooooooooooooooooooooooo"
            "ooooooooooooooooooooooooooooooooooooooooooooooooooooooooooooooo..."
        )
        self.assertEqual(ticket.description.strip(), "", msg=ticket.description)

    def test_email_with_quoted_printable_body(self):
        """
        验证 quoted-printable 编码正文的邮件。
        """
        with open(
            os.path.join(THIS_DIR, "test_files/quoted_printable.eml"), encoding="utf-8"
        ) as fd:
            test_email = fd.read()
            ticket = helpdesk.email.extract_email_metadata(
                test_email, self.queue_public, self.logger
            )
        self.assertEqual(ticket.title, "Český test")
        self.assertEqual(
            ticket.description, "Tohle je test českých písmen odeslaných z gmailu."
        )
        followups = FollowUp.objects.filter(ticket=ticket)
        self.assertEqual(len(followups), 1)
        followup = followups[0]
        attachments = FollowUpAttachment.objects.filter(followup=followup)
        self.assertEqual(len(attachments), 1)
        attachment = attachments[0]
        self.assertIn(
            '<div dir="ltr">Tohle je test českých písmen odeslaných z gmailu.</div>\n',
            attachment.file.read().decode("utf-8"),
        )

    def test_email_with_8bit_encoding_and_utf_8(self):
        """
        验证 8bit 传输编码与 UTF-8 字符集邮件。关联问题：https://github.com/django-helpdesk/django-helpdesk/issues/732
        """
        with open(
            os.path.join(THIS_DIR, "test_files/all-special-chars.eml"), encoding="utf-8"
        ) as fd:
            test_email = fd.read()
            ticket = helpdesk.email.extract_email_metadata(
                test_email, self.queue_public, self.logger
            )
        self.assertEqual(ticket.title, "Testovácí email")
        self.assertEqual(ticket.description, "íářčšáíéřášč")

    @override_settings(HELPDESK_FULL_FIRST_MESSAGE_FROM_EMAIL=False)
    def test_email_with_utf_8_non_decodable_sequences(self):
        """
        验证包含无法按 UTF-8 解码序列的邮件。保留完整首封邮件配置为 True 时，转发内容仍应出现在工单描述中；否则仅在 FollowUp.comment 中。此测试的 HTML 与纯文本内容不同，虽不典型，仍为向后兼容而支持。
        """
        with open(
            os.path.join(THIS_DIR, "test_files/utf-nondecodable.eml"), encoding="utf-8"
        ) as fd:
            test_email = fd.read()
        ticket = helpdesk.email.extract_email_metadata(
            test_email, self.queue_public, self.logger
        )
        self.assertEqual(ticket.title, "Fwd: Cyklozaměstnavatel - změna vyhodnocení")
        self.assertIn(
            "prosazuje lepší",
            ticket.description,
            f'Missing text "prosazuje lepší" in description: {ticket.description}',
        )
        followups = FollowUp.objects.filter(ticket=ticket)
        followup = followups[0]
        attachments = FollowUpAttachment.objects.filter(followup=followup)
        attachment = attachments[0]
        self.assertIn("prosazuje lepší", attachment.file.read().decode("utf-8"))

    @override_settings(HELPDESK_FULL_FIRST_MESSAGE_FROM_EMAIL=True)
    def test_email_with_forwarded_message_just_message_stored(self):
        """
        保留完整首封邮件配置为 True 时，转发内容须保留在工单描述；否则仅出现在处理记录评论中。
        """
        with open(
            os.path.join(THIS_DIR, "test_files/forwarded-message.eml"), encoding="utf-8"
        ) as fd:
            test_email = fd.read()
        ticket = helpdesk.email.extract_email_metadata(
            test_email, self.queue_public, self.logger
        )
        self.assertEqual(ticket.title, "Test with original message from GitHub")
        self.assertIn("This is email body", ticket.description)
        self.assertTrue("Hello there!" in ticket.description, ticket.description)
        self.assertTrue(FollowUp.objects.filter(ticket=ticket).count() == 1)

    @override_settings(HELPDESK_FULL_FIRST_MESSAGE_FROM_EMAIL=False)
    def test_email_with_forwarded_message_chained_messages_stored(self):
        """
        保留完整首封邮件配置为 True 时，转发内容须保留在工单描述；否则仅出现在处理记录评论中。
        """
        with open(
            os.path.join(THIS_DIR, "test_files/forwarded-message.eml"), encoding="utf-8"
        ) as fd:
            test_email = fd.read()
        ticket = helpdesk.email.extract_email_metadata(
            test_email, self.queue_public, self.logger
        )
        self.assertEqual(ticket.title, "Test with original message from GitHub")
        self.assertIn("This is email body", ticket.description)
        self.assertTrue("Hello there!" not in ticket.description, ticket.description)
        followups = FollowUp.objects.filter(ticket=ticket).values("comment")
        self.assertTrue(followups.count() == 1)
        self.assertTrue(
            "Hello there!" in followups[0]["comment"], followups[0]["comment"]
        )

    def test_will_delete_ignored_email(self):
        """
        按配置忽略邮件，并抛出正确异常以确保从邮箱删除。
        """
        message, from_meta, _ = utils.generate_text_email(locale="es_ES")
        ignore = IgnoreEmail(
            name="Test Ignore", email_address=from_meta[1], keep_in_mailbox=False
        )
        ignore.save()
        with self.assertRaises(DeleteIgnoredTicketException):
            extract_email_metadata(message.as_string(), self.queue_public, self.logger)

    def test_will_not_delete_ignored_email(self):
        """
        按配置忽略邮件，并抛出正确异常以确保不从邮箱删除。
        """
        message, from_meta, _ = utils.generate_text_email(locale="es_ES")
        ignore = IgnoreEmail(
            name="Test Ignore", email_address=from_meta[1], keep_in_mailbox=True
        )
        ignore.save()
        with self.assertRaises(IgnoreTicketException):
            extract_email_metadata(message.as_string(), self.queue_public, self.logger)

    def test_utf8_filename_attachment(self):
        """
        验证从 Content-Disposition 中正确提取 UTF-8 附件文件名。
        """
        filename = "TeléfonoMañana.txt"
        part = utils.generate_file_mime_part(locale="es_ES", filename=filename)
        files: list[SimpleUploadedFile] = []
        process_as_attachment(part, counter=1, files=files, logger=self.logger)
        sent_file: SimpleUploadedFile = files[0]
        # 提取器会添加部分标识前缀，因此比较末尾内容。
        self.assertTrue(
            sent_file.name.endswith(filename),
            f"Filename extracted does not match: {sent_file.name}",
        )

    def test_wrong_extension_attachment(self):
        """
        无效扩展名附件不应中断邮件处理。
        """
        message, _, _ = utils.generate_multipart_email(
            type_list=["plain", "executable"]
        )

        self.assertEqual(len(mail.outbox), 0)  # @UndefinedVariable

        with self.assertLogs(logger="helpdesk", level="ERROR") as cm:
            extract_email_metadata(message.as_string(), self.queue_public, self.logger)

            self.assertIn(
                "ERROR:helpdesk:['Unsupported file extension: .exe']", cm.output
            )

        self.assertEqual(len(mail.outbox), 1)  # @UndefinedVariable
        self.assertEqual(
            f"[test-1] {message.get('subject')} (Opened)", mail.outbox[0].subject
        )

    def test_multiple_attachments(self):
        """
        验证保存多个附件。
        """
        message, _, _ = utils.generate_multipart_email(
            type_list=["plain", "file", "image"]
        )

        self.assertEqual(len(mail.outbox), 0)  # @UndefinedVariable

        extract_email_metadata(message.as_string(), self.queue_public, self.logger)

        self.assertEqual(len(mail.outbox), 1)  # @UndefinedVariable
        self.assertEqual(
            f"[test-1] {message.get('subject')} (Opened)", mail.outbox[0].subject
        )

        ticket = Ticket.objects.get()
        followup = ticket.followup_set.get()
        self.assertEqual(2, followup.followupattachment_set.count())

    def test_multiple_attachments_with_wrong_extension(self):
        """
        无效扩展名附件不应妨碍其他有效附件保存。
        """
        message, _, _ = utils.generate_multipart_email(
            type_list=["plain", "executable", "file", "executable"]
        )

        self.assertEqual(len(mail.outbox), 0)  # @UndefinedVariable

        with self.assertLogs(logger="helpdesk", level="ERROR") as cm:
            extract_email_metadata(message.as_string(), self.queue_public, self.logger)

            self.assertIn(
                "ERROR:helpdesk:['Unsupported file extension: .exe']", cm.output
            )

        ticket = Ticket.objects.get()
        followup = ticket.followup_set.get()
        self.assertEqual(1, followup.followupattachment_set.count())

    def test_email_with_multipart_as_attachment(self):
        """
        验证将 multipart 邮件附件正确保存为附件。
        """
        att_filename = "email_attachment.eml"
        message, _, _ = utils.generate_multipart_email(type_list=["plain", "html"])
        email_attachment, _, _ = utils.generate_multipart_email(
            type_list=["plain", "html"]
        )
        att_content = email_attachment.as_string()
        message.attach(
            utils.generate_file_mime_part(filename=att_filename, content=att_content)
        )

        extract_email_metadata(message.as_string(), self.queue_public, self.logger)
        self.assertEqual(len(mail.outbox), 1)  # @UndefinedVariable
        self.assertEqual(
            f"[test-1] {message.get('subject')} (Opened)", mail.outbox[0].subject
        )

        ticket = Ticket.objects.get()
        followup = ticket.followup_set.get()

        for att_retrieved in followup.followupattachment_set.all():
            if helpdesk.email.HTML_EMAIL_ATTACHMENT_FILENAME == att_retrieved.filename:
                # 忽略作为附件保存的 HTML 正文。
                continue
            self.assertTrue(
                att_retrieved.filename.endswith(att_filename),
                f"Filename of attached multipart not detected: {att_retrieved.filename}",
            )
            with att_retrieved.file.open("r") as f:
                retrieved_content = f.read()
                self.assertEqual(
                    att_content,
                    retrieved_content,
                    f"Retrieved attachment content different to original :\n\n{att_content}\n\n{retrieved_content}",
                )

    def test_email_with_inline_and_multipart_as_attachments(self):
        """
        验证同时包含内联附件和 multipart 邮件附件的邮件。
        """
        inline_att_filename = "inline_attachment.jpg"
        email_att_filename = "email_attachment2.eml"
        # 创建带 ID 的内联附件，以便正文引用。
        inline_image_id = "liTE5er6Dbnd"
        inline_attachment = utils.generate_image_mime_part(
            locale="en_US",
            imagename=inline_att_filename,
            disposition_primary_type="inline",
        )
        inline_attachment.add_header("X-Attachment-Id", inline_image_id)
        inline_attachment.add_header("Content-ID", "<" + inline_image_id + ">")
        # 创建同时含纯文本和 HTML 部分的邮件。
        alt_email_message = MIMEMultipart("alternative")
        # 创建引用内联附件的纯文本和 HTML 正文。
        plain_body = (
            "Test with inline image: \n[image: " + inline_att_filename + "]\n\n"
        )
        plain_msg = MIMEText(plain_body)
        alt_email_message.attach(plain_msg)
        html_body = (
            '<div><div>Test with inline image: <img src=3D"cid:'
            + inline_image_id
            + '" alt=3D="'
            + inline_att_filename
            + '"><br></div>'
        )
        html_msg = MIMEText(html_body, "html")
        alt_email_message.attach(html_msg)
        # 创建待附加的邮件，并将其加入附件。
        email_to_be_attached, _, _ = utils.generate_multipart_email(
            type_list=["plain", "html"]
        )
        email_as_attachment = MIMEMessage(email_to_be_attached)
        email_as_attachment.add_header(
            "Content-Disposition", "attachment", filename=email_att_filename
        )
        # 创建根 multipart 容器，并添加其他部分。
        related_message = MIMEMultipart("related")
        related_message.attach(alt_email_message)
        related_message.attach(inline_attachment)
        base_message = MIMEMultipart("mixed")
        base_message.attach(related_message)
        base_message.attach(email_as_attachment)
        utils.add_simple_email_headers(
            base_message, locale="en_US", use_short_email=True
        )
        # 将邮件部分交给邮件处理流程。
        extract_email_metadata(base_message.as_string(), self.queue_public, self.logger)

        self.assertEqual(len(mail.outbox), 1)  # @UndefinedVariable
        self.assertEqual(
            f"[test-1] {base_message.get('subject')} (Opened)", mail.outbox[0].subject
        )

        ticket = Ticket.objects.get()
        followup = ticket.followup_set.get()
        # 检查内联内容和附件均作为附件文件保存。
        inline_found = False
        email_attachment_found = False
        for att_retrieved in followup.followupattachment_set.all():
            if helpdesk.email.HTML_EMAIL_ATTACHMENT_FILENAME == att_retrieved.filename:
                # 忽略作为附件保存的 HTML 正文。
                continue
            if att_retrieved.filename.endswith(inline_att_filename):
                inline_found = True
            elif att_retrieved.filename.endswith(email_att_filename):
                email_attachment_found = True
            else:
                self.assertTrue(
                    False,
                    f"Unexpected file in ticket attachments: {att_retrieved.filename}",
                )
        self.assertTrue(
            email_attachment_found,
            f"Email attachment file not found ticket attachments: {email_att_filename}",
        )
        self.assertTrue(
            inline_found, f"Inline file not found in email: {inline_att_filename}"
        )

    def test_email_with_txt_as_attachment_with_simple_alternative_message(self):
        """
        验证带 .txt 邮件附件的邮件，正文 multipart/alternative 直接位于主 multipart/mixed 下，不含 multipart/related。
        """
        email_att_filename = "the_quick_brown_fox.txt"
        # 创建同时含纯文本和 HTML 部分的邮件。
        alt_email_message = MIMEMultipart("alternative")
        # 创建引用内联附件的纯文本和 HTML 正文。
        plain_body = "Is wet birds attached?\n\n"
        plain_msg = MIMEText(plain_body)
        alt_email_message.attach(plain_msg)
        html_body = "<div><div>Is wet birds attached?</div><br></div>"
        html_msg = MIMEText(html_body, "html")
        alt_email_message.attach(html_msg)
        # 创建根 multipart 容器，并添加其他部分。
        base_message = MIMEMultipart("mixed")
        base_message.attach(alt_email_message)
        email_attachment = MIMEText("Wet birds don't fly at night.")
        email_attachment.add_header(
            "Content-Disposition", "attachment", filename=email_att_filename
        )
        base_message.attach(email_attachment)
        utils.add_simple_email_headers(
            base_message, locale="en_US", use_short_email=True
        )
        # 将邮件部分交给邮件处理流程。
        extract_email_metadata(base_message.as_string(), self.queue_public, self.logger)
        self.assertEqual(len(mail.outbox), 1)  # @UndefinedVariable
        # self.assertEqual(f'[test-1] {base_message.get("subject")} (Opened)', mail.outbox[0].subject)

        ticket = Ticket.objects.get()
        followup = ticket.followup_set.get()
        # 检查附件已保存为附件文件。
        email_attachment_found = False
        for att_retrieved in followup.followupattachment_set.all():
            if helpdesk.email.HTML_EMAIL_ATTACHMENT_FILENAME == att_retrieved.filename:
                # 忽略作为附件保存的 HTML 正文。
                continue
            if att_retrieved.filename.endswith(email_att_filename):
                email_attachment_found = True
            else:
                self.assertTrue(
                    False,
                    f"Unexpected file in ticket attachments: {att_retrieved.filename}",
                )
        self.assertTrue(
            email_attachment_found,
            f"Email attachment file not found ticket attachments: {email_att_filename}",
        )

    @override_settings(QUEUE_EMAIL_BOX_UPDATE_ONLY=False)
    def test_email_for_new_ticket_when_setting_allows_create(self):
        """
        QUEUE_EMAIL_BOX_UPDATE_ONLY=False 时，可通过邮件创建新工单。
        """
        message, _, _ = utils.generate_text_email(locale="en_GB")
        ticket = helpdesk.email.extract_email_metadata(
            message.as_string(), self.queue_public, self.logger
        )
        self.assertIsNotNone(ticket, "Ticket not created when it should be.")

    @override_settings(QUEUE_EMAIL_BOX_UPDATE_ONLY=True)
    def test_email_for_no_new_ticket_when_setting_only_allows_update(self):
        """
        QUEUE_EMAIL_BOX_UPDATE_ONLY=True 时，不可通过邮件创建新工单。
        """
        message, _, _ = utils.generate_text_email(locale="es_ES")
        ticket = helpdesk.email.extract_email_metadata(
            message.as_string(), self.queue_public, self.logger
        )
        self.assertIsNone(ticket, f"Ticket was created when it should not be: {ticket}")

    def test_with_attachment_but_no_body_part(self):
        """
        验证没有正文但包含附件的邮件。
        """
        message, _, _ = utils.generate_multipart_email(
            type_list=["image"],
        )
        # 将邮件部分交给邮件处理流程。
        extract_email_metadata(message.as_string(), self.queue_public, self.logger)
        self.assertEqual(len(mail.outbox), 1)  # @UndefinedVariable
        ticket = Ticket.objects.get()
        followup = ticket.followup_set.get()
        # 检查附件已保存为附件文件。
        email_attachment_found = followup.followupattachment_set.exists()
        self.assertTrue(
            email_attachment_found,
            "Email attachment file not found in ticket attachment for empty body.",
        )

    def test_with_attachment_but_empty_body(self):
        """
        验证正文为空但包含附件的邮件。
        """
        message, _, _ = utils.generate_multipart_email(
            type_list=["plain", "image"],
            body="",
        )
        # 将邮件部分交给邮件处理流程。
        extract_email_metadata(message.as_string(), self.queue_public, self.logger)
        self.assertEqual(len(mail.outbox), 1)  # @UndefinedVariable
        ticket = Ticket.objects.get()
        followup = ticket.followup_set.get()
        # 检查附件已保存为附件文件。
        email_attachment_found = followup.followupattachment_set.exists()
        self.assertTrue(
            email_attachment_found,
            "Email attachment file not found in ticket attachment for empty body.",
        )

    @patch("helpdesk.email.get_ticket_id_from_subject_slug")
    @patch("helpdesk.email.create_object_from_email_message")
    def test_ticket_id_lookup_across_queues(
        self, mock_create_object, mock_get_ticket_id
    ):
        """
        验证工单 ID 查找：当前队列找不到时检查其他队列；其他队列匹配则关联该队列；全部不匹配则在原队列创建新工单。
        """
        # 创建额外的测试队列。
        queue_other1 = Queue.objects.create(
            title="Other Queue 1", slug="other1", email_box_type="local"
        )
        queue_other2 = Queue.objects.create(
            title="Other Queue 2", slug="other2", email_box_type="local"
        )

        # 场景一：当前队列找不到工单 ID，其他队列找到。
        mock_get_ticket_id.side_effect = [
            None,  # 在 self.queue_public 中未找到。
            123,  # 在 queue_other1 中找到。
        ]

        # 模拟 Queue.objects.exclude().filter()，返回指定的其他队列。
        with patch("helpdesk.models.Queue.objects") as mock_queue_objects:
            mock_queue_objects.exclude.return_value.filter.return_value = [
                queue_other1,
                queue_other2,
            ]

            message, _, _ = utils.generate_email_with_subject(
                subject="[other1-123] Test Subject"
            )
            ticket = extract_email_metadata(
                message.as_string(), self.queue_public, self.logger
            )

            # 断言先对当前队列、再对 other1 调用主题工单 ID 提取函数。
            mock_get_ticket_id.assert_has_calls(
                [
                    mock.call(self.queue_public.slug, mock.ANY, self.logger),
                    mock.call(queue_other1.slug, mock.ANY, self.logger),
                ]
            )

            # 断言创建函数收到匹配的工单 ID 和其他队列。
            mock_create_object.assert_called_once()
            args, _kwargs = mock_create_object.call_args
            self.assertEqual(args[1], 123)  # 工单 ID 参数。
            self.assertEqual(args[2]["queue"], queue_other1)  # 邮件载荷参数。

        mock_get_ticket_id.reset_mock()
        mock_create_object.reset_mock()

        # 场景二：所有队列都找不到 ID，在原队列创建新工单。
        mock_get_ticket_id.side_effect = [
            None,  # 在 self.queue_public、queue_other1 和 queue_other2 中均未找到。
            None,
            None,
        ]

        with patch("helpdesk.models.Queue.objects") as mock_queue_objects:
            mock_queue_objects.exclude.return_value.filter.return_value = [
                queue_other1,
                queue_other2,
            ]

            message, _, _ = utils.generate_email_with_subject(
                subject="[nonexistent-456] New Ticket Subject"
            )
            ticket = extract_email_metadata(  # noqa
                message.as_string(), self.queue_public, self.logger
            )

            # 断言对所有队列调用主题工单 ID 提取函数。
            mock_get_ticket_id.assert_has_calls(
                [
                    mock.call(self.queue_public.slug, mock.ANY, self.logger),
                    mock.call(queue_other1.slug, mock.ANY, self.logger),
                    mock.call(queue_other2.slug, mock.ANY, self.logger),
                ]
            )

            # 断言创建函数收到空工单 ID 和原始队列。
            mock_create_object.assert_called_once()
            args, _kwargs = mock_create_object.call_args
            self.assertIsNone(args[1])
            self.assertEqual(args[2]["queue"], self.queue_public)


class EmailTaskTests(MailFixtureTestCase):
    def setUp(self):
        self.num_queues = 5
        self.exception_queues = [2, 4]
        self.q_ids = []
        for i in range(self.num_queues):
            q = Queue.objects.create(
                title=f"Test{i + 1}",
                slug=f"test{i + 1}",
                email_box_type="local",
                allow_email_submission=True,
            )
            self.q_ids.append(q.id)
        self.logger = logging.getLogger("helpdesk")

    def test_get_email_with_debug_to_stdout_option(self):
        """
        测试 debug_to_stdout 选项。
        """
        # 分别以 debug_to_stdout=True 和 False 调用，确认 handle 正确接收选项。
        for debug_to_stdout in [True, False]:
            with mock.patch.object(
                Command, "handle", return_value=None
            ) as mocked_handle:
                call_command(
                    "get_email", "--debug_to_stdout"
                ) if debug_to_stdout else call_command("get_email")
                mocked_handle.assert_called_once()
                for _, kwargs in mocked_handle.call_args_list:
                    self.assertEqual(debug_to_stdout, (kwargs["debug_to_stdout"]))

    @patch("helpdesk.email.process_queue")
    def test_get_email_with_queue_failure(self, mocked_process_queue):
        """
        指定队列处理异常时，仍应继续处理其他队列。
        """
        ret_values = [
            Exception(f"Error Q{i};") if (i in self.exception_queues) else None
            for i in range(1, self.num_queues + 1)
        ]
        mocked_process_queue.side_effect = ret_values
        call_command(
            "get_email",
            "--debug_to_stdout",
        )
        self.assertEqual(mocked_process_queue.call_count, self.num_queues)
        not_processed_count = Queue.objects.filter(
            email_box_type__isnull=False,
            allow_email_submission=True,
            email_box_last_check__isnull=True,
        ).count()
        self.assertEqual(
            not_processed_count,
            len(self.exception_queues),
            "Incorrect number of queues that did not get processed due to a forced exception.",
        )


class GetEmailParametricTemplate:
    """
    在不同邮件获取方式和 SOCKS 配置下检查基本邮件功能。
    """

    def setUp(self):
        self.temp_logdir = mkdtemp()
        kwargs = {
            "title": "Basic Queue",
            "slug": "QQ",
            "allow_public_submission": True,
            "allow_email_submission": True,
            "email_box_type": self.method,
            "logging_dir": self.temp_logdir,
            "logging_type": "none",
        }

        if self.method == "local":
            kwargs["email_box_local_dir"] = "/var/lib/mail/helpdesk/"
        else:
            kwargs["email_box_host"] = unrouted_email_server
            kwargs["email_box_port"] = unused_port

        if self.socks:
            kwargs["socks_proxy_type"] = self.socks
            kwargs["socks_proxy_host"] = unrouted_socks_server
            kwargs["socks_proxy_port"] = unused_port

        self.queue_public = Queue.objects.create(**kwargs)

        self.token = {
            "token_type": "Bearer",
            "access_token": "asdfoiw37850234lkjsdfsdf",
            "refresh_token": "sldvafkjw34509s8dfsdf",
            "expires_in": "3600",
            "expires_at": fake_time + 3600,
        }
        self.client_id = "foo"
        self.client = BackendApplicationClient(self.client_id)

    def tearDown(self):
        rmtree(self.temp_logdir)

    def test_read_plain_email(self):
        """
        从队列读取纯文本邮件并创建工单；针对每种邮件来源模拟符合协议格式、包含测试数据的后端响应。
        """
        # 示例邮件文本来自 Django 文档。
        # https://docs.djangoproject.com/en/1.10/ref/unicode/
        test_email_from = "Arnbjörg Ráðormsdóttir <arnbjorg@example.com>"
        test_email_subject = "My visit to Sør-Trøndelag"
        test_email_body = "Unicode helpdesk comment with an s-hat (ŝ) via email."
        test_email = (
            "To: helpdesk@example.com\nFrom: "
            + test_email_from
            + "\nSubject: "
            + test_email_subject
            + "\n\n"
            + test_email_body
        )
        test_mail_len = len(test_email)

        if self.socks:
            from socks import ProxyConnectionError

            with self.assertRaisesRegex(
                ProxyConnectionError, f"{unrouted_socks_server}:{unused_port}"
            ):
                call_command("get_email")

        else:
            # 测试从本地目录读取邮件。
            if self.method == "local":
                with (
                    mock.patch("os.listdir") as mocked_listdir,
                    mock.patch("helpdesk.email.isfile") as mocked_isfile,
                    mock.patch("builtins.open", mock.mock_open(read_data=test_email)),
                    mock.patch("os.unlink"),
                ):
                    mocked_isfile.return_value = True
                    mocked_listdir.return_value = ["filename1", "filename2"]

                    call_command("get_email")

                    mocked_listdir.assert_called_with("/var/lib/mail/helpdesk/")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename1")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename2")

            elif self.method == "pop3":
                # 按 RFC 1939 模拟 poplib.POP3 的 list 和 retr 响应。
                pop3_emails = {
                    "1": ("+OK", test_email.split("\n")),
                    "2": ("+OK", test_email.split("\n")),
                }
                pop3_mail_list = (
                    "+OK 2 messages",
                    (f"1 {test_mail_len}", f"2 {test_mail_len}"),
                )
                mocked_poplib_server = mock.Mock()
                mocked_poplib_server.list = mock.Mock(return_value=pop3_mail_list)
                mocked_poplib_server.retr = mock.Mock(
                    side_effect=lambda x: pop3_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.poplib", autospec=True
                ) as mocked_poplib:
                    mocked_poplib.POP3 = mock.Mock(return_value=mocked_poplib_server)
                    call_command("get_email")

            elif self.method == "imap":
                # 按 RFC 3501 模拟 imaplib.IMAP4 的 search 和 fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", test_email),)),
                    "2": ("OK", (("2", test_email),)),
                }
                imap_mail_list = ("OK", ("1 2",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.imaplib", autospec=True
                ) as mocked_imaplib:
                    mocked_imaplib.IMAP4 = mock.Mock(return_value=mocked_imaplib_server)
                    call_command("get_email")

            elif self.method == "oauth":
                # 模拟 oauthlib 会话和 requests OAuth 后端客户端，再按 RFC 3501 模拟 IMAP search、fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", test_email),)),
                    "2": ("OK", (("2", test_email),)),
                }
                imap_mail_list = ("OK", ("1 2",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )

                mocked_oauth_backend_client = mock.Mock()
                with mock.patch(
                    "helpdesk.email.oauth2lib", autospec=True
                ) as mocked_oauth2lib:
                    mocked_oauth2lib.BackendApplicationClient = mock.Mock(
                        return_value=mocked_oauth_backend_client
                    )

                    mocked_oauth_session = mock.Mock()
                    mocked_oauth_session.fetch_token = mock.Mock(return_value={})

                    with mock.patch(
                        "helpdesk.email.requests_oauthlib", autospec=True
                    ) as mocked_requests_oauthlib:
                        mocked_requests_oauthlib.OAuth2Session = mock.Mock(
                            return_value=mocked_oauth_session
                        )

                        with mock.patch(
                            "helpdesk.email.imaplib", autospec=True
                        ) as mocked_imaplib:
                            mocked_imaplib.IMAP4 = mock.Mock(
                                return_value=mocked_imaplib_server
                            )

                            call_command("get_email")

            ticket1 = get_object_or_404(Ticket, pk=1)
            self.assertEqual(ticket1.ticket_for_url, f"QQ-{ticket1.id}")
            self.assertEqual(ticket1.title, test_email_subject)
            self.assertEqual(ticket1.description, test_email_body)

            ticket2 = get_object_or_404(Ticket, pk=2)
            self.assertEqual(ticket2.ticket_for_url, f"QQ-{ticket2.id}")
            self.assertEqual(ticket2.title, test_email_subject)
            self.assertEqual(ticket2.description, test_email_body)

    def test_commas_in_mail_headers(self):
        """
        验证邮件头中以 UTF-8 编码的逗号正确解码，参见问题 #832。
        """
        # 按 RFC 标准格式构造发件人，并覆盖 last_name，确保包含非 ASCII 字符。
        test_email_from_meta = utils.generate_email_address(
            "fr_FR", last_name_override="Bouissières"
        )
        test_email_subject = "Commas in From lines"
        test_email_body = "Testing commas in from email UTF-8."
        test_email = (
            "To: helpdesk@example.com\nFrom: "
            + test_email_from_meta[0]
            + "\nSubject: "
            + test_email_subject
            + "\n\n"
            + test_email_body
        )
        test_mail_len = len(test_email)

        if self.socks:
            from socks import ProxyConnectionError

            with self.assertRaisesRegex(
                ProxyConnectionError, f"{unrouted_socks_server}:{unused_port}"
            ):
                call_command("get_email")

        else:
            # 测试从本地目录读取邮件。
            if self.method == "local":
                with (
                    mock.patch("os.listdir") as mocked_listdir,
                    mock.patch("helpdesk.email.isfile") as mocked_isfile,
                    mock.patch("builtins.open", mock.mock_open(read_data=test_email)),
                    mock.patch("os.unlink"),
                ):
                    mocked_isfile.return_value = True
                    mocked_listdir.return_value = ["filename1", "filename2"]

                    call_command("get_email")

                    mocked_listdir.assert_called_with("/var/lib/mail/helpdesk/")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename1")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename2")

            elif self.method == "pop3":
                # 按 RFC 1939 模拟 poplib.POP3 的 list 和 retr 响应。
                pop3_emails = {
                    "1": ("+OK", test_email.split("\n")),
                    "2": ("+OK", test_email.split("\n")),
                }
                pop3_mail_list = (
                    "+OK 2 messages",
                    (f"1 {test_mail_len}", f"2 {test_mail_len}"),
                )
                mocked_poplib_server = mock.Mock()
                mocked_poplib_server.list = mock.Mock(return_value=pop3_mail_list)
                mocked_poplib_server.retr = mock.Mock(
                    side_effect=lambda x: pop3_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.poplib", autospec=True
                ) as mocked_poplib:
                    mocked_poplib.POP3 = mock.Mock(return_value=mocked_poplib_server)
                    call_command("get_email")

            elif self.method == "imap":
                # 按 RFC 3501 模拟 imaplib.IMAP4 的 search 和 fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", test_email),)),
                    "2": ("OK", (("2", test_email),)),
                }
                imap_mail_list = ("OK", ("1 2",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.imaplib", autospec=True
                ) as mocked_imaplib:
                    mocked_imaplib.IMAP4 = mock.Mock(return_value=mocked_imaplib_server)
                    call_command("get_email")

            elif self.method == "oauth":
                # 模拟 oauthlib 会话和 requests OAuth 后端客户端，再按 RFC 3501 模拟 IMAP search、fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", test_email),)),
                    "2": ("OK", (("2", test_email),)),
                }
                imap_mail_list = ("OK", ("1 2",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )

                mocked_oauth_backend_client = mock.Mock()
                with mock.patch(
                    "helpdesk.email.oauth2lib", autospec=True
                ) as mocked_oauth2lib:
                    mocked_oauth2lib.BackendApplicationClient = mock.Mock(
                        return_value=mocked_oauth_backend_client
                    )

                    mocked_oauth_session = mock.Mock()
                    mocked_oauth_session.fetch_token = mock.Mock(return_value={})

                    with mock.patch(
                        "helpdesk.email.requests_oauthlib", autospec=True
                    ) as mocked_requests_oauthlib:
                        mocked_requests_oauthlib.OAuth2Session = mock.Mock(
                            return_value=mocked_oauth_session
                        )

                        with mock.patch(
                            "helpdesk.email.imaplib", autospec=True
                        ) as mocked_imaplib:
                            mocked_imaplib.IMAP4 = mock.Mock(
                                return_value=mocked_imaplib_server
                            )

                            call_command("get_email")

            ticket1 = get_object_or_404(Ticket, pk=1)
            self.assertEqual(ticket1.ticket_for_url, f"QQ-{ticket1.id}")
            self.assertEqual(ticket1.submitter_email, test_email_from_meta[1])
            self.assertEqual(ticket1.title, test_email_subject)
            self.assertEqual(ticket1.description, test_email_body)

            ticket2 = get_object_or_404(Ticket, pk=2)
            self.assertEqual(ticket2.ticket_for_url, f"QQ-{ticket2.id}")
            self.assertEqual(ticket2.submitter_email, test_email_from_meta[1])
            self.assertEqual(ticket2.title, test_email_subject)
            self.assertEqual(ticket2.description, test_email_body)

    def test_read_email_with_template_tag(self):
        """
        从队列读取含 Django 模板标签的纯文本邮件并创建工单；对各邮件来源模拟真实格式响应。
        """
        # 示例邮件文本来自 Django 文档。
        # https://docs.djangoproject.com/en/1.10/ref/unicode/
        test_email_from = "Arnbjörg Ráðormsdóttir <arnbjorg@example.com>"
        test_email_subject = "My visit to Sør-Trøndelag"
        test_email_body = (
            "Reporting some issue with the template tag: {% if helpdesk %}."
        )
        test_email = (
            "To: helpdesk@example.com\nFrom: "
            + test_email_from
            + "\nSubject: "
            + test_email_subject
            + "\n\n"
            + test_email_body
        )
        test_mail_len = len(test_email)

        if self.socks:
            from socks import ProxyConnectionError

            with self.assertRaisesRegex(
                ProxyConnectionError, f"{unrouted_socks_server}:{unused_port}"
            ):
                call_command("get_email")

        else:
            # 测试从本地目录读取邮件。
            if self.method == "local":
                with (
                    mock.patch("os.listdir") as mocked_listdir,
                    mock.patch("helpdesk.email.isfile") as mocked_isfile,
                    mock.patch("builtins.open", mock.mock_open(read_data=test_email)),
                    mock.patch("os.unlink"),
                ):
                    mocked_isfile.return_value = True
                    mocked_listdir.return_value = ["filename1", "filename2"]

                    call_command("get_email")

                    mocked_listdir.assert_called_with("/var/lib/mail/helpdesk/")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename1")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename2")

            elif self.method == "pop3":
                # 按 RFC 1939 模拟 poplib.POP3 的 list 和 retr 响应。
                pop3_emails = {
                    "1": ("+OK", test_email.split("\n")),
                    "2": ("+OK", test_email.split("\n")),
                }
                pop3_mail_list = (
                    "+OK 2 messages",
                    (f"1 {test_mail_len}", f"2 {test_mail_len}"),
                )
                mocked_poplib_server = mock.Mock()
                mocked_poplib_server.list = mock.Mock(return_value=pop3_mail_list)
                mocked_poplib_server.retr = mock.Mock(
                    side_effect=lambda x: pop3_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.poplib", autospec=True
                ) as mocked_poplib:
                    mocked_poplib.POP3 = mock.Mock(return_value=mocked_poplib_server)
                    call_command("get_email")

            elif self.method == "imap":
                # 按 RFC 3501 模拟 imaplib.IMAP4 的 search 和 fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", test_email),)),
                    "2": ("OK", (("2", test_email),)),
                }
                imap_mail_list = ("OK", ("1 2",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.imaplib", autospec=True
                ) as mocked_imaplib:
                    mocked_imaplib.IMAP4 = mock.Mock(return_value=mocked_imaplib_server)
                    call_command("get_email")

            elif self.method == "oauth":
                # 模拟 oauthlib 会话和 requests OAuth 后端客户端，再按 RFC 3501 模拟 IMAP search、fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", test_email),)),
                    "2": ("OK", (("2", test_email),)),
                }
                imap_mail_list = ("OK", ("1 2",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )

                mocked_oauth_backend_client = mock.Mock()
                with mock.patch(
                    "helpdesk.email.oauth2lib", autospec=True
                ) as mocked_oauth2lib:
                    mocked_oauth2lib.BackendApplicationClient = mock.Mock(
                        return_value=mocked_oauth_backend_client
                    )

                    mocked_oauth_session = mock.Mock()
                    mocked_oauth_session.fetch_token = mock.Mock(return_value={})

                    with mock.patch(
                        "helpdesk.email.requests_oauthlib", autospec=True
                    ) as mocked_requests_oauthlib:
                        mocked_requests_oauthlib.OAuth2Session = mock.Mock(
                            return_value=mocked_oauth_session
                        )

                        with mock.patch(
                            "helpdesk.email.imaplib", autospec=True
                        ) as mocked_imaplib:
                            mocked_imaplib.IMAP4 = mock.Mock(
                                return_value=mocked_imaplib_server
                            )

                            call_command("get_email")

            ticket1 = get_object_or_404(Ticket, pk=1)
            self.assertEqual(ticket1.ticket_for_url, f"QQ-{ticket1.id}")
            self.assertEqual(ticket1.title, test_email_subject)
            self.assertEqual(ticket1.description, test_email_body)

            ticket2 = get_object_or_404(Ticket, pk=2)
            self.assertEqual(ticket2.ticket_for_url, f"QQ-{ticket2.id}")
            self.assertEqual(ticket2.title, test_email_subject)
            self.assertEqual(ticket2.description, test_email_body)

    def test_read_html_multipart_email(self):
        """
        从队列读取同时包含 HTML 与纯文本的 multipart MIME 邮件并创建工单；对各来源模拟真实格式响应。
        """
        # 示例邮件文本来自 Python 文档。
        # https://docs.python.org/3/library/email-examples.html
        me = "my@example.com"
        you = "your@example.com"
        # 抄送邮箱需按字母排序验证。实现使用集合，应转为列表并排序，才能确保测试顺序稳定。
        cc_one = "nobody@example.com"
        cc_two = "other@example.com"
        cc = cc_one + ", " + cc_two
        subject = "Link"
        # 创建邮件容器，正确 MIME 类型为 multipart/alternative。
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = me
        msg["To"] = you
        msg["Cc"] = cc
        # 创建纯文本和 HTML 两种正文。
        text = "Hi!\nHow are you?\nHere is the link you wanted:\nhttps://www.python.org"
        html = """\
        <html>
        <head></head>
        <body>
            <p>Hi!<br>
            How are you?<br>
            Here is the <a href="https://www.python.org">link</a> you wanted.
            </p>
        </body>
        </html>
        """
        # 记录两部分 MIME 类型：text/plain 和 text/html。
        part1 = MIMEText(text, "plain")
        part2 = MIMEText(html, "html")
        # 将各部分加入邮件容器。按 RFC 2046，multipart 最后一个部分优先级最高，此处为 HTML。
        msg.attach(part1)
        msg.attach(part2)

        test_mail_len = len(msg)

        if self.socks:
            from socks import ProxyConnectionError

            with self.assertRaisesRegex(
                ProxyConnectionError, f"{unrouted_socks_server}:{unused_port}"
            ):
                call_command("get_email")

        else:
            # 测试从本地目录读取邮件。
            if self.method == "local":
                with (
                    mock.patch("os.listdir") as mocked_listdir,
                    mock.patch("helpdesk.email.isfile") as mocked_isfile,
                    mock.patch(
                        "builtins.open", mock.mock_open(read_data=msg.as_string())
                    ),
                    mock.patch("os.unlink"),
                ):
                    mocked_isfile.return_value = True
                    mocked_listdir.return_value = ["filename1", "filename2"]

                    call_command("get_email")

                    mocked_listdir.assert_called_with("/var/lib/mail/helpdesk/")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename1")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename2")

            elif self.method == "pop3":
                # 按 RFC 1939 模拟 poplib.POP3 的 list 和 retr 响应。
                pop3_emails = {
                    "1": ("+OK", msg.as_string().split("\n")),
                    "2": ("+OK", msg.as_string().split("\n")),
                }
                pop3_mail_list = (
                    "+OK 2 messages",
                    (f"1 {test_mail_len}", f"2 {test_mail_len}"),
                )
                mocked_poplib_server = mock.Mock()
                mocked_poplib_server.list = mock.Mock(return_value=pop3_mail_list)
                mocked_poplib_server.retr = mock.Mock(
                    side_effect=lambda x: pop3_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.poplib", autospec=True
                ) as mocked_poplib:
                    mocked_poplib.POP3 = mock.Mock(return_value=mocked_poplib_server)
                    call_command("get_email")

            elif self.method == "imap":
                # 按 RFC 3501 模拟 imaplib.IMAP4 的 search 和 fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", msg.as_string()),)),
                    "2": ("OK", (("2", msg.as_string()),)),
                }
                imap_mail_list = ("OK", ("1 2",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.imaplib", autospec=True
                ) as mocked_imaplib:
                    mocked_imaplib.IMAP4 = mock.Mock(return_value=mocked_imaplib_server)
                    call_command("get_email")

            elif self.method == "oauth":
                # 模拟 oauthlib 会话和 requests OAuth 后端客户端，再按 RFC 3501 模拟 IMAP search、fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", msg.as_string()),)),
                    "2": ("OK", (("2", msg.as_string()),)),
                }
                imap_mail_list = ("OK", ("1 2",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )

                mocked_oauth_backend_client = mock.Mock()
                with mock.patch(
                    "helpdesk.email.oauth2lib", autospec=True
                ) as mocked_oauth2lib:
                    mocked_oauth2lib.BackendApplicationClient = mock.Mock(
                        return_value=mocked_oauth_backend_client
                    )

                    mocked_oauth_session = mock.Mock()
                    mocked_oauth_session.fetch_token = mock.Mock(return_value={})

                    with mock.patch(
                        "helpdesk.email.requests_oauthlib", autospec=True
                    ) as mocked_requests_oauthlib:
                        mocked_requests_oauthlib.OAuth2Session = mock.Mock(
                            return_value=mocked_oauth_session
                        )

                        with mock.patch(
                            "helpdesk.email.imaplib", autospec=True
                        ) as mocked_imaplib:
                            mocked_imaplib.IMAP4 = mock.Mock(
                                return_value=mocked_imaplib_server
                            )

                            call_command("get_email")

            ticket1 = get_object_or_404(Ticket, pk=1)
            self.assertEqual(ticket1.ticket_for_url, f"QQ-{ticket1.id}")
            self.assertEqual(ticket1.title, subject)
            # 纯文本应成为工单描述。
            self.assertEqual(ticket1.description, text)
            # HTML MIME 部分应作为附件关联到处理记录。
            followup1 = get_object_or_404(FollowUp, pk=1)
            self.assertEqual(followup1.ticket.id, 1)
            attach1 = get_object_or_404(FollowUpAttachment, pk=1)
            self.assertEqual(attach1.followup.id, 1)
            self.assertEqual(attach1.filename, "email_html_body.txt")
            cc0 = get_object_or_404(TicketCC, pk=1)
            self.assertEqual(cc0.email, you)
            cc1 = get_object_or_404(TicketCC, pk=2)
            self.assertEqual(cc1.email, cc_one)
            cc2 = get_object_or_404(TicketCC, pk=3)
            self.assertEqual(cc2.email, cc_two)
            self.assertEqual(len(TicketCC.objects.filter(ticket=1)), 3)

            ticket2 = get_object_or_404(Ticket, pk=2)
            self.assertEqual(ticket2.ticket_for_url, f"QQ-{ticket2.id}")
            self.assertEqual(ticket2.title, subject)
            # 纯文本应成为工单描述。
            self.assertEqual(ticket2.description, text)
            # HTML MIME 部分应作为附件关联到处理记录。
            followup2 = get_object_or_404(FollowUp, pk=2)
            self.assertEqual(followup2.ticket.id, 2)
            attach2 = get_object_or_404(FollowUpAttachment, pk=2)
            self.assertEqual(attach2.followup.id, 2)
            self.assertEqual(attach2.filename, "email_html_body.txt")

    def test_read_pgp_signed_email(self):
        """
        读取 PGP 签名邮件，验证 Base64 和 PGP 签名处理正确。
        """
        # 示例邮件来自 GitHub 问题 #567。
        with open(os.path.join(THIS_DIR, "test_files/pgp.eml"), encoding="utf-8") as fd:
            test_email = fd.read()
        test_mail_len = len(test_email)

        if self.socks:
            from socks import ProxyConnectionError

            with self.assertRaisesRegex(
                ProxyConnectionError, f"{unrouted_socks_server}:{unused_port}"
            ):
                call_command("get_email")

        else:
            # 测试从本地目录读取邮件。
            if self.method == "local":
                with (
                    mock.patch("os.listdir") as mocked_listdir,
                    mock.patch("helpdesk.email.isfile") as mocked_isfile,
                    mock.patch("builtins.open", mock.mock_open(read_data=test_email)),
                    mock.patch("os.unlink"),
                ):
                    mocked_isfile.return_value = True
                    mocked_listdir.return_value = ["filename1"]

                    call_command("get_email")

                    mocked_listdir.assert_called_with("/var/lib/mail/helpdesk/")
                    mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename1")

            elif self.method == "pop3":
                # 按 RFC 1939 模拟 poplib.POP3 的 list 和 retr 响应。
                pop3_emails = {
                    "1": ("+OK", test_email.split("\n")),
                }
                pop3_mail_list = ("+OK 1 message", (f"1 {test_mail_len}"))
                mocked_poplib_server = mock.Mock()
                mocked_poplib_server.list = mock.Mock(return_value=pop3_mail_list)
                mocked_poplib_server.retr = mock.Mock(
                    side_effect=lambda x: pop3_emails["1"]
                )
                with mock.patch(
                    "helpdesk.email.poplib", autospec=True
                ) as mocked_poplib:
                    mocked_poplib.POP3 = mock.Mock(return_value=mocked_poplib_server)
                    call_command("get_email")

            elif self.method == "imap":
                # 按 RFC 3501 模拟 imaplib.IMAP4 的 search 和 fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", test_email),)),
                }
                imap_mail_list = ("OK", ("1",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )
                with mock.patch(
                    "helpdesk.email.imaplib", autospec=True
                ) as mocked_imaplib:
                    mocked_imaplib.IMAP4 = mock.Mock(return_value=mocked_imaplib_server)
                    call_command("get_email")

            elif self.method == "oauth":
                # 模拟 oauthlib 会话和 requests OAuth 后端客户端，再按 RFC 3501 模拟 IMAP search、fetch 响应。
                imap_emails = {
                    "1": ("OK", (("1", test_email),)),
                }
                imap_mail_list = ("OK", ("1",))
                mocked_imaplib_server = mock.Mock()
                mocked_imaplib_server.search = mock.Mock(return_value=imap_mail_list)
                # 忽略第二个参数，因为数据项或 MIME 部分固定为 RFC822。
                mocked_imaplib_server.fetch = mock.Mock(
                    side_effect=lambda x, _: imap_emails[x]
                )

                mocked_oauth_backend_client = mock.Mock()
                with mock.patch(
                    "helpdesk.email.oauth2lib", autospec=True
                ) as mocked_oauth2lib:
                    mocked_oauth2lib.BackendApplicationClient = mock.Mock(
                        return_value=mocked_oauth_backend_client
                    )

                    mocked_oauth_session = mock.Mock()
                    mocked_oauth_session.fetch_token = mock.Mock(return_value={})

                    with mock.patch(
                        "helpdesk.email.requests_oauthlib", autospec=True
                    ) as mocked_requests_oauthlib:
                        mocked_requests_oauthlib.OAuth2Session = mock.Mock(
                            return_value=mocked_oauth_session
                        )

                        with mock.patch(
                            "helpdesk.email.imaplib", autospec=True
                        ) as mocked_imaplib:
                            mocked_imaplib.IMAP4 = mock.Mock(
                                return_value=mocked_imaplib_server
                            )

                            call_command("get_email")

            ticket1 = get_object_or_404(Ticket, pk=1)
            self.assertEqual(ticket1.ticket_for_url, f"QQ-{ticket1.id}")
            self.assertEqual(
                ticket1.title, "example email that crashes django-helpdesk get_email"
            )
            self.assertEqual(
                ticket1.description,
                """hi, thanks for looking into this :)\n\nhttps://github.com/django-helpdesk/django-helpdesk/issues/567#issuecomment-342954233""",
            )
            # MIME 部分应作为附件关联到处理记录。
            followup1 = get_object_or_404(FollowUp, pk=1)
            self.assertEqual(followup1.ticket.id, 1)
            attach1 = get_object_or_404(FollowUpAttachment, pk=1)
            self.assertEqual(attach1.followup.id, 1)
            self.assertEqual(attach1.filename, "part-1_signature.asc")
            self.assertEqual(
                attach1.file.read(),
                b"""-----BEGIN PGP SIGNATURE-----

iQIcBAEBCAAGBQJaA3dnAAoJELBLc7QPITnLN54P/3Zsu7+AIQWDFTvziJfCqswG
u99fG+iWa6ER+iuZG0YU1BdIxIjSKt1pvqB0yXITlT9FCdf1zc0pmeJ08I0a5pVa
iaym5prVUro5BNQ6Vqoo0jvOCKNrACtFNv85zDzXbPNP8TrUss41U+ackPHkOHov
cmJ5YZFQebYXXpibFSIDimVGfwI57vyTWvolttZFLSI1mgGX7MvHaKh253QLdXIo
EUih40rOw3f/nYPEKyW8QA72ImBsZdcZI5buiiCC1bgMkKSFSNAFiIanYEpGNMnO
3zYKBpbpBhnWSi5orwx47/v4/Yb/qVr5ppuV23+YoMfEGT8cHPTAdYpnpE27ByAv
jvpxKEwmkUzD1WxOmQdCcPJPyWz1OBUVvjj0nn0Espnz8V8esl9+IFs739lpFBHu
fWWA315LTmIJMGH5Ujf4myiQeXDo6Gsy6WhE13q7MKTq3tnyi5dJG9GJCBf646dL
RwcDf9O7MvKSV2kSPmryLnUF7D+2fva+Cy+CvJDVJCo5zr4ucXPXZ4htpI6Pjpd5
oPHvbqxSCMJrQ7eAFTYmBNGauSyr0XvGM1qmHBZD/laQEJHYgLT2ILrymZhVDHtK
W7tXhGjMoUvqAxiKkmG3UHFqN4k3EYo13PwoOWyJHD1M9ArbX/Sk9l8DDguCh3DW
a9eiiQ+3V1v+7wWHXCzq
=6JeP
-----END PGP SIGNATURE-----
""",
            )
            # 这里是否应该使用 application/pgp-signature？
            # self.assertEqual(attach1.mime_type, 'text/plain')


class GetEmailCCHandling(MailFixtureTestCase):
    """
    检查邮件抄送处理，需要独立测试环境。
    """

    def setUp(self):
        self.temp_logdir = mkdtemp()

        kwargs = {
            "title": "CC Queue",
            "slug": "CC",
            "allow_public_submission": True,
            "allow_email_submission": True,
            "email_address": "queue@example.com",
            "email_box_type": "local",
            "email_box_local_dir": "/var/lib/mail/helpdesk/",
            "logging_dir": self.temp_logdir,
            "logging_type": "none",
        }
        self.queue_public = Queue.objects.create(**kwargs)

        user1_kwargs = {
            "username": "staff",
            "email": "staff@example.com",
            "password": make_password("Test1234"),
            "is_staff": True,
            "is_superuser": False,
            "is_active": True,
        }
        self.staff_user = User.objects.create(**user1_kwargs)

        user2_kwargs = {
            "username": "assigned",
            "email": "assigned@example.com",
            "password": make_password("Test1234"),
            "is_staff": True,
            "is_superuser": False,
            "is_active": True,
        }
        self.assigned_user = User.objects.create(**user2_kwargs)

        user3_kwargs = {
            "username": "observer",
            "email": "observer@example.com",
            "password": make_password("Test1234"),
            "is_staff": True,
            "is_superuser": False,
            "is_active": True,
        }
        self.observer_user = User.objects.create(**user3_kwargs)

        ticket_kwargs = {
            "title": "Original Ticket",
            "queue": self.queue_public,
            "submitter_email": "submitter@example.com",
            "assigned_to": self.assigned_user,
            "status": 1,
        }
        self.original_ticket = Ticket.objects.create(**ticket_kwargs)

        cc_kwargs = {
            "ticket": self.original_ticket,
            "user": self.staff_user,
            "can_view": True,
            "can_update": True,
        }
        self.original_cc = TicketCC.objects.create(**cc_kwargs)

    def tearDown(self):
        rmtree(self.temp_logdir)

    def test_read_email_cc(self):
        """
        读取纯文本邮件并追加到工单，重点验证抄送地址处理。
        """
        # 先确认测试工单存在。
        ticket1 = get_object_or_404(Ticket, pk=1)
        self.assertEqual(ticket1.ticket_for_url, "CC-1")
        self.assertEqual(ticket1.title, "Original Ticket")
        # 当前仅 staff_user 为抄送用户。
        self.assertEqual(len(TicketCC.objects.filter(ticket=1)), 1)
        ccstaff = get_object_or_404(TicketCC, pk=1)
        self.assertEqual(ccstaff.user, User.objects.get(username="staff"))
        self.assertEqual(ticket1.assigned_to, User.objects.get(username="assigned"))
        # 示例邮件文本来自 Django 文档。
        # https://docs.djangoproject.com/en/1.10/ref/unicode/
        test_email_from = "submitter@example.com"
        # 抄送地址需按字母顺序验证；实现使用集合，转成列表并排序才能确保测试稳定。
        test_email_cc_one = "Alice Ráðormsdóttir <alice@example.com>"
        test_email_cc_two = "nobody@example.com"
        test_email_cc_three = "other@example.com"
        test_email_cc_four = "someone@example.com"
        ticket_user_emails = "assigned@example.com, staff@example.com, submitter@example.com, observer@example.com, queue@example.com"
        test_email_subject = "[CC-1] My visit to Sør-Trøndelag"
        test_email_body = "Unicode helpdesk comment with an s-hat (ŝ) via email."
        test_email = (
            "To: queue@example.com\nCc: "
            + test_email_cc_one
            + ", "
            + test_email_cc_one
            + ", "
            + test_email_cc_two
            + ", "
            + test_email_cc_three
            + "\nCC: "
            + test_email_cc_one
            + ", "
            + test_email_cc_three
            + ", "
            + test_email_cc_four
            + ", "
            + ticket_user_emails
            + "\nFrom: "
            + test_email_from
            + "\nSubject: "
            + test_email_subject
            + "\n\n"
            + test_email_body
        )

        with (
            mock.patch("os.listdir") as mocked_listdir,
            mock.patch("helpdesk.email.isfile") as mocked_isfile,
            mock.patch("builtins.open", mock.mock_open(read_data=test_email)),
            mock.patch("os.unlink"),
        ):
            mocked_isfile.return_value = True
            mocked_listdir.return_value = ["filename1"]

            call_command("get_email")

            mocked_listdir.assert_called_with("/var/lib/mail/helpdesk/")
            mocked_isfile.assert_any_call("/var/lib/mail/helpdesk/filename1")
        # 处理完成后有 9 个不同的抄送邮箱。
        self.assertEqual(len(TicketCC.objects.filter(ticket=1)), 9)
        # 确认没有重复记录，工作人员和提交人也没有被重复添加为邮箱形式的 TicketCC。
        cc1 = get_object_or_404(TicketCC, pk=1)
        self.assertEqual(cc1.user, User.objects.get(username="staff"))
        cc2 = get_object_or_404(TicketCC, pk=2)
        self.assertEqual(cc2.email, "alice@example.com")
        cc3 = get_object_or_404(TicketCC, pk=3)
        self.assertEqual(cc3.email, test_email_cc_two)
        cc4 = get_object_or_404(TicketCC, pk=4)
        self.assertEqual(cc4.email, test_email_cc_three)
        cc5 = get_object_or_404(TicketCC, pk=5)
        self.assertEqual(cc5.email, test_email_cc_four)
        cc6 = get_object_or_404(TicketCC, pk=6)
        self.assertEqual(cc6.email, "assigned@example.com")
        cc7 = get_object_or_404(TicketCC, pk=7)
        self.assertEqual(cc7.email, "staff@example.com")
        cc8 = get_object_or_404(TicketCC, pk=8)
        self.assertEqual(cc8.email, "submitter@example.com")
        cc9 = get_object_or_404(TicketCC, pk=9)
        self.assertEqual(cc9.user, User.objects.get(username="observer"))
        self.assertEqual(cc9.email, "observer@example.com")


# 构建测试用例参数矩阵。
case_methods = [c[0] for c in Queue._meta.get_field("email_box_type").choices]
# 如需测试 SOCKS，取消注释；测试速度会明显变慢。
# case_socks = [False] + [c[0] for c in Queue._meta.get_field('socks_proxy_type').choices]
case_socks = [False]
case_matrix = list(itertools.product(case_methods, case_socks))
# 根据参数矩阵生成 TestCase。
thismodule = sys.modules[__name__]
for method, socks in case_matrix:
    if method == "local" and socks:
        continue

    socks_str = "Nosocks"
    if socks:
        socks_str = socks.capitalize()
    test_name = str(f"TestGetEmail{method.capitalize()}{socks_str}")

    cl = type(
        test_name,
        (GetEmailParametricTemplate, MailFixtureTestCase),
        {"method": method, "socks": socks},
    )
    setattr(thismodule, test_name, cl)
