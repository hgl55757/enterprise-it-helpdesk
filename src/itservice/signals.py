"""覆盖创建和直接状态保存；普通评论/历史编辑不在信号里猜测首响。"""

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from helpdesk.models import Ticket

from .sla import record_update, start_sla
from .sla_events import ticket_sync_deferred


@receiver(pre_save, sender=Ticket, dispatch_uid="itservice_sla_ticket_previous_status")
def remember_ticket_status(sender, instance, raw=False, update_fields=None, **kwargs):
    if (
        raw
        or instance._state.adding
        or (update_fields is not None and "status" not in update_fields)
    ):
        return
    instance._sla_old_status = (
        sender.objects.filter(pk=instance.pk).values_list("status", flat=True).first()
    )


@receiver(post_save, sender=Ticket, dispatch_uid="itservice_sla_ticket_status")
def synchronize_ticket_sla(
    sender, instance, created, raw=False, update_fields=None, **kwargs
):
    if raw or ticket_sync_deferred(instance.pk):
        return
    if created:
        start_sla(instance, at=instance.created)
    elif update_fields is None or "status" in update_fields:
        record_update(
            instance,
            event_kind="system",
            at=timezone.now(),
            old_status=getattr(instance, "_sla_old_status", None),
        )
