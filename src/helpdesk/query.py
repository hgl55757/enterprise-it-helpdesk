import json
from base64 import b64decode, b64encode

from django.core.exceptions import SuspiciousOperation
from django.db.models import F, Max, OuterRef, Q, Subquery, Window
from django.urls import reverse
from django.utils.html import escape
from django.utils.translation import gettext as _
from model_utils import Choices

from helpdesk.serializers import DatatablesTicketSerializer

from .models import FollowUp, Ticket


def query_to_base64(query):
    """
    将查询参数字典转换为 Base64 编码的字节对象。
    """
    return b64encode(json.dumps(query).encode("UTF-8")).decode("ascii")


def query_from_base64(b64data):
    """
    将 Base64 编码的字节对象还原为查询参数字典。
    """
    query = {"search_string": ""}
    query.update(json.loads(b64decode(b64data).decode("utf-8")))
    if query["search_string"] is None:
        query["search_string"] = ""
    return query


def get_search_filter_args(search):
    if not search:
        return Q()
    if search.startswith("queue:"):
        return Q(queue__title__icontains=search[len("queue:") :])
    if search.startswith("priority:"):
        return Q(priority__icontains=search[len("priority:") :])
    my_filter = Q()
    for subsearch in search.split("OR"):
        subsearch = subsearch.strip()
        if not subsearch:
            continue
        my_filter |= (
            Q(id__icontains=subsearch)
            | Q(title__icontains=subsearch)
            | Q(description__icontains=subsearch)
            | Q(priority__icontains=subsearch)
            | Q(resolution__icontains=subsearch)
            | Q(submitter_email__icontains=subsearch)
            | Q(assigned_to__email__icontains=subsearch)
            | Q(ticketcustomfieldvalue__value__icontains=subsearch)
            | Q(created__icontains=subsearch)
            | Q(due_date__icontains=subsearch)
        )
    return my_filter


DATATABLES_ORDER_COLUMN_CHOICES = Choices(
    ("0", "id"),
    ("1", "title"),
    ("2", "priority"),
    ("3", "queue"),
    ("4", "status"),
    ("5", "created"),
    ("6", "due_date"),
    ("7", "assigned_to"),
    ("8", "submitter_email"),
    ("9", "last_followup"),
    # 保留的排序列映射示例：('10', 'time_spent')。
    ("11", "kbitem"),
)


DATATABLES_COLUMN_NUM_LOOKUP = {v: k for k, v in DATATABLES_ORDER_COLUMN_CHOICES}


# 只允许工单列表界面实际生成的筛选键，参见 staff.py 的 filter_in_params、filter_null_params 及 filters/date.html。客户端可控制 Base64 载荷中的 filtering/filtering_null，它们会传入 Q(**...)，必须在到达 ORM 前拒绝未知键。否则可跨越 assigned_to__password 等任意关联，用 recordsFiltered 的变化探测无关数据。
ALLOWED_FILTER_FIELDS = {
    "queue__id__in",
    "queue__id__isnull",
    "assigned_to__id__in",
    "assigned_to__id__isnull",
    "status__in",
    "status__isnull",
    "priority__in",
    "priority__isnull",
    "kbitem__in",
    "kbitem__isnull",
    "created__gte",
    "created__lte",
}


def _validate_filter_keys(filters):
    invalid = set(filters) - ALLOWED_FILTER_FIELDS
    if invalid:
        raise SuspiciousOperation(
            f"Disallowed filter field(s): {', '.join(sorted(invalid))}"
        )


def _validate_sorting(sorting):
    # 复用 get_datatables_context() 的排序列允许列表，使 timeline_ticket_list 等 __run__ 调用者不能按任意关联路径排序。
    if sorting not in DATATABLES_COLUMN_NUM_LOOKUP:
        raise SuspiciousOperation(f"Disallowed sort field: {sorting}")


def last_followup_subquery():
    """
    获取每张工单最近的 FollowUp 日期，以便在按 last_followup 排序前添加查询注解；该名称不是真实模型字段，参见 __run__。
    """
    return Subquery(
        FollowUp.objects.order_by()
        .annotate(
            last_followup=Window(
                expression=Max("date"),
                partition_by=[
                    F("ticket_id"),
                ],
                order_by="-date",
            )
        )
        .filter(ticket_id=OuterRef("id"))
        .values("last_followup")
        .distinct()
    )


def get_query_class():
    from django.conf import settings

    def _get_query_class():
        return __Query__

    return getattr(settings, "HELPDESK_QUERY_CLASS", _get_query_class)()


