import sys
from pathlib import Path

"""只在专用proof数据库驱动真实Redis/Celery验收，禁止在业务库造数据。"""

import json
import os
from datetime import timedelta

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "demodesk.config.runtime_settings")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
django.setup()
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from demodesk.config.celery import app
from helpdesk.models import Queue, Ticket
from itservice.models import SlaCycle, SlaReminder, TicketSLA
from itservice.tasks import runtime_health, scan_sla_reminders, send_sla_reminders

assert not app.conf.task_always_eager
assert settings.DATABASES["default"]["NAME"] == "helpdesk_async_proof"
assert settings.CELERY_TASK_DEFAULT_QUEUE == "helpdesk-proof"
assert settings.EMAIL_BACKEND == "django.core.mail.backends.console.EmailBackend"
health = runtime_health.delay().get(timeout=45)
assert health["database"] == "postgresql"
owner = get_user_model().objects.create_user(
    username="proof-handler", is_staff=True, email="proof@example.com"
)
queue = Queue.objects.create(title="Async proof", slug="async-proof")
ticket = Ticket.objects.create(
    title="Isolated async proof", queue=queue, assigned_to=owner
)
past = timezone.now() - timedelta(seconds=10)
TicketSLA.objects.filter(ticket=ticket).update(response_due_at=past)
SlaCycle.objects.filter(ticket_sla__ticket=ticket).update(resolution_due_at=past)
assert scan_sla_reminders.delay().get(timeout=45) == {"created": 2}
assert send_sla_reminders.delay().get(timeout=45) == {"sent": 2, "failed": 0}
assert scan_sla_reminders.delay().get(timeout=45) == {"created": 0}
assert send_sla_reminders.delay().get(timeout=45) == {"sent": 0, "failed": 0}
second = Ticket.objects.create(title="Retry proof", queue=queue)
TicketSLA.objects.filter(ticket=second).update(response_due_at=past)
assert scan_sla_reminders.delay().get(timeout=45) == {"created": 1}
assert send_sla_reminders.delay().get(timeout=45) == {"sent": 0, "failed": 1}
failed = SlaReminder.objects.get(ticket_sla__ticket=second)
assert (
    failed.status == "failed"
    and failed.attempts == 1
    and failed.next_attempt_at is not None
)
second.assigned_to = owner
second.save()
SlaReminder.objects.filter(pk=failed.pk).update(
    next_attempt_at=timezone.now() - timedelta(seconds=1)
)
assert send_sla_reminders.delay().get(timeout=45) == {"sent": 1, "failed": 0}
failed.refresh_from_db()
assert failed.status == "sent" and failed.attempts == 2
assert send_sla_reminders.delay().get(timeout=45) == {"sent": 0, "failed": 0}
print(
    json.dumps(
        {
            "broker": "redis",
            "database": health["database"],
            "real_worker": True,
            "reminders": 3,
            "accepted_by_console_backend": 3,
            "deduplication": True,
            "retry_after_configuration_fix": True,
            "real_emails_sent": 0,
        }
    )
)
