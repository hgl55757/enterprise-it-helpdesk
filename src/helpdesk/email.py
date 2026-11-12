"""
Django Helpdesk：基于 Django、面向小型企业的工单跟踪系统。

(c) Copyright 2008 Jutda. Copyright 2018 Timothy Hobbs. All Rights Reserved.
See LICENSE for details.
"""

# import base64
from __future__ import annotations

import email
import imaplib
import logging
import mimetypes
import os
import poplib
import re
import socket
import ssl
import sys
import traceback
from datetime import timedelta
from email import policy
from email.message import EmailMessage, MIMEPart
from email.utils import getaddresses
from os.path import isfile, join
from time import ctime

import oauthlib.oauth2 as oauth2lib
import requests_oauthlib
from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import Q
from django.utils import encoding, timezone
from django.utils.translation import gettext as _
from email_reply_parser import EmailReplyParser

from helpdesk import settings as helpdesk_settings
from helpdesk.exceptions import DeleteIgnoredTicketException, IgnoreTicketException
from helpdesk.lib import process_attachments, safe_template_context
from helpdesk.models import FollowUp, IgnoreEmail, Queue, Ticket
from helpdesk.signals import new_ticket_done, update_ticket_done
from helpdesk.update_ticket import create_ticket_backlinks

# 导入用户模型，可能是自定义模型。
User = get_user_model()

MULTIPLE_USERS_SAME_EMAIL_MSG = "CC email address is linked to more than 1 active user"
STRIPPED_SUBJECT_STRINGS = [
    "Re: ",
    "Fw: ",
    "RE: ",
    "FW: ",
    "Automatic reply: ",
]

# 用于保存入站邮件原始 HTML 正文的附件文件名。
#
# 刻意保存为 .txt：任何能给队列发邮件的人都可能在正文中放入任意 HTML 和脚本。附件从工单页直接链接，由 Web 服务器按扩展名内联提供；若保存为 .html，工作人员打开附件时就可能在登录会话中执行发件人的脚本。
#
# 存储扩展名决定 Web 服务器如何提供文件，因此影响安全性。数据库中的 mime_type 是独立字段，仅用于展示和决定是否可预览；仍保留 text/html，准确描述字节内容，并驱动 attachment_preview 中的安全清理预览。
#
# 文件名不使用 gettext 翻译，避免译文改变扩展名。例如 es_CO 曾将其译为 email_html_body.html.，进而改变服务器提供文件的方式。
HTML_EMAIL_ATTACHMENT_FILENAME = "email_html_body.txt"


def process_email(quiet: bool = False, debug_to_stdout: bool = False):
    if debug_to_stdout:
        print("Extracting email into queues...")
    q: Queue()  # 提前添加循环变量类型信息，改善 IDE 提示。
    for q in Queue.objects.filter(
        email_box_type__isnull=False, allow_email_submission=True
    ):
        log_msg = f"Processing queue: {q.slug} Email address: {q.email_address}..."
        if debug_to_stdout:
            print(log_msg)
        logger = logging.getLogger("django.helpdesk.queue." + q.slug)
        logging_types = {
            "info": logging.INFO,
            "warn": logging.WARNING,
            "error": logging.ERROR,
            "crit": logging.CRITICAL,
            "debug": logging.DEBUG,
        }
        if q.logging_type in logging_types:
            logger.setLevel(logging_types[q.logging_type])
        elif not q.logging_type or q.logging_type == "none":
            # 移除全部处理器，使日志暂不输出。
            logger.handlers = []
            logger.propagate = False
        if quiet:
            logger.propagate = (
                False  # 不向根日志记录器传播，避免输出到控制台。
            )
        # 仅在队列配置了日志文件时写入专用文件。
        if (
            q.logging_type in logging_types
        ) and q.logging_dir:  # 已启用日志且已指定目录时执行。
            log_file_handler = logging.FileHandler(
                join(q.logging_dir, q.slug + "_get_email.log")
            )
            logger.addHandler(log_file_handler)
        else:
            log_file_handler = None
            if not q.email_box_last_check:
                q.email_box_last_check = timezone.now() - timedelta(minutes=30)
        try:
            queue_time_delta = timedelta(minutes=q.email_box_interval or 0)
            if (q.email_box_last_check + queue_time_delta) < timezone.now():
                process_queue(q, logger=logger)
                q.email_box_last_check = timezone.now()
                q.save()
                log_msg: str = f"Queue successfully processed: {q.slug}"
                logger.info(log_msg)
                if debug_to_stdout:
                    print(log_msg)
        except Exception:
            logger.exception(f"Queue processing failed: {q.slug}")
            if debug_to_stdout:
                print(f"Queue processing failed: {q.slug}")
                print("-" * 60)
                traceback.print_exc(file=sys.stdout)
        finally:
            # 若创建了文件处理器，必须正确关闭。
            try:
                if log_file_handler:
                    log_file_handler.close()
            except Exception:
                logger.exception("Failed to close log file handler")
            try:
                if log_file_handler:
                    logger.removeHandler(log_file_handler)
            except Exception:
                logger.exception("Failed to remove log file handler")
    if debug_to_stdout:
        print("Email extraction into queues completed.")


