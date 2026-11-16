"""确定性模拟已读取实例过期，避免依赖线程和 SQLite 锁行为。"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from helpdesk.models import Queue, Ticket
from helpdesk.update_ticket import update_ticket
from helpdesk.workflow import WorkflowConflict


class WorkflowRaceRegressionTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.actor = User.objects.create_user(username="race_actor", is_staff=True)
        self.original_owner = User.objects.create_user(
            username="original_owner", is_staff=True
        )
        self.next_owner = User.objects.create_user(username="next_owner", is_staff=True)
        self.queue = Queue.objects.create(title="Race queue", slug="race")

    def test_stale_comment_cannot_overwrite_owner_status_or_modified_data(self):
        for kind in ("owner", "status", "modified"):
            with self.subTest(kind=kind):
                stale = Ticket.objects.create(
                    title=f"Original {kind}",
                    queue=self.queue,
                    assigned_to=self.original_owner,
                )
                if kind == "owner":
                    changes = {"assigned_to_id": self.next_owner.pk}
                elif kind == "status":
                    changes = {"status": Ticket.CLOSED_STATUS}
                else:
                    changes = {
                        "title": "Newer metadata must survive",
                        "modified": stale.modified + timedelta(seconds=1),
                    }
                # 模拟另一个请求已经完成保存；故意不刷新原实例。
                Ticket.objects.filter(pk=stale.pk).update(**changes)
                with self.assertRaises(WorkflowConflict):
                    update_ticket(
                        self.actor,
                        stale,
                        comment="Comment from an old page",
                        public=False,
                    )
                actual = Ticket.objects.get(pk=stale.pk)
                for field, expected in changes.items():
                    self.assertEqual(getattr(actual, field), expected)
                self.assertFalse(actual.followup_set.exists())

    def test_bulk_assign_without_target_is_rejected_without_changes(self):
        ticket = Ticket.objects.create(
            title="Keep original assignment",
            queue=self.queue,
            assigned_to=self.original_owner,
        )
        self.client.force_login(self.actor)
        response = self.client.post(
            reverse("helpdesk:mass_update"),
            {"ticket_id": [ticket.pk], "action": "assign"},
        )
        self.assertEqual(response.status_code, 400)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to_id, self.original_owner.pk)
        self.assertFalse(ticket.followup_set.exists())
