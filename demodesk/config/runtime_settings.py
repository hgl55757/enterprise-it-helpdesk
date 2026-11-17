"""显式选择的容器/PG开发配置；默认settings仍使用SQLite。"""

import os

from .settings import *

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "helpdesk"),
        "USER": os.environ.get("POSTGRES_USER", "helpdesk"),
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "15432"),
    }
}
MEDIA_ROOT = "/data/media"
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
EMAIL_TIMEOUT = 15
ITSERVICE_SLA_AUTOMATION_ENABLED = (
    os.environ.get("ITSERVICE_SLA_AUTOMATION_ENABLED", "0") == "1"
)
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://127.0.0.1:16379/0")
CELERY_RESULT_BACKEND = os.environ.get(
    "CELERY_RESULT_BACKEND", "redis://127.0.0.1:16379/1"
)
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_RESULT_EXPIRES = 3600
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BEAT_SCHEDULE = (
    {
        "sla-scan": {"task": "itservice.scan_sla_reminders", "schedule": 60.0},
        "sla-dispatch": {"task": "itservice.dispatch_sla_reminders", "schedule": 30.0},
    }
    if ITSERVICE_SLA_AUTOMATION_ENABLED
    else {}
)

CELERY_TASK_DEFAULT_QUEUE = os.environ.get("CELERY_TASK_DEFAULT_QUEUE", "helpdesk")

# 两个本机端口的演练登录会话分开，避免互相替换sessionid。
SESSION_COOKIE_NAME = "enterprise_helpdesk_pg_session"


# 本机主入口同样保护媒体，避免DEBUG开发静态路由绕过工单权限。
ITSERVICE_PROTECTED_MEDIA = True
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(
    MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware") + 1,
    "itservice.media.ProtectedMediaMiddleware",
)
