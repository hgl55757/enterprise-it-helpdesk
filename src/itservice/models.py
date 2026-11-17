"""企业业务资料独立于支持队列、账号凭据及上游界面偏好。"""

from typing import ClassVar

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


class ValidatedModel(models.Model):
    """业务保存主动校验；唯一性与关键关系另由数据库约束兜底。"""

    class Meta:
        abstract = True

    def normalize(self):
        pass

    def clean_fields(self, exclude=None):
        self.normalize()
        super().clean_fields(exclude=exclude)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class Department(ValidatedModel):
    code = models.CharField("部门代码", max_length=32, unique=True)
    name = models.CharField("部门名称", max_length=100)
    is_active = models.BooleanField("启用", default=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "业务部门"
        verbose_name_plural = "业务部门"
        ordering = ("code",)

    def normalize(self):
        self.code = (self.code or "").strip().upper()
        self.name = (self.name or "").strip()

    def __str__(self):
        return f"{self.code} · {self.name}"


class EmployeeProfile(ValidatedModel):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name="账号",
        on_delete=models.CASCADE,
        related_name="employee_profile",
    )
    department = models.ForeignKey(
        Department,
        verbose_name="当前部门",
        on_delete=models.PROTECT,
        related_name="employees",
        null=True,
        blank=True,
    )
    employee_no = models.CharField(
        "工号", max_length=32, unique=True, null=True, blank=True
    )
    phone = models.CharField("联系电话", max_length=32, blank=True)

    class Meta:
        verbose_name = "员工资料"
        verbose_name_plural = "员工资料"
        ordering = ("user_id",)

    def normalize(self):
        self.employee_no = (self.employee_no or "").strip().upper() or None
        self.phone = (self.phone or "").strip()

    def clean(self):
        super().clean()
        # 停用部门保留原有资料，但不能再新增成员或迁入。
        if (
            self.department_id
            and Department.objects.filter(
                pk=self.department_id, is_active=False
            ).exists()
        ):
            old = (
                type(self)
                .objects.filter(pk=self.pk)
                .values_list("department_id", flat=True)
                .first()
            )
            if self._state.adding or old != self.department_id:
                raise ValidationError({"department": "不能将员工归入已停用部门。"})

    def __str__(self):
        return self.user.get_username()


class Asset(ValidatedModel):
    class AssetType(models.TextChoices):
        COMPUTER = "computer", "电脑"
        PRINTER = "printer", "打印机"
        NETWORK = "network", "网络设备"
        OTHER = "other", "其他"

    class UsageType(models.TextChoices):
        PERSONAL = "personal", "个人领用"
        SHARED = "shared", "部门公用"

    class Status(models.TextChoices):
        IN_USE = "in_use", "在用"
        SPARE = "spare", "闲置"
        IN_REPAIR = "in_repair", "维修"
        RETIRED = "retired", "报废"

    asset_code = models.CharField("资产编号", max_length=64, unique=True)
    name = models.CharField("设备名称", max_length=100)
    asset_type = models.CharField(
        "设备类型", max_length=16, choices=AssetType.choices, default=AssetType.COMPUTER
    )
    brand = models.CharField("品牌", max_length=100, blank=True)
    model = models.CharField("型号", max_length=100, blank=True)
    serial_number = models.CharField("序列号", max_length=100, blank=True)
    department = models.ForeignKey(
        Department,
        verbose_name="管理部门",
        on_delete=models.PROTECT,
        related_name="assets",
    )
    usage_type = models.CharField(
        "使用方式", max_length=16, choices=UsageType.choices, default=UsageType.PERSONAL
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="当前领用人",
        on_delete=models.SET_NULL,
        related_name="assigned_assets",
        null=True,
        blank=True,
    )
    status = models.CharField(
        "设备状态", max_length=16, choices=Status.choices, default=Status.SPARE
    )
    notes = models.TextField("管理备注", blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "设备档案"
        verbose_name_plural = "设备档案"
        ordering = ("asset_code",)
        constraints: ClassVar[list] = [
            models.CheckConstraint(
                condition=~Q(usage_type="shared") | Q(assigned_to__isnull=True),
                name="itservice_shared_asset_no_user",
            ),
        ]

    def normalize(self):
        self.asset_code = (self.asset_code or "").strip().upper()
        self.name = (self.name or "").strip()
        self.serial_number = (self.serial_number or "").strip()

    def clean(self):
        super().clean()
        errors = {}
        old = (
            type(self)
            .objects.filter(pk=self.pk)
            .values("asset_code", "department_id")
            .first()
        )
        if old and old["asset_code"] != self.asset_code:
            errors["asset_code"] = "资产编号创建后不可更改，请保留原编号以便追溯。"
        if (
            self.department_id
            and Department.objects.filter(
                pk=self.department_id, is_active=False
            ).exists()
            and (not old or old["department_id"] != self.department_id)
        ):
            errors["department"] = "不能将设备归入已停用部门。"
        if self.usage_type == self.UsageType.SHARED and self.assigned_to_id:
            errors["assigned_to"] = "部门公用设备不能同时指定个人领用人。"
        if (
            self.usage_type == self.UsageType.PERSONAL
            and self.status == self.Status.IN_USE
            and not self._meta.get_field("assigned_to")
            .remote_field.model._default_manager.filter(
                pk=self.assigned_to_id, is_active=True
            )
            .exists()
        ):
            errors["assigned_to"] = "个人在用设备必须指定启用的领用账号。"
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.asset_code} · {self.name}"


