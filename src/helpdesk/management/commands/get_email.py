#!/usr/bin/python
"""
Jutda Helpdesk：基于 Django 的企业工单系统。
scripts/get_email.py：供 cron 定期执行，检查队列配置的 POP、IMAP 邮箱或本地邮件目录，将新邮件创建为工单，或追加到已有工单。

(c) Copyright 2008 Jutda. All Rights Reserved. See LICENSE for details.
"""

from django.core.management.base import BaseCommand

from helpdesk.email import process_email


class Command(BaseCommand):
    help = (
        "Process django-helpdesk queues and process e-mails via POP3/IMAP or "
        "from a local mailbox directory as required, feeding them into the helpdesk."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--quiet",
            action="store_true",
            dest="quiet",
            default=False,
            help="Hide details about each queue/message as they are processed",
        )
        parser.add_argument(
            "--debug_to_stdout",
            action="store_true",
            dest="debug_to_stdout",
            default=False,
            help="Log additional messaging to stdout.",
        )

    def handle(self, *args, **options):
        quiet = options.get("quiet")
        debug_to_stdout = options.get("debug_to_stdout")
        process_email(quiet=quiet, debug_to_stdout=debug_to_stdout)


if __name__ == "__main__":
    process_email()
