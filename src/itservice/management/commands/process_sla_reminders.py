from django.core.management.base import BaseCommand

from itservice.reminders import dispatch_sla_reminders, enqueue_sla_reminders


class Command(BaseCommand):
    help = "生成去重SLA提醒；只有传--send才交给当前邮件后端。"

    def add_arguments(self, parser):
        parser.add_argument(
            "--send",
            action="store_true",
            help="投递当前可执行提醒（会使用当前邮件后端）",
        )

    def handle(self, *args, **options):
        count = enqueue_sla_reminders()
        self.stdout.write(f"新增提醒{count}条。")
        if options["send"]:
            self.stdout.write(str(dispatch_sla_reminders()))
        else:
            self.stdout.write("未发送邮件；需要投递时显式加--send。")