class SlaPolicy(ValidatedModel):
    """仅影响未来新工单/新解决轮次，已经保存的时限快照不回写。"""

    priority = models.PositiveSmallIntegerField(
        "优先级", unique=True, choices=[(i, str(i)) for i in range(1, 6)]
    )
    response_minutes = models.PositiveIntegerField(
        "首次响应时限（分钟）",
        validators=[MinValueValidator(1), MaxValueValidator(5256000)],
    )
    resolution_minutes = models.PositiveIntegerField(
        "解决时限（分钟）",
        validators=[MinValueValidator(1), MaxValueValidator(5256000)],
    )
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "SLA时限政策"
        verbose_name_plural = "SLA时限政策"
        ordering = ("priority",)
        constraints: ClassVar[list] = [
            models.CheckConstraint(
                condition=Q(priority__gte=1, priority__lte=5),
                name="itservice_sla_policy_priority",
            ),
            models.CheckConstraint(
                condition=Q(response_minutes__gte=1, response_minutes__lte=5256000),
                name="itservice_sla_response_positive",
            ),
            models.CheckConstraint(
                condition=Q(resolution_minutes__gte=1, resolution_minutes__lte=5256000),
                name="itservice_sla_resolution_positive",
            ),
        ]

    def __str__(self):
        return f"优先级 {self.priority}：首响{self.response_minutes}分钟 / 解决{self.resolution_minutes}分钟"


class TicketSLA(models.Model):
    """工单首次响应事实及状态观察点；不从历史评论猜测过去响应。"""

    ticket = models.OneToOneField(
        "helpdesk.Ticket",
        on_delete=models.CASCADE,
        related_name="sla",
        verbose_name="工单",
    )
    started_at = models.DateTimeField("SLA开始时间")
    priority = models.PositiveSmallIntegerField("首次响应采用的优先级")
    response_minutes = models.PositiveIntegerField(
        "首次响应时限快照（分钟）", null=True, blank=True
    )
    response_applicable = models.BooleanField("首次响应适用", default=True)
    response_due_at = models.DateTimeField(
        "首次响应截止", null=True, blank=True, db_index=True
    )
    first_response_at = models.DateTimeField("首次人工公开响应", null=True, blank=True)
    first_response_followup = models.ForeignKey(
        "helpdesk.FollowUp",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="first_response_slas",
        verbose_name="首次响应来源",
    )
    response_breached_at = models.DateTimeField(
        "首次响应违约边界", null=True, blank=True
    )
    response_wait_ended_at = models.DateTimeField(
        "首次响应等待结束", null=True, blank=True
    )
    observed_status = models.PositiveSmallIntegerField("最近观察的工单状态")

    class Meta:
        verbose_name = "工单SLA"
        verbose_name_plural = "工单SLA"
        ordering = ("ticket_id",)

    def __str__(self):
        return f"工单 #{self.ticket_id} SLA"


