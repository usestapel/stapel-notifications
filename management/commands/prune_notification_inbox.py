"""Delete inbox items past the retention period.

    manage.py prune_notification_inbox                          # dry run
    manage.py prune_notification_inbox --commit                 # INBOX_RETENTION_DAYS
    manage.py prune_notification_inbox --older-than-days 180 --commit

With neither ``--older-than-days`` nor ``INBOX_RETENTION_DAYS`` set the
inbox keeps everything and the command does nothing.
"""
from django.core.management.base import BaseCommand

from stapel_notifications.conf import notifications_settings
from stapel_notifications.inbox import prune


class Command(BaseCommand):
    help = "Delete inbox items older than the retention period (dry run unless --commit)."

    def add_arguments(self, parser):
        parser.add_argument("--older-than-days", type=int, default=None,
                            help="Override INBOX_RETENTION_DAYS.")
        parser.add_argument("--commit", action="store_true",
                            help="Actually delete. Without it the command only counts.")

    def handle(self, *args, **options):
        days = options["older_than_days"]
        if days is None:
            days = int(notifications_settings.INBOX_RETENTION_DAYS or 0)
        if days <= 0:
            self.stdout.write("retention is off (INBOX_RETENTION_DAYS=0): nothing to do")
            return
        count = prune(days, commit=options["commit"])
        verb = "deleted" if options["commit"] else "would delete"
        self.stdout.write(f"{verb} {count} inbox item(s) older than {days} day(s)")