def pop3_sync(q, logger, server):
    server.getwelcome()
    try:
        server.stls()
    except Exception:  # noqa: BLE001 - StartTLS support/failure varies by server; fall back to unencrypted
        logger.warning(
            "POP3 StartTLS failed or unsupported. Connection will be unencrypted."
        )
    server.user(q.email_box_user or helpdesk_settings.QUEUE_EMAIL_BOX_USER)
    server.pass_(q.email_box_pass or helpdesk_settings.QUEUE_EMAIL_BOX_PASSWORD)

    messagesInfo = server.list()[1]
    logger.info(f"Received {len(messagesInfo)} messages from POP3 server")

    for msgRaw in messagesInfo:
        if type(msgRaw) is bytes:
            try:
                msg = msgRaw.decode("utf-8")
            except UnicodeError:
                # 无法直接解码时保留原始内容。
                msg = msgRaw
        else:
            # 已经是字符串。
            msg = msgRaw
        msgNum = msg.split(" ")[0]
        logger.info(f"Processing message {msgNum}")

        raw_content = server.retr(msgNum)[1]
        if type(raw_content[0]) is bytes:
            full_message = "\n".join([elm.decode("utf-8") for elm in raw_content])
        else:
            full_message = encoding.force_str("\n".join(raw_content), errors="replace")
        try:
            ticket = extract_email_metadata(
                message=full_message, queue=q, logger=logger
            )
        except IgnoreTicketException:
            logger.warning(
                f"Message {msgNum} was ignored and will be left on POP3 server"
            )
        except DeleteIgnoredTicketException:
            logger.warning(f"Message {msgNum} was ignored and deleted from POP3 server")
            server.dele(msgNum)
        else:
            if ticket:
                server.dele(msgNum)
                logger.info(
                    f"Successfully processed message {msgNum}, deleted from POP3 server"
                )
            else:
                logger.warning(
                    f"Message {msgNum} was not successfully processed, and will be left on POP3 server"
                )

    server.quit()


def imap_sync(q, logger, server):
    try:
        try:
            server.starttls()
        except Exception:  # noqa: BLE001 - StartTLS support/failure varies by server; fall back to unencrypted
            logger.warning(
                "IMAP4 StartTLS unsupported or failed. Connection will be unencrypted."
            )
        server.login(
            q.email_box_user or helpdesk_settings.QUEUE_EMAIL_BOX_USER,
            q.email_box_pass or helpdesk_settings.QUEUE_EMAIL_BOX_PASSWORD,
        )
        server.select(q.email_box_imap_folder)
    except imaplib.IMAP4.abort:
        logger.error(
            "IMAP login failed. Check that the server is accessible and that "
            "the username and password are correct."
        )
        server.logout()
        sys.exit()
    except ssl.SSLError:
        logger.error(
            "IMAP login failed due to SSL error. This is often due to a timeout. "
            "Please check your connection and try again."
        )
        server.logout()
        sys.exit()

    try:
        data = server.search(None, "NOT", "DELETED")[1]
        if data:
            msgnums = data[0].split()
            logger.info(f"Received {len(msgnums)} messages from IMAP server")
            for num in msgnums:
                logger.info(f"Processing message {num}")
                data = server.fetch(num, "(RFC822)")[1]
                full_message = encoding.force_str(data[0][1], errors="replace")
                try:
                    ticket = extract_email_metadata(
                        message=full_message, queue=q, logger=logger
                    )
                except IgnoreTicketException:
                    logger.warning(
                        f"Message {num} was ignored and will be left on IMAP server"
                    )
                except DeleteIgnoredTicketException:
                    server.store(num, "+FLAGS", "\\Deleted")
                    logger.warning(
                        f"Message {num} was ignored and deleted from IMAP server"
                    )
                except TypeError:
                    # 记录错误及调用栈，帮助定位问题。
                    logger.exception(f"Unexpected error processing message {num}")
                else:
                    if ticket:
                        server.store(num, "+FLAGS", "\\Deleted")
                        logger.info(
                            f"Successfully processed message {num}, deleted from IMAP server"
                        )
                    else:
                        logger.warning(
                            f"Message {num} was not successfully processed, and will be left on IMAP server"
                        )
    except imaplib.IMAP4.error:
        logger.error(
            "IMAP retrieve failed. Is the folder '%s' spelled correctly, and does it exist on the server?",
            q.email_box_imap_folder,
        )

    server.expunge()
    server.close()
    server.logout()