class __Query__:
    def __init__(self, huser, base64query=None, query_params=None):
        self.huser = huser
        self.params = query_params if query_params else query_from_base64(base64query)
        self.base64 = base64query if base64query else query_to_base64(query_params)
        self.result = None

    def get_search_filter_args(self):
        search = self.params.get("search_string", "")
        return get_search_filter_args(search)

    def __run__(self, queryset):
        """
        将字典形式的筛选参数应用于 Django 查询集，例如 MyModel.objects.all() 或 filter(user=request.user)。
        params 包含：filtering（ORM 筛选字典，如 {'user__id__in': [1, 3, 103], 'title__contains': 'foo'}）、search_string（自由文本）、sorting（排序列名）。
        """
        q_args = []
        value_filters = self.params.get("filtering", {})
        null_filters = self.params.get("filtering_null", {})
        _validate_filter_keys(value_filters)
        _validate_filter_keys(null_filters)
        if null_filters and value_filters:
            # 检查普通值筛选是否与 ISNULL 筛选针对同一字段，以构建 OR 条件。
            matched_null_keys = []
            for null_key in null_filters:
                field_path = null_key[:-8]  # 移除 __isnull 后缀。
                matched_key = None
                for val_key in value_filters:
                    if val_key.startswith(field_path):
                        matched_key = val_key
                        break
                if matched_key:
                    # 将匹配的筛选条件移入 Q 对象。
                    matched_null_keys.append(null_key)
                    # 构建“字段值属于选中项，或者字段为 NULL”的 OR 查询。
                    v = {}
                    v[val_key] = value_filters[val_key]
                    n = {}
                    n[null_key] = null_filters[null_key]
                    q_args.append(Q(**v) | Q(**n))
                    del value_filters[matched_key]
            # 移除已经匹配处理的空值筛选键。
            for null_key in matched_null_keys:
                del null_filters[null_key]
        # 除 get() 外也在此应用权限范围，避免自定义 HELPDESK_QUERY_CLASS 覆盖 get() 后丢失边界；子类仍可覆盖本方法，因此不是绝对保证。使用同一查询中的 Q 条件，而非连接队列列表。
        queryset = queryset.filter(self.huser.accessible_tickets_q())
        queryset = queryset.filter(
            *q_args,
            (Q(**value_filters) & Q(**null_filters)) & self.get_search_filter_args(),
        )
        sorting = self.params.get("sorting", None)
        if sorting:
            _validate_sorting(sorting)
            sortreverse = self.params.get("sortreverse", None)
            if sortreverse:
                sorting = f"-{sorting}"
            if sorting.lstrip("-") == "last_followup":
                # last_followup 是查询注解而非模型字段，必须先添加到查询集才能用于排序。
                queryset = queryset.annotate(last_followup=last_followup_subquery())
            queryset = queryset.order_by(sorting)
        # https://stackoverflow.com/questions/30487056/django-queryset-contains-duplicate-entries
        return queryset.distinct()

    def get(self):
        # __run__() 自身实施权限边界；此处配置 select_related()，
        # 这是列表视图所需的筛选，不是权限校验步骤。
        return self.__run__(Ticket.objects.select_related())

    def get_datatables_context(self, *, column_lookup=None, **kwargs):
        """
        接收视图传来的工单查询集，为 ticket_list.html 的 DataTables 提供数据。存在搜索字符串时筛选数据。draw、length 等是表格分页和展示元数据，结果传给 serializers.py 中的 DatatablesTicketSerializer。可传入字典覆盖默认排序列映射。
        """
        objects = self.get()
        draw = int(kwargs.get("draw", [0])[0])
        length = int(kwargs.get("length", [25])[0])
        start = int(kwargs.get("start", [0])[0])
        search_value = kwargs.get("search[value]", [""])[0]
        if column_lookup is None:
            column_lookup = DATATABLES_ORDER_COLUMN_CHOICES
            num_lookup = DATATABLES_COLUMN_NUM_LOOKUP
        else:
            num_lookup = {v: k for k, v in column_lookup}

        sorting = self.params.get("sorting", "created")
        default_order_col = num_lookup.get(sorting, "5")
        sortreverse = self.params.get("sortreverse", None)
        default_order = "desc" if sortreverse else "asc"

        order_column = kwargs.get("order[0][column]", [default_order_col])[0]
        order = kwargs.get("order[0][dir]", [default_order])[0]

        order_column = column_lookup[order_column]
        # Django ORM 使用前缀 - 表示降序。
        if order == "desc":
            order_column = "-" + order_column

        # 序列化器会访问 obj.last_followup，因此无论如何排序都必须添加此注解。按该字段排序时 __run__ 已添加，同表达式覆盖不影响正确性；增加少量子查询计划开销，以满足序列化要求。
        queryset = objects.annotate(last_followup=last_followup_subquery())

        total = queryset.count()

        if search_value:  # 当前未使用的代码。
            queryset = queryset.filter(get_search_filter_args(search_value))

        count = queryset.count()
        queryset = queryset.order_by(order_column)[start : start + length]
        return {
            "data": DatatablesTicketSerializer(queryset, many=True).data,
            "recordsFiltered": count,
            "recordsTotal": total,
            "draw": draw,
        }

    def get_timeline_context(self):
        events = []

        for ticket in self.get():
            for followup in ticket.followup_set.all():
                event = {
                    "start_date": self.mk_timeline_date(followup.date),
                    "text": {
                        "headline": ticket.title + " - " + followup.title,
                        "text": (
                            (
                                escape(followup.comment)
                                if followup.comment
                                else _("No text")
                            )
                            + '<br/> <a href="{}" class="btn" role="button">{}</a>'.format(
                                reverse(
                                    "helpdesk:view", kwargs={"ticket_id": ticket.pk}
                                ),
                                _("View ticket"),
                            )
                        ),
                    },
                    "group": _("Messages"),
                }
                events.append(event)

        return {
            "events": events,
        }

    def mk_timeline_date(self, date):
        return {
            "year": date.year,
            "month": date.month,
            "day": date.day,
            "hour": date.hour,
            "minute": date.minute,
            "second": date.second,
        }
