"""
遍历所有接收客户端标识的工作人员路由，验证拒绝外部队列。过去按视图选择性调用 ticket_perm_check()，连续安全报告都源于遗漏，因此这里要求 URL 配置中的每条路由都分类：接受外部队列测试，或在 NO_TICKET_DATA 中注明豁免原因，否则失败。
早期只查 ticket_id 参数，遗漏按处理人、队列 slug 或无参数获取工单的 RSS，因此必须分类全部路由。断言响应内容不含外部数据，而非固定状态码，以兼容 403、404 和带提示重定向等拒绝方式。
"""

import json

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from helpdesk import settings
from helpdesk.models import (
    Checklist,
    FollowUp,
    FollowUpAttachment,
    Queue,
    Ticket,
    TicketCC,
    TicketDependency,
)
from helpdesk.query import query_to_base64
from helpdesk.user import HelpdeskUser

# 外部工单及其关联对象都含此标记；任何响应包含它都表示越过了权限边界。
MARKER = "SWEEPMARKER_FOREIGN_QUEUE_CONTENT"

# 列出不返回工单数据的路由及豁免原因。URL 配置中每条路由必须在测试或此表中出现，否则 test_every_route_is_classified 失败。
NO_TICKET_DATA = {
    "savequery": "stores a search definition, returns no ticket",
    "delete_query": "acts on a SavedSearch owned by the caller",
    "user_settings": "the caller's own UserSettings",
    "email_ignore": "IgnoreEmail rows, not tickets",
    "email_ignore_add": "IgnoreEmail rows, not tickets",
    "email_ignore_del": "IgnoreEmail rows, not tickets",
    "checklist_templates": "ChecklistTemplate rows, not attached to a ticket",
    "edit_checklist_template": "ChecklistTemplate rows, not attached to a ticket",
    "delete_checklist_template": "ChecklistTemplate rows, not attached to a ticket",
    "raw": "serves PreSetReply bodies only; preset scoping is its own question",
    "home": "public portal landing page",
    "submit": "public submission form",
    "submit_iframe": "public submission form",
    "success_iframe": "public submission confirmation",
    "public_view": "public portal, gated by submitter email or secret key "
    "rather than by queue permissions",
    "public_change_language": "sets a language cookie",
    "kb_index": "knowledge base",
    "kb_category": "knowledge base",
    "kb_category_iframe": "knowledge base",
    "kb_vote": "knowledge base",
    "login": "authentication",
    "logout": "authentication",
    "password_change": "authentication",
    "password_change_done": "authentication",
    "password_reset": "authentication",
    "password_reset_done": "authentication",
    "password_reset_confirm": "authentication",
    "password_reset_complete": "authentication",
    "help_context": "static help page",
    "system_settings": "renders configured settings, no ticket data",
}