def imap_oauth_sync(q, logger, server):
    """
    使用 OAuth 认证的 IMAP 邮件服务器，仅针对 O365 实现测试过。使用配置中的 HELPDESK OAuth 字典。
    """

    try:
        logger.debug("Start Mailbox polling via IMAP OAUTH")

        client = oauth2lib.BackendApplicationClient(
            client_id=helpdesk_settings.HELPDESK_OAUTH["client_id"],
            scope=helpdesk_settings.HELPDESK_OAUTH["scope"],
        )

        oauth = requests_oauthlib.OAuth2Session(client=client)
        token = oauth.fetch_token(
            token_url=helpdesk_settings.HELPDESK_OAUTH["token_url"],
            client_id=helpdesk_settings.HELPDESK_OAUTH["client_id"],
            client_secret=helpdesk_settings.HELPDESK_OAUTH["secret"],
            include_client_id=True,
        )

        server.debug = helpdesk_settings.HELPDESK_IMAP_DEBUG_LEVEL
        # TODO：是否将认证字符串模板移到外部配置或队列表中？
        server.authenticate(
            "XOAUTH2",
            lambda x: (
                f"user={q.email_box_user}\x01auth=Bearer {token['access_token']}\x01\x01".encode()
            ),
        )
        # 选择入站邮件文件夹。
        server.select(q.email_box_imap_folder)

    except imaplib.IMAP4.abort:
        logger.exception("IMAP authentication failed in OAUTH")
        server.logout()
        sys.exit()

    except ssl.SSLError:
        logger.exception(
            "IMAP login failed due to SSL error. (This is often due to a timeout)"
        )
        server.logout()
        sys.exit()

    try:
        data = server.search(None, "NOT", "DELETED")[1]
        if data:
            msgnums = data[0].split()
            logger.info(f"Found {len(msgnums)} message(s) on IMAP server")
            for num in msgnums:
                logger.info(f"Processing message {num}")
                data = server.fetch(num, "(RFC822)")[1]
                full_message = encoding.force_str(data[0][1], errors="replace")

                try:
                    ticket = extract_email_metadata(
                        message=full_message, queue=q, logger=logger
                    )

                except IgnoreTicketException as itex:
                    logger.warning(f"Message {num} was ignored. {itex}")

                except DeleteIgnoredTicketException:
                    server.store(num, "+FLAGS", "\\Deleted")
                    server.expunge()
                    logger.warning(
                        f"Message {num} was ignored and deleted from IMAP server"
                    )

                except TypeError:
                    # 记录错误及调用栈，帮助定位问题。
                    logger.exception(f"Unexpected error processing message {num}")

                else:
                    if ticket:
                        server.store(num, "+FLAGS", "\\Deleted")
                        server.expunge()
                        logger.info(
                            f"Successfully processed message {num}, deleted from IMAP server"
                        )
                    else:
                        logger.warning(
                            f"Message {num} was not successfully processed, and will be left on IMAP server"
                        )

    except imaplib.IMAP4.error:
        logger.error(
            "IMAP retrieve failed. Is the folder '%s' spelled correctly, and does it exist on the server?",
            q.email_box_imap_folder,
        )
    # 清除标记删除的邮件并退出登录。
    server.expunge()
    server.close()
    server.logout()


def process_queue(q, logger):
    logger.info(
        f"***** {ctime()}: Begin processing mail for django-helpdesk queue: {q.title}"
    )

    if q.socks_proxy_type and q.socks_proxy_host and q.socks_proxy_port:
        try:
            import socks
        except ImportError:
            no_socks_msg = (
                "Queue has been configured with proxy settings, "
                "but no socks library was installed. Try to "
                "install PySocks via PyPI."
            )
            logger.error(no_socks_msg)
            raise ImportError(no_socks_msg)

        proxy_type = {
            "socks4": socks.SOCKS4,
            "socks5": socks.SOCKS5,
        }.get(q.socks_proxy_type)

        socks.set_default_proxy(
            proxy_type=proxy_type, addr=q.socks_proxy_host, port=q.socks_proxy_port
        )
        socket.socket = socks.socksocket

    email_box_type = helpdesk_settings.QUEUE_EMAIL_BOX_TYPE or q.email_box_type

    mail_defaults = {
        "pop3": {
            "ssl": {
                "port": 995,
                "init": poplib.POP3_SSL,
            },
            "insecure": {
                "port": 110,
                "init": poplib.POP3,
            },
            "sync": pop3_sync,
        },
        "imap": {
            "ssl": {
                "port": 993,
                "init": imaplib.IMAP4_SSL,
            },
            "insecure": {
                "port": 143,
                "init": imaplib.IMAP4,
            },
            "sync": imap_sync,
        },
        "oauth": {
            "ssl": {
                "port": 993,
                "init": imaplib.IMAP4_SSL,
            },
            "insecure": {
                "port": 143,
                "init": imaplib.IMAP4,
            },
            "sync": imap_oauth_sync,
        },
    }
    if email_box_type in mail_defaults:
        encryption = "insecure"
        if q.email_box_ssl or helpdesk_settings.QUEUE_EMAIL_BOX_SSL:
            encryption = "ssl"
        if not q.email_box_port:
            q.email_box_port = mail_defaults[email_box_type][encryption]["port"]

        server = mail_defaults[email_box_type][encryption]["init"](
            q.email_box_host or helpdesk_settings.QUEUE_EMAIL_BOX_HOST,
            int(q.email_box_port),
        )
        logger.info(f"Attempting {email_box_type.upper()} server login")
        mail_defaults[email_box_type]["sync"](q, logger, server)

    elif email_box_type == "local":
        mail_dir = q.email_box_local_dir or "/var/lib/mail/helpdesk/"
        mail = [
            join(mail_dir, f) for f in os.listdir(mail_dir) if isfile(join(mail_dir, f))
        ]
        logger.info(f"Found {len(mail)} messages in local mailbox directory")

        logger.info(f"Found {len(mail)} messages in local mailbox directory")
        for i, m in enumerate(mail, 1):
            logger.info(f"Processing message {i}")
            with open(m, "r") as f:
                full_message = encoding.force_str(f.read(), errors="replace")
                try:
                    ticket = extract_email_metadata(
                        message=full_message, queue=q, logger=logger
                    )
                except IgnoreTicketException:
                    logger.warning(
                        "Message %d was ignored and will be left in local directory", i
                    )
                except DeleteIgnoredTicketException:
                    os.unlink(m)
                    logger.warning(
                        "Message %d was ignored and deleted local directory", i
                    )
                else:
                    if ticket:
                        logger.info(
                            "Successfully processed message %d, ticket/comment created.",
                            i,
                        )
                        try:
                            # 成功创建或更新工单后删除邮件文件。
                            os.unlink(m)
                        except OSError as e:
                            logger.error("Unable to delete message %d (%s).", i, str(e))
                        else:
                            logger.info("Successfully deleted message %d.", i)
                    else:
                        logger.warning(
                            "Message %d was not successfully processed, and will be left in local directory",
                            i,
                        )


