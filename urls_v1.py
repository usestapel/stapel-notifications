"""URL configuration for stapel-notifications.

Composable per-block urlpatterns factories. Hosts can either

    include('stapel_notifications.urls')     # what the configuration enables

or assemble their own URLconf from the factories:

    from stapel_notifications.urls import get_feed_urls, get_inbox_urls
    urlpatterns = [*get_feed_urls(), *get_inbox_urls()]

Each factory is gated by its ``NOTIFICATIONS_*`` axis from
``stapel_notifications.conf`` (``enabled=None`` — the default — consults the
axis, ``enabled=True/False`` overrides it). A block the configuration turned
off is not mounted: 404, absent from the OpenAPI schema, and reported
``false`` by ``GET capabilities/``.
"""
from typing import NamedTuple

from django.urls import path

from .views import (
    DeviceTokenView,
    DeviceTokenDeleteView,
    DeviceUnregisterBodyView,
    DeviceUnregisterView,
    NotificationCapabilitiesView,
    NotificationKeysView,
    NotificationFeedView,
    NotificationFeedReadView,
    InboxReadView,
    InboxUnreadCountView,
    InboxView,
    PreferencesView,
)

__all__ = [
    'GATE_REGISTRY',
    'PUSH_DEVICES_FLAGS', 'FEED_FLAGS', 'INBOX_FLAGS', 'PREFERENCES_FLAGS',
    'get_push_devices_urls', 'get_notification_keys_urls', 'get_feed_urls',
    'get_inbox_urls', 'get_preferences_urls', 'get_capabilities_urls',
    'urlpatterns',
]


class GateEntry(NamedTuple):
    """One gated URL block: which flags gate which url patterns.

    ``flags`` compose with OR — the block is mounted while ANY flag is on,
    and disappears only when ALL of them are off. Empty flags = always on.
    """
    name: str
    flags: tuple
    patterns: tuple


#: Gate registry (capability-config.md §2 p.2): every URL factory declares
#: ``(name, gating flags, contributed patterns)`` through ``_gated()`` below.
#: Populated at import time whatever is mounted (it describes the full
#: surface); the capabilities.json emitter reads it.
GATE_REGISTRY: dict = {}


#: ``{block: (sensitive, why-always-on)}`` for the blocks with no axis.
_BLOCK_META = {
    'notification_keys': (False, "staff/service registry read by the translation collector; out of the product surface"),
    'capabilities': (False, "the frontend asks which notification screens exist before it renders any of them"),
}


#: The gates of the four product blocks. ``GET capabilities/`` reads these
#: same tuples, so the answer is what the URLconf mounts.
PUSH_DEVICES_FLAGS = ('NOTIFICATIONS_PUSH_DEVICES',)
FEED_FLAGS = ('NOTIFICATIONS_FEED',)
INBOX_FLAGS = ('NOTIFICATIONS_INBOX',)
PREFERENCES_FLAGS = ('NOTIFICATIONS_PREFERENCES',)


def _gated(name, enabled, flags, patterns):
    """Register a gated URL block and apply its gate in one step.

    Records ``(name, flags, patterns)`` in GATE_REGISTRY unconditionally,
    then hands the decision to ``stapel_core.django.surface.gated_urls``,
    which records the block in core's SURFACE_REGISTRY and lets the boot
    checks see a block mounted against its own flags. A block with no flags
    is always on and must have its reason in ``_BLOCK_META``.
    """
    from stapel_core.django.surface import gated_urls

    from .conf import notifications_settings

    sensitive, reason = _BLOCK_META.get(name, (False, ''))
    GATE_REGISTRY[name] = GateEntry(name, tuple(flags), tuple(patterns))
    return gated_urls(
        f"notifications.{name}", flags, patterns,
        settings=notifications_settings, enabled=enabled,
        sensitive=sensitive, reason=reason,
    )


def get_push_devices_urls(enabled=None):
    """The caller's push devices: register, list, unregister. ``NOTIFICATIONS_PUSH_DEVICES``."""
    return _gated('push_devices', enabled, PUSH_DEVICES_FLAGS, [
        # Name unchanged though the view now also lists: a host's reverse() is a
        # seam, and renaming it would break callers for a nicer word.
        path('devices/', DeviceTokenView.as_view(), name='device-token-register'),
        # Two segments, so it can never be shadowed by (or shadow) the one-segment
        # token route below whatever a token happens to look like.
        path('devices/by-id/<int:device_id>/', DeviceUnregisterView.as_view(), name='device-unregister'),
        # Before the token route: the token travels in the body here.
        path('devices/unregister/', DeviceUnregisterBodyView.as_view(), name='device-unregister-body'),
        path('devices/<str:token>/', DeviceTokenDeleteView.as_view(), name='device-token-delete'),
    ])


def get_notification_keys_urls(enabled=None):
    """Translation-key registry for the translate collector. Always on, staff/service only."""
    return _gated('notification_keys', enabled, (), [
        path('notification-keys/', NotificationKeysView.as_view(), name='notification-keys'),
    ])


def get_feed_urls(enabled=None):
    """The push journal as a feed, and marking it read. ``NOTIFICATIONS_FEED``."""
    return _gated('feed', enabled, FEED_FLAGS, [
        path('feed/', NotificationFeedView.as_view(), name='notification-feed'),
        path('feed/read/', NotificationFeedReadView.as_view(), name='notification-feed-read'),
    ])


def get_inbox_urls(enabled=None):
    """The inbox: page, unread count, mark read. ``NOTIFICATIONS_INBOX``."""
    return _gated('inbox', enabled, INBOX_FLAGS, [
        path('inbox/', InboxView.as_view(), name='notification-inbox'),
        path('inbox/unread-count/', InboxUnreadCountView.as_view(), name='notification-inbox-unread-count'),
        path('inbox/read/', InboxReadView.as_view(), name='notification-inbox-read'),
    ])


def get_preferences_urls(enabled=None):
    """The preferences screen: categories x channels, quiet hours. ``NOTIFICATIONS_PREFERENCES``."""
    return _gated('preferences', enabled, PREFERENCES_FLAGS, [
        path('preferences/', PreferencesView.as_view(), name='notification-preferences'),
    ])


def get_capabilities_urls(enabled=None):
    """``GET capabilities/`` — which of the blocks above exist. Always on, public."""
    return _gated('capabilities', enabled, (), [
        path('capabilities/', NotificationCapabilitiesView.as_view(), name='notification-capabilities'),
    ])


urlpatterns = (
    get_push_devices_urls()
    + get_notification_keys_urls()
    + get_feed_urls()
    + get_inbox_urls()
    + get_preferences_urls()
    + get_capabilities_urls()
)
