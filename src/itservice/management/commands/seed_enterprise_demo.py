"""新建隔离合成演示数据，不读取或导出真实业务库。"""

import json
import os
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.test.utils import override_settings
from django.utils import timezone

from helpdesk import settings as helpdesk_settings
from helpdesk.models import FollowUpAttachment, Queue, Ticket
from helpdesk.update_ticket import update_ticket
from itservice.models import Asset, Department, EmployeeProfile, SlaCycle, TicketSLA
from itservice.reminders import enqueue_sla_reminders


class Command(BaseCommand):
    help = "只在显式允许的新空PostgreSQL演示库创建合成资料，拒绝主库和重复初始化。"

    def handle(self, *args, **options):
        if not (
            os.environ.get("ITSERVICE_DEMO_ENABLED") == "1"
            and connection.vendor == "postgresql"
            and connection.settings_dict["NAME"].startswith("helpdesk_demo_")
        ):
            raise CommandError(
                "Refusing to seed: explicit demo flag and a dedicated PostgreSQL helpdesk_demo_* database are required."
            )
        if (
            helpdesk_settings.HELPDESK_GET_FOLLOWUP_WEBHOOK_URLS()
            or helpdesk_settings.HELPDESK_GET_NEW_TICKET_WEBHOOK_URLS()
        ):
            raise CommandError(
                "Disable outbound webhooks in the isolated demo before seeding."
            )
        User = get_user_model()
        if User.objects.exists() or Ticket.objects.exists():
            raise CommandError(
                "Demo initialization requires an empty database; existing accounts/data are left unchanged."
            )
        password = os.environ.get("ITSERVICE_DEMO_PASSWORD", "")
        try:
            validate_password(password, User(username="demo-employee"))
        except ValidationError as error:
            raise CommandError(
                "Set a strong ITSERVICE_DEMO_PASSWORD in the private demo environment."
            ) from error
        if len(password) < 12:
            raise CommandError(
                "ITSERVICE_DEMO_PASSWORD must be at least 12 characters."
            )
        created_files = []
        try:
            with (
                transaction.atomic(),
                override_settings(
                    EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend"
                ),
            ):
                office = Department.objects.create(
                    code="DEMO-OFFICE", name="演示行政部"
                )
                support = Department.objects.create(code="DEMO-IT", name="演示IT支持部")
                accounts = {}
                for username, label, staff, superuser, department in [
                    ("demo-admin", "演示管理员", True, True, support),
                    ("demo-agent", "演示工作人员", True, False, support),
                    ("demo-employee", "演示员工甲", False, False, office),
                    ("demo-colleague", "演示员工乙", False, False, office),
                ]:
                    user = User.objects.create_user(
                        username=username,
                        first_name=label,
                        email=username + "@example.invalid",
                        password=password,
                        is_staff=staff,
                        is_superuser=superuser,
                    )
                    EmployeeProfile.objects.create(user=user, department=department)
                    accounts[username] = user
                employee, colleague = (
                    accounts["demo-employee"],
                    accounts["demo-colleague"],
                )
                agent, admin = accounts["demo-agent"], accounts["demo-admin"]
                queue = Queue.objects.create(
                    title="演示终端支持",
                    slug="demo-desktop",
                    allow_public_submission=True,
                )
                Queue.objects.create(
                    title="演示网络支持",
                    slug="demo-network",
                    allow_public_submission=True,
                )
                personal = Asset.objects.create(
                    asset_code="DEMO-PC-001",
                    name="员工甲笔记本",
                    department=office,
                    assigned_to=employee,
                    usage_type="personal",
                    status="in_use",
                )
                shared = Asset.objects.create(
                    asset_code="DEMO-PRINTER-001",
                    name="行政部公用打印机",
                    asset_type="printer",
                    department=office,
                    usage_type="shared",
                    status="in_use",
                )
                Asset.objects.create(
                    asset_code="DEMO-PC-002",
                    name="员工乙笔记本",
                    department=office,
                    assigned_to=colleague,
                    usage_type="personal",
                    status="in_use",
                )

                def create(
                    title,
                    requester=employee,
                    creator=employee,
                    owner=agent,
                    asset=shared,
                ):
                    return Ticket.objects.create(
                        title=title,
                        description="独立合成演示数据，不含真实员工信息。",
                        queue=queue,
                        submitter=requester,
                        created_by=creator,
                        submitter_email=requester.email,
                        requester_department=office,
                        assigned_to=owner,
                        asset=asset,
                        priority=3,
                    )

                opened = create("演示｜笔记本无法开机", owner=None, asset=personal)
                create(
                    "演示｜同事的公用打印机报修", requester=colleague, creator=colleague
                )
                resolved = create("演示｜已解决待本人确认", creator=agent)
                private = update_ticket(
                    agent,
                    resolved,
                    comment="内部诊断：已核对设备端口与连接。",
                    public=False,
                )
                public = update_ticket(
                    agent,
                    resolved,
                    comment="已恢复打印连接，请确认是否正常。",
                    public=True,
                    new_status=Ticket.RESOLVED_STATUS,
                )
                closed = create(
                    "演示｜已关闭可填写原因重开", creator=agent, asset=personal
                )
                update_ticket(
                    agent,
                    closed,
                    comment="已完成设备设置。",
                    public=True,
                    new_status=Ticket.RESOLVED_STATUS,
                )
                update_ticket(
                    agent,
                    closed,
                    comment="演示结案记录。",
                    public=True,
                    new_status=Ticket.CLOSED_STATUS,
                )
                create("演示｜接手前需填写交接原因", owner=admin)
                overdue = create("演示｜预置SLA超时样本")
                # 仅此隔离演示记录预设过去时点，供立即演示；不是还原真实历史。
                started = timezone.now() - timedelta(days=3)
                Ticket.objects.filter(pk=overdue.pk).update(
                    created=started, modified=started
                )
                TicketSLA.objects.filter(ticket=overdue).update(
                    started_at=started, response_due_at=started + timedelta(hours=2)
                )
                SlaCycle.objects.filter(ticket_sla__ticket=overdue).update(
                    started_at=started, resolution_due_at=started + timedelta(hours=24)
                )
                reminder_count = enqueue_sla_reminders()
                for followup, filename, content in [
                    (public, "公开处理说明.txt", "已恢复打印连接，请确认。"),
                    (private, "内部诊断说明.txt", "仅限有处理权限的工作人员查看。"),
                ]:
                    attachment = FollowUpAttachment(
                        followup=followup,
                        file=SimpleUploadedFile(filename, content.encode("utf8")),
                    )
                    try:
                        attachment.save()
                    finally:
                        if attachment.file._committed:
                            created_files.append(
                                (attachment.file.storage, attachment.file.name)
                            )
        except Exception:
            for storage, name in created_files:
                try:
                    storage.delete(name)
                except OSError:
                    self.stderr.write(
                        "A newly created demo file could not be cleaned; inspect the isolated demo volume."
                    )
            raise
        self.stdout.write(
            json.dumps(
                {
                    "synthetic": True,
                    "accounts": list(accounts),
                    "departments": 2,
                    "assets": 3,
                    "tickets": 6,
                    "attachments": 2,
                    "pending_reminders": reminder_count,
                    "open_ticket": opened.pk,
                    "resolved_ticket": resolved.pk,
                    "closed_ticket": closed.pk,
                    "password": "Read ITSERVICE_DEMO_PASSWORD in .env.demo; not printed.",
                    "outbound_email_sent": 0,
                },
                ensure_ascii=False,
            )
        )