def decodeUnknown(charset, string):
    if string and not isinstance(string, str):
        if not charset:
            try:
                return str(string, encoding="utf-8", errors="replace")
            except UnicodeError:
                return str(string, encoding="iso8859-1", errors="replace")
        return str(string, encoding=charset, errors="replace")
    return string


def decode_mail_headers(string):
    decoded = email.header.decode_header(string)
    return " ".join(
        [
            str(msg, encoding=charset, errors="replace") if charset else str(msg)
            for msg, charset in decoded
        ]
    )


def is_autoreply(message):
    """
    接收提供 .get(header_name) 方法的邮件对象；疑似自动回复时返回 True，否则返回 False，以避免邮件循环。
    """
    any_if_this = [
        False
        if not message.get("Auto-Submitted")
        else message.get("Auto-Submitted").lower() != "no",
        message.get("X-Auto-Response-Suppress") in ("DR", "AutoReply", "All"),
        message.get("List-Id"),
        message.get("List-Unsubscribe"),
    ]
    return any(any_if_this)


def create_ticket_cc(ticket, cc_list, logger):
    if not cc_list:
        return []
    # 在函数内部导入，避免未定义引用或循环导入。

    new_ticket_ccs = []
    from helpdesk.views.staff import User, subscribe_to_ticket_updates

    for __, cced_email in cc_list:
        cced_email = cced_email.strip()
        if cced_email == ticket.queue.email_address:
            continue

        user_id = None

        user_list = User.objects.filter(email=cced_email, is_active=True).values_list(
            "id", flat=True
        )
        count = user_list.count()
        if count == 0:
            if getattr(
                helpdesk_settings, "LOG_WARN_WHEN_CC_EMAIL_NOT_LINKED_TO_A_USER", False
            ):
                logger.warning(
                    f"CC email address is not linked to an active user: {cced_email}"
                )
        elif count > 1:
            if getattr(
                helpdesk_settings,
                "LOG_WARN_WHEN_CC_EMAIL_LINKED_TO_MORE_THAN_1_USER",
                True,
            ):
                logger.warning(f"{MULTIPLE_USERS_SAME_EMAIL_MSG}: {cced_email}")
        else:
            user_id = user_list[0]

        try:
            ticket_cc = subscribe_to_ticket_updates(
                ticket=ticket, user_id=user_id, email=cced_email
            )
            new_ticket_ccs.append(ticket_cc)
        except ValidationError:
            pass

    return new_ticket_ccs


