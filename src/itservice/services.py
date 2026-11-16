"""可复用的资料查询与设备选择范围，不向员工开放整个部门的工单。"""

from django.db.models import Q

from .models import Asset, EmployeeProfile


def department_for(user):
    if not user or not user.is_authenticated:
        return None
    return (
        EmployeeProfile.objects.filter(user=user)
        .values_list("department_id", flat=True)
        .first()
    )


def reportable_assets(user):
    if not user or not user.is_authenticated or not user.is_active:
        return Asset.objects.none()
    allowed = Q(usage_type=Asset.UsageType.PERSONAL, assigned_to=user)
    department_id = department_for(user)
    if department_id:
        allowed |= Q(
            usage_type=Asset.UsageType.SHARED,
            department_id=department_id,
            department__is_active=True,
        )
    return Asset.objects.exclude(status=Asset.Status.RETIRED).filter(allowed)


def set_ticket_origin(ticket, creator):
    """只在首次创建调用；调部门不能把历史工单快照一起改写。"""
    ticket.created_by = creator if creator and creator.is_authenticated else None
    ticket.requester_department_id = department_for(ticket.submitter)
