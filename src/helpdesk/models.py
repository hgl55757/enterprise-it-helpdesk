"""
django-helpdesk：基于 Django、面向小型企业的工单跟踪系统。

(c) Copyright 2008 Jutda. All Rights Reserved. See LICENSE for details.

models.py：定义数据模型及其对应的数据库结构，是 helpdesk 的核心。
"""

from __future__ import annotations

import datetime
import mimetypes
import os
import re
import uuid
from io import StringIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models, router, transaction
from django.db.models import QuerySet
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from markdown import markdown
from markdown.extensions import Extension
from rest_framework import serializers

from helpdesk import settings as helpdesk_settings

from .lib import (
    build_base_url,
    convert_value,
    daily_time_spent_calculation,
    format_time_spent,
)
from .sanitize import sanitize_markdown_html
from .templated_email import send_templated_mail
from .validators import validate_file_extension

User = get_user_model()


class EscapeHtml(Extension):
    def extendMarkdown(self, md):
        md.preprocessors.deregister("html_block")
        md.inlinePatterns.deregister("html")


def get_markdown(text):
    """
    检查 Markdown 可点击链接中的非法协议，并移除协议部分。
    反复检查，直到不再发生替换，以处理替换后文本中仍嵌套非法协议的情况。
    随后将 Markdown 转换为 HTML，清理不安全内容，并返回可用于模板渲染的安全字符串。
    """
    if not text:
        return ""

    # 查找 Markdown 可点击链接，移除不允许的协议
    pattern = re.compile(r"(\[[\s\S]*?\])\(([\w]*?):([\s\S]*?)\)", flags=re.MULTILINE)
    rerun_scheme_check = True  # 标记本轮替换后是否需要再次检查
    while rerun_scheme_check:
        has_illegal_scheme = False
        for m in re.finditer(pattern, text):
            # 检查协议是否在允许列表中
            if m.group(2).lower() in helpdesk_settings.ALLOWED_URL_SCHEMES:
                # 协议安全，保留原链接
                continue
            # 移除协议部分，保留其余内容
            text = text.replace(m.group(0), f"{m.group(1)}({m.group(3)})")
            has_illegal_scheme = True
        rerun_scheme_check = has_illegal_scheme
    rendered = markdown(
        text,
        extensions=[
            EscapeHtml(),
            "markdown.extensions.nl2br",
            "markdown.extensions.fenced_code",
        ],
    )
    # 上面的循环只处理内联链接；输出清理会覆盖所有生成的 HTML
    return mark_safe(sanitize_markdown_html(rendered))


class Queue(models.Model):
    """
    队列是一组工单的集合，通常按业务领域或部门划分。

    例如，公司可以为每种产品建立队列，也可以分别为财务、售前和技术支持建立队列。
    """

    title = models.CharField(
        _("Title"),
        max_length=100,
    )

    slug = models.SlugField(
        _("Slug"),
        max_length=50,
        unique=True,
        help_text=_(
            "This slug is used when building ticket ID's. Once set, "
            "try not to change it or e-mailing may get messy."
        ),
    )

    email_address = models.EmailField(
        _("E-Mail Address"),
        blank=True,
        null=True,
        help_text=_(
            "All outgoing e-mails for this queue will use this e-mail "
            "address. If you use IMAP or POP3, this should be the e-mail "
            "address for that mailbox."
        ),
    )

    locale = models.CharField(
        _("Locale"),
        max_length=10,
        blank=True,
        null=True,
        help_text=_(
            "Locale of this queue. All correspondence in this "
            "queue will be in this language."
        ),
    )

    allow_public_submission = models.BooleanField(
        _("Allow Public Submission?"),
        blank=True,
        default=False,
        help_text=_("Should this queue be listed on the public submission form?"),
    )

    allow_email_submission = models.BooleanField(
        _("Allow E-Mail Submission?"),
        blank=True,
        default=False,
        help_text=_("Do you want to poll the e-mail box below for new tickets?"),
    )

    escalate_days = models.IntegerField(
        _("Escalation Days"),
        blank=True,
        null=True,
        help_text=_(
            "For tickets which are not held, how often do you wish to "
            "increase their priority? Set to 0 for no escalation."
        ),
    )

    new_ticket_cc = models.CharField(
        _("New Ticket CC Address"),
        blank=True,
        null=True,
        max_length=200,
        help_text=_(
            "If an e-mail address is entered here, then it will "
            "receive notification of all new tickets created for this queue. "
            "Enter a comma between multiple e-mail addresses."
        ),
    )

    updated_ticket_cc = models.CharField(
        _("Updated Ticket CC Address"),
        blank=True,
        null=True,
        max_length=200,
        help_text=_(
            "If an e-mail address is entered here, then it will "
            "receive notification of all activity (new tickets, closed "
            "tickets, updates, reassignments, etc) for this queue. Separate "
            "multiple addresses with a comma."
        ),
    )

    enable_notifications_on_email_events = models.BooleanField(
        _("Notify contacts when email updates arrive"),
        blank=True,
        default=False,
        help_text=_(
            "When an email arrives to either create a ticket or to "
            "interact with an existing discussion. Should email notifications be sent ? "
            "Note: the new_ticket_cc and updated_ticket_cc work independently of this feature"
        ),
    )

    email_box_type = models.CharField(
        _("E-Mail Box Type"),
        max_length=5,
        choices=(
            ("pop3", _("POP 3")),
            ("imap", _("IMAP")),
            ("oauth", _("IMAP OAUTH")),
            ("local", _("Local Directory")),
        ),
        blank=True,
        null=True,
        help_text=_(
            "E-Mail server type for creating tickets automatically "
            "from a mailbox - both POP3 and IMAP are supported, as well as "
            "reading from a local directory."
        ),
    )

    email_box_host = models.CharField(
        _("E-Mail Hostname"),
        max_length=200,
        blank=True,
        null=True,
        help_text=_(
            "Your e-mail server address - either the domain name or "
            'IP address. May be "localhost".'
        ),
    )

    email_box_port = models.IntegerField(
        _("E-Mail Port"),
        blank=True,
        null=True,
        help_text=_(
            "Port number to use for accessing e-mail. Default for "
            'POP3 is "110", and for IMAP is "143". This may differ on some '
            "servers. Leave it blank to use the defaults."
        ),
    )

    email_box_ssl = models.BooleanField(
        _("Use SSL for E-Mail?"),
        blank=True,
        default=False,
        help_text=_(
            "Whether to use SSL for IMAP or POP3 - the default ports "
            "when using SSL are 993 for IMAP and 995 for POP3."
        ),
    )

    email_box_user = models.CharField(
        _("E-Mail Username"),
        max_length=200,
        blank=True,
        null=True,
        help_text=_("Username for accessing this mailbox."),
    )

    email_box_pass = models.CharField(
        _("E-Mail Password"),
        max_length=200,
        blank=True,
        null=True,
        help_text=_("Password for the above username"),
    )

    email_box_imap_folder = models.CharField(
        _("IMAP Folder"),
        max_length=100,
        blank=True,
        null=True,
        help_text=_(
            "If using IMAP, what folder do you wish to fetch messages "
            "from? This allows you to use one IMAP account for multiple "
            "queues, by filtering messages on your IMAP server into separate "
            "folders. Default: INBOX."
        ),
    )

    email_box_local_dir = models.CharField(
        _("E-Mail Local Directory"),
        max_length=200,
        blank=True,
        null=True,
        help_text=_(
            "If using a local directory, what directory path do you "
            "wish to poll for new email? "
            "Example: /var/lib/mail/helpdesk/"
        ),
    )

    permission_name = models.CharField(
        _("Django auth permission name"),
        max_length=72,  # 为 prepare_permission_name() 在 slug 前添加的字符预留长度
        blank=True,
        null=True,
        editable=False,
        help_text=_("Name used in the django.contrib.auth permission system"),
    )

    email_box_interval = models.IntegerField(
        _("E-Mail Check Interval"),
        help_text=_("How often do you wish to check this mailbox? (in Minutes)"),
        blank=True,
        null=True,
        default="5",
    )

    email_box_last_check = models.DateTimeField(
        blank=True,
        null=True,
        editable=False,
        # 此字段由 management/commands/get_mail.py 更新
    )

    socks_proxy_type = models.CharField(
        _("Socks Proxy Type"),
        max_length=8,
        choices=(("socks4", _("SOCKS4")), ("socks5", _("SOCKS5"))),
        blank=True,
        null=True,
        help_text=_(
            "SOCKS4 or SOCKS5 allows you to proxy your connections through a SOCKS server."
        ),
    )

    socks_proxy_host = models.GenericIPAddressField(
        _("Socks Proxy Host"),
        blank=True,
        null=True,
        help_text=_("Socks proxy IP address. Default: 127.0.0.1"),
    )

    socks_proxy_port = models.IntegerField(
        _("Socks Proxy Port"),
        blank=True,
        null=True,
        help_text=_("Socks proxy port number. Default: 9150 (default TOR port)"),
    )

    logging_type = models.CharField(
        _("Logging Type"),
        max_length=5,
        choices=(
            ("none", _("None")),
            ("debug", _("Debug")),
            ("info", _("Information")),
            ("warn", _("Warning")),
            ("error", _("Error")),
            ("crit", _("Critical")),
        ),
        blank=True,
        null=True,
        help_text=_(
            "Set the default logging level. All messages at that "
            "level or above will be logged to the directory set "
            "below. If no level is set, logging will be disabled."
        ),
    )

    logging_dir = models.CharField(
        _("Logging Directory"),
        max_length=200,
        blank=True,
        null=True,
        help_text=_(
            "If logging is enabled, what directory should we use to "
            "store log files for this queue? "
            "The standard logging mechanisms are used if no directory is set"
        ),
    )

    default_owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="default_owner",
        blank=True,
        null=True,
        verbose_name=_("Default owner"),
    )

    dedicated_time = models.DurationField(
        help_text=_("Time to be spent on this Queue in total"), blank=True, null=True
    )

    def __str__(self):
        return f"{self.title}"

    class Meta:
        ordering = ("title",)
        verbose_name = _("Queue")
        verbose_name_plural = _("Queues")

    def _from_address(self):
        """
        提供 SMTP 格式的发件人地址，例如 'Name <email>'。
        必要时可将简短错误信息放入发件人名称，便于管理员发现并修复。
        """
        if not self.email_address:
            # 检查是否已经采用 "Foo <foo@example.com>" 格式
            default_email = re.match(
                ".*<(?P<email>.*@*.)>", settings.DEFAULT_FROM_EMAIL
            )
            if default_email is not None:
                # 已采用正确格式，直接使用
                return f"NO QUEUE EMAIL ADDRESS DEFINED {settings.DEFAULT_FROM_EMAIL}"
            else:
                return f"NO QUEUE EMAIL ADDRESS DEFINED <{settings.DEFAULT_FROM_EMAIL}>"
        else:
            return f"{self.title} <{self.email_address}>"

    from_address = property(_from_address)

    @property
    def time_spent(self):
        """
        汇总队列内各工单处理记录的耗时，返回计算得到的总耗时。
        """
        res = FollowUp.objects.filter(ticket__queue=self).aggregate(
            models.Sum("time_spent")
        )
        return res.get("time_spent__sum", datetime.timedelta(0))

    @property
    def time_spent_formated(self):
        return format_time_spent(self.time_spent)

    def prepare_permission_name(self):
        """
        生成权限代号，并保存到 permission_name 中。
        :return: 可用于创建 Permission 对象的权限代号。
        """
        # 准备与此队列关联的权限
        basename = f"queue_access_{self.slug}"
        self.permission_name = f"helpdesk.{basename}"
        return basename

    def save(self, *args, **kwargs):
        if self.email_box_type == "imap" and not self.email_box_imap_folder:
            self.email_box_imap_folder = "INBOX"

        if self.socks_proxy_type:
            if not self.socks_proxy_host:
                self.socks_proxy_host = "127.0.0.1"
            if not self.socks_proxy_port:
                self.socks_proxy_port = 9150
        else:
            self.socks_proxy_host = None
            self.socks_proxy_port = None

        if not self.email_box_port:
            if self.email_box_type == "imap" and self.email_box_ssl:
                self.email_box_port = 993
            elif self.email_box_type == "imap" and not self.email_box_ssl:
                self.email_box_port = 143
            elif self.email_box_type == "pop3" and self.email_box_ssl:
                self.email_box_port = 995
            elif self.email_box_type == "pop3" and not self.email_box_ssl:
                self.email_box_port = 110

        if not self.id:
            # 准备权限代号及权限对象
            # 即使当前配置暂时不需要这些权限，也进行准备
            basename = self.prepare_permission_name()

            Permission.objects.create(
                name=_("Permission for queue: ") + self.title,
                content_type=ContentType.objects.get_for_model(self.__class__),
                codename=basename,
            )

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        permission_name = self.permission_name
        super().delete(*args, **kwargs)

        # 队列成功删除后，删除对应权限（如果存在）
        if permission_name:
            try:
                p = Permission.objects.get(codename=permission_name[9:])
                p.delete()
            except ObjectDoesNotExist:
                pass


