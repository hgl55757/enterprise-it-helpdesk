import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.test.client import Client
from django.urls import reverse
from django.utils import timezone

from helpdesk import settings as helpdesk_settings
from helpdesk.models import FollowUp, Queue, Ticket


@override_settings(USE_TZ=True)
class TimeSpentAutoTestCase(TestCase):
    def setUp(self):
        """
        创建队列、工单和用户。
        """
        self.queue_public = Queue.objects.create(
            title="Queue 1",
            slug="q1",
            allow_public_submission=True,
            dedicated_time=timedelta(minutes=60),
        )

        self.ticket_data = {
            "queue": self.queue_public,
            "title": "test ticket",
            "description": "test ticket description",
        }

        self.user = User.objects.create(
            username="staff",
            email="staff@example.com",
            password=make_password("Test1234"),
            is_staff=True,
            is_superuser=False,
            is_active=True,
        )

        self.client = Client()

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

    def test_add_two_followups_time_spent_auto(self):
        """
        测试自动计算 time_spent。
        """
        # 启用自动计算。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_AUTO = True

        # 依次为工单创建时间、处理记录创建时间、预期值。
        TEST_VALUES = (
            # 星期五。
            (
                "2024-03-01T00:00:00+00:00",
                "2024-03-01T09:30:10+00:00",
                timedelta(hours=9, minutes=30, seconds=10),
            ),
            (
                "2024-03-01T00:00:00+00:00",
                "2024-03-01T23:59:58+00:00",
                timedelta(hours=23, minutes=59, seconds=58),
            ),
            (
                "2024-03-01T00:00:00+00:00",
                "2024-03-01T23:59:59+00:00",
                timedelta(hours=23, minutes=59, seconds=59),
            ),
            (
                "2024-03-01T00:00:00+00:00",
                "2024-03-02T00:00:00+00:00",
                timedelta(hours=24),
            ),
            (
                "2024-03-01T00:00:00+00:00",
                "2024-03-02T09:00:00+00:00",
                timedelta(hours=33),
            ),
            (
                "2024-03-01T00:00:00+00:00",
                "2024-03-03T00:00:00+00:00",
                timedelta(hours=48),
            ),
        )

        for ticket_time, fup_time, assertion_delta in TEST_VALUES:
            # 创建测试工单并设置时间。
            ticket = Ticket.objects.create(**self.ticket_data)
            ticket_time_p = datetime.strptime(ticket_time, "%Y-%m-%dT%H:%M:%S%z")
            ticket.created = ticket_time_p
            ticket.modified = ticket_time_p
            ticket.save()

            fup_time_p = datetime.strptime(fup_time, "%Y-%m-%dT%H:%M:%S%z")
            followup1 = FollowUp.objects.create(
                ticket=ticket,
                date=fup_time_p,
                title="Testing followup",
                comment="Testing followup time spent",
                public=True,
                user=self.user,
                new_status=1,
                message_id=uuid.uuid4().hex,
                time_spent=None,
            )

            self.assertEqual(
                followup1.time_spent.total_seconds(), assertion_delta.total_seconds()
            )
            self.assertEqual(
                ticket.time_spent.total_seconds(), assertion_delta.total_seconds()
            )

            # 按不同时间间隔添加第二条处理记录。
            for delta in (
                timedelta(seconds=1),
                timedelta(minutes=1),
                timedelta(hours=1),
                timedelta(days=1),
                timedelta(days=10),
            ):
                followup2 = FollowUp.objects.create(
                    ticket=ticket,
                    date=followup1.date + delta,
                    title="Testing followup 2",
                    comment="Testing followup time spent 2",
                    public=True,
                    user=self.user,
                    new_status=1,
                    message_id=uuid.uuid4().hex,
                    time_spent=None,
                )

                self.assertEqual(
                    followup2.time_spent.total_seconds(), delta.total_seconds()
                )
                self.assertEqual(
                    ticket.time_spent.total_seconds(),
                    assertion_delta.total_seconds() + delta.total_seconds(),
                )

                # 删除第二条处理记录，以便继续测试其他时间间隔。
                followup2.delete()

    def test_followup_time_spent_auto_opening_hours(self):
        """
        结合营业时间与节假日测试自动工时计算。
        """

        # 启用自动计算。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_AUTO = True
        helpdesk_settings.FOLLOWUP_TIME_SPENT_OPENING_HOURS = {
            "monday": (0, 23.9999),
            "tuesday": (8, 18),
            "wednesday": (8.5, 18.5),
            "thursday": (0, 10),
            "friday": (13, 23),
            "saturday": (0, 0),
            "sunday": (0, 0),
        }

        # 添加节假日。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_HOLIDAYS = (
            "2024-03-18",
            "2024-03-19",
            "2024-03-20",
            "2024-03-21",
            "2024-03-22",
        )

        # 依次为工单创建时间、处理记录创建时间、预期值。
        TEST_VALUES = (
            # 星期一。
            (
                "2024-03-04T00:00:00+00:00",
                "2024-03-04T09:30:10+00:00",
                timedelta(hours=9, minutes=30, seconds=10),
            ),
            # 星期二。
            (
                "2024-03-05T07:00:00+00:00",
                "2024-03-05T09:00:00+00:00",
                timedelta(hours=1),
            ),
            (
                "2024-03-05T17:50:00+00:00",
                "2024-03-05T17:51:00+00:00",
                timedelta(minutes=1),
            ),
            (
                "2024-03-05T17:50:00+00:00",
                "2024-03-05T19:51:00+00:00",
                timedelta(minutes=10),
            ),
            (
                "2024-03-05T18:00:00+00:00",
                "2024-03-05T23:59:59+00:00",
                timedelta(hours=0),
            ),
            (
                "2024-03-05T20:00:00+00:00",
                "2024-03-05T20:59:59+00:00",
                timedelta(hours=0),
            ),
            # 星期三。
            (
                "2024-03-06T08:00:00+00:00",
                "2024-03-06T09:01:00+00:00",
                timedelta(minutes=31),
            ),
            (
                "2024-03-06T01:00:00+00:00",
                "2024-03-06T19:30:10+00:00",
                timedelta(hours=10),
            ),
            (
                "2024-03-06T18:01:00+00:00",
                "2024-03-06T19:00:00+00:00",
                timedelta(minutes=29),
            ),
            # 星期四。
            (
                "2024-03-07T00:00:00+00:00",
                "2024-03-07T09:30:10+00:00",
                timedelta(hours=9, minutes=30, seconds=10),
            ),
            (
                "2024-03-07T09:30:00+00:00",
                "2024-03-07T10:30:00+00:00",
                timedelta(minutes=30),
            ),
            # 星期五。
            (
                "2024-03-08T00:00:00+00:00",
                "2024-03-08T23:30:10+00:00",
                timedelta(hours=10),
            ),
            # 星期六。
            (
                "2024-03-09T00:00:00+00:00",
                "2024-03-09T09:30:10+00:00",
                timedelta(hours=0),
            ),
            # 星期日。
            (
                "2024-03-10T00:00:00+00:00",
                "2024-03-10T09:30:10+00:00",
                timedelta(hours=0),
            ),
            # 从星期一到星期日。
            (
                "2024-03-04T04:00:00+00:00",
                "2024-03-10T09:00:00+00:00",
                timedelta(hours=60),
            ),
            # 两周。
            (
                "2024-03-04T04:00:00+00:00",
                "2024-03-17T09:00:00+00:00",
                timedelta(hours=124),
            ),
            # 三周，其中第三周为假期。
            (
                "2024-03-04T04:00:00+00:00",
                "2024-03-24T09:00:00+00:00",
                timedelta(hours=124),
            ),
            (
                "2024-03-18T04:00:00+00:00",
                "2024-03-24T09:00:00+00:00",
                timedelta(hours=0),
            ),
        )

        for ticket_time, fup_time, assertion_delta in TEST_VALUES:
            # 创建测试工单并设置时间。
            ticket = Ticket.objects.create(**self.ticket_data)
            ticket_time_p = datetime.strptime(ticket_time, "%Y-%m-%dT%H:%M:%S%z")
            ticket.created = ticket_time_p
            ticket.modified = ticket_time_p
            ticket.save()

            fup_time_p = datetime.strptime(fup_time, "%Y-%m-%dT%H:%M:%S%z")
            followup1 = FollowUp.objects.create(
                ticket=ticket,
                date=fup_time_p,
                title="Testing followup",
                comment="Testing followup time spent",
                public=True,
                user=self.user,
                new_status=1,
                message_id=uuid.uuid4().hex,
                time_spent=None,
            )

            self.assertEqual(
                followup1.time_spent.total_seconds(), assertion_delta.total_seconds()
            )
            self.assertEqual(
                ticket.time_spent.total_seconds(), assertion_delta.total_seconds()
            )

        # 移除营业时间和节假日配置。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_OPENING_HOURS = {}
        helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_HOLIDAYS = ()

    def test_followup_time_spent_auto_exclude_statuses(self):
        """
        测试自动工时计算排除 OPEN_STATUS 的情况。
        """

        # 启用自动计算。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_AUTO = True

        # OPEN_STATUS 的处理记录不计入工时。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_STATUSES = (Ticket.OPEN_STATUS,)

        # 创建测试工单并设置时间。
        ticket = Ticket.objects.create(**self.ticket_data)
        ticket_time_p = datetime.strptime(
            "2024-03-04T00:00:00+00:00", "%Y-%m-%dT%H:%M:%S%z"
        )
        ticket.created = ticket_time_p
        ticket.modified = ticket_time_p
        ticket.save()

        fup_time_p = datetime.strptime(
            "2024-03-10T00:00:00+00:00", "%Y-%m-%dT%H:%M:%S%z"
        )
        followup1 = FollowUp.objects.create(
            ticket=ticket,
            date=fup_time_p,
            title="Testing followup",
            comment="Testing followup time spent",
            public=True,
            user=self.user,
            new_status=1,
            message_id=uuid.uuid4().hex,
            time_spent=None,
        )

        # 默认待处理状态已排除，因此处理记录工时应为零。
        self.assertEqual(followup1.time_spent.total_seconds(), 0.0)
        self.assertEqual(ticket.time_spent.total_seconds(), 0.0)

        # 移除状态排除规则。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_STATUSES = ()

    def test_followup_time_spent_auto_exclude_queues(self):
        """
        测试自动工时计算的队列排除规则。
        """

        # 启用自动计算。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_AUTO = True

        # 默认队列内的处理记录不计入工时。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_QUEUES = ("q1",)

        # 创建测试工单并设置时间。
        ticket = Ticket.objects.create(**self.ticket_data)
        ticket_time_p = datetime.strptime(
            "2024-03-04T00:00:00+00:00", "%Y-%m-%dT%H:%M:%S%z"
        )
        ticket.created = ticket_time_p
        ticket.modified = ticket_time_p
        ticket.save()

        fup_time_p = datetime.strptime(
            "2024-03-10T00:00:00+00:00", "%Y-%m-%dT%H:%M:%S%z"
        )
        followup1 = FollowUp.objects.create(
            ticket=ticket,
            date=fup_time_p,
            title="Testing followup",
            comment="Testing followup time spent",
            public=True,
            user=self.user,
            new_status=1,
            message_id=uuid.uuid4().hex,
            time_spent=None,
        )

        # 默认队列已排除，因此处理记录工时应为零。
        self.assertEqual(followup1.time_spent.total_seconds(), 0.0)
        self.assertEqual(ticket.time_spent.total_seconds(), 0.0)

        # 移除队列排除规则。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_QUEUES = ()

    def test_http_followup_time_spent_auto_exclude_queues(self):
        """
        通过测试客户端验证工时计算的队列排除规则。
        """

        # 启用自动计算。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_AUTO = True
        helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_QUEUES = ("stop1", "stop2")

        # 创建工作人员账号。
        self.loginUser()

        # 创建服务队列。
        queues_sequence = ("new", "stop1", "resume1", "stop2", "resume2", "end")
        queues = {}
        for slug in queues_sequence:
            queues[slug] = Queue.objects.create(
                title=slug,
                slug=slug,
            )

        # 创建工单。
        initial_data = {
            "title": "Queue change ticket test",
            "queue": queues["new"],
            "assigned_to": self.user,
            "status": Ticket.OPEN_STATUS,
            "created": timezone.now() - timedelta(days=10),
            "description": "Followup time spent auto exclude queues",
        }
        ticket = Ticket.objects.create(**initial_data)

        # 每隔一小时创建切换队列的处理记录；第一条与工单同时创建，不切换队列。
        # 时间线：新建 → 一小时 → 暂停一 → 即刻恢复一 → 一小时 → 暂停二 → 即刻恢复二 → 一小时 → 结束。
        for i, queue in enumerate(queues_sequence):
            # 创建处理记录。
            post_data = {
                "comment": f"ticket in queue {queue}",
                "queue": queues[queue].id,
                "queue_change_reason": f"Route to {queue}",
                "title": ticket.title,
                "priority": ticket.priority,
            }
            # 在动作发生时固定时间；同次回复与内部审计有相同时间点。
            with patch(
                "helpdesk.update_ticket.timezone.now",
                return_value=ticket.created + timedelta(hours=i),
            ):
                response = self.client.post(
                    reverse("helpdesk:update", kwargs={"ticket_id": ticket.id}),
                    post_data,
                )
            self.assertEqual(response.status_code, 302)
            latest_fup = ticket.followup_set.latest("id")
            if i:
                self.assertEqual(latest_fup.time_spent, timedelta(0))

        # 所有处理记录对应的总时长为五小时。
        self.assertEqual(latest_fup.date - ticket.created, timedelta(hours=5))
        # 排除两小时后，计算工时应为三小时。
        self.assertEqual(
            ticket.time_spent.total_seconds(), timedelta(hours=3).total_seconds()
        )

        # 移除队列排除规则。
        helpdesk_settings.FOLLOWUP_TIME_SPENT_EXCLUDE_QUEUES = ()
