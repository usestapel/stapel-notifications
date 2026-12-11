"""Root URLconf for stapel-notifications — v1 canon mount (api-versioning.md §2, §6).

Canon: ``/<mod>/api/v1/...`` — the version segment sits right after ``api/``.
Hosts keep mounting ``include('stapel_notifications.urls')`` under their
``.../api/`` prefix; this module contributes the mandatory ``v1/``
sub-prefix. The URL set, the per-block factories and the gate registry live
in ``urls_v1.py`` and are re-exported here, so a host assembling its own
URLconf imports them from ``stapel_notifications.urls`` (and mounts the
factory output under its own ``v1/`` prefix).
"""
from django.urls import include, path

from stapel_notifications.urls_v1 import (  # noqa: F401  (re-export, see docstring)
    FEED_FLAGS,
    GATE_REGISTRY,
    INBOX_FLAGS,
    PREFERENCES_FLAGS,
    PUSH_DEVICES_FLAGS,
    get_capabilities_urls,
    get_feed_urls,
    get_inbox_urls,
    get_notification_keys_urls,
    get_preferences_urls,
    get_push_devices_urls,
)

__all__ = [
    'GATE_REGISTRY',
    'PUSH_DEVICES_FLAGS', 'FEED_FLAGS', 'INBOX_FLAGS', 'PREFERENCES_FLAGS',
    'get_push_devices_urls', 'get_notification_keys_urls', 'get_feed_urls',
    'get_inbox_urls', 'get_preferences_urls', 'get_capabilities_urls',
    'urlpatterns',
]

urlpatterns = [
    path('v1/', include('stapel_notifications.urls_v1')),
]