def mk_secret():
    return str(uuid.uuid4())


class Ticket(models.Model):
    """
    为便于快速创建工单，只要求填写用于分类和管理的最少必要字段。
    用户之后可以返回并补充其他信息。

    例如，客户打电话时，可以先填写基本信息并保存工单，尽快将工单编号告知客户；
    通话结束后，再补充详细内容。

    assigned_to 是可选字段。未分配的工单会显示在仪表盘上，提醒工作人员主动接单。
    """

    OPEN_STATUS = helpdesk_settings.OPEN_STATUS
    REOPENED_STATUS = helpdesk_settings.REOPENED_STATUS
    RESOLVED_STATUS = helpdesk_settings.RESOLVED_STATUS
    CLOSED_STATUS = helpdesk_settings.CLOSED_STATUS
    DUPLICATE_STATUS = helpdesk_settings.DUPLICATE_STATUS

    STATUS_CHOICES = helpdesk_settings.TICKET_STATUS_CHOICES
    OPEN_STATUSES = helpdesk_settings.TICKET_OPEN_STATUSES
    STATUS_CHOICES_FLOW = helpdesk_settings.TICKET_STATUS_CHOICES_FLOW
    STATUS_CSS_CLASSES = helpdesk_settings.TICKET_STATUS_CSS_CLASSES

    PRIORITY_CHOICES = helpdesk_settings.TICKET_PRIORITY_CHOICES
    PRIORITY_CSS_CLASSES = helpdesk_settings.TICKET_PRIORITY_CSS_CLASSES

    title = models.CharField(_("Title"), max_length=200)

    queue = models.ForeignKey(Queue, on_delete=models.CASCADE, verbose_name=_("Queue"))

    created = models.DateTimeField(
        _("Created"),
        blank=True,
        help_text=_("Date this ticket was first created"),
        auto_now_add=True,
    )

    modified = models.DateTimeField(
        _("Modified"),
        blank=True,
        help_text=_("Date this ticket was most recently changed."),
        auto_now=True,
    )

    # 账号身份与通知邮箱分开保存；旧工单、匿名及邮件工单允许暂不关联账号。
    submitter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_tickets",
        verbose_name=_("Submitter account"),
        help_text=_("The authenticated user who submitted this ticket."),
    )

    # 可空扩展兼容旧工单；业务部门与支持队列是两个独立概念。
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("Created by"),
        on_delete=models.PROTECT,
        related_name="created_helpdesk_tickets",
        null=True,
        blank=True,
        editable=False,
    )
    asset = models.ForeignKey(
        "itservice.Asset",
        verbose_name=_("Reported asset"),
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )
    requester_department = models.ForeignKey(
        "itservice.Department",
        verbose_name=_("Requester department at creation"),
        on_delete=models.PROTECT,
        related_name="reported_tickets",
        null=True,
        blank=True,
        editable=False,
    )

    submitter_email = models.EmailField(
        _("Submitter E-Mail"),
        blank=True,
        null=True,
        help_text=_(
            "The submitter will receive an email for all public "
            "follow-ups left for this task."
        ),
    )

    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="assigned_to",
        blank=True,
        null=True,
        verbose_name=_("Assigned to"),
    )

    status = models.IntegerField(
        _("Status"), choices=STATUS_CHOICES, default=OPEN_STATUS
    )

    on_hold = models.BooleanField(
        _("On Hold"),
        blank=True,
        default=False,
        help_text=_("If a ticket is on hold, it will not automatically be escalated."),
    )

    description = models.TextField(
        _("Description"),
        blank=True,
        null=True,
        help_text=_("The content of the customers query."),
    )

    resolution = models.TextField(
        _("Resolution"),
        blank=True,
        null=True,
        help_text=_("The resolution provided to the customer by our staff."),
    )

    priority = models.IntegerField(
        _("Priority"),
        choices=PRIORITY_CHOICES,
        default=3,
        blank=3,
        help_text=_("1 = Highest Priority, 5 = Low Priority"),
    )

    due_date = models.DateTimeField(
        _("Due on"),
        blank=True,
        null=True,
    )

    last_escalation = models.DateTimeField(
        blank=True,
        null=True,
        editable=False,
        help_text=_(
            "The date this ticket was last escalated - updated "
            "automatically by management/commands/escalate_tickets.py."
        ),
    )

    secret_key = models.CharField(
        _("Secret key needed for viewing/editing ticket by non-logged in users"),
        max_length=36,
        default=mk_secret,
    )

    kbitem = models.ForeignKey(
        "KBItem",
        blank=True,
        null=True,
        on_delete=models.CASCADE,
        verbose_name=_(
            "Knowledge base item the user was viewing when they created this ticket."
        ),
    )

    merged_to = models.ForeignKey(
        "self",
        verbose_name=_("merged to"),
        related_name="merged_tickets",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )

    class Meta:
        get_latest_by = "created"
        ordering = ("id",)
        verbose_name = _("Ticket")
        verbose_name_plural = _("Tickets")

    def __str__(self) -> str:
        return f"{self.id} {self.title}"

    def get_absolute_url(self) -> str:
        return reverse_lazy("helpdesk:view", args=(self.id,))

    def save(self, *args, **kwargs) -> None:
        if len(self.title) > 200:
            self.title = self.title[:197] + "..."

        # 工单与同步SLA信号同事务，避免创建记录成功但计时初始化失败。
        alias = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=alias):
            super().save(*args, **kwargs)

    @property
    def time_spent(self):
        """
        汇总该工单所有 FollowUp 的耗时，返回计算得到的总耗时。
        """
        res = FollowUp.objects.filter(ticket=self).aggregate(models.Sum("time_spent"))
        return res.get("time_spent__sum", datetime.timedelta(0))

    @property
    def time_spent_formated(self):
        return format_time_spent(self.time_spent)

    def send(self, roles, dont_send_to=None, sent_to=None, **kwargs):
        """
        向需要关注此工单的收件人发送通知。

        roles 是字典，将角色映射到 (模板, 上下文) 二元组。
        未出现在字典中的角色不会收到本次通知。
        支持的角色有 submitter、new_ticket_cc、ticket_cc 和 assigned_to。

        示例：
        {
            'submitter': (template_name, context),
            'assigned_to': (template_name2, context),
        }

        **kwargs 会传给 templated_email.py 中的 send_templated_mail。
        返回不应重复发送的邮箱地址集合，包含已发送地址、dont_send_to 及队列邮箱。
        """
        recipients = set()

        if dont_send_to is not None:
            recipients.update(dont_send_to)

        recipients.add(self.queue.email_address)

        def send(role, recipient):
            if recipient and recipient not in recipients and role in roles:
                template, context = roles[role]
                delivered = send_templated_mail(
                    template,
                    context,
                    recipient,
                    sender=self.queue.from_address,
                    **kwargs,
                )
                recipients.add(recipient)
                if sent_to is not None and delivered:
                    sent_to.add(recipient)

        send("submitter", self.submitter_email)
        send("ticket_cc", self.queue.updated_ticket_cc)
        send("new_ticket_cc", self.queue.new_ticket_cc)
        if self.assigned_to:
            send("assigned_to", self.assigned_to.email)
        if self.queue.enable_notifications_on_email_events:
            for cc in self.ticketcc_set.all():
                send("ticket_cc", cc.email_address)
        return recipients

    def get_notification_recipients(self, user=None):
        """
        在发送公开处理记录之前，生成用于提示用户的收件人列表。
        """
        recipients = set()
        exclude = {self.queue.email_address}
        if user and user.email:
            exclude.add(user.email)

        if self.submitter_email and self.submitter_email not in exclude:
            recipients.add(self.submitter_email)

        if (
            self.assigned_to
            and self.assigned_to.email
            and self.assigned_to.email not in exclude
            and self.assigned_to.usersettings_helpdesk.email_on_ticket_change
        ):
            recipients.add(self.assigned_to.email)

        if self.queue.updated_ticket_cc and self.queue.updated_ticket_cc not in exclude:
            recipients.add(self.queue.updated_ticket_cc)

        if self.queue.enable_notifications_on_email_events:
            for cc in self.ticketcc_set.all():
                addr = cc.email_address
                if addr and addr not in exclude:
                    recipients.add(addr)

        return sorted(recipients)

    @property
    def get_assigned_to(self) -> str:
        """
        显示工单处理人的全名或用户名；未分配时显示“未分配”。
        """

        taker = self.assigned_to

        if not taker:
            return _("Unassigned")

        return taker.get_full_name() or taker.get_username()

    @property
    def ticket(self) -> str:
        """
        生成便于阅读的工单编号，由队列 slug 和工单 ID 组成，通常用于邮件主题。
        """

        return f"[{self.ticket_for_url}]"

    @property
    def ticket_for_url(self) -> str:
        """
        生成适合放入 URL 的工单编号，用于链接。
        """
        return f"{self.queue.slug}-{self.id}"

    @property
    def get_priority_css_class(self) -> str:
        """
        返回优先级对应的 Bootstrap 样式类。

        为兼容旧代码而保留，供 API 的 row_class 字段及部分非 DataTables 模板使用。
        注意：此处返回的是不带前缀的徽章类（如 success），在 Bootstrap 5 的 <tr> 上不生效。
        徽章渲染请参见 get_priority_badge_class。
        """
        CSS_MAP = {1: "danger", 2: "warning", 5: "success"}
        return CSS_MAP.get(self.priority, "")

    @property
    def get_status_badge_class(self) -> str:
        """
        从配置中获取工单状态徽章对应的 Bootstrap 样式类。
        """

        return self.STATUS_CSS_CLASSES.get(self.status, "")

    @property
    def get_priority_badge_class(self) -> str:
        """
        从配置中获取优先级徽章对应的 Bootstrap 样式类。
        """
        return self.PRIORITY_CSS_CLASSES.get(self.priority, "")

    @property
    def get_status(self) -> str:
        """
        显示工单状态；需要时附加“挂起”提示。
        """

        held_msg, dep_msg = _("On Hold"), _("Open dependencies")
        status = self.get_status_display()

        if self.on_hold:
            status = f"{status} - {held_msg}"

        if not self.can_be_resolved:
            status = f"{status} - {dep_msg}"

        return status

    def _get_allowed_status_flow(self):
        """
        返回当前状态允许切换到的工单状态列表。
        """
        status_id_list = self.STATUS_CHOICES_FLOW.get(self.status, ())
        if status_id_list:
            # 保持配置中的状态顺序，并添加用于展示的标签
            status_dict = dict(helpdesk_settings.TICKET_STATUS_CHOICES)
            new_statuses = [
                (status_id, status_dict.get(status_id, _("No label")))
                for status_id in status_id_list
            ]
        else:
            # 若当前状态没有对应映射，则默认允许所有状态选项
            new_statuses = helpdesk_settings.TICKET_STATUS_CHOICES
        return new_statuses

    get_allowed_status_flow = property(_get_allowed_status_flow)

    @property
    def ticket_url(self) -> str:
        """
        返回此工单的公开查看链接，用于提供给工单提交人。
        """
        base_url = build_base_url()
        path = reverse_lazy("helpdesk:public_view")

        return f"{base_url}{path}?ticket={self.ticket_for_url}&email={self.submitter_email}&key={self.secret_key}"

    @property
    def staff_url(self) -> str:
        """
        返回包含完整域名的工单绝对 URL。
        """

        base_url = build_base_url()
        path = self.get_absolute_url()

        return f"{base_url}{path}"

    @property
    def can_be_resolved(self) -> bool:
        """
        若所有依赖工单均已解决（或没有依赖），返回 True；否则返回 False。
        """

        qs = TicketDependency.objects.filter(ticket=self)
        unresolved_deps = qs.filter(depends_on__status__in=Ticket.OPEN_STATUSES)
        return not unresolved_deps.exists()

    def get_submitter_userprofile(self) -> User | None:
        return self.submitter

    @staticmethod
    def queue_and_id_from_query(query) -> tuple[str, str]:
        """
        执行与 ticket_for_url 相反的解析，正确处理 slug 中包含连字符的队列。

        例如：
            "pay-1" -> ("pay", "1")
            "1-ord-99-72" -> ("1-ord-99", "72")
        """

        *parts, ticket_id = query.split("-")
        return "-".join(parts), ticket_id

    def get_markdown(self) -> SafeString:
        return get_markdown(self.description)

    @property
    def get_resolution_markdown(self) -> SafeString:
        return get_markdown(self.resolution)

    def add_email_to_ticketcc_if_not_in(
        self,
        email: str | None = None,
        user: User | None = None,
        ticketcc: TicketCC | None = None,
    ) -> TicketCC | None:
        """
        检查给定的 email、user_email 或 ticketcc_email 是否已经关联到工单
        （提交人邮箱、处理人邮箱或抄送列表）。
        若未重复，则新增工单抄送记录，或将传入的抄送记录移到当前工单。
        """

        new_email = (
            getattr(ticketcc, "display", None) or getattr(user, "email", None) or email
        )
        if not new_email:
            raise ValueError(
                "You must provide at least one parameter to get the email from",
            )

        # 收集已关联到此工单的所有邮箱地址
        ticket_emails = [x.display for x in self.ticketcc_set.all()] + [
            self.submitter_email,
            getattr(self.assigned_to, "email", None),
        ]

        # 检查该邮箱是否尚未关联到工单
        if new_email in ticket_emails:
            return

        if ticketcc:
            ticketcc.ticket = self
            ticketcc.save(update_fields=["ticket"])
        elif user:
            ticketcc, _ = self.ticketcc_set.get_or_create(user=user)
        else:
            ticketcc, _ = self.ticketcc_set.get_or_create(email=new_email)

        return ticketcc

    def public_custom_field_values(self):
        """
        返回允许向工单提交人展示的自定义字段值。
        """
        return self.ticketcustomfieldvalue_set.filter(
            field__staff_only=False
        ).select_related("field")

    def set_custom_field_values(self) -> None:
        for field in CustomField.objects.all():
            try:
                value = self.ticketcustomfieldvalue_set.get(field=field).value
            except TicketCustomFieldValue.DoesNotExist:
                value = None
            setattr(self, f"custom_{field.name}", value)

    def save_custom_field_values(self, data) -> None:
        for field, value in data.items():
            if field.startswith("custom_"):
                field_name = field.replace("custom_", "", 1)
                customfield = CustomField.objects.get(name=field_name)
                cfv, created = self.ticketcustomfieldvalue_set.get_or_create(
                    field=customfield, defaults={"value": convert_value(value)}
                )
                if not created:
                    cfv.value = convert_value(value)
                    cfv.save()