def create_object_from_email_message(message, ticket_id, payload, files, logger):
    ticket, previous_followup, new = None, None, False
    now = timezone.now()

    queue = payload["queue"]
    sender_email = payload["sender_email"]

    to_list = getaddresses(message.get_all("To", []))
    cc_list = getaddresses(message.get_all("Cc", []))

    message_id = message.get("Message-Id")
    in_reply_to = message.get("In-Reply-To")

    if message_id:
        message_id = message_id.strip()

    if in_reply_to:
        in_reply_to = in_reply_to.strip()

    if in_reply_to is not None:
        try:
            queryset = FollowUp.objects.filter(message_id=in_reply_to).order_by("-date")
            if queryset.count() > 0:
                previous_followup = queryset.first()
                ticket = previous_followup.ticket
        except FollowUp.DoesNotExist:
            pass  # 继续尝试处理，邮件头可能不准确。

    if previous_followup is None and ticket_id is not None:
        try:
            ticket = Ticket.objects.get(id=ticket_id)
        except Ticket.DoesNotExist:
            ticket = None
        else:
            new = False
            # 检查此工单是否已合并到其他工单。
            if ticket.merged_to:
                logger.info(f"Ticket has been merged to {ticket.merged_to.ticket}")
                # 后续操作使用合并后的主工单。
                ticket = ticket.merged_to

    autoreply = is_autoreply(message)

    # 新问题：创建 Ticket 实例。
    if ticket is None:
        if not getattr(settings, "QUEUE_EMAIL_BOX_UPDATE_ONLY", False):
            ticket = Ticket.objects.create(
                title=payload["subject"],
                queue=queue,
                submitter_email=sender_email,
                created=now,
                description=payload["body"],
                priority=payload["priority"],
            )
            ticket.save()
            logger.debug(f"Created new ticket {ticket.queue.slug}-{ticket.id}")
            new = True
        else:
            # 邮件可能没有正文，只有附件。
            logger.debug(
                "The QUEUE_EMAIL_BOX_UPDATE_ONLY setting is True so new ticket not created."
            )
            return None
    # 重新打开已有问题；但外出通知等自动回复不得改变工单状态。
    elif ticket.status in helpdesk_settings.EMAIL_REOPEN_STATUSES and not autoreply:
        ticket.status = Ticket.REOPENED_STATUS
        ticket.save()

    f = FollowUp(
        ticket=ticket,
        title=_("E-Mail Received from {sender_email}").format(
            sender_email=sender_email
        ),
        date=now,
        public=True,
        comment=payload.get("full_body", payload["body"]) or "",
        message_id=message_id,
    )

    if ticket.status == Ticket.REOPENED_STATUS:
        f.new_status = Ticket.REOPENED_STATUS
        f.title = _("Ticket Re-Opened by E-Mail Received from {sender_email}").format(
            sender_email=sender_email
        )

    f.save()
    logger.debug("Created new FollowUp for Ticket")

    logger.info(f"[{ticket.queue.slug}-{ticket.id}] {ticket.title}")

    if helpdesk_settings.HELPDESK_ENABLE_ATTACHMENTS:
        try:
            attached = process_attachments(f, files)
        except ValidationError as e:
            logger.error(str(e))
        else:
            for att_file in attached:
                logger.info(
                    "Attachment '%s' (with size %s) successfully added to ticket from email.",
                    att_file[0],
                    att_file[1].size,
                )

    context = safe_template_context(ticket)

    new_ticket_ccs = []
    new_ticket_ccs.append(create_ticket_cc(ticket, to_list + cc_list, logger))

    if autoreply:
        logger.info(
            "Message seems to be auto-reply, not sending any emails back to the sender"
        )
        f.email_recipients = []
    else:
        f.email_recipients = sorted(
            send_info_email(message_id, f, ticket, context, queue, new)
        )
    f.save()

    sender_user = User.objects.filter(email=sender_email).first()
    create_ticket_backlinks(ticket, f, user=sender_user)

    if new:
        # 创建新工单时发送信号。
        new_ticket_done.send(sender="create_object_from_email_message", ticket=ticket)
    else:
        # 更新工单时，携带处理记录发送信号。
        update_ticket_done.send(sender="create_object_from_email_message", followup=f)
    return ticket


def send_info_email(
    message_id: str, f: FollowUp, ticket: Ticket, context: dict, queue: dict, new: bool
):
    # 根据创建的对象和抄送名单向相关人员发邮件；自动回复需要添加相应邮件头。
    extra_headers = {
        "In-Reply-To": message_id,
        "Auto-Submitted": "auto-replied",
        "X-Auto-Response-Suppress": "All",
        "Precedence": "auto_reply",
    }
    sent_to = set()
    if new:
        ticket.send(
            {
                "submitter": ("newticket_submitter", context),
                "new_ticket_cc": ("newticket_cc", context),
                "ticket_cc": ("newticket_cc", context),
            },
            sent_to=sent_to,
            fail_silently=True,
            extra_headers=extra_headers,
        )
    else:
        context.update(comment=f.comment)
        ticket.send(
            {
                "submitter": ("updated_submitter", context),
                "assigned_to": ("updated_owner", context),
            },
            sent_to=sent_to,
            fail_silently=True,
            extra_headers=extra_headers,
        )
        if queue.enable_notifications_on_email_events:
            ticket.send(
                {"ticket_cc": ("updated_cc", context)},
                sent_to=sent_to,
                fail_silently=True,
                extra_headers=extra_headers,
            )
    return sent_to


