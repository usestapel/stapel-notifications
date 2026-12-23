"""``GET capabilities/`` — which notification blocks this deployment mounts.

The answer and the URLconf read the same flag tuples (``urls_v1.*_FLAGS``).
The routes are fixed when the URLconf is imported; the answer is read per
request. A block forced on with ``get_*_urls(enabled=True)`` is mounted but
reported by its axis. Every key is always present. Two keys report
behaviour a client renders by rather than a route: ``feed_undelivered``
(``FEED_INCLUDE_UNDELIVERED``, while the feed is mounted) and
``quiet_hours_release`` (the effective ``QUIET_HOURS_RELEASE`` mode).
"""
from __future__ import annotations


class NotificationCapabilitiesService:
    """Builds the capabilities answer from the route axes."""

    @staticmethod
    def get_capabilities():
        from stapel_core.django.surface import flags_on

        from . import urls_v1 as gates
        from .conf import notifications_settings as s
        from .dto import NotificationCapabilities

        return NotificationCapabilities(
            push_devices=flags_on(s, gates.PUSH_DEVICES_FLAGS),
            feed=flags_on(s, gates.FEED_FLAGS),
            inbox=flags_on(s, gates.INBOX_FLAGS),
            preferences=flags_on(s, gates.PREFERENCES_FLAGS),
            # Behaviour switches, not route axes: no route depends on them.
            feed_undelivered=bool(s.FEED_INCLUDE_UNDELIVERED) and flags_on(s, gates.FEED_FLAGS),
            quiet_hours_release=release_mode(),
        )


#: The ``QUIET_HOURS_RELEASE`` modes.
RELEASE_MODES = ("digest", "summary", "each")


def release_mode() -> str:
    """The effective ``QUIET_HOURS_RELEASE``: an empty value is ``"digest"``
    and any other unknown value ``"each"`` — what 0.35 did with them
    (``W008`` names the value)."""
    from .conf import notifications_settings

    mode = notifications_settings.QUIET_HOURS_RELEASE
    if mode in RELEASE_MODES:
        return mode
    return "each" if mode else "digest"


def _on(name: str) -> bool:
    from stapel_core.django.surface import flags_on

    from . import urls_v1
    from .conf import notifications_settings

    return flags_on(notifications_settings, getattr(urls_v1, name))


def inbox_on() -> bool:
    """Is the inbox axis on? Off: no row is written, read or named in a push,
    and no ``inbox.*`` event is emitted."""
    return _on("INBOX_FLAGS")


def feed_on() -> bool:
    """Is the feed axis on? Off: no ``notification.*`` event is emitted."""
    return _on("FEED_FLAGS")


def socket_on() -> bool:
    """Is the socket routed? It carries feed and inbox events: while either is on."""
    return feed_on() or inbox_on()


__all__ = [
    "RELEASE_MODES",
    "NotificationCapabilitiesService",
    "feed_on",
    "inbox_on",
    "release_mode",
    "socket_on",
]
