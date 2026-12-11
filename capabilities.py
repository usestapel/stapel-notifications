"""``GET capabilities/`` — which notification blocks this deployment mounts.

Read from the same gate tuples ``urls_v1`` mounts the blocks with, so the
answer and the URLconf cannot disagree. Every key is always present.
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
        )


def inbox_on() -> bool:
    """Is the inbox axis on? Off: no row is written, read or named in a push."""
    from stapel_core.django.surface import flags_on

    from .conf import notifications_settings
    from .urls_v1 import INBOX_FLAGS

    return flags_on(notifications_settings, INBOX_FLAGS)


__all__ = ["NotificationCapabilitiesService", "inbox_on"]
