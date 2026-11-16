"""跨页面和 API 复用的基本动作校验，保留上游可配置状态流转。"""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _


class WorkflowConflict(ValidationError):
    """页面保存的旧状态/处理人已改变，提示刷新而不是覆盖。"""


def validate_status_change(ticket, target):
    try:
        target = int(target)
    except (TypeError, ValueError):
        raise ValidationError(_("Invalid ticket status.")) from None
    if target not in {value for value, _label in ticket.STATUS_CHOICES}:
        raise ValidationError(_("Invalid ticket status."))
    # 同状态评论不应因为后来增加依赖而被拦截。
    if (
        target != ticket.status
        and target in (ticket.RESOLVED_STATUS, ticket.CLOSED_STATUS)
        and not ticket.can_be_resolved
    ):
        raise ValidationError(
            _("Resolve the dependent tickets before resolving or closing this ticket.")
        )
    return target


def validate_resolution_details(ticket, target, comment):
    """本次实际转入已解决时须有处理说明；不强制将私有说明公开。"""
    if (
        target == ticket.RESOLVED_STATUS
        and target != ticket.status
        and (not isinstance(comment, str) or not comment.strip())
    ):
        raise ValidationError("标记已解决时，请填写本次处理说明；私有说明仍保持私有。")


def validate_owner_change(ticket, actor, owner, reason="", expected_owner=None):
    if owner in (-1, None) or owner == (ticket.assigned_to_id or 0):
        return
    if expected_owner is not None:
        try:
            expected = int(expected_owner)
        except (TypeError, ValueError):
            raise ValidationError(
                _("Refresh the ticket and confirm its current handler.")
            ) from None
        if expected != (ticket.assigned_to_id or 0):
            raise WorkflowConflict(
                _("The handler has changed. Refresh the ticket before assigning it.")
            )
    if ticket.assigned_to_id and actor and owner == actor.pk:
        if expected_owner is None:
            raise ValidationError(
                _("Refresh the ticket and confirm its current handler.")
            )
        if not (reason or "").strip():
            raise ValidationError(
                _("Enter a handoff reason before taking over another handler's ticket.")
            )


def validate_queue_change(ticket, actor, target, reason=""):
    """公开提交资格只允许新建，转移已有工单须实际队列访问资格。"""
    from .models import Queue
    from .user import HelpdeskUser

    try:
        target_id = int(target)
    except (TypeError, ValueError):
        raise ValidationError("请选择有效的目标队列。") from None
    if target_id in (-1, ticket.queue_id):
        return ticket.queue_id
    huser = HelpdeskUser(actor)
    if not huser.can_access_ticket(ticket):
        raise ValidationError("无权转移此工单。")
    destination = Queue.objects.filter(pk=target_id).first()
    if destination is None or not huser.can_access_queue(destination):
        raise ValidationError(
            "无权将已有工单转入该队列；允许公开提交不代表有转入权限。"
        )
    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError("转队列时请填写原因，并核对处理人是否需要调整。")
    return target_id