class SlaCycle(models.Model):
    """每次真实重开产生新轮次；已结束轮次不因重开而覆盖。"""

    class CompletionKind(models.TextChoices):
        RESOLVED = "resolved", "已解决"
        CLOSED = "closed", "直接关闭"
        DUPLICATE = "duplicate", "重复工单"

    ticket_sla = models.ForeignKey(
        TicketSLA,
        on_delete=models.CASCADE,
        related_name="cycles",
        verbose_name="工单SLA",
    )
    number = models.PositiveIntegerField("解决轮次")
    started_at = models.DateTimeField("本轮开始")
    priority = models.PositiveSmallIntegerField("本轮采用的优先级")
    resolution_minutes = models.PositiveIntegerField("本轮解决时限快照（分钟）")
    resolution_due_at = models.DateTimeField("本轮解决截止", db_index=True)
    completed_at = models.DateTimeField("本轮完成", null=True, blank=True)
    completion_kind = models.CharField(
        "完成方式", max_length=16, choices=CompletionKind.choices, blank=True
    )
    resolution_breached_at = models.DateTimeField(
        "本轮解决违约边界", null=True, blank=True
    )

    class Meta:
        verbose_name = "SLA解决轮次"
        verbose_name_plural = "SLA解决轮次"
        ordering = ("ticket_sla_id", "number")
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=("ticket_sla", "number"), name="itservice_sla_unique_cycle"
            ),
            models.UniqueConstraint(
                fields=("ticket_sla",),
                condition=Q(completed_at__isnull=True),
                name="itservice_sla_one_active_cycle",
            ),
            models.CheckConstraint(
                condition=Q(number__gte=1), name="itservice_sla_cycle_positive"
            ),
            models.CheckConstraint(
                condition=Q(resolution_minutes__gte=1),
                name="itservice_sla_cycle_minutes_positive",
            ),
        ]

    def __str__(self):
        return f"工单 #{self.ticket_sla.ticket_id} 第{self.number}轮"


class SlaReminder(models.Model):
    """持久提醒队列：首响每票一次，解决每轮一次；投递尝试单独留痕。"""

    class Kind(models.TextChoices):
        RESPONSE = "response", "首次响应超时"
        RESOLUTION = "resolution", "本轮解决超时"

    class Status(models.TextChoices):
        PENDING = "pending", "待发送"
        SENDING = "sending", "发送中（中断后需核对）"
        SENT = "sent", "已交给邮件后端"
        FAILED = "failed", "发送失败"
        SKIPPED = "skipped", "已失效跳过"

    ticket_sla = models.ForeignKey(
        TicketSLA,
        on_delete=models.CASCADE,
        related_name="reminders",
        verbose_name="工单SLA",
    )
    cycle = models.ForeignKey(
        SlaCycle,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="reminders",
        verbose_name="解决轮次",
    )
    kind = models.CharField("提醒类型", max_length=16, choices=Kind.choices)
    due_at = models.DateTimeField("原始截止")
    created_at = models.DateTimeField("提醒生成时间", auto_now_add=True)
    status = models.CharField(
        "投递状态",
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    attempts = models.PositiveIntegerField("累计尝试次数", default=0)
    next_attempt_at = models.DateTimeField(
        "下次尝试", default=timezone.now, null=True, blank=True, db_index=True
    )
    claimed_at = models.DateTimeField("本次领取时间", null=True, blank=True)
    sent_at = models.DateTimeField("后端接受时间", null=True, blank=True)
    recipients = models.JSONField("本次收件人快照", default=list, blank=True)
    last_error = models.CharField("最近错误摘要", max_length=500, blank=True)

    class Meta:
        verbose_name = "SLA提醒"
        verbose_name_plural = "SLA提醒"
        ordering = ("created_at", "pk")
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=("ticket_sla", "kind"),
                condition=Q(kind="response"),
                name="itservice_sla_response_notice",
            ),
            models.UniqueConstraint(
                fields=("cycle", "kind"),
                condition=Q(kind="resolution"),
                name="itservice_sla_cycle_notice",
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind="response", cycle__isnull=True)
                    | Q(kind="resolution", cycle__isnull=False)
                ),
                name="itservice_sla_notice_kind",
            ),
        ]

    def __str__(self):
        return f"工单 #{self.ticket_sla.ticket_id} · {self.get_kind_display()}"