def get_ticket_id_from_subject_slug(
    queue_slug: str, subject: str, logger: logging.Logger
) -> int | None:
    """
    从邮件主题提取工单 ID；以 queue_slug 为参照匹配，匹配成功则返回 ID。
    """
    matchobj = re.match(r".*\[" + queue_slug + r"-(?P<id>\d+)\]", subject)
    ticket_id = None
    if matchobj:
        # 这是一封回复或转发邮件。
        ticket_id = matchobj.group("id")
        logger.info(f"Matched tracking ID {queue_slug}-{ticket_id}")
    else:
        logger.info("No tracking ID matched.")
    return ticket_id


def add_file_if_always_save_incoming_email_message(files_, message: str) -> None:
    """
    当 HELPDESK_ALWAYS_SAVE_INCOMING_EMAIL_MESSAGE 为 True 时，将邮件文件加入 files_ 列表。
    """
    if getattr(settings, "HELPDESK_ALWAYS_SAVE_INCOMING_EMAIL_MESSAGE", False):
        # 将邮件保存为附件，以备复杂标记渲染异常时查看原文。
        files_.append(
            SimpleUploadedFile(
                _("original_message.eml").replace(
                    ".eml", timezone.localtime().strftime("_%d-%m-%Y_%H:%M") + ".eml"
                ),
                str(message).encode("utf-8"),
                "text/plain",
            )
        )


def get_encoded_body(body: str) -> str:
    try:
        return body.encode("ascii").decode("unicode_escape")
    except UnicodeEncodeError:
        return body


def get_body_from_fragments(body) -> str:
    """
    用两个换行符连接正文片段，得到完整正文。
    """
    return "\n\n".join(f.content for f in EmailReplyParser.read(body).fragments)


def get_email_body_from_part_payload(part) -> str:
    """
    解码载荷中的正文；解码失败时保留原内容。
    """
    try:
        return encoding.smart_str(part.get_payload(decode=True))
    except UnicodeDecodeError:
        return encoding.smart_str(part.get_payload(decode=False))


def attempt_body_extract_from_html(message: str) -> str:
    mail = BeautifulSoup(str(message), "html.parser")
    beautiful_body = mail.find("body")
    body = None
    full_body = None
    if beautiful_body:
        try:
            body = beautiful_body.text
            full_body = body
        except AttributeError:
            pass
    if not body:
        body = ""
    return body, full_body


def mime_content_to_string(
    part: EmailMessage,
) -> str:
    """
    提取 MIME 正文部分的内容。
    :param part: 要读取内容的 MIME 部分。
    """
    content_bytes = part.get_payload(decode=True)
    charset = part.get_content_charset()
    # MIME 邮件默认 7bit，转为 UTF-8 时可能需要额外解码，应正确处理。
    if part["Content-Transfer-Encoding"] in [None, "8bit", "7bit"] and (
        charset == "utf-8" or charset is None
    ):
        charset = "unicode_escape"
    content = decodeUnknown(charset, content_bytes)
    return content


def parse_email_content(mime_content: str, is_extract_full_email_msg: bool) -> str:
    if is_extract_full_email_msg:
        # 获取包含历史转发和回复部分的完整内容。
        return mime_content
    else:
        # 仅获取主要正文，去除实际回复文字以下的历史内容。
        return EmailReplyParser.parse_reply(mime_content)


def extract_email_message_content(
    part: MIMEPart,
    files: list,
    include_chained_msgs: bool,
) -> (str, str):
    """
    使用 email 包的 get_body() 提取邮件正文。HTML 正文存为附件，优先以纯文本作为工单内容；只有 HTML 时，解析并提取简单文本。对包含多个附件的 multipart/related 正文单独处理。
    :param part: 待查找的邮件 MIME 根部分。
    :param files: 收集需保存为附件的 MIME 部分。
    :param include_chained_msgs: 是否提取包含历史回复的完整邮件正文。
    """
    message_part: MIMEPart = part.get_body()
    # 处理只有附件、没有正文的情况。
    if not message_part:
        return None, None
    parent_part: MIMEPart = part
    content_type = message_part.get_content_type()
    # 处理 multipart/related 格式邮件。
    if "multipart/related" == content_type:
        # 尝试从 related MIME 部分重新提取实际正文。
        parent_part = message_part
        message_part = message_part.get_body(
            preferencelist=[
                "html",
                "plain",
            ]
        )
        content_type = message_part.get_content_type()
    mime_content = None
    formatted_body = None  # HTML 需要包裹时，使用辅助变量以保留原始内容。
    if "text/html" == content_type:
        # 将 HTML 正文保存为附件，必要时添加外层结构。
        mime_content = mime_content_to_string(message_part)
        if "<body" not in mime_content:
            formatted_body = f"<body>{mime_content}</body>"
        if "<html" not in mime_content:
            formatted_body = f'<html><head><meta charset="utf-8" /></head>\
                               {mime_content if formatted_body is None else formatted_body}</html>'
        files.append(
            SimpleUploadedFile(
                HTML_EMAIL_ATTACHMENT_FILENAME,
                (mime_content if formatted_body is None else formatted_body).encode(
                    "utf-8"
                ),
                # 此 MIME 类型仅记录到数据库，不用于提供文件；安全性由存储时的 .txt 扩展名保证，参见 HTML_EMAIL_ATTACHMENT_FILENAME。
                "text/html",
            )
        )
        # 尝试获取纯文本正文。
        plain_message_part = parent_part.get_body(
            preferencelist=[
                "plain",
            ]
        )
        if plain_message_part:
            # 使用纯文本部分替换 mime_content。
            mime_content = mime_content_to_string(plain_message_part)
            message_part = plain_message_part
            content_type = "text/plain"
        else:
            # 尝试将 HTML 回复转换为纯文本。
            mime_content, _x = attempt_body_extract_from_html(
                mime_content if formatted_body is None else formatted_body
            )
    else:
        # 若为 text/plain 或其他内容类型，则解码后按原内容保存。
        mime_content = mime_content_to_string(message_part)
    # 至此应已得到 MIME 内容。
    filtered_body = (
        parse_email_content(mime_content, include_chained_msgs) if mime_content else ""
    )
    if not filtered_body or "" == filtered_body.strip():
        # 某测试邮件的 HTML 与纯文本正文不同，虽通常应保持一致，这里仍作为特殊情况处理并尝试提取 HTML 中的纯文本。
        if formatted_body:
            filtered_body, _x = attempt_body_extract_from_html(formatted_body)
        else:
            filtered_body = mime_content
    # 只有正文排除了历史邮件链时，才需另取完整邮件。
    return filtered_body, mime_content


