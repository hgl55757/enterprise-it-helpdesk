"""仅显式容器运行配置注册Celery，普通SQLite启动不要求Celery依赖。"""

import os

if os.environ.get("DJANGO_SETTINGS_MODULE") in {
    "demodesk.config.runtime_settings",
    "demodesk.config.production_settings",
}:
    from .celery import app as celery_app  # noqa: F401
