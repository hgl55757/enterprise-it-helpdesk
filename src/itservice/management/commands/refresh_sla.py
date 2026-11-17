"""可手动/定时运行的同步扫描；本轮不发邮件、不依赖Celery。"""

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from itservice.sla import refresh_breaches


class Command(BaseCommand):
    help = "固化SLA超时事实（不发送提醒），重复执行不会重复记录。"

    def add_arguments(self, parser):
        parser.add_argument(
            "--at", help="可选ISO日期时间，用于重现检查时间；默认当前时间"
        )

    def handle(self, *args, **options):
        at = None
        if options["at"]:
            try:
                at = parse_datetime(options["at"])
            except ValueError as error:
                raise CommandError("--at不是有效的日期时间。") from error
            if at is None:
                raise CommandError(
                    "--at必须是ISO格式日期时间，例如2026-11-16T15:00:00+00:00"
                )
        counts = refresh_breaches(at=at)
        self.stdout.write(
            self.style.SUCCESS(
                f"新增首响违约 {counts['response']} 项，解决违约 {counts['resolution']} 项；未发送通知。"
            )
        )
