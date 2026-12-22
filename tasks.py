"""Celery task autodiscovery for stapel_notifications.

``app.autodiscover_tasks()`` imports this module in every worker, which
registers ``stapel_notifications.prune_push_devices`` whether or not the host
imports ``beat``. Without Celery the import is a no-op.
"""
from .beat import prune_push_devices  # noqa: F401
