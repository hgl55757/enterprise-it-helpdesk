"""
django-helpdesk 模板权限辅助函数：判断用户可对处理记录执行哪些操作。集中在此实现，保证菜单及各菜单项的可见性规则一致。
"""

from django.template import Library
from helpdesk import settings as helpdesk_settings


register = Library()


@register.filter(name="can_edit_followup")
def can_edit_followup(followup, user):
    """
    判断 user 能否编辑 followup。没有作者的记录来自邮件、公开表单或系统生成，并非工作人员编写，因此不向任何人提供编辑入口。
    """
    if not helpdesk_settings.HELPDESK_SHOW_EDIT_BUTTON_FOLLOW_UP:
        return False
    if not followup.user:
        return False
    return user == followup.user or user.is_superuser


@register.filter(name="can_delete_followup")
def can_delete_followup(followup, user):
    """
    判断 user 能否删除 followup。
    """
    return bool(
        helpdesk_settings.HELPDESK_SHOW_DELETE_BUTTON_SUPERUSER_FOLLOW_UP
        and user.is_superuser
    )