class FollowUpManager(models.Manager):
    def private_followups(self):
        return self.filter(public=False)

    def public_followups(self):
        return self.filter(public=True)


class FollowUp(models.Model):
    """
    FollowUp 表示一次工单评论和／或变更。
    它保存简短标题、用户评论和本次记录的新状态，便于在工单详情页展示。
    标题会在保存时根据用户执行的操作自动生成。

    设计上，非公开的处理记录不向提交人展示，也不通过邮件发送给提交人，工作人员可见。
    注意：这是处理记录本身的可见性规则；若评论被复制到 Ticket.resolution，
    仍需单独检查解决方案的展示与通知逻辑，不能仅依赖 public 标记防止泄露。
    """

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        verbose_name=_("Ticket"),
    )

    date = models.DateTimeField(_("Date"), default=timezone.now)

    title = models.CharField(
        _("Title"),
        max_length=200,
        blank=True,
        null=True,
    )

    comment = models.TextField(
        _("Comment"),
        blank=True,
        null=True,
    )

    public = models.BooleanField(
        _("Public"),
        blank=True,
        default=False,
        help_text=_(
            "Public tickets are viewable by the submitter and all "
            "staff, but non-public tickets can only be seen by staff."
        ),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("User"),
    )

    new_status = models.IntegerField(
        _("New Status"),
        choices=Ticket.STATUS_CHOICES,
        blank=True,
        null=True,
        help_text=_("If the status was changed, what was it changed to?"),
    )

    message_id = models.CharField(
        _("E-Mail ID"),
        max_length=256,
        blank=True,
        null=True,
        help_text=_("The Message ID of the submitter's email."),
        editable=False,
    )

    objects = FollowUpManager()

    time_spent = models.DurationField(
        help_text=_("Time spent on this follow up"), blank=True, null=True
    )

    email_recipients = models.JSONField(
        _("E-Mail Recipients"),
        blank=True,
        null=True,
        default=None,
        help_text=_(
            "Addresses successfully notified by e-mail about this follow-up. "
            "Null means recipients were not recorded."
        ),
    )

    class Meta:
        ordering = ("date",)
        verbose_name = _("Follow-up")
        verbose_name_plural = _("Follow-ups")

    def __str__(self):
        return f"{self.title}"

    def get_absolute_url(self):
        return f"{self.ticket.get_absolute_url()}#followup{self.id}"

    def save(self, *args, **kwargs):
        self.ticket.modified = timezone.now()
        self.ticket.save()

        if helpdesk_settings.FOLLOWUP_TIME_SPENT_AUTO and not self.time_spent:
            self.time_spent = self.time_spent_calculation()

        super().save(*args, **kwargs)

    def get_markdown(self):
        return get_markdown(self.comment)

    #: 私有处理记录：仅工作人员可见的内部备注。
    DIRECTION_INTERNAL = "internal"
    #: 工作人员发出的公开处理记录，面向提交人。
    DIRECTION_OUTBOUND = "outbound"
    #: 来自提交人的公开处理记录。
    DIRECTION_INBOUND = "inbound"

    @property
    def is_from_submitter(self):
        """
        判断这条处理记录是否来自服务台外部的提交人。

        通过邮件收到的记录带有提交人的消息 ID。
        否则根据作者判断：非工作人员视为提交人，工作人员或无作者的记录不视为提交人。
        此规则有一个已知例外：公开工单页面目前不会为匿名提交记录用户，
        因此这类记录的作者为空，无法与服务台自动生成的记录区分，会被判定为非提交人来源。
        """
        from helpdesk.decorators import is_helpdesk_staff

        if self.message_id:
            return True
        if self.user is None:
            return False
        return not is_helpdesk_staff(self.user)

    @property
    def direction(self):
        """
        返回处理记录的流向，用于界面展示。
        私有记录只在服务台内部流转，无论作者是谁，均返回 DIRECTION_INTERNAL。
        """
        if not self.public:
            return self.DIRECTION_INTERNAL
        if self.is_from_submitter:
            return self.DIRECTION_INBOUND
        return self.DIRECTION_OUTBOUND

    @property
    def time_spent_formated(self):
        return format_time_spent(self.time_spent)

    def time_spent_calculation(self):
        """
        根据规则配置计算并返回时间差 timedelta。
        """

        open_hours = helpdesk_settings.FOLLOWUP_TIME_SPENT_OPENING_HOURS
        holidays = helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_HOLIDAYS
        exclude_statuses = helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_STATUSES
        exclude_queues = helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_QUEUES

        # 查询此工单之前的处理记录
        prev_fup_qs = self.ticket.followup_set.all()
        if self.id:
            # 若当前记录已存在于数据库，仅保留时间早于它的记录
            prev_fup_qs = prev_fup_qs.filter(date__lt=self.date)

        # 处理耗时统计的排除规则

        # 从上一条处理记录或工单中获取先前状态，用于检查排除规则
        if exclude_statuses:
            try:
                prev_fup = prev_fup_qs.latest("date")
                prev_status = prev_fup.new_status
            except ObjectDoesNotExist:
                prev_status = self.ticket.status

            # 命中状态排除规则，不计入耗时
            if prev_status in exclude_statuses:
                return datetime.timedelta(seconds=0)

        # 获取先前所属队列，用于检查排除规则
        if exclude_queues:
            try:
                prev_fup_ids = prev_fup_qs.values_list("id", flat=True)
                prev_queue_change = TicketChange.objects.filter(
                    followup_id__in=prev_fup_ids, field=_("Queue")
                ).latest("id")
                prev_queue = Queue.objects.get(pk=prev_queue_change.new_value)
                prev_queue_slug = prev_queue.slug
            except ObjectDoesNotExist:
                prev_queue_slug = self.ticket.queue.slug

            # 命中队列排除规则，不计入耗时
            if prev_queue_slug in exclude_queues:
                return datetime.timedelta(seconds=0)

        # 未命中排除规则

        time_spent_seconds = 0

        # 从上一条处理记录或工单中获取起始时间
        try:
            prev_fup = prev_fup_qs.latest("date")
            earliest = prev_fup.date
        except ObjectDoesNotExist:
            earliest = self.ticket.created

        # 结束时间为当前处理记录的时间
        latest = self.date

        # 按天拆分时间区间
        days = latest.toordinal() - earliest.toordinal()
        for day in range(days + 1):
            if day == 0:
                start_day_time = earliest
                if days == 0:
                    # 起止时间在同一天时的处理
                    end_day_time = latest
                else:
                    end_day_time = earliest.replace(
                        hour=23, minute=59, second=59, microsecond=999999
                    )
            elif day == days:
                start_day_time = latest.replace(hour=0, minute=0, second=0)
                end_day_time = latest
            else:
                middle_day_time = earliest + datetime.timedelta(days=day)
                start_day_time = middle_day_time.replace(hour=0, minute=0, second=0)
                end_day_time = middle_day_time.replace(
                    hour=23, minute=59, second=59, microsecond=999999
                )

            if start_day_time.strftime("%Y-%m-%d") not in holidays:
                time_spent_seconds += daily_time_spent_calculation(
                    start_day_time, end_day_time, open_hours
                )

        return datetime.timedelta(seconds=time_spent_seconds)


