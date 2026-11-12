"""
django-helpdesk 的 in_list 模板过滤器，相当于在模板中执行 if x in y。
示例：food='pizza'，best_foods=['pizza', 'pie', 'cake']。
{% if food|in_list:best_foods %}
你选择了我们喜欢的食物。
{% else %}
这不是我们偏好的食物。
{% endif %}

(c) Copyright 2008 Jutda. All Rights Reserved. See LICENSE for details.
"""

from django import template


def in_list(value, arg):
    return value in (arg or [])


register = template.Library()
register.filter(in_list)
