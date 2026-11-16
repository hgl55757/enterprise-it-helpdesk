"""
django-helpdesk：基于 Django、面向小型企业的工单跟踪系统。
lib.py：通用辅助函数，例如多部分邮件处理。

(c) Copyright 2008 Jutda. All Rights Reserved. See LICENSE for details.
"""

import logging
import mimetypes
from datetime import date, datetime, time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.db.models.query import QuerySet
from django.utils.encoding import smart_str

from helpdesk import settings as helpdesk_settings

logger = logging.getLogger("helpdesk")

User = get_user_model()


def ticket_template_context(ticket):
    context = {}

    for field in (
        "title",
        "created",
        "modified",
        "submitter_email",
        "status",
        "get_status_display",
        "on_hold",
        "description",
        "resolution",
        "priority",
        "get_priority_display",
        "last_escalation",
        "ticket",
        "ticket_for_url",
        "merged_to",
        "get_status",
        "ticket_url",
        "staff_url",
        "_get_assigned_to",
    ):
        attr = getattr(ticket, field, None)
        if callable(attr):
            context[field] = f"{attr()}"
        else:
            context[field] = attr
    context["assigned_to"] = context["_get_assigned_to"]

    return context


def queue_template_context(queue):
    context = {}

    for field in ("title", "slug", "email_address", "from_address", "locale"):
        attr = getattr(queue, field, None)
        if callable(attr):
            context[field] = attr()
        else:
            context[field] = attr

    return context


def safe_template_context(ticket):
    """
    返回可用于渲染评论等内容的模板上下文字典，提供受控的工单和队列参数。不要直接暴露完整 Ticket、Queue 对象，以免通过 {{ ticket.queue.email_box_password }} 或 {{ ticket.assigned_to.password }} 读取机密信息。
    代价是模型变化后需同步维护此映射，未来可考虑更好的实现。
    """

    context = {
        "queue": queue_template_context(ticket.queue),
        "ticket": ticket_template_context(ticket),
    }
    context["ticket"]["queue"] = context["queue"]

    return context


def text_is_spam(text, request):
    # 参考 sciyoshi 的博客文章。
    # http://sciyoshi.com/blog/2008/aug/27/using-akismet-djangos-new-comments-framework/
    # 认定为垃圾内容时返回 True，否则返回 False；无法检查时默认视为非垃圾内容。
    try:
        from akismet import Akismet
    except ImportError:
        return False
    from django.contrib.sites.models import Site
    from django.core.exceptions import ImproperlyConfigured

    try:
        site = Site.objects.get_current()
    except ImproperlyConfigured:
        site = Site(domain="configure-django-sites.com")

    # 参考 https://akismet.readthedocs.io/en/latest/overview.html#using-akismet

    apikey = None

    if hasattr(settings, "TYPEPAD_ANTISPAM_API_KEY"):
        apikey = settings.TYPEPAD_ANTISPAM_API_KEY
    elif hasattr(settings, "PYTHON_AKISMET_API_KEY"):
        # python-akismet 包要求的新环境变量。
        apikey = settings.PYTHON_AKISMET_API_KEY
    elif hasattr(settings, "AKISMET_API_KEY"):
        # 已弃用，仅为向后兼容而保留。
        apikey = settings.AKISMET_API_KEY
    else:
        return False

    ak = Akismet(
        blog_url=f"http://{site.domain}/",
        key=apikey,
    )

    if hasattr(settings, "TYPEPAD_ANTISPAM_API_KEY"):
        ak.baseurl = "api.antispam.typepad.com/1.1/"

    if ak.verify_key():
        ak_data = {
            "user_ip": request.META.get("REMOTE_ADDR", "127.0.0.1"),
            "user_agent": request.headers.get("User-Agent", ""),
            "referrer": request.headers.get("Referer", ""),
            "comment_type": "comment",
            "comment_author": "",
        }

        return ak.comment_check(smart_str(text), data=ak_data)

    return False


def process_attachments(followup, attached_files, *, allow_partial=True):
    """邮件默认保留合法附件；网页显式采用整批校验，避免错误提交遗留文件。"""
    max_email_attachment_size = getattr(
        settings, "HELPDESK_MAX_EMAIL_ATTACHMENT_SIZE", 512000
    )
    attachments = []
    pending = []
    errors = []

    # 先验证整批附件；不能保存前一个文件后才发现后一个文件不合法。
    for attached in attached_files:
        if not attached.size:
            continue
        from helpdesk.models import FollowUpAttachment

        filename = smart_str(attached.name)
        att = FollowUpAttachment(
            followup=followup,
            file=attached,
            filename=filename,
            mime_type=attached.content_type
            or mimetypes.guess_type(filename, strict=False)[0]
            or "application/octet-stream",
            size=attached.size,
        )
        try:
            att.full_clean()
        except ValidationError as error:
            errors.extend(
                message for message in error.messages if message not in errors
            )
        else:
            pending.append(att)

    if errors and not allow_partial:
        raise ValidationError(errors)

    try:
        with transaction.atomic():
            for att in pending:
                att.save()
                if att.size < max_email_attachment_size:
                    attachments.append([att.filename, att.file])
    except Exception:
        # 数据库事务不会回滚文件存储；仅清理本次已提交给存储的文件。
        # 当前附件的文件可能已保存、但其数据库 INSERT 失败，因此也要检查。
        for att in pending:
            if att.file and att.file._committed:
                try:
                    att.file.storage.delete(att.file.name)
                except Exception:
                    logger.exception(
                        "Failed to clean up uploaded attachment %s", att.file.name
                    )
        raise

    if errors:
        # 邮件接入记录错误，但合法附件已经保留，维持原有容错行为。
        raise ValidationError(errors)
    return attachments