class TicketChangeQuerySet(models.QuerySet):
    def public(self):
        """
        返回允许向提交人展示的字段变更。
        自定义字段变更以字段名记录；仅工作人员可见的自定义字段变更会被排除。
        """
        return self.exclude(
            field__in=CustomField.objects.filter(staff_only=True).values("name")
        )


class TicketChange(models.Model):
    """
    记录每次 FollowUp 对所属工单所做的字段变更（如标题、优先级等），用于展示变更明细。
    """

    followup = models.ForeignKey(
        FollowUp,
        on_delete=models.CASCADE,
        verbose_name=_("Follow-up"),
    )

    field = models.CharField(
        _("Field"),
        max_length=200,
    )

    old_value = models.TextField(
        _("Old Value"),
        blank=True,
        null=True,
    )

    new_value = models.TextField(
        _("New Value"),
        blank=True,
        null=True,
    )

    objects = TicketChangeQuerySet.as_manager()

    def __str__(self):
        out = f"{self.field} "
        if not self.new_value:
            out += gettext("removed")
        elif not self.old_value:
            out += gettext("set to %s") % self.new_value
        else:
            out += gettext('changed from "%(old_value)s" to "%(new_value)s"') % {
                "old_value": self.old_value,
                "new_value": self.new_value,
            }
        return out

    class Meta:
        verbose_name = _("Ticket change")
        verbose_name_plural = _("Ticket changes")


