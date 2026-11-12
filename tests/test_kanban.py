from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue, Ticket

from .helpers import get_staff_user


def _make_queue():
    return Queue.objects.create(title="Test Queue", slug="test_kanban")


def _ticket(queue, status, modified_weeks_ago):
    t = Ticket.objects.create(
        title="Test ticket",
        queue=queue,
        status=status,
        due_date=timezone.now() + timedelta(weeks=1),
    )
    # Ticket.save() 会覆盖 modified；绕过它以设置测试所需的工单时间。
    Ticket.objects.filter(pk=t.pk).update(
        modified=timezone.now() - timedelta(weeks=modified_weeks_ago)
    )
    return t


class KanbanClosedTicketFilterTests(TestCase):
    def setUp(self):
        self.queue = _make_queue()
        self.user = get_staff_user()
        self.client.login(username=self.user.get_username(), password="password")
        self.url = reverse("helpdesk:kanban")

    def test_recent_closed_ticket_is_shown(self):
        """
        测试看板已关闭工单显示周数：最近两周修改的工单应显示，因为 2 小于 6。
        """
        t = _ticket(self.queue, Ticket.CLOSED_STATUS, modified_weeks_ago=2)
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_KANBAN_DEFAULT_RENDER_CLOSED_TICKETS_WEEKS", 6
        ):
            response = self.client.get(self.url)
        self.assertContains(response, t.title)

    def test_stale_closed_ticket_is_hidden(self):
        """
        测试看板已关闭工单显示周数：八周前修改的已关闭工单不应显示，因为 8 大于 6。
        """
        t = _ticket(self.queue, Ticket.CLOSED_STATUS, modified_weeks_ago=8)
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_KANBAN_DEFAULT_RENDER_CLOSED_TICKETS_WEEKS", 6
        ):
            response = self.client.get(self.url)
        self.assertNotContains(response, t.title)

    def test_stale_duplicate_ticket_is_hidden(self):
        """
        测试看板已关闭工单显示周数：八周前修改的重复工单不应显示，因为 8 大于 6。
        """
        t = _ticket(self.queue, Ticket.DUPLICATE_STATUS, modified_weeks_ago=8)
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_KANBAN_DEFAULT_RENDER_CLOSED_TICKETS_WEEKS", 6
        ):
            response = self.client.get(self.url)
        self.assertNotContains(response, t.title)

    def test_disabled_filter_shows_stale_closed_ticket(self):
        """
        关闭周数筛选（设为 0）时，显示所有工单。
        """
        t = _ticket(self.queue, Ticket.CLOSED_STATUS, modified_weeks_ago=8)
        with mock.patch.object(
            helpdesk_settings, "HELPDESK_KANBAN_DEFAULT_RENDER_CLOSED_TICKETS_WEEKS", 0
        ):
            response = self.client.get(self.url)
        self.assertContains(response, t.title)
