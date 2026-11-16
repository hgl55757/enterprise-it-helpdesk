from typing import ClassVar

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from rest_framework import viewsets
from rest_framework.mixins import CreateModelMixin
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import (
    DjangoModelPermissions,
    IsAdminUser,
    IsAuthenticated,
)
from rest_framework.viewsets import GenericViewSet

from helpdesk import settings as helpdesk_settings
from helpdesk.models import FollowUp, FollowUpAttachment, Queue, Ticket
from helpdesk.serializers import (
    FollowUpAttachmentSerializer,
    FollowUpSerializer,
    PublicTicketListingSerializer,
    TicketSerializer,
    UserSerializer,
)
from helpdesk.user import HelpdeskUser


def restrict_relation(serializer, field_name, queryset):
    """
    收紧可写关联字段的查询集，防止引用无权访问的对象。读取和更新已由 get_queryset() 限制，但创建时客户端仍可能指定其他队列工单或处理记录的主键，必须限制序列化器关联。字段缺失或不再是关联时抛出异常，避免重命名后静默丢失权限检查。
    """
    target = getattr(serializer, "child", serializer)
    field = target.fields.get(field_name)
    if field is None:
        raise ImproperlyConfigured(
            f"{type(target).__name__} has no field {field_name!r} to restrict."
        )
    if not hasattr(field, "queryset"):
        raise ImproperlyConfigured(
            f"{type(target).__name__}.{field_name} is not a relation, "
            "so it cannot be restricted to a queryset."
        )
    field.queryset = queryset


class ConservativePagination(PageNumberPagination):
    page_size = 25
    page_size_query_param = "page_size"


class UserTicketViewSet(viewsets.ReadOnlyModelViewSet):
    """
    返回当前用户提交的所有工单，默认分页。
    """

    serializer_class = PublicTicketListingSerializer
    pagination_class = ConservativePagination
    permission_classes: ClassVar[list] = [IsAuthenticated]

    def get_queryset(self):
        # 本人数据按稳定的账号外键查询，不根据邮箱认领历史或他人工单。
        tickets = Ticket.objects.filter(submitter=self.request.user).order_by(
            "-created", "-pk"
        )
        for ticket in tickets:
            ticket.set_custom_field_values()
        return tickets


class TicketViewSet(viewsets.ModelViewSet):
    """
    提供工单标准操作的视图集。可用 status 查询参数按状态筛选，例如 /api/tickets/?status=Open,Resolved 返回待处理或已解决工单。
    """

    queryset = Ticket.objects.all()
    serializer_class = TicketSerializer
    pagination_class = ConservativePagination
    permission_classes: ClassVar[list] = [IsAdminUser]

    def get_queryset(self):
        tickets = HelpdeskUser(self.request.user).accessible_tickets()

        # 按状态筛选。
        status = self.request.query_params.get("status", None)
        if status:
            statuses = status.split(",") if status else []
            status_choices = helpdesk_settings.TICKET_STATUS_CHOICES
            number_statuses = []
            for status in statuses:
                for choice in status_choices:
                    if str(choice[0]) == status:
                        number_statuses.append(choice[0])
            if number_statuses:
                tickets = tickets.filter(status__in=number_statuses)

        for ticket in tickets:
            ticket.set_custom_field_values()
        return tickets

    def get_object(self):
        ticket = super().get_object()
        ticket.set_custom_field_values()
        return ticket

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        # 新建沿用公开提交选择；已有工单转队列另由统一动作验证实际访问权。
        huser = HelpdeskUser(self.request.user)
        queues = huser.get_queues()
        if isinstance(serializer.instance, Ticket):
            # 本人分派带来的单张工单访问权允许保留其现有队列，不授予转入其他队列资格。
            ids = [queue.pk for queue in huser.accessible_queues()]
            ids.append(serializer.instance.queue_id)
            queues = Queue.objects.filter(pk__in=ids)
        restrict_relation(serializer, "queue", queues)
        # merged_to 指向另一张工单，也可能跨越权限边界；若不限制，用户可将自己的工单关联到无权访问的工单，确认其存在并写入引用。
        restrict_relation(
            serializer,
            "merged_to",
            HelpdeskUser(self.request.user).accessible_tickets(),
        )
        return serializer


class FollowUpViewSet(viewsets.ModelViewSet):
    queryset = FollowUp.objects.all()
    serializer_class = FollowUpSerializer
    pagination_class = ConservativePagination
    permission_classes: ClassVar[list] = [IsAdminUser]

    def get_queryset(self):
        return FollowUp.objects.filter(
            ticket__in=HelpdeskUser(self.request.user).accessible_tickets()
        )

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        restrict_relation(
            serializer, "ticket", HelpdeskUser(self.request.user).accessible_tickets()
        )
        return serializer

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class FollowUpAttachmentViewSet(viewsets.ModelViewSet):
    queryset = FollowUpAttachment.objects.all()
    serializer_class = FollowUpAttachmentSerializer
    pagination_class = ConservativePagination
    permission_classes: ClassVar[list] = [IsAdminUser]

    def accessible_followups(self):
        return FollowUp.objects.filter(
            ticket__in=HelpdeskUser(self.request.user).accessible_tickets()
        )

    def get_queryset(self):
        return FollowUpAttachment.objects.filter(
            followup__in=self.accessible_followups()
        )

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        restrict_relation(serializer, "followup", self.accessible_followups())
        return serializer


class CreateUserView(CreateModelMixin, GenericViewSet):
    """
    创建用户账号。IsAdminUser 仅检查 is_staff，不代表具有创建账号权限，单独使用会比后台用户创建页面更宽松。DjangoModelPermissions 根据查询集模型检查新增权限，兼容自定义 AUTH_USER_MODEL。两项均需保留，避免仅持模型权限的非工作人员也能创建账号。
    """

    queryset = get_user_model().objects.all()
    serializer_class = UserSerializer
    permission_classes: ClassVar[list] = [IsAdminUser, DjangoModelPermissions]