def attachment_path(instance, filename):
    """
    转发调用附件实例的方法，获取附件存储路径。
    """
    return instance.attachment_path(filename)


class Attachment(models.Model):
    """
    表示附件文件，可来自电子邮件附件，也可通过网页上传。
    """

    file = models.FileField(
        _("File"),
        upload_to=attachment_path,
        max_length=1000,
        validators=[validate_file_extension],
    )

    filename = models.CharField(
        _("Filename"),
        blank=True,
        max_length=1000,
    )

    mime_type = models.CharField(
        _("MIME Type"),
        blank=True,
        max_length=255,
    )

    size = models.IntegerField(
        _("Size"),
        blank=True,
        help_text=_("Size of this file in bytes"),
    )

    def __str__(self):
        return f"{self.filename}"

    def save(self, *args, **kwargs):
        if not self.size:
            self.size = self.get_size()

        if not self.filename:
            self.filename = self.get_filename()

        if not self.mime_type:
            self.mime_type = (
                mimetypes.guess_type(self.filename, strict=False)[0]
                or "application/octet-stream"
            )

        return super().save(*args, **kwargs)

    def get_filename(self):
        return str(self.file)

    def get_size(self):
        return self.file.file.size

    def attachment_path(self, filename):
        """
        生成附件存储路径，将文件放入与工单／处理记录 ID 对应的目录，
        降低同名附件被覆盖的风险。
        """
        assert NotImplementedError(
            "This method is to be implemented by Attachment classes"
        )

    class Meta:
        ordering = ("filename",)
        verbose_name = _("Attachment")
        verbose_name_plural = _("Attachments")
        abstract = True


class FollowUpAttachment(Attachment):
    followup = models.ForeignKey(
        FollowUp,
        on_delete=models.CASCADE,
        verbose_name=_("Follow-up"),
    )

    def attachment_path(self, filename):
        path = f"helpdesk/attachments/{self.followup.ticket.ticket_for_url}-{self.followup.ticket.secret_key}/{self.followup.id}"
        att_path = os.path.join(settings.MEDIA_ROOT, path)
        if (
            settings.STORAGES == "django.core.files.storage.FileSystemStorage"
            and not os.path.exists(att_path)
        ):
            os.makedirs(att_path, helpdesk_settings.HELPDESK_ATTACHMENT_DIR_PERMS)
        return os.path.join(path, filename)


class KBIAttachment(Attachment):
    kbitem = models.ForeignKey(
        "KBItem",
        on_delete=models.CASCADE,
        verbose_name=_("Knowledge base item"),
    )

    def attachment_path(self, filename):
        path = f"helpdesk/attachments/kb/{self.kbitem.category}/{self.kbitem.id}"
        att_path = os.path.join(settings.MEDIA_ROOT, path)
        if (
            settings.STORAGES == "django.core.files.storage.FileSystemStorage"
            and not os.path.exists(att_path)
        ):
            os.makedirs(att_path, helpdesk_settings.HELPDESK_ATTACHMENT_DIR_PERMS)
        return os.path.join(path, filename)


