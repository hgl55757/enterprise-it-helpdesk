from typing import ClassVar

from django.contrib import admin

from .models import (
    Asset,
    Department,
    EmployeeProfile,
    SlaCycle,
    SlaPolicy,
    SlaReminder,
    TicketSLA,
)


class CompanyAdmin(admin.ModelAdmin):
    """业务资料和资产先由系统管理员维护，不凭 is_staff 自动授予权限。"""

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Department)
class DepartmentAdmin(CompanyAdmin):
    list_display = ("code", "name", "is_active")
    search_fields = ("code", "name")
    list_filter = ("is_active",)
    readonly_fields = ("created_at", "updated_at")


@admin.register(EmployeeProfile)
class EmployeeProfileAdmin(CompanyAdmin):
    list_display = ("user", "employee_no", "department", "phone")
    search_fields = ("user__username", "employee_no", "department__name")
    list_filter = ("department",)
    autocomplete_fields = ("user", "department")
    list_select_related = ("user", "department")


@admin.register(Asset)
class AssetAdmin(CompanyAdmin):
    list_display = (
        "asset_code",
        "name",
        "asset_type",
        "usage_type",
        "department",
        "assigned_to",
        "status",
    )
    search_fields = ("asset_code", "name", "serial_number", "assigned_to__username")
    list_filter = ("asset_type", "usage_type", "status", "department")
    autocomplete_fields = ("department", "assigned_to")
    list_select_related = ("department", "assigned_to")
    readonly_fields = ("created_at", "updated_at")
    fieldsets: ClassVar[tuple] = (
        (
            "设备信息",
            {
                "fields": (
                    "asset_code",
                    "name",
                    "asset_type",
                    "brand",
                    "model",
                    "serial_number",
                )
            },
        ),
        (
            "使用与归属",
            {"fields": ("department", "usage_type", "assigned_to", "status")},
        ),
        ("其他", {"fields": ("notes", "created_at", "updated_at")}),
    )

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return (*fields, "asset_code") if obj else fields


@admin.register(SlaPolicy)
class SlaPolicyAdmin(CompanyAdmin):
    list_display = ("priority", "response_minutes", "resolution_minutes", "updated_at")
    readonly_fields = ("updated_at",)


class SlaHistoryAdmin(CompanyAdmin):
    """时限历史由业务动作生成，后台只能查看，不做人工增删改。"""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)


@admin.register(TicketSLA)
class TicketSLAAdmin(SlaHistoryAdmin):
    list_display = (
        "ticket",
        "priority",
        "response_due_at",
        "first_response_at",
        "response_breached_at",
        "response_applicable",
    )
    list_filter = ("response_applicable", "priority")
    search_fields = ("ticket__title",)
    list_select_related = ("ticket",)


@admin.register(SlaCycle)
class SlaCycleAdmin(SlaHistoryAdmin):
    list_display = (
        "ticket_sla",
        "number",
        "priority",
        "resolution_due_at",
        "completed_at",
        "completion_kind",
        "resolution_breached_at",
    )
    list_filter = ("completion_kind", "priority")
    search_fields = ("ticket_sla__ticket__title",)
    list_select_related = ("ticket_sla__ticket",)


@admin.register(SlaReminder)
class SlaReminderAdmin(SlaHistoryAdmin):
    list_display = (
        "ticket_sla",
        "kind",
        "cycle",
        "status",
        "attempts",
        "next_attempt_at",
        "sent_at",
    )
    list_filter = ("status", "kind")
    list_select_related = ("ticket_sla__ticket", "cycle")
    actions = ("retry_failed", "mark_interrupted")

    @admin.action(description="重新排队失败提醒（保留累计次数）", permissions=("view",))
    def retry_failed(self, request, queryset):
        from django.utils import timezone

        rows = queryset.filter(status=SlaReminder.Status.FAILED)
        for item in rows:
            self.log_change(request, item, "人工重新排队失败提醒")
        count = rows.update(
            status=SlaReminder.Status.PENDING, next_attempt_at=timezone.now()
        )
        self.message_user(request, f"已重新排队{count}条失败提醒。")

    @admin.action(description="发送中断：核对投递结果后标为失败", permissions=("view",))
    def mark_interrupted(self, request, queryset):
        rows = queryset.filter(status=SlaReminder.Status.SENDING)
        for item in rows:
            self.log_change(request, item, "人工确认发送中断，标记待核对失败")
        count = rows.update(
            status=SlaReminder.Status.FAILED,
            next_attempt_at=None,
            last_error="发送中断，结果未知；核对是否已投递后才可人工重试。",
        )
        self.message_user(request, f"已标记{count}条中断提醒；不会自动重试。")
