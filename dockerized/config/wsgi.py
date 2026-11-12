"""
django-helpdesk 演示项目的 WSGI 配置。
通过模块级变量 application 暴露 WSGI 可调用对象。
详情：https://docs.djangoproject.com/en/1.10/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dockerized.config.local_settings")

application = get_wsgi_application()
