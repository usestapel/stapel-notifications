"""Release deliveries held by quiet hours once their window has ended.

    manage.py release_deferred_notifications              # one pass
    manage.py release_deferred_notifications --limit 5000

Run it every minute (cron, a beat schedule, a k8s CronJob). Each pass claims
due rows by compare-and-set, so overlapping runs or several replicas never
send a held delivery twice. A person with several held pushes gets one digest
(``QUIET_HOURS_RELEASE = "digest"``), and release times are spread per person
over ``QUIET_HOURS_RELEASE_SPREAD`` seconds so a morning does not arrive as
one burst.
"""
from django.core.management.base import BaseCommand

from stapel_notifications.deferred import release_due


class Command(BaseCommand):
    help = "Release quiet-hours deliveries whose window has ended (exactly once)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=1000,
                            help="At most this many held rows per pass.")

    def handle(self, *args, **options):
        counts = release_due(limit=options["limit"])
        self.stdout.write(" ".join(f"{k}={v}" for k, v in counts.items()))
