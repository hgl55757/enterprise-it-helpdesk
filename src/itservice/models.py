"""企业业务资料独立于支持队列、账号凭据及上游界面偏好。"""

from typing import ClassVar

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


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
