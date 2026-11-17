"""
django-helpdesk 演示项目的 Django 配置。
"""

import os

from django.contrib.messages import constants as messages
from django.utils.translation import gettext_lazy as _

# 以 os.path.join(BASE_DIR, ...) 的形式构建项目内部路径。
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# 快速开发配置，不适用于生产环境。
# 部署检查清单：https://docs.djangoproject.com/en/1.11/howto/deployment/checklist/

# 安全提醒：生产环境使用的 SECRET_KEY 必须保密。
SECRET_KEY = "_crkn1+fnzu5$vns_-d+^ayiq%z4k*s!!ag0!mfy36(y!vrazd"

# 安全提醒：生产环境不要开启调试模式。
DEBUG = True

ALLOWED_HOSTS = []

# 正式部署时应配置 HTTPS 和安全 Cookie，再启用下列设置。
#
# SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
# SESSION_COOKIE_SECURE = True
# CSRF_COOKIE_SECURE = True
#
# 此处为便于本地演示而保留为注释；配置开发或生产服务器时，请重新评估并启用适当设置。

# 团队模式的默认值由下方环境变量表达式控制；请以实际表达式为准。
HELPDESK_TEAMS_MODE_ENABLED = (
    os.getenv("HELPDESK_TEAMS_MODE_ENABLED", "false").lower() == "true"
)

# 应用配置
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",
    "django.contrib.humanize",
    "helpdesk",  # 注册本项目的应用。
    "itservice.apps.ITServiceConfig",  # 企业资料与设备扩展。
    "rest_framework",  # API 所需的应用。
]
if HELPDESK_TEAMS_MODE_ENABLED:
    INSTALLED_APPS.extend(
        [
            "account",  # pinax-teams 所需的应用。
            "pinax.invitations",  # pinax-teams 所需的应用。
            "pinax.teams",  # 团队支持
            "reversion",  # pinax-teams 所需的应用。
        ]
    )

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "demodesk.config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "debug": True,
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "demodesk.config.wsgi.application"


# django-helpdesk 配置。
# 可在这里重新定义配置项，覆盖默认值。完整列表见 docs/configuration.rst；下方列出常用设置。

HELPDESK_DEFAULT_SETTINGS = {
    "use_email_as_submitter": True,
    "email_on_ticket_assign": True,
    "email_on_ticket_change": True,
    "login_view_ticketlist": True,
    "tickets_per_page": 25,
}

# 是否启用公开网页门户？
HELPDESK_VIEW_A_TICKET_PUBLIC = True
HELPDESK_SUBMIT_A_TICKET_PUBLIC = True

# 仅启用的工作人员可出现在工单处理人的分派选项中。
HELPDESK_STAFF_ONLY_TICKET_OWNERS = True

# 是否启用知识库？
HELPDESK_KB_ENABLED = True

# 是否启用看板？
HELPDESK_KANBAN_ENABLED = True
HELPDESK_KANBAN_DEFAULT_DUE_WEEKS = None
HELPDESK_KANBAN_DEFAULT_RENDER_CLOSED_TICKETS_WEEKS = 6

HELPDESK_TICKETS_TIMELINE_ENABLED = True

# 可将用户直接重定向至登录页，而不是先显示公开门户。
HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT = False
LOGIN_URL = "helpdesk:login"
LOGIN_REDIRECT_URL = "helpdesk:home"
# 退出后可跳转到指定页面，而不是默认退出页面。
# LOGOUT_REDIRECT_URL = 'helpdesk:home'

# 数据库：演示默认使用 SQLite3，也可配置 MySQL 或 PostgreSQL，详情见文档。
# https://docs.djangoproject.com/en/1.11/ref/settings/#databases

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.path.join(BASE_DIR, "db.sqlite3"),
    }
}


# 站点配置：支持同一服务器托管多个站点；仅托管一个站点时通常保留默认值即可。
# https://docs.djangoproject.com/en/1.11/ref/contrib/sites/

SITE_ID = 1


# 会话配置
# https://docs.djangoproject.com/en/1.11/topics/http/sessions

SESSION_COOKIE_AGE = 86400  # 等于 1 天。

# 为提高安全性可设置这些 Cookie 标志，但它们可能影响本地测试。
# CSRF_COOKIE_SECURE = True
# SESSION_COOKIE_SECURE = True
# CSRF_COOKIE_HTTPONLY = True
# SESSION_COOKIE_HTTPONLY = True


# 密码校验
# https://docs.djangoproject.com/en/1.11/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# 邮件配置
# https://docs.djangoproject.com/en/1.11/topics/email/

# 演示使用控制台邮件后端，只在控制台打印邮件，不实际发送。
DEFAULT_FROM_EMAIL = "helpdesk@example.com"
SERVER_EMAIL = "helpdesk@example.com"
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# 如需测试真实邮件发送，请取消下方注释并修改配置。
# EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
# EMAIL_HOST = 'smtp.example.com'
# EMAIL_PORT = '25'

# 国际化配置
# https://docs.djangoproject.com/en/1.11/topics/i18n/

# django-helpdesk 原始默认语言是 en，也支持其他语言。
# 原文列出的较完整翻译包括 es-MX、ru、zh-Hans。可通过 Transifex 贡献翻译，详情见 CONTRIBUTING.rst。
LANGUAGE_CODE = "zh-hans"

LANGUAGES = [
    ("en", _("English")),
    ("es", _("Spanish")),
    ("it", _("Italian")),
    ("de", _("German")),
    ("fr", _("French")),
    ("pt", _("Portuguese")),
    ("pl", _("Polish")),
    ("tr", _("Turkish")),
    ("zh-hans", _("Chinese")),
    ("sr", _("Serbian")),
    ("cs", _("Czech")),
    ("ru", _("Russian")),
    ("ca", _("Catalan")),
    ("el", _("Greek")),
]

LOCALE_PATHS = [
    os.path.join(BASE_DIR, "locale"),
]

TIME_ZONE = "UTC"

USE_I18N = True


USE_TZ = True


# 静态文件：CSS、JavaScript 和图片。
# https://docs.djangoproject.com/en/1.11/howto/static-files/

STATIC_URL = "/static/"
# 使用 collectstatic 前必须定义静态资源收集目录。
STATIC_ROOT = os.path.join(BASE_DIR, "static")

# MEDIA_ROOT 指定上传文件保存目录，这里用于存放工单附件。
MEDIA_URL = "/media/"
MEDIA_ROOT = os.path.join(BASE_DIR, "media")

# 初始数据文件
# https://docs.djangoproject.com/en/1.11/ref/settings/#std:setting-FIXTURE_DIRS
# 这些初始数据目录用于演示项目；自己的项目仅在提供自定义初始数据时需要配置。
FIXTURE_DIRS = [os.path.join(BASE_DIR, "fixtures")]


# Django 3.2 及以上版本：设置自动主键字段的默认类型。
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"


MESSAGE_TAGS = {
    messages.INFO: "primary",
    messages.ERROR: "danger",
}

try:
    from .local_settings import *
except ImportError:
    pass

# SLA升级通知名单由部署者显式配置，不自动把提交人或普通抄送人当作运维负责人。
ITSERVICE_SLA_MANAGER_EMAILS = tuple(
    address.strip()
    for address in os.environ.get("ITSERVICE_SLA_MANAGER_EMAILS", "").split(",")
    if address.strip()
)