def format_time_spent(time_spent):
    """
    将 time_spent 统一格式化为 [H]HHh:MMm，保持各界面的显示一致。
    """
    if time_spent:
        time_spent = f"{int(time_spent.total_seconds()) // 3600:02d}h:{int(time_spent.total_seconds()) % 3600 // 60:02d}m"
    else:
        time_spent = ""
    return time_spent


def convert_value(value):
    """
    将日期时间类型转换为已知的固定格式字符串。
    """
    if type(value) is datetime:
        return value.strftime(helpdesk_settings.CUSTOMFIELD_DATETIME_FORMAT)
    elif type(value) is date:
        return value.strftime(helpdesk_settings.CUSTOMFIELD_DATE_FORMAT)
    elif type(value) is time:
        return value.strftime(helpdesk_settings.CUSTOMFIELD_TIME_FORMAT)
    else:
        return value


def daily_time_spent_calculation(earliest, latest, open_hours):
    """
    根据营业时间计算单日时间区间内的秒数。
    """

    time_spent_seconds = 0

    # 避免日期按不同语言区域渲染。
    weekday = (
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    )[earliest.weekday()]

    # 确保配置有效。
    MIDNIGHT = 23.9999
    start, end = open_hours.get(weekday, (0, MIDNIGHT))
    if not 0 <= start <= end <= MIDNIGHT:
        raise ImproperlyConfigured(
            "HELPDESK_FOLLOWUP_TIME_SPENT_OPENING_HOURS"
            f" setting for {weekday} out of (0, 23.9999) boundary"
        )

    # 将小数转换为分钟和秒。
    start_hour, start_minute, start_second = (
        int(start),
        int(start % 1 * 60),
        int(start * 60 % 1 * 60),
    )
    end_hour, end_minute, end_second = (
        int(end),
        int(end % 1 * 60),
        int(end * 60 % 1 * 60),
    )

    # 转换时间，以便计算时间差。
    earliest_f = earliest.hour + earliest.minute / 60 + earliest.second / 3600
    latest_f = (
        latest.hour
        + latest.minute / 60
        + latest.second / (60 * 60)
        + latest.microsecond / (60 * 60 * 999999)
    )

    # 若结束时间与营业结束时间均为午夜，为工时增加一秒。
    if latest_f >= MIDNIGHT and end == MIDNIGHT:
        time_spent_seconds += 1

    if earliest_f < start:
        earliest = earliest.replace(
            hour=start_hour, minute=start_minute, second=start_second
        )
    elif earliest_f >= end:
        earliest = earliest.replace(hour=end_hour, minute=end_minute, second=end_second)

    if latest_f < start:
        latest = latest.replace(
            hour=start_hour, minute=start_minute, second=start_second
        )
    elif latest_f >= end:
        latest = latest.replace(hour=end_hour, minute=end_minute, second=end_second)

    day_delta = latest - earliest
    time_spent_seconds += day_delta.seconds

    return time_spent_seconds


def get_assignable_users(filter_staff: bool) -> QuerySet:
    users = User.objects.filter(is_active=True)

    if filter_staff:
        users = users.filter(is_staff=True)

    return users.order_by(User.USERNAME_FIELD)


def validate_ticket_owner(user):
    """按现有配置核验分派对象，不把选项过滤误当作后端权限检查。"""
    if (
        user is not None
        and not get_assignable_users(
            helpdesk_settings.HELPDESK_STAFF_ONLY_TICKET_OWNERS
        )
        .filter(pk=user.pk)
        .exists()
    ):
        from django.utils.translation import gettext as _

        raise ValidationError(
            _("Select an active user eligible for ticket assignment.")
        )
    return user


def build_base_url() -> str:
    """
    根据 sites 框架配置的域名构建项目基础地址，例如 https://mydomain.com。
    """

    from django.contrib.sites.models import Site

    try:
        site = Site.objects.get_current()
    except Site.DoesNotExist:
        site = Site(domain="configure-django-sites.com")

    protocol = "https" if helpdesk_settings.HELPDESK_USE_HTTPS_IN_EMAIL_LINK else "http"

    return f"{protocol}://{site.domain}"
