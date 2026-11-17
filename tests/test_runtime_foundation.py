"""跨数据库导入保留用户设置主键；可选Celery任务受开关保护。"""

import importlib.util
import io
import json
import tempfile
from pathlib import Path
from unittest import skipIf
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.management import call_command
from django.test import TestCase, override_settings

from helpdesk.models import UserSettings

HAS_CELERY = importlib.util.find_spec("celery") is not None
if HAS_CELERY:
    from itservice.tasks import scan_sla_reminders, send_sla_reminders


class FixtureRestoreTests(TestCase):
    def test_raw_user_restore_does_not_create_conflicting_default_settings(self):
        user = get_user_model().objects.create_user(id=9000, username="restore-user")
        settings = UserSettings.objects.get(user=user)
        data = json.loads(serializers.serialize("json", [user, settings]))
        data[1]["pk"] = 9001
        user.delete()
        with tempfile.TemporaryDirectory() as folder:
            fixture = Path(folder) / "restore.json"
            fixture.write_text(json.dumps(data), encoding="utf8")
            call_command("loaddata", str(fixture), stdout=io.StringIO(), verbosity=0)
        restored = get_user_model().objects.get(username="restore-user")
        self.assertEqual(UserSettings.objects.filter(user=restored).count(), 1)
        self.assertEqual(UserSettings.objects.get(user=restored).pk, 9001)


@skipIf(not HAS_CELERY, "Celery is optional in the local SQLite environment")
class SlaTaskSwitchTests(TestCase):
    @override_settings(ITSERVICE_SLA_AUTOMATION_ENABLED=False)
    def test_disabled_tasks_do_not_scan_or_send(self):
        with (
            patch("itservice.tasks.enqueue_sla_reminders") as scan,
            patch("itservice.tasks.dispatch_sla_reminders") as send,
        ):
            self.assertEqual(scan_sla_reminders.run(), {"disabled": True})
            self.assertEqual(send_sla_reminders.run(), {"disabled": True})
        scan.assert_not_called()
        send.assert_not_called()

    @override_settings(ITSERVICE_SLA_AUTOMATION_ENABLED=True)
    def test_enabled_scan_uses_persistent_outbox(self):
        with patch("itservice.tasks.enqueue_sla_reminders", return_value=3) as scan:
            self.assertEqual(scan_sla_reminders.run(), {"created": 3})
        scan.assert_called_once_with()

    @override_settings(ITSERVICE_SLA_AUTOMATION_ENABLED=True)
    def test_enabled_dispatch_uses_existing_retry_rules(self):
        with patch(
            "itservice.tasks.dispatch_sla_reminders",
            return_value={"sent": 1, "failed": 2},
        ) as send:
            self.assertEqual(send_sla_reminders.run(), {"sent": 1, "failed": 2})
        send.assert_called_once_with()
