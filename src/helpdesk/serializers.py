from copy import copy

from django.contrib.auth import get_user_model, password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import APIException, ValidationError

from itservice.services import reportable_assets

from .forms import TicketForm
from .lib import format_time_spent, validate_ticket_owner
from .models import CustomField, FollowUp, FollowUpAttachment, Ticket
from .update_ticket import update_ticket
from .user import HelpdeskUser
from .workflow import (
    WorkflowConflict,
    validate_owner_change,
    validate_queue_change,
    validate_resolution_details,
    validate_status_change,
)


class DatatablesTicketSerializer(serializers.ModelSerializer):
    """
    Ticket 模型序列化器，返回 ticket_list.html 数据表所需的格式，由 staff.datatables_ticket_list 调用。
    """

    ticket = serializers.SerializerMethodField()
    assigned_to = serializers.SerializerMethodField()
    submitter = serializers.SerializerMethodField()
    last_followup = serializers.SerializerMethodField()
    created = serializers.DateTimeField(format="iso-8601", read_only=True)
    due_date = serializers.DateTimeField(format="iso-8601", read_only=True)
    status = serializers.SerializerMethodField()
    status_badge_class = serializers.SerializerMethodField()
    row_class = serializers.SerializerMethodField()
    priority_badge_class = serializers.SerializerMethodField()
    time_spent = serializers.SerializerMethodField()
    queue = serializers.SerializerMethodField()
    kbitem = serializers.SerializerMethodField()

    class Meta:
        model = Ticket
        # fields = '__all__'
        fields = (
            "ticket",
            "id",
            "priority",
            "priority_badge_class",
            "title",
            "queue",
            "status",
            "status_badge_class",
            "created",
            "due_date",
            "assigned_to",
            "submitter",
            "last_followup",
            "row_class",
            "time_spent",
            "kbitem",
        )

    def get_queue(self, obj):
        return {"title": obj.queue.title, "id": obj.queue.id}

    def get_ticket(self, obj):
        return str(obj.id) + " " + obj.ticket

    def get_status(self, obj):
        return obj.get_status

    def get_status_badge_class(self, obj):
        return obj.get_status_badge_class

    def get_priority_badge_class(self, obj):
        return obj.get_priority_badge_class

    def get_assigned_to(self, obj):
        if obj.assigned_to:
            return obj.assigned_to.get_username()
        return "None"

    def get_submitter(self, obj):
        return obj.submitter_email

    def get_time_spent(self, obj):
        return format_time_spent(obj.time_spent)

    def get_row_class(self, obj):
        return obj.get_priority_css_class

    def get_kbitem(self, obj):
        return obj.kbitem.title if obj.kbitem else ""

    def get_last_followup(self, obj):
        return obj.last_followup


class FollowUpAttachmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = FollowUpAttachment
        fields = ("id", "followup", "file", "filename", "mime_type", "size")


class FollowUpSerializer(serializers.ModelSerializer):
    followupattachment_set = FollowUpAttachmentSerializer(many=True, read_only=True)
    attachments = serializers.ListField(
        child=serializers.FileField(), write_only=True, required=False
    )
    date = serializers.DateTimeField(read_only=True)

    class Meta:
        model = FollowUp
        fields = (
            "id",
            "ticket",
            "user",
            "title",
            "comment",
            "public",
            "new_status",
            "time_spent",
            "attachments",
            "followupattachment_set",
            "date",
            "message_id",
            "email_recipients",
        )
        read_only_fields = ("email_recipients",)

    def get_fields(self):
        fields = super().get_fields()
        if self.instance is not None:
            for name in (
                "new_status",
                "user",
                "date",
                "message_id",
                "email_recipients",
            ):
                fields[name].read_only = True
        return fields

    def create(self, validated_data):
        if validated_data["user"]:
            user = validated_data["user"]
        else:
            user = self.context["request"].user
        try:
            return update_ticket(
                user=user,
                ticket=validated_data["ticket"],
                title=validated_data.get("title", None),
                comment=validated_data.get("comment", ""),
                files=validated_data.get("attachments", None),
                public=validated_data.get("public", False),
                new_status=validated_data.get("new_status", None),
                time_spent=validated_data.get("time_spent", None),
            )
        except DjangoValidationError as error:
            raise ValidationError(error.messages) from error


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)

    class Meta:
        model = get_user_model()
        fields = ("first_name", "last_name", "username", "email", "password")

    def validate(self, attrs):
        """
        对新密码应用项目的 AUTH_PASSWORD_VALIDATORS。set_password() 只进行哈希，不负责强度校验；缺少此步骤会让 API 成为绕过校验的入口。使用其他提交字段构造未保存用户供验证器比较，使 UserAttributeSimilarityValidator 等能够读取用户名和邮箱。
        """
        attrs = super().validate(attrs)
        password = attrs.get("password")
        if password is not None:
            user = get_user_model()(
                **{name: value for name, value in attrs.items() if name != "password"}
            )
            try:
                password_validation.validate_password(password, user)
            except DjangoValidationError as error:
                raise ValidationError({"password": error.messages}) from error
        return attrs

    def create(self, validated_data):
        """
        创建账号前先对密码进行哈希。默认 ModelSerializer.create() 将含明文密码的 validated_data 直接写入数据库，即使之后 set_password() 覆盖，明文仍可能留在预写日志、二进制日志、副本及查询日志中。先取出密码并哈希，再仅保存一次，避免明文入库。
        """
        password = validated_data.pop("password")
        user = self.Meta.model(**validated_data)
        user.is_active = True
        user.set_password(password)
        user.save()
        return user


