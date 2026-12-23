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
skipped/               the type's ``collapse`` tag     ``no_device``
collapse_invalid       was left unfilled
skipped/category_muted the person switched it off      ``muted``
skipped/preference_off
skipped/quiet_hours    dropped by the quiet-hours mode ``muted``
deferred/quiet_hours   held by quiet hours             ``held``
skipped/digested       covered by a quiet-hours digest ``summarized``
=====================  ==============================  ==================

Not in the feed: a push that failed for a technical reason (``failed``, a
held push dropped after failing for a day), a rate-limited one, a held push
whose release found it a duplicate, any reason not in
``UNDELIVERED_STATES``, and the digest push itself (``notifications.digest``)
— the items it stands for are in the feed. An undelivered row is a feed item
only when it was written while the switch was on: those rows carry the feed
copy (title, body, ``data``); rows written before do not and stay
journal-only. A type opts out with ``"feed_when_undelivered": False``
(security-class types and the digest never are feed items while undelivered).

One item per notification per recipient, whatever the redelivery order
(``services``), keyed on the event AND the type as the delivery claim is: no
muted or held item for an event already delivered on push (the delivery
claim says so) or that already has one, and a send of an event that has a
muted, held or summarized item turns that item into the sent row in place
(same id, ``created_at``, ``read_at``: the feed is ordered by when the
notification happened; the send moment is the internal journal key
``sent_at_epoch``). Every release outcome settles
a held item (``deferred._replay``). Muted and held items send no
``notification.new`` frame: they are not alerts.

The badge counts every unread feed row except ``muted`` ones: a category the
person switched off appears in the list and does not raise the bell. The
push badge is the same number once the push is written; a held item the
person already read is still delivered at release, and is not counted again.
"""
from __future__ import annotations

from django.db.models import Q

from .conf import notifications_settings
from .outcomes import (
    CATEGORY_MUTED,
    COLLAPSE_INVALID,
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

#: The one table an undelivered journal row is read by: ``(status, reason)``
#: -> ``delivery_state``. The feed query, the badge and ``delivery_state``
#: are all built from it, so a reason that is not here is not in the feed —
#: there is no default state for a row nobody mapped.
UNDELIVERED_STATES = {
    (SKIPPED, CATEGORY_MUTED): MUTED,
    (SKIPPED, PREFERENCE_OFF): MUTED,
    (SKIPPED, QUIET_HOURS): MUTED,
    (DEFERRED, QUIET_HOURS): HELD,
    (SKIPPED, DIGESTED): SUMMARIZED,
    (SKIPPED, COLLAPSE_INVALID): NO_DEVICE,
}

#: States listed in the feed and not counted in the badge.
UNCOUNTED_STATES = (MUTED,)

#: The key every feed row carries in ``data`` (``services`` writes it); a
#: skipped or deferred row without it was written while the switch was off.
FEED_MARKER = "notification_type"


def include_undelivered() -> bool:
    """Is ``FEED_INCLUDE_UNDELIVERED`` on?"""
    return bool(notifications_settings.FEED_INCLUDE_UNDELIVERED)


def _security_class(routing: dict) -> bool:
    from .routing import SECURITY_GROUPS

    return routing.get("group") in SECURITY_GROUPS or bool(routing.get("security"))


def feed_when_undelivered(routing: dict | None) -> bool:
    """May a muted or held push of this type be a feed item? The type's
    ``"feed_when_undelivered"`` (default True); never for a security-class
    type (it is never muted or held either, so this only states it)."""
    routing = routing or {}
    if _security_class(routing):
        return False
    return routing.get("feed_when_undelivered", True) is not False


def summarizable(routing: dict | None) -> bool:
    """May a held push of this type be folded into a quiet-hours summary?
    The type's ``"summarize"`` (default True); never for a security-class
    type."""
    routing = routing or {}
    if _security_class(routing):
        return False
    return routing.get("summarize", True) is not False


def _states(states=None) -> Q:
    q = Q(pk__in=[])
    for (status, reason), state in UNDELIVERED_STATES.items():
        if states is None or state in states:
            q |= Q(status=status, reason=reason)
    return q


def feed_queryset(user_id):
    """The rows the feed IS (see the module docstring)."""
    from .deferred import DIGEST_TYPE
    from .models import NotificationLog

    rows = NotificationLog.objects.filter(user_id=user_id, channel="push")
    if not include_undelivered():
        return rows.filter(status="sent")
    return rows.filter(Q(status="sent") | (Q(data__has_key=FEED_MARKER) & _states())).exclude(
        notification_type=DIGEST_TYPE,
    )


def badge_queryset(user_id):
    """Unread feed rows that count toward the badge: all but ``muted``."""
    rows = feed_queryset(user_id).filter(read_at__isnull=True)
    if include_undelivered():
        rows = rows.exclude(_states(UNCOUNTED_STATES))
    return rows


def unread_count(user_id) -> int:
    """The badge: unread rows in this recipient's whole feed, not a page."""
    return badge_queryset(user_id).count()


def unread_after_push(user_id, notification_type: str, log_id) -> int:
    """The badge a push carries: the feed's unread count once this push's
    row is written (the row is written after the provider returns).

    Off: the unread rows plus this one. On, the push may already BE a feed
    row (``log_id``: a released held push, a muted or held item a redelivery
    now sends): it counts once, and not at all when the person already read
    it. The summary is no feed row; it carries the count as it is.
    """
    from .deferred import DIGEST_TYPE

    rows = badge_queryset(user_id)
    if not include_undelivered():
        return rows.count() + 1
    if notification_type == DIGEST_TYPE:
        return rows.count()
    if log_id is None:
        return rows.count() + 1
    from .models import NotificationLog

    already_read = NotificationLog.objects.filter(
        id=log_id, user_id=user_id, read_at__isnull=False,
    ).exists()
    return rows.exclude(id=log_id).count() + (0 if already_read else 1)


def delivery_state(entry) -> str:
    """The machine state of one feed row (see the module docstring).

    Raises ``LookupError`` for a row the feed does not list: the query is
    built from the same table, so that is a caller passing a journal row
    that is no feed item.
    """
    if entry.status == "sent":
        if entry.reason == DEVICES_DENIED or entry.device_count == 0:
            return NO_DEVICE
        return DELIVERED
    try:
        return UNDELIVERED_STATES[(entry.status, entry.reason)]
    except KeyError:
        raise LookupError(
            f"journal row {entry.status}/{entry.reason} is not a feed item"
        ) from None


def read_queryset(user_id, ids):
    """The unread rows ``POST feed/read/ {ids}`` marks.

    A summary push names its own journal row (``data.notification_id``),
    which is no feed item while the switch is on. Reading it reads what it
    summarised: the caller's unread ``summarized`` items that this digest
    covered (``data.digest_event_id``, written when its window was
    released), not an earlier window's.
    """
    from .deferred import DIGEST_TYPE
    from .models import NotificationLog

    unread = feed_queryset(user_id).filter(read_at__isnull=True)
    picked = Q(id__in=ids)
    if include_undelivered():
        digests = [
            event_id for event_id in NotificationLog.objects.filter(
                id__in=ids, user_id=user_id, channel="push",
                notification_type=DIGEST_TYPE, status="sent",
            ).values_list("data__event_id", flat=True)
            if event_id
        ]
        if digests:
            picked |= _states((SUMMARIZED,)) & Q(data__digest_event_id__in=digests)
    return unread.filter(picked)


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
    "feed_when_undelivered",
    "include_undelivered",
    "read_queryset",
    "summarizable",
    "unread_after_push",
    "unread_count",
]