class PreSetReply(models.Model):
    """
    允许管理员定义预设回复，简化处理进展和解决方案的发送。
    预设回复本质上是可使用有限上下文的 Django 模板。
    例如，可遍历 {{ ticket.followup_set.all }}，按层次展示所有处理记录。

    回复工单时，用户可以选择当前队列的预设回复，并通过 AJAX 获取正文。
    """

    class Meta:
        ordering = ("name",)
        verbose_name = _("Pre-set reply")
        verbose_name_plural = _("Pre-set replies")

    queues = models.ManyToManyField(
        Queue,
        blank=True,
        help_text=_(
            "Leave blank to allow this reply to be used for all "
            "queues, or select those queues you wish to limit this reply to."
        ),
    )

    name = models.CharField(
        _("Name"),
        max_length=100,
        help_text=_(
            "Only used to assist users with selecting a reply - not shown to the user."
        ),
    )

    body = models.TextField(
        _("Body"),
        help_text=_(
            "Context available: {{ ticket }} - ticket object (eg "
            "{{ ticket.title }}); {{ queue }} - The queue; and {{ user }} "
            "- the current user."
        ),
    )

    def __str__(self):
        return f"{self.name}"


class EscalationExclusion(models.Model):
    """
    EscalationExclusion 用于指定不执行优先级升级的日期，例如周末或公共假日。
    也适用于每周仅在某一天处理业务的队列。

    如需定期创建排除日期，可参考 README 中运行 create_escalation_exclusions.py 的 cron 示例。
    """

    queues = models.ManyToManyField(
        Queue,
        blank=True,
        help_text=_(
            "Leave blank for this exclusion to be applied to all queues, "
            "or select those queues you wish to exclude with this entry."
        ),
    )

    name = models.CharField(
        _("Name"),
        max_length=100,
    )

    date = models.DateField(
        _("Date"),
        help_text=_("Date on which escalation should not happen"),
    )

    def __str__(self):
        return f"{self.name}"

    class Meta:
        verbose_name = _("Escalation exclusion")
        verbose_name_plural = _("Escalation exclusions")


class EmailTemplate(models.Model):
    """
    邮件模板比其他模板更常需要修改，因此存储在数据库中。
    这样管理员无需访问文件系统，也能修改邮件模板。
    """

    template_name = models.CharField(
        _("Template Name"),
        max_length=100,
    )

    subject = models.CharField(
        _("Subject"),
        max_length=100,
        help_text=_(
            'This will be prefixed with "[ticket.ticket] ticket.title"'
            '. We recommend something simple such as "(Updated") or "(Closed)"'
            " - the same context is available as in plain_text, below."
        ),
    )

    heading = models.CharField(
        _("Heading"),
        max_length=100,
        help_text=_(
            "In HTML e-mails, this will be the heading at the top of "
            "the email - the same context is available as in plain_text, "
            "below."
        ),
    )

    plain_text = models.TextField(
        _("Plain Text"),
        help_text=_(
            "The context available to you includes {{ ticket }}, "
            "{{ queue }}, and depending on the time of the call: "
            "{{ resolution }} or {{ comment }}."
        ),
    )

    html = models.TextField(
        _("HTML"),
        help_text=_("The same context is available here as in plain_text, above."),
    )

    locale = models.CharField(
        _("Locale"),
        max_length=10,
        blank=True,
        null=True,
        help_text=_("Locale of this template."),
    )

    def __str__(self):
        return f"{self.template_name}"

    class Meta:
        ordering = ("template_name", "locale")
        verbose_name = _("e-mail template")
        verbose_name_plural = _("e-mail templates")


class KBCategory(models.Model):
    """
    表示知识库中一组问答所属的分类。
    """

    name = models.CharField(_("Name of the category"), max_length=100)
    title = models.CharField(_("Title on knowledgebase page"), max_length=100)
    slug = models.SlugField(_("Slug"))
    description = models.TextField(_("Description"))
    queue = models.ForeignKey(
        Queue,
        blank=True,
        null=True,
        on_delete=models.CASCADE,
        verbose_name=_(
            "Default queue when creating a ticket after viewing this category."
        ),
    )
    public = models.BooleanField(
        default=True, verbose_name=_("Is KBCategory publicly visible?")
    )

    class Meta:
        ordering = ("title",)
        verbose_name = _("Knowledge base category")
        verbose_name_plural = _("Knowledge base categories")

    def __str__(self) -> str:
        return f"{self.name}"

    def get_absolute_url(self) -> str:
        return reverse_lazy("helpdesk:kb_category", kwargs={"slug": self.slug})


class KBItem(models.Model):
    """
    表示知识库中的一篇条目，采用简单的问答形式。
    """

    voted_by = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="votes")
    downvoted_by = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name="downvotes"
    )
    category = models.ForeignKey(
        KBCategory, on_delete=models.CASCADE, verbose_name=_("Category")
    )
    title = models.CharField(
        _("Title"),
        max_length=100,
    )
    question = models.TextField(_("Question"))
    answer = models.TextField(_("Answer"))
    votes = models.IntegerField(
        _("Votes"), help_text=_("Total number of votes cast for this item"), default=0
    )
    recommendations = models.IntegerField(
        _("Positive Votes"),
        help_text=_("Number of votes for this item which were POSITIVE."),
        default=0,
    )

    last_updated = models.DateTimeField(
        _("Last Updated"),
        help_text=_("The date on which this question was most recently changed."),
        blank=True,
    )

    team = models.ForeignKey(
        helpdesk_settings.HELPDESK_TEAMS_MODEL,
        on_delete=models.SET_NULL,
        verbose_name=_("Team"),
        blank=True,
        null=True,
    )

    order = models.PositiveIntegerField(_("Order"), blank=True, null=True)
    enabled = models.BooleanField(_("Enabled to display to users"), default=True)

    class Meta:
        ordering = ("order", "title")
        verbose_name = _("Knowledge base item")
        verbose_name_plural = _("Knowledge base items")

    def __str__(self) -> str:
        return f"{self.category.title}: {self.title}"

    def get_absolute_url(self) -> str:
        url = self.category.get_absolute_url()
        return f"{url}?kbitem={self.pk}"

    def save(self, *args, **kwargs):
        if not self.last_updated:
            self.last_updated = timezone.now()
        return super().save(*args, **kwargs)

    def get_team(self):
        return helpdesk_settings.HELPDESK_KBITEM_TEAM_GETTER(self)

    @property
    def score(self) -> int | str:
        """
        返回满分为 10 分的评分；没有投票时返回“未评分”。
        """

        if self.votes > 0:
            return (self.recommendations / self.votes) * 10
        else:
            return _("Unrated")

    def query_url(self) -> str:
        url = reverse_lazy("helpdesk:list")
        return f"{url}?kbitem={self.pk}"

    def num_open_tickets(self) -> int:
        return Ticket.objects.filter(
            kbitem=self, status__in=Ticket.OPEN_STATUSES
        ).count()

    def unassigned_tickets(self) -> QuerySet[Ticket]:
        return Ticket.objects.filter(
            kbitem=self, status__in=Ticket.OPEN_STATUSES, assigned_to__isnull=True
        )

    def get_markdown(self) -> str:
        return get_markdown(self.answer)


