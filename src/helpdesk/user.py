from django.db.models import Q

from helpdesk import settings as helpdesk_settings
from helpdesk.models import Queue, Ticket

if helpdesk_settings.HELPDESK_KB_ENABLED:
    from helpdesk.models import KBCategory, KBItem


def huser_from_request(req):
    return HelpdeskUser(req.user)


class HelpdeskUser:
    def __init__(self, user):
        self.user = user

    def get_queues(self):
        """
        返回提供给用户选择的队列列表。
        :param user: 提供 has_perm 方法的用户对象。
        :return: Queue 对象列表。
        """
        user = self.user
        all_queues = Queue.objects.all()
        public_ids = [q.pk for q in Queue.objects.filter(allow_public_submission=True)]
        limit_queues_by_user = (
            helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
            and not user.is_superuser
        )
        if limit_queues_by_user:
            id_list = [q.pk for q in all_queues if user.has_perm(q.permission_name)]
            id_list += public_ids
            return all_queues.filter(pk__in=id_list)
        else:
            return all_queues

    def get_allowed_kb_categories(self):
        categories = []
        if helpdesk_settings.HELPDESK_KB_ENABLED:
            for cat in KBCategory.objects.all():
                if self.can_access_kbcategory(cat):
                    categories.append(cat)
        return categories

    def get_assigned_kb_items(self):
        kbitems = []
        if helpdesk_settings.HELPDESK_KB_ENABLED:
            for item in KBItem.objects.all():
                if item.get_team() and item.get_team().is_member(self.user):
                    kbitems.append(item)
        return kbitems

    def accessible_queues(self):
        """
        返回用户实际可打开其中工单的队列，比 get_queues() 更严格；后者为填充选择器还会包含接受公开提交的队列。
        """
        return [q for q in self.get_queues() if self.can_access_queue(q)]

    def accessible_tickets_q(self):
        """
        以 Q 条件表达 can_access_ticket() 规则，可应用于任意 Ticket 查询集，避免额外子查询。允许授权队列中的工单，或分配给当前用户的工单，不限后者所属队列。
        使用 get_all_permissions() 读取直接权限和组权限；get_user_permissions() 会漏掉组授权。
        """
        if self.has_full_access():
            return Q()
        if not self.user.is_authenticated:
            return Q(pk__in=[])
        reachable = Q(assigned_to=self.user)
        if helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION:
            # 与 can_access_queue() 保持相同配置判断：关闭按队列授权时，队列权限不授予访问资格，两处规则不能矛盾。
            reachable |= Q(queue__permission_name__in=self.user.get_all_permissions())
        return reachable

    def accessible_tickets(self):
        """
        can_access_ticket() 的查询集形式，供按客户端 ID 获取工单的视图使用。集中维护权限规则；所有读取或修改工单的路径应从此查询集开始，而不是直接使用 Ticket.objects，减少遗漏校验。
        """
        return Ticket.objects.filter(self.accessible_tickets_q())

    def has_full_access(self):
        if self.user.is_superuser:
            return True
        if helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION:
            return False
        if self.user.is_staff:
            return True
        allow_non_staff = helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE
        if callable(allow_non_staff):
            return bool(allow_non_staff(self.user))
        return (
            bool(allow_non_staff) and self.user.is_authenticated and self.user.is_active
        )

    def can_access_queue(self, queue):
        """
        检查用户是否可访问指定队列。
        :param user: 提供 has_perm 的用户对象。
        :param queue: Queue 实例。
        :return: 通过默认或显式授权可访问时返回 True，否则 False。
        """
        if self.has_full_access():
            return True
        else:
            return (
                helpdesk_settings.HELPDESK_ENABLE_PER_QUEUE_STAFF_PERMISSION
                and self.user.has_perm(queue.permission_name)
            )

    def can_access_ticket(self, ticket):
        """
        检查用户是否有权访问指定工单；无权时拒绝访问。
        """
        user = self.user
        return bool(
            self.can_access_queue(ticket.queue)
            or self.has_full_access()
            or ticket.assigned_to
            and user.id == ticket.assigned_to.id
        )

    def can_access_kbcategory(self, category):
        if category.public:
            return True
        return self.has_full_access() or (
            category.queue and self.can_access_queue(category.queue)
        )
