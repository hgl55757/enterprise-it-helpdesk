"""
django-helpdesk 演示项目的 Django 配置。
配置说明：https://docs.djangoproject.com/en/1.11/topics/settings/
完整配置项：https://docs.djangoproject.com/en/1.11/ref/settings/
"""

import os

from django.core.exceptions import ImproperlyConfigured

# 以 os.path.join(BASE_DIR, ...) 的形式构建项目内部路径。
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# 快速开发配置，不适用于生产环境。
# 部署检查清单：https://docs.djangoproject.com/en/1.11/howto/deployment/checklist/

# 从环境变量 DJANGO_HELPDESK_SECRET_KEY 读取 SECRET_KEY。
try:
    SECRET_KEY = os.environ["DJANGO_HELPDESK_SECRET_KEY"]
except KeyError:
    raise ImproperlyConfigured(
        "DJANGO_HELPDESK_SECRET_KEY environment variable is not set"
    ) from None

# 安全提醒：生产环境不要开启调试模式。
DEBUG = False

ALLOWED_HOSTS = os.environ.get(
    "DJANGO_HELPDESK_ALLOWED_HOSTS", "*, localhost, 0.0.0.0"
).split(",")

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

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

# 团队模式的默认值由下方环境变量表达式控制；请以实际表达式为准。
HELPDESK_TEAMS_MODE_ENABLED = (
    os.getenv("HELPDESK_TEAMS_MODE_ENABLED", "false").lower() == "true"
)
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
    "whitenoise.middleware.WhiteNoiseMiddleware",
]

ROOT_URLCONF = "dockerized.config.urls"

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

WSGI_APPLICATION = "dockerized.config.wsgi.application"


# django-helpdesk 配置。
# 可在这里重新定义配置项，覆盖默认值。完整列表见 docs/configuration.rst；下方列出常用设置。

HELPDESK_DEFAULT_SETTINGS = {
    "use_email_as_submitter": os.environ.get("HELPDESK_USE_EMAIL_AS_SUBMITTER", "True")
    == "True",
    "email_on_ticket_assign": os.environ.get("HELPDESK_EMAIL_ON_TICKET_ASSIGN", "True")
    == "True",
    "email_on_ticket_change": os.environ.get("HELPDESK_EMAIL_ON_TICKET_CHANGE", "True")
    == "True",
    "login_view_ticketlist": os.environ.get("HELPDESK_LOGIN_VIEW_TICKETLIST", "True")
    == "True",
    "tickets_per_page": os.environ.get("HELPDESK_TICKETS_PER_PAGE", "25"),
}

# 是否启用公开网页门户？
HELPDESK_VIEW_A_TICKET_PUBLIC = (
    os.environ.get("HELPDESK_VIEW_A_TICKET_PUBLIC", "True") == "True"
)
HELPDESK_SUBMIT_A_TICKET_PUBLIC = (
    os.environ.get("HELPDESK_SUBMIT_A_TICKET_PUBLIC", "True") == "True"
)

# 是否启用看板？
HELPDESK_KANBAN_ENABLED = os.environ.get("HELPDESK_KANBAN_ENABLED", "True") == "True"

# 是否启用知识库？
HELPDESK_KB_ENABLED = os.environ.get("HELPDESK_KB_ENABLED", "True") == "True"

HELPDESK_TICKETS_TIMELINE_ENABLED = (
    os.environ.get("HELPDESK_TICKETS_TIMELINE_ENABLED", "True") == "True"
)

# 可将用户直接重定向至登录页，而不是先显示公开门户。
HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT = (
    os.environ.get("HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT", "False") == "True"
)
LOGIN_URL = "helpdesk:login"
LOGIN_REDIRECT_URL = "helpdesk:home"


DATABASES = {
    # 配置 PostgreSQL，主机名和数据库名为 postgres，密码从环境变量读取。
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "postgres"),
        "USER": os.environ.get("POSTGRES_USER", "postgres"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "postgres"),
        "HOST": os.environ.get("POSTGRES_HOST", "postgres"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
    }
}


# 站点配置：支持同一服务器托管多个站点；仅托管一个站点时通常保留默认值即可。
# https://docs.djangoproject.com/en/1.11/ref/contrib/sites/

SITE_ID = 1


# 会话配置
# https://docs.djangoproject.com/en/1.11/topics/http/sessions

SESSION_COOKIE_AGE = 86400  # 等于 1 天。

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
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "example@example.com")
SERVER_EMAIL = os.environ.get("SERVER_EMAIL", "example@example.com")

if os.environ.get("EMAIL_HOST", None):
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    try:
        EMAIL_HOST = os.environ["EMAIL_HOST"]
    except KeyError:
        raise ImproperlyConfigured("Please set the EMAIL_HOST environment variable.")
    try:
        EMAIL_PORT = os.environ["EMAIL_PORT"]
    except KeyError:
        raise ImproperlyConfigured("Please set the EMAIL_PORT environment variable.")
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# 国际化配置
# https://docs.djangoproject.com/en/1.11/topics/i18n/

# django-helpdesk 原始默认语言是 en，也支持其他语言。
# 原文列出的较完整翻译包括 es-MX、ru、zh-Hans。可通过 Transifex 贡献翻译，详情见 CONTRIBUTING.rst。
LANGUAGE_CODE = "en-US"

TIME_ZONE = "UTC"

USE_I18N = True


USE_TZ = True


# 静态文件：CSS、JavaScript 和图片。
# https://docs.djangoproject.com/en/1.11/howto/static-files/
def normpath(*args):
    return os.path.normpath(os.path.abspath(os.path.join(*args)))


PROJECT_ROOT = normpath(__file__, "..", "..")
STATIC_ROOT = os.environ.get(
    "DJANGO_HELPDESK_STATIC_ROOT", normpath(PROJECT_ROOT, "static")
)
STATIC_URL = os.environ.get("DJANGO_HELPDESK_STATIC_URL", "/static/")


# MEDIA_ROOT 指定上传文件保存目录，这里用于存放工单附件。
MEDIA_URL = "/media/"
MEDIA_ROOT = "/data/media"

# Django 3.2 及以上版本：设置自动主键字段的默认类型。
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "ERROR",  # 若需输出所有调试消息，将日志级别改为 DEBUG。
            "propagate": True,
        },
    },
}
