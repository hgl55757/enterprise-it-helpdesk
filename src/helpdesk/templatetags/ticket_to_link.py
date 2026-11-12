"""
在工单评论中提供类似 Wiki 的工单链接。例如 #3180 自动链接到 3180 号工单，并按状态添加样式，已关闭工单可显示删除线。

(c) Copyright 2008 Jutda. All Rights Reserved. See LICENSE for details.
"""

from django import template
from django.urls import reverse
from django.utils.safestring import mark_safe
from helpdesk.models import Ticket
import re


def num_to_link(text):
    if text == "":
        return text

    matches = []
    for match in re.finditer(r"(?:[^&]|\b|^)#(\d+)\b", text):
        matches.append(match)

    for match in reversed(matches):
        number = match.groups()[0]
        url = reverse("helpdesk:view", args=[number])
        try:
            ticket = Ticket.objects.get(id=number)
        except Ticket.DoesNotExist:
            ticket = None

        if ticket:
            style = ticket.get_status_display()
            text = (
                "%s <a href='%s' class='ticket_link_status ticket_link_status_%s'>#%s</a>%s"
                % (
                    text[: match.start() + 1],
                    url,
                    style,
                    match.groups()[0],
                    text[match.end() :],
                )
            )
    return mark_safe(text)


register = template.Library()
register.filter(num_to_link)