class BaseTicketSerializer(serializers.ModelSerializer):
    # 各自定义字段以 custom_<name> 加入序列化器。输出面向非工作人员时将此标志设为 False，排除 staff_only 字段。
    include_staff_only_custom_fields = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 添加自定义字段。
        custom_fields = CustomField.objects.all()
        if not self.include_staff_only_custom_fields:
            custom_fields = custom_fields.filter(staff_only=False)
        for field in custom_fields:
            self.fields[f"custom_{field.name}"] = field.build_api_field()


class PublicTicketListingSerializer(BaseTicketSerializer):
    """
    公开 API 工单列表使用的序列化器，不要在此暴露私有字段。
    """

    include_staff_only_custom_fields = False

    ticket = serializers.SerializerMethodField()
    submitter = serializers.SerializerMethodField()
    created = serializers.DateTimeField(format="iso-8601", read_only=True)
    due_date = serializers.DateTimeField(format="iso-8601", read_only=True)
    status = serializers.SerializerMethodField()
    queue = serializers.SerializerMethodField()
    kbitem = serializers.SerializerMethodField()
    secret_key = serializers.CharField(read_only=True)

    class Meta:
        model = Ticket
        # fields = '__all__'
        fields = (
            "ticket",
            "id",
            "title",
            "queue",
            "status",
            "created",
            "due_date",
            "submitter",
            "kbitem",
            "secret_key",
        )

    def get_queue(self, obj):
        return {"title": obj.queue.title, "id": obj.queue.id}

    def get_ticket(self, obj):
        return str(obj.id) + " " + obj.ticket

    def get_status(self, obj):
        return obj.get_status

    def get_submitter(self, obj):
        return obj.submitter_email

    def get_kbitem(self, obj):
        return obj.kbitem.title if obj.kbitem else ""


class TicketAPIConflict(APIException):
    status_code = 409
    default_detail = "工单已改变，请刷新后再操作。"