class ForeignQueueSweepTestCase(TestCase):
    def setUp(self):
        original = settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
        settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = True
        self.addCleanup(
            setattr,
            settings,
            "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION",
            original,
        )
        User = get_user_model()

        # 两队列都不接受公开提交，以单独验证队列授权边界，不混入 get_queues() 的公开队列扩展行为。
        self.mine = Queue.objects.create(title="Mine", slug="mine")
        self.theirs = Queue.objects.create(title="Theirs", slug="theirs")

        self.staff = User.objects.create(
            username="restricted", is_staff=True, email="r@example.com"
        )
        self.staff.set_password("pass")
        self.staff.save()
        self.staff.user_permissions.add(
            Permission.objects.get(codename=self.mine.permission_name[9:])
        )

        # 让受害者持有外部工单，使按处理人而非工单 ID 获取的 RSS 也能测试跨界泄露。
        self.victim = User.objects.create(
            username="victim", is_staff=True, email="v@example.com"
        )

        self.my_ticket = Ticket.objects.create(title="Mine", queue=self.mine)
        self.foreign = Ticket.objects.create(
            title=MARKER,
            queue=self.theirs,
            description=MARKER,
            assigned_to=self.victim,
        )
        # 再添加未分配工单，供未分配 RSS 测试；上方已分配工单不会出现在该订阅中。
        self.foreign_unassigned = Ticket.objects.create(
            title=MARKER, queue=self.theirs, description=MARKER
        )

        self.foreign_followup = FollowUp.objects.create(
            ticket=self.foreign, title=MARKER, comment=MARKER, public=False
        )
        self.foreign_attachment = FollowUpAttachment.objects.create(
            followup=self.foreign_followup,
            file=SimpleUploadedFile(
                f"{MARKER}.txt", MARKER.encode(), content_type="text/plain"
            ),
            filename=f"{MARKER}.txt",
        )
        self.foreign_cc = TicketCC.objects.create(
            ticket=self.foreign, email="cc@example.com"
        )
        self.foreign_checklist = Checklist.objects.create(
            ticket=self.foreign, name=MARKER
        )
        self.foreign_dependency = TicketDependency.objects.create(
            ticket=self.foreign, depends_on=self.my_ticket
        )
        self.client.login(username="restricted", password="pass")

    def foreign_kwargs(self, names):
        """
        返回指向外部队列对象的参数。遇到未识别参数时让测试失败，而非跳过，以暴露尚未决定权限边界的新路由形态。
        """
        known = {
            "ticket_id": self.foreign.id,
            "followup_id": self.foreign_followup.id,
            "attachment_id": self.foreign_attachment.id,
            "cc_id": self.foreign_cc.id,
            "dependency_id": self.foreign_dependency.id,
            "checklist_id": self.foreign_checklist.id,
        }
        unknown = set(names) - set(known)
        if unknown:
            self.fail(
                f"Route parameters {sorted(unknown)} are not covered by this "
                "sweep. Add a foreign-queue value for them so the new route is "
                "actually exercised."
            )
        return {name: known[name] for name in names}

    def all_routes(self):
        """
        直接读取 helpdesk.urls，返回每条路由的名称和参数；不使用根解析器 reverse_dict，因为它不暴露命名空间下的路由。
        """
        from helpdesk import urls as helpdesk_urls

        found = []
        for entry in helpdesk_urls.urlpatterns:
            name = getattr(entry, "name", None)
            pattern = getattr(entry, "pattern", None)
            if not name or pattern is None:
                continue  # 这是 include()，不是具体路由。
            found.append((name, tuple(pattern.regex.groupindex)))
        return sorted(set(found))

    def ticket_routes(self):
        """
        提取带 ticket_id 的路由子集，供两种 ID 配对遍历测试使用。
        """
        return [
            (f"helpdesk:{name}", params)
            for name, params in self.all_routes()
            if "ticket_id" in params
        ]

    def other_routes(self):
        """
        不接收 ticket_id 但返回工单数据的路由，包括按处理人、队列 slug、编码查询或无参数访问；早期测试遗漏了这一类。
        """
        return [
            (name, params)
            for name, params in self.all_routes()
            if "ticket_id" not in params and name not in NO_TICKET_DATA
        ]

    def other_kwargs(self, name, params):
        """
        为无 ticket_id 的路由构造参数，使未限制权限的视图会返回外部工单。
        """
        known = {
            "user_name": self.victim.username,
            "queue_slug": self.theirs.slug,
            "report": "queuestatus",
            "query": query_to_base64(
                {"filtering": {}, "sorting": "created", "search_string": ""}
            ),
        }
        unknown = set(params) - set(known)
        if unknown:
            self.fail(
                f"Route {name} takes {sorted(unknown)}, which this sweep cannot "
                "build. Add a value that would expose the foreign queue, or "
                "list the route in NO_TICKET_DATA with a reason."
            )
        return {p: known[p] for p in params}

    def test_every_route_is_classified(self):
        """
        本文件保证每条路由都受测试或列入 NO_TICKET_DATA；两者皆不属于时失败，防止新增入口未决定权限边界。RSS 曾因没有 ticket_id 参数而被遗漏。
        """
        exercised = {
            name for name, _ in self.all_routes() if name not in NO_TICKET_DATA
        }
        self.assertGreater(len(exercised), 20)
        for name, params in self.all_routes():
            with self.subTest(route=name):
                self.assertTrue(
                    name in NO_TICKET_DATA or name in exercised,
                    f"Route {name} is classified neither way.",
                )

    def test_no_route_without_a_ticket_id_serves_foreign_content(self):
        """
        仪表盘、列表、报表和 RSS 可在 URL 不带工单 ID 时读取工单，测试无需篡改 ID。
        """
        routes = self.other_routes()
        self.assertGreater(len(routes), 10, routes)
        for name, params in routes:
            with self.subTest(route=name):
                url = reverse(
                    f"helpdesk:{name}", kwargs=self.other_kwargs(name, params)
                )
                response = self.client.get(url, follow=True)
                self.assertNotIn(
                    MARKER,
                    response.content.decode(errors="replace"),
                    f"{name} served content from a queue the user cannot access",
                )

    def test_the_sweep_actually_found_the_routes(self):
        """
        防止遍历没有匹配任何路由却静默通过，使后续断言失去意义。
        """
        names = [name for name, _ in self.ticket_routes()]
        self.assertGreater(len(names), 8, names)
        for expected in ("helpdesk:view", "helpdesk:edit", "helpdesk:update"):
            self.assertIn(expected, names)

    def test_no_route_serves_foreign_queue_content(self):
        for name, params in self.ticket_routes():
            with self.subTest(route=name):
                url = reverse(name, kwargs=self.foreign_kwargs(params))
                response = self.client.get(url, follow=True)
                body = response.content.decode(errors="replace")
                self.assertNotIn(
                    MARKER,
                    body,
                    f"{name} served content from a queue the user cannot access",
                )

    def test_no_route_mutates_a_foreign_ticket(self):
        """
        即使 POST 没有有效载荷，也应先因权限被拒绝，而不是先进入正文校验。
        """
        before = {
            "title": self.foreign.title,
            "queue": self.foreign.queue_id,
            "status": self.foreign.status,
            "on_hold": self.foreign.on_hold,
        }
        for name, params in self.ticket_routes():
            with self.subTest(route=name):
                url = reverse(name, kwargs=self.foreign_kwargs(params))
                self.client.post(url, {}, follow=True)
                self.foreign.refresh_from_db()
                self.assertEqual(
                    {
                        "title": self.foreign.title,
                        "queue": self.foreign.queue_id,
                        "status": self.foreign.status,
                        "on_hold": self.foreign.on_hold,
                    },
                    before,
                    f"{name} modified a ticket in a queue the user cannot access",
                )

    def test_no_route_accepts_a_foreign_child_under_a_permitted_ticket(self):
        """
        验证错配主键：可访问的父工单搭配外部队列的处理记录、附件或检查清单。只测试外部父子组合无法发现“校验父工单后独立读取子对象”的漏洞。这属于 CWE-639，也是 GHSA-jh3j-fh4x-98pj 的部分问题。
        """
        mine = {"ticket_id": self.my_ticket.id}
        for name, params in self.ticket_routes():
            children = [p for p in params if p != "ticket_id"]
            if not children:
                continue
            with self.subTest(route=name):
                kwargs = dict(mine, **self.foreign_kwargs(children))
                url = reverse(name, kwargs=kwargs)
                body = self.client.get(url, follow=True).content.decode(
                    errors="replace"
                )
                self.assertNotIn(
                    MARKER,
                    body,
                    f"{name} served a child object from a foreign queue when "
                    "paired with a ticket the user may access",
                )
                self.client.post(url, {}, follow=True)
                self.foreign_followup.refresh_from_db()
                self.assertEqual(
                    self.foreign_followup.ticket_id,
                    self.foreign.id,
                    f"{name} moved a foreign follow-up",
                )

    def test_permitted_queue_still_works(self):
        """
        测试不得仅因为所有路由都坏了而通过。
        """
        response = self.client.get(
            reverse("helpdesk:view", kwargs={"ticket_id": self.my_ticket.id})
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.get(
            reverse("helpdesk:update", kwargs={"ticket_id": self.my_ticket.id})
        )
        self.assertEqual(response.status_code, 200)

    def test_kanban_update_checks_the_authorization_helper(self):
        """
        kanban_update_ticket 曾用 get_queues()，其中包含公开提交队列，导致能修改自己无权打开的工单状态。
        """
        public_queue = Queue.objects.create(
            title="Public", slug="pub", allow_public_submission=True
        )
        ticket = Ticket.objects.create(title="Public one", queue=public_queue)
        response = self.client.post(
            reverse("helpdesk:kanban_update", kwargs={"ticket_id": ticket.id}),
            json.dumps({"status": Ticket.CLOSED_STATUS}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        ticket.refresh_from_db()
        self.assertNotEqual(ticket.status, Ticket.CLOSED_STATUS)

    def test_forged_relation_is_rejected_with_a_response(self):
        """
        限制处理记录表单的工单查询集后，外部 ID 会变成校验错误；视图应返回含错误的表单，而不是执行到末尾返回 None。
        """
        my_followup = FollowUp.objects.create(
            ticket=self.my_ticket, title="Mine", comment="Mine"
        )
        response = self.client.post(
            reverse(
                "helpdesk:followup_edit",
                kwargs={
                    "ticket_id": self.my_ticket.id,
                    "followup_id": my_followup.id,
                },
            ),
            {
                "title": "Moved",
                "ticket": self.foreign.id,
                "comment": "Moved",
                "new_status": self.my_ticket.status,
                "time_spent": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, MARKER)
        my_followup.refresh_from_db()
        self.assertEqual(my_followup.ticket_id, self.my_ticket.id)

    def test_the_query_class_applies_the_boundary_itself(self):
        """
        自定义 HELPDESK_QUERY_CLASS 覆盖 get() 时不能丢失队列边界，因此 __run__() 也实施限制，不盲目信任传入查询集。
        """
        from helpdesk.query import __Query__
        from helpdesk.user import HelpdeskUser

        query = __Query__(
            HelpdeskUser(self.staff),
            query_params={"filtering": {}, "sorting": "created", "search_string": ""},
        )
        results = query.__run__(Ticket.objects.all())
        self.assertNotIn(self.foreign, results)
        self.assertIn(self.my_ticket, results)


class AccessibleTicketsParityTestCase(TestCase):
    """
    逐张工单验证查询集 accessible_tickets() 与 can_access_ticket() 判断完全一致。两者实现方式不同，分别依赖权限集合和 has_perm，可能发生规则漂移。
    """

    def build(self):
        User = get_user_model()
        granted = Queue.objects.create(title="Granted", slug="granted")
        other = Queue.objects.create(title="Other", slug="other")
        public = Queue.objects.create(
            title="Public", slug="public", allow_public_submission=True
        )
        users = {
            "staff": User.objects.create(username="s", is_staff=True),
            "non-staff": User.objects.create(username="n", is_staff=False),
            "superuser": User.objects.create(
                username="r", is_staff=True, is_superuser=True
            ),
            "grouped": User.objects.create(username="g", is_staff=True),
        }
        permission = Permission.objects.get(codename=granted.permission_name[9:])
        for label, user in users.items():
            if label == "grouped":
                # 通过用户组授予队列权限，验证 get_user_permissions() 无法覆盖的组授权路径。
                group = Group.objects.create(name="agents")
                group.permissions.add(permission)
                user.groups.add(group)
            else:
                user.user_permissions.add(permission)
        tickets = [
            Ticket.objects.create(title="in a granted queue", queue=granted),
            Ticket.objects.create(title="in another queue", queue=other),
            Ticket.objects.create(title="in a public queue", queue=public),
            Ticket.objects.create(
                title="assigned, in another queue",
                queue=other,
                assigned_to=users["staff"],
            ),
        ]
        return users, tickets

    def test_the_queryset_matches_the_predicate(self):
        users, tickets = self.build()
        original = settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
        self.addCleanup(
            setattr,
            settings,
            "HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION",
            original,
        )
        User = get_user_model()
        for per_queue in (True, False):
            settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION = per_queue
            for label, known in users.items():
                # 重新读取用户，清除上一轮权限缓存。
                huser = HelpdeskUser(User.objects.get(username=known.username))
                reachable = set(huser.accessible_tickets().values_list("id", flat=True))
                for ticket in tickets:
                    with self.subTest(
                        per_queue=per_queue, user=label, ticket=ticket.title
                    ):
                        self.assertEqual(
                            huser.can_access_ticket(ticket),
                            ticket.id in reachable,
                            f"accessible_tickets() and can_access_ticket() "
                            f"disagree about '{ticket.title}' for the {label} "
                            f"account with per-queue mode {per_queue}",
                        )
