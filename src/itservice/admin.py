from typing import ClassVar

from django.contrib import admin

from .models import Asset, Department, EmployeeProfile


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
