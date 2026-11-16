"""挂起是独立标记；不在这里宣称SLA已经暂停计时。"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from .decorators import is_helpdesk_staff
from .models import FollowUp, Ticket, TicketChange
from .user import HelpdeskUser


def validate_hold_change(ticket, on_hold, reason=""):
    if on_hold == ticket.on_hold:
        return
    if on_hold:
        if ticket.status not in Ticket.OPEN_STATUSES:
            raise ValidationError("只有待处理或重新打开的工单可以挂起。")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("挂起工单时，请填写内部挂起原因。")


@transaction.atomic
def set_ticket_hold(ticket, actor, on_hold, reason=""):
    locked = Ticket.objects.select_for_update().get(pk=ticket.pk)
    if not is_helpdesk_staff(actor) or not HelpdeskUser(actor).can_access_ticket(
        locked
    ):
        raise PermissionDenied
    validate_hold_change(locked, on_hold, reason)
    if locked.on_hold == on_hold:
        return locked
    old = locked.on_hold
    locked.on_hold = on_hold
    locked.save(update_fields=("on_hold", "modified"))
    followup = FollowUp.objects.create(
        ticket=locked,
        user=actor,
        title=_("Ticket placed on hold") if on_hold else _("Ticket taken off hold"),
        comment=(reason or "").strip(),
        public=False,
    )
    TicketChange.objects.create(
        followup=followup,
        field=_("On Hold"),
        old_value=str(old),
        new_value=str(on_hold),
    )
    return locked
