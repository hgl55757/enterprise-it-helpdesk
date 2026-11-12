"""
生成正确用户模型的后台地址。
模板示例：{% url 'changelist'|user_admin_url %}

(c) Copyright 2008 Jutda. All Rights Reserved. See LICENSE for details.
"""

from django import template
from django.contrib.auth import get_user_model


def user_admin_url(action):
    user = get_user_model()
    try:
        model_name = user._meta.module_name.lower()
    except AttributeError:  # Django 1.8 移除了 module_name 别名。
        model_name = user._meta.model_name.lower()

    return "admin:%s_%s_%s" % (user._meta.app_label, model_name, action)


register = template.Library()
register.filter(user_admin_url)
