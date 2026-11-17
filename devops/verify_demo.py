"""只在新初始化的隔离演示环境验证HTTP角色边界，不用于主库。"""

import json
import os
import sys
from io import StringIO
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    import django

    django.setup()
    from django.core.management import call_command
    from django.core.management.base import CommandError
    from django.db import connection

    from helpdesk.models import FollowUpAttachment, Ticket

    if not (
        os.environ.get("ITSERVICE_DEMO_ENABLED") == "1"
        and connection.vendor == "postgresql"
        and connection.settings_dict["NAME"].startswith("helpdesk_demo_")
    ):
        raise RuntimeError("Dedicated PostgreSQL demo environment required.")
    password = os.environ["ITSERVICE_DEMO_PASSWORD"]
    base = "http://app:8000"

    def login(username):
        session = requests.Session()
        session.trust_env = False
        session.headers["Host"] = "localhost"
        assert session.get(base + "/login/", timeout=10).status_code == 200
        response = session.post(
            base + "/login/",
            data={
                "username": username,
                "password": password,
                "csrfmiddlewaretoken": session.cookies.get("csrftoken"),
            },
            allow_redirects=False,
            timeout=10,
        )
        assert response.status_code == 302, "Demo HTTP login failed"
        return session

    agent, employee, admin = (
        login("demo-agent"),
        login("demo-employee"),
        login("demo-admin"),
    )
    assert agent.get(base + "/business/reports/service/", timeout=10).status_code == 200
    assert (
        employee.get(base + "/business/reports/service/", timeout=10).status_code == 403
    )
    assert admin.get(base + "/admin/", timeout=10).status_code == 200
    own = Ticket.objects.get(title="演示｜已解决待本人确认")
    response = employee.get(base + "/view/", params={"ticket": own.pk}, timeout=10)
    assert response.status_code == 200
    assert "已恢复打印连接".encode() in response.content
    assert "内部诊断：已核对设备端口与连接。".encode() not in response.content
    files = list(
        FollowUpAttachment.objects.filter(followup__ticket=own).select_related(
            "followup"
        )
    )
    assert len(files) == 2
    for attachment in files:
        assert agent.get(base + attachment.file.url, timeout=10).status_code == 200
        assert employee.get(base + attachment.file.url, timeout=10).status_code == (
            200 if attachment.followup.public else 404
        )
    before = Ticket.objects.count()
    try:
        call_command("seed_enterprise_demo", stdout=StringIO())
    except CommandError as error:
        assert "existing accounts/data are left unchanged" in str(error)
    else:
        raise AssertionError("Repeated demo initialization was not refused")
    assert Ticket.objects.count() == before
    print(
        json.dumps(
            {
                "real_http_login": True,
                "staff_report": True,
                "employee_report_denied": True,
                "public_attachment_allowed": True,
                "private_attachment_denied": True,
                "repeat_seed_refused": True,
                "business_records_created_by_probe": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
