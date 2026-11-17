from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from helpdesk.models import FollowUp, KBCategory, KBItem, Queue, Ticket
from helpdesk.query import query_to_base64

from .helpers import get_staff_user


class QueryTests(TestCase):
    def setUp(self):
        # self.maxDiff = None
        self.queue = Queue.objects.create(
            title="Test queue",
            slug="test_queue",
            allow_public_submission=True,
        )
        self.queue.save()
        cat = KBCategory.objects.create(
            title="Test Cat",
            slug="test_cat",
            description="This is a test category",
            queue=self.queue,
        )
        cat.save()
        self.kbitem1 = KBItem.objects.create(
            category=cat,
            title="KBItem 1",
            question="What?",
            answer="A KB Item",
        )
        self.user = get_staff_user()
        self.ticket1 = Ticket.objects.create(
            title="unassigned to kbitem",
            queue=self.queue,
            description="lol",
        )
        self.ticket1.save()
        self.ticket2 = Ticket.objects.create(
            title="assigned to kbitem",
            queue=self.queue,
            description="lol",
            kbitem=self.kbitem1,
        )
        self.ticket2.save()

    def loginUser(self, is_staff=True):
        """
        创建工作人员账号并登录。
        """
        User = get_user_model()
        self.user = User.objects.create(
            username="User_1",
            is_staff=is_staff,
        )
        self.user.set_password("pass")
        self.user.save()
        self.client.login(username="User_1", password="pass")

    def test_query_basic(self):
        self.loginUser()
        query = query_to_base64({})
        response = self.client.get(
            reverse("helpdesk:datatables_ticket_list", args=[query])
        )
        resp_json = response.json()
        self.assertEqual(
            resp_json,
            {
                "data": [
                    {
                        "ticket": f"{self.ticket1.pk} [test_queue-{self.ticket1.pk}]",
                        "id": self.ticket1.pk,
                        "priority": 3,
                        "priority_badge_class": "success",
                        "title": "unassigned to kbitem",
                        "queue": {"title": "Test queue", "id": self.queue.pk},
                        "status": "Open",
                        "status_badge_class": "danger",
                        "created": self.ticket1.created.isoformat().replace(
                            "+00:00", "Z"
                        ),
                        "due_date": None,
                        "assigned_to": "None",
                        "submitter": None,
                        "last_followup": None,
                        "row_class": "",
                        "time_spent": "",
                        "kbitem": "",
                    },
                    {
                        "ticket": f"{self.ticket2.pk} [test_queue-{self.ticket2.pk}]",
                        "id": self.ticket2.pk,
                        "priority": 3,
                        "priority_badge_class": "success",
                        "title": "assigned to kbitem",
                        "queue": {"title": "Test queue", "id": self.queue.pk},
                        "status": "Open",
                        "status_badge_class": "danger",
                        "created": self.ticket2.created.isoformat().replace(
                            "+00:00", "Z"
                        ),
                        "due_date": None,
                        "assigned_to": "None",
                        "submitter": None,
                        "last_followup": None,
                        "row_class": "",
                        "time_spent": "",
                        "kbitem": "KBItem 1",
                    },
                ],
                "recordsFiltered": 2,
                "recordsTotal": 2,
                "draw": 0,
            },
        )

    def test_query_by_kbitem(self):
        self.loginUser()
        query = query_to_base64({"filtering": {"kbitem__in": [self.kbitem1.pk]}})
        response = self.client.get(
            reverse("helpdesk:datatables_ticket_list", args=[query])
        )
        resp_json = response.json()
        self.assertEqual(
            resp_json,
            {
                "data": [
                    {
                        "ticket": f"{self.ticket2.pk} [test_queue-{self.ticket2.pk}]",
                        "id": self.ticket2.pk,
                        "priority": 3,
                        "priority_badge_class": "success",
                        "title": "assigned to kbitem",
                        "queue": {"title": "Test queue", "id": self.queue.pk},
                        "status": "Open",
                        "status_badge_class": "danger",
                        "created": resp_json["data"][0]["created"],
                        "due_date": None,
                        "assigned_to": "None",
                        "submitter": None,
                        "last_followup": None,
                        "row_class": "",
                        "time_spent": "",
                        "kbitem": "KBItem 1",
                    }
                ],
                "recordsFiltered": 1,
                "recordsTotal": 1,
                "draw": 0,
            },
        )

    def test_query_by_no_kbitem(self):
        self.loginUser()
        query = query_to_base64({"filtering_null": {"kbitem__isnull": True}})
        response = self.client.get(
            reverse("helpdesk:datatables_ticket_list", args=[query])
        )
        resp_json = response.json()
        self.assertEqual(
            resp_json,
            {
                "data": [
                    {
                        "ticket": f"{self.ticket1.pk} [test_queue-{self.ticket1.pk}]",
                        "id": self.ticket1.pk,
                        "priority": 3,
                        "priority_badge_class": "success",
                        "title": "unassigned to kbitem",
                        "queue": {"title": "Test queue", "id": self.queue.pk},
                        "status": "Open",
                        "status_badge_class": "danger",
                        "created": resp_json["data"][0]["created"],
                        "due_date": None,
                        "assigned_to": "None",
                        "submitter": None,
                        "last_followup": None,
                        "row_class": "",
                        "time_spent": "",
                        "kbitem": "",
                    }
                ],
                "recordsFiltered": 1,
                "recordsTotal": 1,
                "draw": 0,
            },
        )

    def test_query_rejects_unallowed_filtering_key(self):
        """
        工作人员不得通过 filtering 筛选任意关联模型字段，例如其他用户密码哈希。
        """
        self.loginUser()
        query = query_to_base64(
            {"filtering": {"assigned_to__password__startswith": "pbkdf2"}}
        )
        response = self.client.get(
            reverse("helpdesk:datatables_ticket_list", args=[query])
        )
        self.assertEqual(response.status_code, 400)

    def test_query_rejects_unallowed_filtering_null_key(self):
        self.loginUser()
        query = query_to_base64(
            {"filtering_null": {"assigned_to__password__isnull": True}}
        )
        response = self.client.get(
            reverse("helpdesk:datatables_ticket_list", args=[query])
        )
        self.assertEqual(response.status_code, 400)

    def test_query_rejects_unallowed_sorting_key_on_datatables(self):
        self.loginUser()
        query = query_to_base64({"sorting": "queue__email_box_pass"})
        response = self.client.get(
            reverse("helpdesk:datatables_ticket_list", args=[query])
        )
        self.assertEqual(response.status_code, 400)

    def test_query_rejects_unallowed_sorting_key_on_timeline(self):
        """
        回归测试：时间线没有 DataTables 的第二次允许列表排序来抵消注入，因此 __run__ 本身必须拒绝非法排序。
        """
        self.loginUser()
        query = query_to_base64({"sorting": "queue__email_box_pass"})
        response = self.client.get(
            reverse("helpdesk:timeline_ticket_list", args=[query])
        )
        self.assertEqual(response.status_code, 400)

    def test_query_allows_known_sorting_key_on_timeline(self):
        self.loginUser()
        query = query_to_base64({"sorting": "queue"})
        response = self.client.get(
            reverse("helpdesk:timeline_ticket_list", args=[query])
        )
        self.assertEqual(response.status_code, 200)

    def test_query_allows_new_sorting_keys_on_timeline(self):
        self.loginUser()
        for sorting in ("id", "due_date", "submitter_email", "last_followup"):
            for sortreverse in (False, True):
                with self.subTest(sorting=sorting, sortreverse=sortreverse):
                    query = query_to_base64(
                        {"sorting": sorting, "sortreverse": sortreverse}
                    )
                    response = self.client.get(
                        reverse("helpdesk:timeline_ticket_list", args=[query])
                    )
                    self.assertEqual(response.status_code, 200)

    def test_query_sorts_datatables_by_last_followup(self):
        self.loginUser()
        FollowUp.objects.create(
            ticket=self.ticket1,
            date=timezone.now() - timezone.timedelta(days=2),
        )
        FollowUp.objects.create(
            ticket=self.ticket2,
            date=timezone.now() - timezone.timedelta(days=1),
        )
        for sortreverse, expected_order in [
            (False, [self.ticket1.pk, self.ticket2.pk]),
            (True, [self.ticket2.pk, self.ticket1.pk]),
        ]:
            with self.subTest(sortreverse=sortreverse):
                query = query_to_base64(
                    {"sorting": "last_followup", "sortreverse": sortreverse}
                )
                response = self.client.get(
                    reverse("helpdesk:datatables_ticket_list", args=[query])
                )
                self.assertEqual(response.status_code, 200)
                resp_json = response.json()
                self.assertEqual(
                    [row["id"] for row in resp_json["data"]], expected_order
                )
