"""PostgreSQL真实双连接验证同一提醒只有一个领取者。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import TransactionTestCase

from helpdesk.models import Queue, Ticket
from itservice.models import SlaReminder
from itservice.reminders import _claim, enqueue_sla_reminders


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locking")
class PostgresReminderClaimTests(TransactionTestCase):
    def test_two_connections_cannot_claim_the_same_reminder(self):
        user = get_user_model().objects.create_user(
            username="worker", is_staff=True, email="worker@example.com"
        )
        queue = Queue.objects.create(title="Support", slug="concurrent-claim")
        ticket = Ticket.objects.create(title="Claim", queue=queue, assigned_to=user)
        at = ticket.sla.response_due_at + timedelta(seconds=1)
        enqueue_sla_reminders(at)
        pk = SlaReminder.objects.get().pk
        barrier = Barrier(2)

        def claim():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return _claim(pk, at) is not None
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: claim(), range(2)))
        self.assertEqual(sum(results), 1)
        reminder = SlaReminder.objects.get(pk=pk)
        self.assertEqual(reminder.status, "sending")
        self.assertEqual(reminder.attempts, 1)
