"""Linux容器中的Celery入口；不在默认SQLite启动时强制导入。"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "demodesk.config.runtime_settings")
app = Celery("enterprise_helpdesk")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