def process_as_attachment(
    part: MIMEPart, counter: int, files: list, logger: logging.Logger
):
    name = part.get_filename()
    if name:
        name = f"part-{counter}_{email.utils.collapse_rfc2231_value(name)}"
    else:
        ext = mimetypes.guess_extension(part.get_content_type())
        name = f"part-{counter}{ext}"
    # 提取载荷时兼顾附加的 multipart。
    payload_bytes = (
        part.as_bytes() if part.is_multipart() else part.get_payload(decode=True)
    )
    files.append(SimpleUploadedFile(name, payload_bytes, mimetypes.guess_type(name)[0]))
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug("Processed MIME as attachment: %s", name)


def extract_email_subject(
    email_msg: EmailMessage,
) -> str:
    subject = email_msg.get("subject", _("Comment from e-mail"))
    subject = decode_mail_headers(decodeUnknown(email_msg.get_charset(), subject))
    for affix in STRIPPED_SUBJECT_STRINGS:
        subject = subject.replace(affix, "")
    return subject.strip()


def extract_attachments(
    target_part: MIMEPart,
    files: list,
    logger: logging.Logger,
    counter: int = 1,
    content_parts_excluded: bool = False,
) -> (int, bool):
    """
    遇到未标记为 inline 或 attachment 的 multipart 时，递归遍历子部分；否则提取内容并保存为附件。确保所有非正文 MIME 部分进入附件列表，并按需使用迭代器，区分嵌套层级更深的 text/plain、text/html 与实际正文。
    :param part: 待处理的 MIME 部分。
    :param files: 收集附件内容或 MIME 部分的列表。
    :param logger: 日志记录器。
    :param counter: 已添加的附件计数。
    :param content_parts_excluded: 是否已排除正文部分。
    :return: 附件数量及是否已排除正文的布尔值。
    """
    content_type = target_part.get_content_type()
    content_maintype = target_part.get_content_maintype()
    if (
        "multipart" == content_maintype
        and target_part.get_content_disposition() not in ["inline", "attachment"]
    ):
        # 遍历邮件各 MIME 部分，提取非正文附件；若为 related multipart，可直接使用排除正文的迭代器。
        if "multipart/related" == content_type:
            if content_parts_excluded:
                # 格式正确的邮件一般不应出现此情况，但仍做兼容处理。
                logger.warning(
                    "WARNING! Content type MIME parts have been excluded but a multipart/related has been encountered.\
                     There may be missing information in attachments."
                )
            else:
                content_parts_excluded = True
            # 使用自动排除正文 MIME 部分的迭代器。
            for part in target_part.iter_attachments():
                counter, content_parts_excluded = extract_attachments(
                    part, files, logger, counter, content_parts_excluded
                )
        # 根据是否已排除正文部分，选择不同的迭代器。
        else:
            # 正文可能占一至两个同级部分，因此至少记录是否找到一个。
            content_part_detected = False
            for part in target_part.iter_parts():
                if not content_parts_excluded and part.get_content_type() in [
                    "text/plain",
                    "text/html",
                ]:
                    content_part_detected = True
                    continue
                # 递归处理内部嵌套的 MIME 部分。
                counter, content_parts_excluded = extract_attachments(
                    part, files, logger, counter, content_parts_excluded
                )
            # 找到正文后标记为已排除，确保其他 text/* 部分仍作为附件保存。
            if content_part_detected:
                content_parts_excluded = True
    else:
        process_as_attachment(target_part, counter, files, logger)
        counter = counter + 1
    return (counter, content_parts_excluded)


