"""
django-helpdesk 模板过滤器 is_helpdesk_staff：用户具备服务台工作人员资格时返回 True。
"""

from django.template import Library
from helpdesk.decorators import is_helpdesk_staff
import logging


logger = logging.getLogger(__name__)
register = Library()


@register.filter(name="is_helpdesk_staff")
def helpdesk_staff(user):
    try:
        return is_helpdesk_staff(user)
    except Exception:
        logger.exception("'helpdesk_staff' template tag (django-helpdesk) crashed")
