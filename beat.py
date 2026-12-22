"""The beat entry that removes push device rows of uninstalled apps.

``manage.py prune_push_devices --commit`` deletes device rows not registered
for ``DEVICE_STALE_DAYS``. It only works when something runs it, so the
schedule ships here, as a splat a host merges, and ``checks.W014`` names a
process that runs beat without it::

    from stapel_notifications.beat import get_push_devices_beat_schedule

    CELERY_BEAT_SCHEDULE = {
        **get_push_devices_beat_schedule(),
        ...
    }

The task is registered by ``stapel_notifications.tasks``, which Celery's
``app.autodiscover_tasks()`` imports, so a host that writes the schedule entry
by hand (``"task": PRUNE_TASK_NAME``) needs nothing else.

Celery is optional: ``prune_push_devices`` is a plain callable and the
command works from cron, a systemd timer or a k8s CronJob.
"""
from __future__ import annotations

#: The task name a beat schedule must reference.
PRUNE_TASK_NAME = "stapel_notifications.prune_push_devices"

#: Key of the shipped entry; a host overrides the cadence with the same key
#: after the splat.
PRUNE_BEAT_KEY = "notifications-prune-push-devices"

#: Once a day: rows age in tens of days.
PRUNE_INTERVAL_SECONDS = 24 * 60 * 60


def prune_push_devices() -> None:
    """Delete device rows not seen for ``DEVICE_STALE_DAYS``."""
    from django.core.management import call_command

    call_command("prune_push_devices", "--commit")


def get_push_devices_beat_schedule(*, seconds: int = PRUNE_INTERVAL_SECONDS) -> dict:
    """Beat entry for the device prune. Add to ``CELERY_BEAT_SCHEDULE``."""
    return {
        PRUNE_BEAT_KEY: {
            "task": PRUNE_TASK_NAME,
            "schedule": float(seconds),
        },
    }


try:  # pragma: no cover - exercised by whichever profile the host installs
    from celery import shared_task
except ImportError:
    pass
else:
    prune_push_devices = shared_task(name=PRUNE_TASK_NAME)(prune_push_devices)
