"""周期任务只调共用持久队列，重试由提醒记录时间控制。"""

from celery import shared_task
from django.conf import settings

from .reminders import dispatch_sla_reminders, enqueue_sla_reminders


@shared_task(name="itservice.scan_sla_reminders", ignore_result=False)
def scan_sla_reminders():
    if not getattr(settings, "ITSERVICE_SLA_AUTOMATION_ENABLED", False):
        return {"disabled": True}
    return {"created": enqueue_sla_reminders()}


@shared_task(name="itservice.dispatch_sla_reminders", ignore_result=False)
def send_sla_reminders():
    if not getattr(settings, "ITSERVICE_SLA_AUTOMATION_ENABLED", False):
        return {"disabled": True}
    return dispatch_sla_reminders()


@shared_task(name="itservice.runtime_health", ignore_result=False)
def runtime_health():
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return {"database": connection.vendor, "worker": "ready"}
