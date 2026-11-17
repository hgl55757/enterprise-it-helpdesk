"""公开邮件访问链接下载时携带原页面凭据，不生成或扩大密钥权限。"""

from urllib.parse import urlencode

from django import template
from django.conf import settings

register = template.Library()


@register.simple_tag(takes_context=True)
def attachment_download_url(context, attachment):
    url = attachment.file.url
    if getattr(settings, "ITSERVICE_PROTECTED_MEDIA", False) and context.get("key"):
        url += ("&" if "?" in url else "?") + urlencode(
            {"key": context["key"], "email": context.get("mail", "")}
        )
    return url