class TicketSerializer(BaseTicketSerializer):
    queue_change_reason = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )
    hold_reason = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )

    handoff_reason = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )
    expected_owner = serializers.IntegerField(
        required=False, min_value=0, write_only=True
    )

    requester = serializers.PrimaryKeyRelatedField(
        queryset=get_user_model().objects.filter(is_active=True),
        required=False,
        allow_null=True,
        write_only=True,
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance:
            if "requester" in attrs or (
                "asset" in attrs and attrs["asset"] != self.instance.asset
            ):
                raise ValidationError(
                    "本接口暂不支持更换已有工单的请求人或设备，请使用受控纠错流程。"
                )
        elif attrs.get("asset"):
            requester = attrs.get("requester") or self.context["request"].user
            if not reportable_assets(requester).filter(pk=attrs["asset"].pk).exists():
                raise ValidationError({"asset": "该设备不在实际请求人可报修范围内。"})
        if self.instance:
            try:
                validate_status_change(
                    self.instance, attrs.get("status", self.instance.status)
                )
                from .ticket_hold import validate_hold_change

                prospective = copy(self.instance)
                prospective.status = attrs.get("status", self.instance.status)
                if "on_hold" in attrs:
                    validate_hold_change(
                        prospective, attrs["on_hold"], attrs.get("hold_reason", "")
                    )
                validate_queue_change(
                    self.instance,
                    self.context["request"].user,
                    attrs.get("queue", self.instance.queue).pk,
                    attrs.get("queue_change_reason", ""),
                )
                validate_resolution_details(
                    self.instance,
                    attrs.get("status", self.instance.status),
                    attrs.get("resolution", ""),
                )
                owner = attrs.get("assigned_to", self.instance.assigned_to)
                validate_owner_change(
                    self.instance,
                    self.context["request"].user,
                    owner.pk if owner else 0,
                    attrs.get("handoff_reason", ""),
                    attrs.get("expected_owner"),
                )
            except WorkflowConflict as error:
                raise TicketAPIConflict(error.messages) from error
            except DjangoValidationError as error:
                raise ValidationError(error.messages) from error
        return attrs

    def validate_assigned_to(self, value):
        try:
            return validate_ticket_owner(value)
        except DjangoValidationError as error:
            raise ValidationError(error.messages) from error

    followup_set = FollowUpSerializer(many=True, read_only=True)
    attachment = serializers.FileField(write_only=True, required=False)

    class Meta:
        model = Ticket
        fields = (
            "id",
            "queue",
            "title",
            "description",
            "resolution",
            "submitter_email",
            "assigned_to",
            "status",
            "on_hold",
            "priority",
            "due_date",
            "merged_to",
            "attachment",
            "followup_set",
            "requester",
            "asset",
            "created_by",
            "requester_department",
            "queue_change_reason",
            "hold_reason",
            "handoff_reason",
            "expected_owner",
        )
        read_only_fields = ("created_by", "requester_department")

    def create(self, validated_data):
        """
        使用 TicketForm 校验并创建工单。
        """
        queues = HelpdeskUser(self.context["request"].user).get_queues()
        queue_choices = [(q.id, q.title) for q in queues]
        data = validated_data.copy()
        data["body"] = data["description"]
        # TicketForm 的外键参数需要 ID，而不是模型实例。
        data["queue"] = data["queue"].id
        if data.get("requester"):
            data["requester"] = data["requester"].pk
        if data.get("asset"):
            data["asset"] = data["asset"].pk
        if data.get("assigned_to"):
            data["assigned_to"] = data["assigned_to"].id
        if data.get("merged_to"):
            data["merged_to"] = data["merged_to"].id

        files = {"attachment": data.pop("attachment", None)}

        ticket_form = TicketForm(
            data=data,
            files=files,
            queue_choices=queue_choices,
            actor=self.context["request"].user,
            business_create=True,
        )
        if ticket_form.is_valid():
            ticket = ticket_form.save(user=self.context["request"].user)
            ticket.set_custom_field_values()
            return ticket

        raise ValidationError(ticket_form.errors)

    @transaction.atomic
    def update(self, instance, validated_data):
        reason = validated_data.pop("handoff_reason", "")
        queue_reason = validated_data.pop("queue_change_reason", "")
        hold_reason = validated_data.pop("hold_reason", "")
        expected_owner = validated_data.pop("expected_owner", None)
        ticket = Ticket.objects.select_for_update().get(pk=instance.pk)
        if not HelpdeskUser(self.context["request"].user).can_access_ticket(ticket):
            from django.core.exceptions import PermissionDenied

            raise PermissionDenied
        target_queue = validated_data.get("queue", ticket.queue)
        if "queue" in validated_data and ticket.queue_id != instance.queue_id:
            raise TicketAPIConflict()
        target = validated_data.get("status", ticket.status)
        owner = validated_data.get("assigned_to", ticket.assigned_to)
        owner_id = owner.pk if owner else 0
        if (
            "assigned_to" in validated_data
            and ticket.assigned_to_id != instance.assigned_to_id
        ):
            raise TicketAPIConflict()
        try:
            validate_status_change(ticket, target)
            validate_owner_change(
                ticket, self.context["request"].user, owner_id, reason, expected_owner
            )
            validate_queue_change(
                ticket, self.context["request"].user, target_queue.pk, queue_reason
            )
            if (
                target != ticket.status
                or owner_id != (ticket.assigned_to_id or 0)
                or target_queue.pk != ticket.queue_id
            ):
                update_ticket(
                    self.context["request"].user,
                    ticket,
                    new_status=target,
                    owner=owner_id,
                    comment=validated_data.get("resolution") or "",
                    public=False,
                    handoff_reason=reason,
                    expected_owner=expected_owner,
                    queue=target_queue.pk,
                    queue_change_reason=queue_reason,
                )
                validated_data.pop("status", None)
                validated_data.pop("assigned_to", None)
                validated_data.pop("queue", None)
            if "on_hold" in validated_data:
                from .ticket_hold import set_ticket_hold

                ticket = set_ticket_hold(
                    ticket,
                    self.context["request"].user,
                    validated_data.pop("on_hold"),
                    reason=hold_reason,
                )
        except WorkflowConflict as error:
            raise TicketAPIConflict(error.messages) from error
        except DjangoValidationError as error:
            raise ValidationError(error.messages) from error
        ticket = super().update(ticket, validated_data)
        ticket.save_custom_field_values(validated_data)
        return ticket
