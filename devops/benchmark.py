"""仅在显式允许的隔离基准库造数，通过真实HTTP测量；禁止用于业务库。"""

import argparse
import base64
import json
import math
import os
import platform
import secrets
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

ROOT = (
    Path("/app")
    if Path("/app/manage.py").is_file()
    else Path(__file__).resolve().parents[1]
)
sys.path.insert(0, str(ROOT))
CREDENTIALS = Path("/tmp/helpdesk-benchmark-credentials.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("seed", "run"))
    parser.add_argument("--tickets", type=int, default=5000)
    parser.add_argument("--requests", type=int, default=40)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--url", default="http://app:8000")
    parser.add_argument("--output", default="/tmp/benchmark-result.json")
    args = parser.parse_args()
    import django

    django.setup()
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from django.utils import timezone

    from helpdesk.models import FollowUp, FollowUpAttachment, Queue, Ticket
    from helpdesk.user import HelpdeskUser
    from itservice.models import SlaCycle, TicketSLA
    from itservice.reports import build_report

    database = connection.settings_dict["NAME"]
    if not (
        os.environ.get("ITSERVICE_BENCHMARK_ENABLED") == "1"
        and database.startswith("helpdesk_benchmark_")
        and connection.vendor == "postgresql"
        and not settings.ITSERVICE_SLA_AUTOMATION_ENABLED
    ):
        raise RuntimeError(
            "Benchmark requires its dedicated PostgreSQL database, explicit enable flag and disabled automation."
        )
    if not (
        100 <= args.tickets <= 50000
        and 1 <= args.requests <= 1000
        and 1 <= args.concurrency <= 16
    ):
        parser.error(
            "Use 100..50000 tickets, 1..1000 requests, 1..16 concurrent clients."
        )
    User = get_user_model()
    if args.mode == "seed":
        if Ticket.objects.exists() or User.objects.exists():
            raise RuntimeError(
                "Seed requires a newly migrated empty benchmark database."
            )
        password = secrets.token_urlsafe(24)
        staff = User.objects.create_user(
            username="benchmark-staff",
            email="staff@example.invalid",
            password=password,
            is_staff=True,
        )
        owner = User.objects.create_user(
            username="benchmark-requester",
            email="requester@example.invalid",
            password=secrets.token_urlsafe(24),
        )
        queues = [
            Queue.objects.create(title=f"Synthetic queue {i}", slug=f"benchmark-{i}")
            for i in range(4)
        ]
        at = timezone.now()
        rows = [
            Ticket(
                title=f"Synthetic repair {i:05d}",
                description="Synthetic workload, not real customer data.",
                queue=queues[i % 4],
                submitter=owner,
                submitter_email=owner.email,
                assigned_to=staff,
                priority=3,
                status=[1, 1, 2, 3, 4, 5][i % 6],
            )
            for i in range(args.tickets)
        ]
        Ticket.objects.bulk_create(rows, batch_size=500)
        for i, ticket in enumerate(rows):
            ticket.created = ticket.modified = at - timedelta(
                minutes=300 + (i * 37) % (90 * 1440)
            )
        Ticket.objects.bulk_update(rows, ("created", "modified"), batch_size=500)
        trackers, cycles, followups = [], [], []
        for i, ticket in enumerate(rows):
            terminal = ticket.status in (3, 4, 5)
            first = (
                ticket.created + timedelta(minutes=30 if i % 2 else 150)
                if i % 3
                else None
            )
            endpoint = ticket.created + timedelta(hours=4) if terminal else None
            trackers.append(
                TicketSLA(
                    ticket=ticket,
                    started_at=ticket.created,
                    priority=3,
                    response_minutes=120,
                    response_applicable=True,
                    response_due_at=ticket.created + timedelta(minutes=120),
                    first_response_at=first,
                    response_wait_ended_at=endpoint,
                    observed_status=ticket.status,
                )
            )
            followups.extend(
                [
                    FollowUp(
                        ticket=ticket,
                        user=staff,
                        public=True,
                        comment="Synthetic public reply",
                        title="Synthetic reply",
                    ),
                    FollowUp(
                        ticket=ticket,
                        user=staff,
                        public=False,
                        comment="Synthetic internal note",
                        title="Synthetic note",
                    ),
                ]
            )
        TicketSLA.objects.bulk_create(trackers, batch_size=500)
        for tracker in trackers:
            ticket = tracker.ticket
            kind = {3: "resolved", 4: "closed", 5: "duplicate"}.get(ticket.status, "")
            cycles.append(
                SlaCycle(
                    ticket_sla=tracker,
                    number=1,
                    started_at=ticket.created,
                    priority=3,
                    resolution_minutes=1440,
                    resolution_due_at=ticket.created + timedelta(days=1),
                    completed_at=tracker.response_wait_ended_at,
                    completion_kind=kind,
                )
            )
        SlaCycle.objects.bulk_create(cycles, batch_size=500)
        FollowUp.objects.bulk_create(followups, batch_size=500)
        public = FollowUpAttachment.objects.create(
            followup=followups[0],
            file=SimpleUploadedFile("public-proof.txt", b"synthetic public attachment"),
        )
        private = FollowUpAttachment.objects.create(
            followup=followups[1],
            file=SimpleUploadedFile(
                "private-proof.txt", b"synthetic private attachment"
            ),
        )
        CREDENTIALS.write_text(
            json.dumps(
                {
                    "username": staff.username,
                    "password": password,
                    "queue": queues[0].pk,
                    "ticket": rows[0].pk,
                    "key": rows[0].secret_key,
                    "email": owner.email,
                    "public_url": public.file.url,
                    "private_url": private.file.url,
                }
            ),
            encoding="utf8",
        )
        CREDENTIALS.chmod(0o600)
        print(
            json.dumps(
                {
                    "seed_tickets": len(rows),
                    "followups": len(followups),
                    "sla_records": len(trackers),
                    "cycles": len(cycles),
                    "synthetic_attachments": 2,
                }
            )
        )
        return

    import requests

    data = json.loads(CREDENTIALS.read_text())
    base = args.url.rstrip("/")
    if url_host(base) not in ("app", "127.0.0.1", "localhost"):
        raise RuntimeError("Only local container/loopback benchmarking is allowed.")
    session = requests.Session()
    session.trust_env = False
    session.headers["Host"] = "localhost"
    response = session.get(base + "/login/", timeout=20)
    response.raise_for_status()
    token = session.cookies.get("csrftoken")
    response = session.post(
        base + "/login/",
        data={
            "username": data["username"],
            "password": data["password"],
            "csrfmiddlewaretoken": token,
        },
        timeout=20,
        allow_redirects=False,
    )
    assert response.status_code == 302, "HTTP login failed"
    response = session.get(
        base + "/business/reports/service/", timeout=20, allow_redirects=False
    )
    assert response.status_code == 200, "Authenticated report failed"
    anonymous = requests.Session()
    anonymous.trust_env = False
    anonymous.headers["Host"] = "localhost"
    assert anonymous.get(base + data["public_url"], timeout=10).status_code == 404
    assert (
        anonymous.get(
            base + data["public_url"],
            params={"key": data["key"], "email": data["email"]},
            timeout=10,
        ).status_code
        == 200
    )
    assert (
        anonymous.get(
            base + data["private_url"],
            params={"key": data["key"], "email": data["email"]},
            timeout=10,
        ).status_code
        == 404
    )
    download = session.get(base + data["private_url"], timeout=10)
    assert (
        download.status_code == 200
        and download.content == b"synthetic private attachment"
    )
    assert "attachment" in download.headers["Content-Disposition"]
    assert (
        anonymous.get(
            base + "/static/helpdesk/vendor/bootstrap/css/bootstrap.min.css", timeout=10
        ).status_code
        == 200
    )
    assert anonymous.get(base + "/business/health/ready/", timeout=10).json() == {
        "ready": True
    }
    query = base64.b64encode(
        json.dumps(
            {"filtering": {}, "sorting": "created", "sortreverse": True}
        ).encode()
    ).decode()
    endpoints = [
        (
            "ticket_list_json",
            "/datatables_ticket_list/" + query + "?draw=1&start=0&length=25",
            "GET",
            200,
        ),
        ("ticket_detail", f"/tickets/{data['ticket']}/", "GET", 200),
        ("service_report", "/business/reports/service/", "GET", 200),
        ("ticket_create_api", "/api/tickets/", "POST", 201),
    ]
    local = threading.local()

    def hit(endpoint):
        if not hasattr(local, "session"):
            local.session = requests.Session()
            local.session.trust_env = False
            local.session.headers.update(
                {"Host": "localhost", "X-CSRFToken": session.cookies.get("csrftoken")}
            )
            local.session.cookies.update(session.cookies)
        _name, path, method, expected = endpoint
        payload = (
            {
                "title": "Synthetic HTTP create " + secrets.token_hex(4),
                "queue": data["queue"],
                "description": "Synthetic creation baseline",
                "submitter_email": "staff@example.invalid",
                "priority": 3,
            }
            if method == "POST"
            else None
        )
        start = time.perf_counter()
        try:
            reply = local.session.request(
                method, base + path, json=payload, timeout=30, allow_redirects=False
            )
            valid = reply.status_code == expected
            if valid and _name == "ticket_list_json":
                valid = len(reply.json().get("data", [])) == 25
            return (time.perf_counter() - start) * 1000, valid, reply.status_code
        except requests.RequestException:
            return (time.perf_counter() - start) * 1000, False, 0

    tickets_before_http = Ticket.objects.count()
    results = []
    for endpoint in endpoints:
        for _ in range(3):
            warmup = hit(endpoint)
            assert warmup[1], f"Warmup failed for {endpoint[0]}: status {warmup[2]}"
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            samples = list(
                pool.map(lambda _, chosen=endpoint: hit(chosen), range(args.requests))
            )
        elapsed = time.perf_counter() - start
        latencies = sorted(sample[0] for sample in samples)
        failures = sum(not sample[1] for sample in samples)
        results.append(
            {
                "endpoint": endpoint[0],
                "method": endpoint[2],
                "requests": len(samples),
                "concurrency": args.concurrency,
                "p50_ms": round(statistics.median(latencies), 2),
                "p95_ms": round(
                    latencies[max(0, math.ceil(len(samples) * 0.95) - 1)], 2
                ),
                "max_ms": round(max(latencies), 2),
                "requests_per_second": round(len(samples) / elapsed, 2),
                "errors": failures,
                "status_codes": sorted({sample[2] for sample in samples}),
            }
        )
    with CaptureQueriesContext(connection) as captured:
        build_report(
            HelpdeskUser(
                User.objects.get(username=data["username"])
            ).accessible_tickets(),
            timezone.now(),
        )
    report = {
        "timestamp_utc": timezone.now().isoformat(),
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "django": django.get_version(),
            "postgresql_server": connection.pg_version,
            "cpu_visible": os.cpu_count(),
            "cpu_model": next(
                (
                    line.split(":", 1)[1].strip()
                    for line in read_optional("/proc/cpuinfo").splitlines()
                    if line.startswith("model name")
                ),
                "unavailable",
            ),
            "memory_visible": next(
                (
                    line.split(":", 1)[1].strip()
                    for line in read_optional("/proc/meminfo").splitlines()
                    if line.startswith("MemTotal:")
                ),
                "unavailable",
            ),
            "workers": os.environ.get("WEB_WORKERS"),
            "threads_per_worker": os.environ.get("WEB_THREADS"),
            "debug": settings.DEBUG,
            "database": "isolated synthetic PostgreSQL",
            "network": "Docker internal HTTP; no browser rendering or WAN latency",
            "host_memory_limit": read_optional("/sys/fs/cgroup/memory.max"),
            "cpu_quota": read_optional("/sys/fs/cgroup/cpu.max"),
        },
        "seed_tickets": args.tickets,
        "tickets_before_http": tickets_before_http,
        "tickets_after_http": Ticket.objects.count(),
        "followups_after_http": FollowUp.objects.count(),
        "warmups_per_endpoint": 3,
        "production_smoke": {
            "login": True,
            "static_200": True,
            "anonymous_file_denied": True,
            "private_file_key_denied": True,
            "staff_download": True,
            "health": True,
        },
        "report_query_count_including_user_lookup": len(captured),
        "results": results,
        "scope": "Single baseline only; not a before/after optimization claim or production capacity guarantee.",
    }
    Path(args.output).write_text(json.dumps(report, indent=2), encoding="utf8")
    print(json.dumps(report))
    if any(row["errors"] for row in results):
        raise SystemExit(1)


def url_host(url):
    from urllib.parse import urlsplit

    return urlsplit(url).hostname


def read_optional(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return "unavailable"


if __name__ == "__main__":
    main()
