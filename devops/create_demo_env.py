"""生成独立本机演示配置；不覆盖现有文件，也不打印密码。"""

import os
import secrets
from pathlib import Path


def main():
    target = Path(__file__).resolve().parents[1] / ".env.demo"
    values = {
        "ITSERVICE_ENV_FILE": "../.env.demo",
        "ITSERVICE_COMPOSE_PROJECT": "enterprise-it-helpdesk-demo",
        "HELPDESK_HTTP_PORT": "8003",
        "POSTGRES_DB": "helpdesk_demo_portfolio",
        "POSTGRES_USER": "helpdesk",
        "POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        "DJANGO_SECRET_KEY": secrets.token_urlsafe(48),
        "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1",
        "DJANGO_HTTPS": "0",
        "DJANGO_EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend",
        "ITSERVICE_SLA_AUTOMATION_ENABLED": "0",
        "ITSERVICE_SLA_MANAGER_EMAILS": "",
        "ITSERVICE_DEMO_ENABLED": "1",
        "ITSERVICE_DEMO_PASSWORD": secrets.token_urlsafe(24),
        "WEB_WORKERS": "2",
        "WEB_THREADS": "2",
    }
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SystemExit(".env.demo already exists; left unchanged.") from None
    with os.fdopen(descriptor, "w", encoding="utf8", newline="\n") as output:
        output.write(
            "\n".join(key + "=" + value for key, value in values.items()) + "\n"
        )
    print(
        "Created .env.demo for independent localhost:8003. Read ITSERVICE_DEMO_PASSWORD locally; do not commit the file."
    )


if __name__ == "__main__":
    main()
