"""
django-helpdesk：基于 Django 的企业工单系统。
create_usersettings.py：为尚无服务台设置的用户创建设置记录。详见 LICENSE。

See LICENSE for details.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils.translation import gettext as _

from helpdesk.models import UserSettings

User = get_user_model()


class Command(BaseCommand):
    """
    创建用户设置的管理命令。
    """

    help = _(
        "Check for user without django-helpdesk UserSettings "
        "and create settings if required. Uses "
        "settings.DEFAULT_USER_SETTINGS which can be overridden to "
        "suit your situation."
    )

    def handle(self, *args, **options):
        """
        处理命令行调用。
        """
        for u in User.objects.all():
            UserSettings.objects.get_or_create(user=u)