def extract_email_metadata(
    message: str, queue: Queue, logger: logging.Logger
) -> Ticket:
    """
    优先提取 text/plain 作为工单描述，并将 text/html 保存为附件。没有纯文本时，移除 HTML 格式后作为描述；两者都没有时使用找到的第一个 text/* 部分。默认只保留实际回复，去除历史邮件链。
    HELPDESK_FULL_FIRST_MESSAGE_FROM_EMAIL 为 True 时，新工单保留完整首封邮件。转发邮件没有新正文时，描述取自 HTML 部分，转发内容放入关联的 FollowUp。
    遍历各 MIME 部分，除作为正文的纯文本部分外，其余按规则保存为附件。通过同名判断去除重复签名图片的优化尚未实现。
    :param message: 收到的原始邮件。
    :param queue: 邮件所属队列。
    :param logger: 日志记录器。
    """
    # message 必须符合 RFC822 格式，才能正确解析。
    # 包含附件的邮件需要显式将 policy 设为 default，原实现尚未说明具体原因。
    message_obj: EmailMessage = email.message_from_string(
        message, EmailMessage, policy=policy.default
    )

    subject = extract_email_subject(message_obj)

    sender_email = _("Unknown Sender")
    sender_hdr = message_obj.get("from")
    if sender_hdr:
        # 解析邮件头；多个地址时取第一个。parseaddr 返回真实姓名与邮箱的二元组，这里只取邮箱。按原文假设，邮箱地址是 ASCII，不进行额外编码。
        sender_email = email.utils.parseaddr(sender_hdr)[1]

    for ignore in IgnoreEmail.objects.filter(Q(queues=queue) | Q(queues__isnull=True)):
        if ignore.test(sender_email):
            raise (
                IgnoreTicketException()
                if ignore.keep_in_mailbox
                else DeleteIgnoredTicketException()
            )

    # 先使用当前队列的 slug 提取工单 ID。
    ticket_id: int | None = get_ticket_id_from_subject_slug(queue.slug, subject, logger)

    # 当前队列没有匹配时，检查其他队列。
    original_queue = queue  # 保留原队列，以便需要时恢复。
    if ticket_id is None:
        # 获取当前队列以外所有启用队列，不依赖 allow_email_submission。
        other_queues = Queue.objects.exclude(id=queue.id).filter(
            email_box_type__isnull=False
        )

        for other_queue in other_queues:
            ticket_id = get_ticket_id_from_subject_slug(
                other_queue.slug, subject, logger
            )
            if ticket_id is not None:
                # 其他队列中找到匹配工单，切换到该队列。
                logger.info(
                    f"Found ticket {ticket_id} matching subject in queue {other_queue.slug} "
                    f"instead of current queue {queue.slug}"
                )
                queue = other_queue
                break

        # 所有队列都未匹配时，恢复原队列，用于新建工单。
        if ticket_id is None:
            queue = original_queue
            logger.info(
                f"No existing ticket found, reverting to original queue {queue.slug}"
            )

    files = []
    # 邮件线程的首封邮件保留完整正文，避免丢失转发内容。
    include_chained_msgs = bool(
        ticket_id is None
        and getattr(settings, "HELPDESK_FULL_FIRST_MESSAGE_FROM_EMAIL", False)
    )
    filtered_body, full_body = extract_email_message_content(
        message_obj, files, include_chained_msgs
    )
    # 根部分不是 multipart 时，已作为正文处理，无需再次提取附件。
    if (
        "multipart" == message_obj.get_content_maintype()
        and helpdesk_settings.HELPDESK_ENABLE_ATTACHMENTS
    ):
        # 将其余 MIME 部分或其内容保存为附件。
        counter, content_parts_excluded = extract_attachments(
            message_obj, files, logger
        )
        # 检查是否预期存在正文部分。
        if not content_parts_excluded and (filtered_body or full_body):
            # 非预期情况，可能表示邮件处理逻辑存在遗漏。
            logger.warning(
                "Failed to exclude email content when parsing all MIME parts in the multipart.\
                 Verify that there were no text/* parts containing message content."
            )
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "Email parsed and %s attachments were found and attached.", counter
            )
    if helpdesk_settings.HELPDESK_ENABLE_ATTACHMENTS:
        add_file_if_always_save_incoming_email_message(files, message)

    smtp_priority = message_obj.get("priority", "")
    smtp_importance = message_obj.get("importance", "")
    high_priority_types = {"high", "important", "1", "urgent"}
    priority = 2 if high_priority_types & {smtp_priority, smtp_importance} else 3

    payload = {
        "body": filtered_body,
        "full_body": full_body,
        "subject": subject,
        "queue": queue,
        "sender_email": sender_email,
        "priority": priority,
        "files": files,
    }

    return create_object_from_email_message(
        message_obj, ticket_id, payload, files, logger=logger
    )