class SavedSearch(models.Model):
    """
    允许用户保存工单搜索的筛选和排序条件，并可选择与其他用户共享。
    便于建立常用筛选，例如：
        * 等待我处理的工单；
        * 等待提交人回复的工单；
        * “优先支持”队列中优先级为 1 的工单；
        * 包含 billing 一词的所有工单。
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        verbose_name=_("User"),
    )

    title = models.CharField(
        _("Query Name"),
        max_length=100,
        help_text=_("User-provided name for this query"),
    )

    shared = models.BooleanField(
        _("Shared With Other Users?"),
        blank=True,
        default=False,
        help_text=_("Should other users see this query?"),
    )

    query = models.TextField(
        _("Search Query"),
        help_text=_("Pickled query object. Be wary changing this."),
    )

    def __str__(self):
        if self.shared:
            return f"{self.title} (*)"
        else:
            return f"{self.title}"

    class Meta:
        verbose_name = _("Saved search")
        verbose_name_plural = _("Saved searches")


def get_default_setting(setting):
    from helpdesk.settings import DEFAULT_USER_SETTINGS

    return DEFAULT_USER_SETTINGS[setting]


def login_view_ticketlist_default():
    return get_default_setting("login_view_ticketlist")


def email_on_ticket_change_default():
    return get_default_setting("email_on_ticket_change")


def email_on_ticket_assign_default():
    return get_default_setting("email_on_ticket_assign")


def tickets_per_page_default():
    return get_default_setting("tickets_per_page")


def use_email_as_submitter_default():
    return get_default_setting("use_email_as_submitter")


def ticket_respond_layout_default():
    return get_default_setting("ticket_respond_layout")


class UserSettings(models.Model):
    """
    保存用户个人设置，例如通知偏好及其他可配置选项。
    """

    PAGE_SIZES = ((10, "10"), (25, "25"), (50, "50"), (100, "100"))

    RESPOND_LAYOUT_TABS = "tabs"
    RESPOND_LAYOUT_BOTTOM = "bottom"
    RESPOND_LAYOUT_TOP = "top"
    RESPOND_LAYOUTS = (
        (RESPOND_LAYOUT_TABS, _("Tabs: follow ups and respond share a tabbed card")),
        (RESPOND_LAYOUT_BOTTOM, _("Respond form below the follow ups")),
        (RESPOND_LAYOUT_TOP, _("Respond form above the follow ups")),
    )

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="usersettings_helpdesk",
    )

    settings_pickled = models.TextField(
        _("DEPRECATED! Settings Dictionary DEPRECATED!"),
        help_text=_(
            "DEPRECATED! This is a base64-encoded representation of a pickled Python dictionary. "
            "Do not change this field via the admin."
        ),
        blank=True,
        null=True,
    )

    login_view_ticketlist = models.BooleanField(
        verbose_name=_("Show Ticket List on Login?"),
        help_text=_(
            "Display the ticket list upon login? Otherwise, the dashboard is shown."
        ),
        default=login_view_ticketlist_default,
    )

    email_on_ticket_change = models.BooleanField(
        verbose_name=_("E-mail me on ticket change?"),
        help_text=_(
            "If you're the ticket owner and the ticket is changed via the web by somebody else,"
            "do you want to receive an e-mail?"
        ),
        default=email_on_ticket_change_default,
    )

    email_on_ticket_assign = models.BooleanField(
        verbose_name=_("E-mail me when assigned a ticket?"),
        help_text=_(
            "If you are assigned a ticket via the web, do you want to receive an e-mail?"
        ),
        default=email_on_ticket_assign_default,
    )

    tickets_per_page = models.IntegerField(
        verbose_name=_("Number of tickets to show per page"),
        help_text=_("How many tickets do you want to see on the Ticket List page?"),
        default=tickets_per_page_default,
        choices=PAGE_SIZES,
    )

    use_email_as_submitter = models.BooleanField(
        verbose_name=_("Use my e-mail address when submitting tickets?"),
        help_text=_(
            "When you submit a ticket, do you want to automatically "
            "use your e-mail address as the submitter address? You "
            "can type a different e-mail address when entering the "
            "ticket if needed, this option only changes the default."
        ),
        default=use_email_as_submitter_default,
    )

    ticket_respond_layout = models.CharField(
        verbose_name=_("Ticket respond form layout"),
        help_text=_("Where should the respond form appear when viewing a ticket?"),
        max_length=16,
        choices=RESPOND_LAYOUTS,
        default=ticket_respond_layout_default,
    )

    def __str__(self):
        return f"Preferences for {self.user}"

    class Meta:
        verbose_name = _("User Setting")
        verbose_name_plural = _("User Settings")


def create_usersettings(sender, instance, created, **kwargs):
    """
    在需要时创建 UserSettings 实例的辅助函数。
    例如，首次通过旧版 syncdb 创建 UserSettings 数据表，或保存新用户时使用。

    如果用户缺少对应设置记录，访问时会出现 UserSettings.DoesNotExist 异常。
    """
    if created and not kwargs.get("raw", False):
        UserSettings.objects.create(user=instance)


models.signals.post_save.connect(create_usersettings, sender=settings.AUTH_USER_MODEL)


class IgnoreEmail(models.Model):
    """
    处理 IMAP 或 POP3 邮箱时，忽略特定发件人的邮件，
    例如 postmaster 或已知需要屏蔽的发件人。
    """

    class Meta:
        verbose_name = _("Ignored e-mail address")
        verbose_name_plural = _("Ignored e-mail addresses")

    queues = models.ManyToManyField(
        Queue,
        blank=True,
        help_text=_(
            "Leave blank for this e-mail to be ignored on all queues, "
            "or select those queues you wish to ignore this e-mail for."
        ),
    )

    name = models.CharField(
        _("Name"),
        max_length=100,
    )

    date = models.DateField(
        _("Date"),
        help_text=_("Date on which this e-mail address was added"),
        blank=True,
        editable=False,
    )

    email_address = models.CharField(
        _("E-Mail Address"),
        max_length=150,
        help_text=_(
            "Enter a full e-mail address, or portions with "
            "wildcards, eg *@domain.com or postmaster@*."
        ),
    )

    keep_in_mailbox = models.BooleanField(
        _("Save Emails in Mailbox?"),
        blank=True,
        default=False,
        help_text=_(
            "Do you want to save emails from this address in the mailbox? "
            "If this is unticked, emails from this address will be deleted."
        ),
    )

    def __str__(self):
        return f"{self.name}"

    def save(self, *args, **kwargs):
        if not self.date:
            self.date = timezone.now()
        return super().save(*args, **kwargs)

    def queue_list(self):
        """
        返回此 IgnoreEmail 规则适用的队列列表。
        若适用于所有队列，则返回 '*'。
        """
        queues = self.queues.all().order_by("title")
        if len(queues) == 0:
            return "*"
        else:
            return ", ".join([str(q) for q in queues])

    def test(self, email):
        """
        可能的匹配情况：
            1. 用户名和域名均匹配；
            2. 用户名是通配符，域名匹配；
            3. 用户名匹配，域名是通配符；
            4. 用户名和域名均为通配符；
            5. 其他情况，即不匹配。

        前四种情况返回 True，第五种返回 False。
        """

        own_parts = self.email_address.split("@")
        email_parts = email.split("@")

        return bool(
            self.email_address == email
            or own_parts[0] == "*"
            and own_parts[1] == email_parts[1]
            or own_parts[1] == "*"
            and own_parts[0] == email_parts[0]
            or own_parts[0] == "*"
            and own_parts[1] == "*"
        )


class TicketCC(models.Model):
    """
    允许最初提交人之外的其他人员关注工单。
    关注者可以是一个电子邮件地址，也可以是系统中的已有用户。
    """

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        verbose_name=_("Ticket"),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        help_text=_("User who wishes to receive updates for this ticket."),
        verbose_name=_("User"),
    )

    email = models.EmailField(
        _("E-Mail Address"),
        blank=True,
        null=True,
        help_text=_("For non-user followers, enter their e-mail address"),
    )

    can_view = models.BooleanField(
        _("Can View Ticket?"),
        blank=True,
        default=False,
        help_text=_("Can this CC login to view the ticket details?"),
    )

    can_update = models.BooleanField(
        _("Can Update Ticket?"),
        blank=True,
        default=False,
        help_text=_("Can this CC login and update the ticket?"),
    )

    def _email_address(self):
        if self.user and self.user.email is not None:
            return self.user.email
        else:
            return self.email

    email_address = property(_email_address)

    def _display(self):
        if self.user:
            return self.user
        else:
            return self.email

    display = property(_display)

    def __str__(self):
        return f"{self.display} for {self.ticket.title}"

    def clean(self):
        if self.user and not self.user.email:
            raise ValidationError("User has no email address")


class CustomFieldManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().order_by("ordering")


class CustomField(models.Model):
    """
    定义附加到工单上的自定义字段。
    """

    name = models.SlugField(
        _("Field Name"),
        help_text=_(
            "As used in the database and behind the scenes. "
            "Must be unique and consist of only lowercase letters with no punctuation."
        ),
        unique=True,
    )

    label = models.CharField(
        _("Label"),
        max_length=30,
        help_text=_("The display label for this field"),
    )

    help_text = models.TextField(
        _("Help Text"),
        help_text=_("Shown to the user when editing the ticket"),
        blank=True,
        null=True,
    )

    DATA_TYPE_CHOICES = (
        ("varchar", _("Character (single line)")),
        ("text", _("Text (multi-line)")),
        ("integer", _("Integer")),
        ("decimal", _("Decimal")),
        ("list", _("List")),
        ("boolean", _("Boolean (checkbox yes/no)")),
        ("date", _("Date")),
        ("time", _("Time")),
        ("datetime", _("Date & Time")),
        ("email", _("E-Mail Address")),
        ("url", _("URL")),
        ("ipaddress", _("IP Address")),
        ("slug", _("Slug")),
    )

    data_type = models.CharField(
        _("Data Type"),
        max_length=100,
        help_text=_("Allows you to restrict the data entered into this field"),
        choices=DATA_TYPE_CHOICES,
    )

    max_length = models.IntegerField(
        _("Maximum Length (characters)"),
        blank=True,
        null=True,
    )

    decimal_places = models.IntegerField(
        _("Decimal Places"),
        help_text=_("Only used for decimal fields"),
        blank=True,
        null=True,
    )

    empty_selection_list = models.BooleanField(
        _("Add empty first choice to List?"),
        default=False,
        help_text=_(
            "Only for List: adds an empty first entry to the choices list, "
            "which enforces that the user makes an active choice."
        ),
    )

    list_values = models.TextField(
        _("List Values"),
        help_text=_("For list fields only. Enter one option per line."),
        blank=True,
        null=True,
    )

    ordering = models.IntegerField(
        _("Ordering"),
        help_text=_(
            "Lower numbers are displayed first; higher numbers are listed later"
        ),
        blank=True,
        null=True,
    )

    def _choices_as_array(self):
        valuebuffer = StringIO(self.list_values)
        choices = [[item.strip(), item.strip()] for item in valuebuffer.readlines()]
        valuebuffer.close()
        return choices

    choices_as_array = property(_choices_as_array)

    required = models.BooleanField(
        _("Required?"),
        help_text=_("Does the user have to enter a value for this field?"),
        default=False,
    )

    staff_only = models.BooleanField(
        _("Staff Only?"),
        help_text=_(
            "If this is ticked, then the public submission form "
            "will NOT show this field"
        ),
        default=False,
    )

    objects = CustomFieldManager()

    def __str__(self):
        return f"{self.name}"

    class Meta:
        verbose_name = _("Custom field")
        verbose_name_plural = _("Custom fields")

    def get_choices(self):
        if self.data_type != "list":
            return None
        choices = self.choices_as_array
        if self.empty_selection_list:
            choices.insert(0, ("", "---------"))
        return choices

    def build_api_field(self):
        customfield_to_api_field_dict = {
            "varchar": serializers.CharField,
            "text": serializers.CharField,
            "integer": serializers.IntegerField,
            "decimal": serializers.DecimalField,
            "list": serializers.ChoiceField,
            "boolean": serializers.BooleanField,
            "date": serializers.DateField,
            "time": serializers.TimeField,
            "datetime": serializers.DateTimeField,
            "email": serializers.EmailField,
            "url": serializers.URLField,
            "ipaddress": serializers.IPAddressField,
            "slug": serializers.SlugField,
        }

        # 根据各字段类型准备对应属性
        attributes = {
            "label": self.label,
            "help_text": self.help_text,
            "required": self.required,
        }
        if self.data_type in ("varchar", "text"):
            attributes["max_length"] = self.max_length
            if self.data_type == "text":
                attributes["style"] = {"base_template": "textarea.html"}
        elif self.data_type == "decimal":
            attributes["decimal_places"] = self.decimal_places
            attributes["max_digits"] = self.max_length
        elif self.data_type == "list":
            attributes["choices"] = self.get_choices()

        try:
            return customfield_to_api_field_dict[self.data_type](**attributes)
        except KeyError:
            raise NameError(f"Unrecognized data_type {self.data_type}")


class TicketCustomFieldValue(models.Model):
    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        verbose_name=_("Ticket"),
    )

    field = models.ForeignKey(
        CustomField,
        on_delete=models.CASCADE,
        verbose_name=_("Field"),
    )

    value = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"{self.ticket} / {self.field}"

    @property
    def default_value(self) -> str:
        return _("Not defined")

    class Meta:
        unique_together = (("ticket", "field"),)
        verbose_name = _("Ticket custom field value")
        verbose_name_plural = _("Ticket custom field values")


class TicketDependency(models.Model):
    """
    ticket 指向的工单必须等 depends_on 指向的工单解决后，才能被解决。
    Ticket 实例的 can_be_resolved 辅助方法用于检查这些依赖工单是否均已解决。
    """

    class Meta:
        unique_together = (("ticket", "depends_on"),)
        verbose_name = _("Ticket dependency")
        verbose_name_plural = _("Ticket dependencies")

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        verbose_name=_("Ticket"),
        related_name="ticketdependency",
    )

    depends_on = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        verbose_name=_("Depends On Ticket"),
        related_name="depends_on",
    )

    def __str__(self):
        return f"{self.ticket} / {self.depends_on}"


def is_a_list_without_empty_element(task_list):
    if not isinstance(task_list, list):
        raise ValidationError(f"{task_list} is not a list")
    for task in task_list:
        if not isinstance(task, str):
            raise ValidationError(f"{task} is not a string")
        if task.strip() == "":
            raise ValidationError("A task cannot be an empty string")


class ChecklistTemplate(models.Model):
    name = models.CharField(verbose_name=_("Name"), max_length=100)
    task_list = models.JSONField(
        verbose_name=_("Task List"), validators=[is_a_list_without_empty_element]
    )

    class Meta:
        verbose_name = _("Checklist Template")
        verbose_name_plural = _("Checklist Templates")

    def __str__(self):
        return self.name


class Checklist(models.Model):
    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        verbose_name=_("Ticket"),
        related_name="checklists",
    )
    name = models.CharField(verbose_name=_("Name"), max_length=100)

    class Meta:
        verbose_name = _("Checklist")
        verbose_name_plural = _("Checklists")

    def __str__(self):
        return self.name

    def create_tasks_from_template(self, template):
        for position, task in enumerate(template.task_list):
            self.tasks.create(description=task, position=position)


class ChecklistTaskQuerySet(models.QuerySet):
    def todo(self):
        return self.filter(completion_date__isnull=True)

    def completed(self):
        return self.filter(completion_date__isnull=False)


class ChecklistTask(models.Model):
    checklist = models.ForeignKey(
        Checklist,
        on_delete=models.CASCADE,
        verbose_name=_("Checklist"),
        related_name="tasks",
    )
    description = models.CharField(verbose_name=_("Description"), max_length=250)
    completion_date = models.DateTimeField(
        verbose_name=_("Completion Date"), null=True, blank=True
    )
    position = models.PositiveSmallIntegerField(
        verbose_name=_("Position"), db_index=True
    )

    objects = ChecklistTaskQuerySet.as_manager()

    class Meta:
        verbose_name = _("Checklist Task")
        verbose_name_plural = _("Checklist Tasks")
        ordering = ("position",)

    def __str__(self):
        return self.description
