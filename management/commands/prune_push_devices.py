"""Delete push device rows not registered for a while.

    manage.py prune_push_devices                          # dry run
    manage.py prune_push_devices --commit                 # DEVICE_STALE_DAYS (60)
    manage.py prune_push_devices --older-than-days 90 --commit

"Registered" is the row's last_seen (``updated_at``): every start of an app
that uses the reporting contract moves it. Schedule it daily next to
``release_deferred_notifications``.
"""
from django.core.management.base import BaseCommand

from stapel_notifications.conf import notifications_settings
from stapel_notifications.device_binding import prune_stale_devices


class Command(BaseCommand):
    help = "Delete push devices not seen for DEVICE_STALE_DAYS (dry run unless --commit)."

    def add_arguments(self, parser):
        parser.add_argument("--older-than-days", type=int, default=None,
                            help="Override DEVICE_STALE_DAYS.")
        parser.add_argument("--batch-size", type=int, default=1000,
                            help="Rows per DELETE statement (default 1000).")
        parser.add_argument("--commit", action="store_true",
                            help="Actually delete. Without it the command only counts.")

    def handle(self, *args, **options):
        days = options["older_than_days"]
        if days is None:
            try:
                days = int(notifications_settings.DEVICE_STALE_DAYS or 0)
            except (TypeError, ValueError):
                days = 0
        if days <= 0:
            self.stdout.write("pruning is off (DEVICE_STALE_DAYS=0): nothing to do")
            return
        count = prune_stale_devices(
            days, commit=options["commit"], batch=max(options["batch_size"], 1),
        )
        verb = "deleted" if options["commit"] else "would delete"
        self.stdout.write(f"{verb} {count} push device(s) not seen for {days} day(s)")
