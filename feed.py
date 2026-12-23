"""What the feed IS: which journal rows ``GET feed/`` returns, and the badge.

One definition, read by the feed page, its unread count, the mark-as-read
write and the push badge. When these drift apart a badge counts rows the
list does not show.

Default (``FEED_INCLUDE_UNDELIVERED`` off): the recipient's sent push rows,
exactly as before 0.36.0.

With ``FEED_INCLUDE_UNDELIVERED`` on, the feed is every push this recipient
was sent a notification for, whatever the switches, quiet hours or devices
said. A switched-off category mutes the push, not the record:

=====================  ==============================  ==================
journal row            meaning                         ``delivery_state``
=====================  ==============================  ==================
sent, devices reached  delivered                       ``delivered``
sent, no device / all  nothing reached a handset       ``no_device``
devices denied
skipped/category_muted the person switched it off      ``muted``
skipped/preference_off
deferred/quiet_hours   held by quiet hours             ``held``
skipped/digested       covered by a quiet-hours digest ``summarized``
=====================  ==============================  ==================

Not in the feed: a push that failed for a technical reason (``failed``, a
held push dropped after failing for a day), a rate-limited one, and the
digest push itself (``notifications.digest``) — the items it stands for are
in the feed. An undelivered row is a feed item only when it was written
while the switch was on: those rows carry the feed copy (title, body,
``data``), rows written before do not and stay journal-only. One row per
notification per recipient: a redelivered request does not write a second
muted or held row (``services``), and a held push that is released later
becomes its own row in place (same id, same ``created_at``, ``read_at``
kept) rather than a second one.

The badge counts every unread feed row except ``muted`` ones: a category the
person switched off appears in the list and does not raise the bell.
"""
from __future__ import annotations

from django.db.models import Q

from .conf import notifications_settings
from .outcomes import (
    CATEGORY_MUTED,
    DEFERRED,
    DEVICES_DENIED,
    DIGESTED,
    PREFERENCE_OFF,
    QUIET_HOURS,
    SKIPPED,
)

DELIVERED = "delivered"
NO_DEVICE = "no_device"
MUTED = "muted"
HELD = "held"
SUMMARIZED = "summarized"

#: Every value ``delivery_state`` can take.
DELIVERY_STATES = (DELIVERED, NO_DEVICE, MUTED, HELD, SUMMARIZED)

#: Skip reasons that are the recipient's own switch, not a technical failure.
MUTE_REASONS = (CATEGORY_MUTED, PREFERENCE_OFF)

#: The key every feed row carries in ``data`` (``services`` writes it); a
#: skipped or deferred row without it was written while the switch was off.
FEED_MARKER = "notification_type"


def include_undelivered() -> bool:
    """Is ``FEED_INCLUDE_UNDELIVERED`` on?"""
    return bool(notifications_settings.FEED_INCLUDE_UNDELIVERED)


def _undelivered() -> Q:
    return Q(data__has_key=FEED_MARKER) & (
        Q(status=SKIPPED, reason__in=(*MUTE_REASONS, DIGESTED))
        | Q(status=DEFERRED, reason=QUIET_HOURS)
    )


def feed_queryset(user_id):
    """The rows the feed IS (see the module docstring)."""
    from .deferred import DIGEST_TYPE
    from .models import NotificationLog

    rows = NotificationLog.objects.filter(user_id=user_id, channel="push")
    if not include_undelivered():
        return rows.filter(status="sent")
    return rows.filter(Q(status="sent") | _undelivered()).exclude(
        notification_type=DIGEST_TYPE,
    )


def badge_queryset(user_id):
    """Unread feed rows that count toward the badge: all but ``muted``."""
    rows = feed_queryset(user_id).filter(read_at__isnull=True)
    if include_undelivered():
        rows = rows.exclude(status=SKIPPED, reason__in=MUTE_REASONS)
    return rows


def unread_count(user_id) -> int:
    """The badge: unread rows in this recipient's whole feed, not a page."""
    return badge_queryset(user_id).count()


def unread_after_push(user_id, notification_type: str, log_id) -> int:
    """The badge a push carries: the unread feed rows plus the one being
    sent, whose row is written after the provider returns.

    With the switch on, a released held push is already a feed row (its id
    is ``log_id``) and is not counted twice, and the digest is no feed row
    at all.
    """
    from .deferred import DIGEST_TYPE

    rows = badge_queryset(user_id)
    if not include_undelivered():
        return rows.count() + 1
    if notification_type == DIGEST_TYPE:
        return rows.count()
    if log_id is not None:
        rows = rows.exclude(id=log_id)
    return rows.count() + 1


def delivery_state(entry) -> str:
    """The machine state of one feed row (see the module docstring)."""
    if entry.status == "sent":
        if entry.reason == DEVICES_DENIED or entry.device_count == 0:
            return NO_DEVICE
        return DELIVERED
    if entry.status == DEFERRED:
        return HELD
    if entry.reason == DIGESTED:
        return SUMMARIZED
    return MUTED


__all__ = [
    "DELIVERED",
    "DELIVERY_STATES",
    "HELD",
    "MUTED",
    "NO_DEVICE",
    "SUMMARIZED",
    "badge_queryset",
    "delivery_state",
    "feed_queryset",
    "include_undelivered",
    "unread_after_push",
    "unread_count",
]
