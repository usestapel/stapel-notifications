"""Quiet hours: when a recipient's window is open, and when it closes.

All arithmetic is in the recipient's local wall clock, through ``zoneinfo``,
never the server's: a window of 22:00–08:00 means 22:00–08:00 where the
person is, across midnight and across a DST change.

* ``start < end`` — a same-day window; ``start > end`` crosses midnight;
  ``start == end`` is empty (never quiet).
* The release time is the next local ``end`` after "now". On a spring-forward
  day an ``end`` that falls in the skipped hour resolves to the instant the
  clock jumps to (``fold=0`` read through UTC), which is still after the
  window; on a fall-back day the first occurrence is used.
* Releases are spread over ``QUIET_HOURS_RELEASE_SPREAD`` seconds after the
  window ends, by a per-recipient offset derived from the user id — stable
  for one person, different across people, so "08:00" is not one burst.

Where the zone comes from, in order: the host's ``TIMEZONE_RESOLVER`` (the
place the host already keeps the person's zone, if it keeps one), the zone
saved with the window, the zone the person's most recently seen device
reported (``POST devices/`` ``timezone``), ``QUIET_HOURS_DEFAULT_TIMEZONE``,
``settings.TIME_ZONE``.

What the window does to one notification is a mode, declared per type under
``"quiet_hours"`` (:func:`mode_of`) and, where the type also declares
``"quiet_hours_choice": True``, chosen by the person (``QuietHours.modes``).
:func:`decide` combines the two with the window; it is the one place that does.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .conf import notifications_settings

logger = logging.getLogger(__name__)

UTC = dt.timezone.utc

#: Keep it and send it when the window ends (``deferred.py``).
HOLD = "hold"
#: Send it as if there were no window.
DELIVER = "deliver"
#: Send it now, without sound or vibration.
SILENT = "silent"
#: Do not send it; the inbox and the feed keep it.
DROP = "drop"

MODES = (HOLD, DELIVER, SILENT, DROP)

#: The words a person chooses between, as the API and ``QuietHours.modes``
#: spell them.
USER_MODES = {"notify": DELIVER, "silent": SILENT, "off": DROP}

#: The window shown to a person who never set one.
DEFAULT_START, DEFAULT_END = dt.time(22), dt.time(8)


def valid_timezone(name: str) -> bool:
    if not name or not isinstance(name, str):
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def _fallback_zone() -> str:
    from django.conf import settings

    return (
        notifications_settings.QUIET_HOURS_DEFAULT_TIMEZONE
        or getattr(settings, "TIME_ZONE", None)
        or "UTC"
    )


def zone_for(user_id, saved: str = "") -> ZoneInfo:
    """The zone a recipient's window is read in (see module docstring)."""
    from .categories import timezone_resolver

    try:
        resolver = timezone_resolver()
    except ImportError:
        logger.warning("notifications: TIMEZONE_RESOLVER cannot be imported (W008)")
        resolver = None
    if resolver is not None and user_id:
        try:
            answer = resolver(str(user_id))
        except Exception:
            logger.warning("notifications: TIMEZONE_RESOLVER failed", exc_info=True)
            answer = None
        if answer and valid_timezone(answer):
            return ZoneInfo(answer)
    if valid_timezone(saved):
        return ZoneInfo(saved)
    device = device_zone(user_id)
    if device:
        return ZoneInfo(device)
    for name in (_fallback_zone(), "UTC"):
        if valid_timezone(name):
            return ZoneInfo(name)
    return ZoneInfo("UTC")  # pragma: no cover - "UTC" is always valid


def device_zone(user_id) -> str | None:
    """The valid zone of the user's most recently seen device that reported one."""
    from .models import DevicePushToken

    if not user_id:
        return None
    zones = (
        DevicePushToken.objects.filter(user_id=user_id, timezone__isnull=False)
        .exclude(timezone="")
        .order_by("-updated_at", "-pk")
        .values_list("timezone", flat=True)[:5]
    )
    for name in zones:
        if valid_timezone(name):
            return name
    return None


def in_window(now: dt.datetime, start: dt.time, end: dt.time, zone: ZoneInfo) -> bool:
    """Is ``now`` (aware) inside ``[start, end)`` local to ``zone``?"""
    if start == end:
        return False
    local = now.astimezone(zone).time().replace(tzinfo=None)
    if start < end:
        return start <= local < end
    return local >= start or local < end


def window_end(now: dt.datetime, end: dt.time, zone: ZoneInfo) -> dt.datetime:
    """The next local ``end`` strictly after ``now``, as an aware UTC instant."""
    local_now = now.astimezone(zone)
    day = local_now.date()
    for _ in range(3):
        candidate = dt.datetime.combine(day, end).replace(tzinfo=zone)
        # Normalise through UTC: a wall time in a DST gap becomes the real
        # instant after the jump.
        instant = candidate.astimezone(UTC)
        if instant > now.astimezone(UTC):
            return instant
        day = day + dt.timedelta(days=1)
    return instant  # pragma: no cover - three days always contain a later end


def spread_offset(user_id) -> dt.timedelta:
    """Per-recipient, deterministic offset inside the release spread."""
    spread = int(notifications_settings.QUIET_HOURS_RELEASE_SPREAD or 0)
    if spread <= 0 or not user_id:
        return dt.timedelta(0)
    digest = hashlib.sha256(str(user_id).encode("utf-8")).digest()
    return dt.timedelta(seconds=int.from_bytes(digest[:4], "big") % spread)


def _enabled_row(user_id):
    """The recipient's ``QuietHours`` row when its window is on and not empty."""
    from .models import QuietHours

    if not user_id:
        return None
    row = QuietHours.objects.filter(user_id=user_id, enabled=True).first()
    return None if row is None or row.start == row.end else row


def window_for(user_id):
    """``(start, end, zone)`` when the recipient has an enabled, non-empty
    window, else None."""
    row = _enabled_row(user_id)
    return row and (row.start, row.end, zone_for(user_id, row.timezone))


def release_time(user_id, now: dt.datetime | None = None) -> dt.datetime | None:
    """When a delivery requested ``now`` may go out, or None for "now".

    None when the recipient has no enabled window or ``now`` is outside it.
    """
    return _release_time(_enabled_row(user_id), user_id, now)


def _release_time(row, user_id, now) -> dt.datetime | None:
    from django.utils import timezone

    if row is None:
        return None
    now = now or timezone.now()
    zone = zone_for(user_id, row.timezone)
    if not in_window(now, row.start, row.end, zone):
        return None
    return window_end(now, row.end, zone) + spread_offset(user_id)


def declared_mode(routing: dict | None) -> str | None:
    """The mode the type's ``"quiet_hours"`` spells, or None for a value that
    spells none (``checks.E015``, ``W018``). ``True`` and no key are ``hold``, ``False`` is ``deliver``."""
    value = (routing or {}).get("quiet_hours")
    if value is None or value is True:
        return HOLD
    if value is False:
        return DELIVER
    return value if isinstance(value, str) and value in MODES else None


def mode_of(routing: dict | None) -> str:
    """The mode a type declares. Every reader of the key comes here.

    An unknown word refuses startup (``checks.E015``). ``hold`` for it here is
    only a defence, for a process that did not run the checks: the notification
    is late rather than lost or loud. Any other value that spells no mode
    (``0``, ``""``) has always meant ``hold`` and still does (``W018``).
    """
    return declared_mode(routing) or HOLD


def offers_choice(routing: dict | None) -> bool:
    """May the person choose the mode of this type? Never for a security-class
    type: quiet hours do not apply to it."""
    routing = routing or {}
    return routing.get("quiet_hours_choice") is True and not _security_class(routing)


def choice_types() -> list[str]:
    """The registered types whose mode the person may choose."""
    from .routing import _effective_types, _channel_list

    held = set(notifications_settings.QUIET_HOURS_CHANNELS or [])
    return sorted(
        name for name, routing in _effective_types().items()
        if offers_choice(routing) and held & set(_channel_list(routing))
    )


def chosen_mode(modes, notification_type: str, routing: dict | None) -> str | None:
    """The person's own mode for this type, or None: no choice, none offered,
    or a stored value that is not one of ``USER_MODES``."""
    if not offers_choice(routing) or not isinstance(modes, dict):
        return None
    word = modes.get(notification_type)
    return USER_MODES.get(word) if isinstance(word, str) else None


def user_word(mode: str) -> str:
    """A mode as the API spells it; ``hold`` has no word a person can choose."""
    return next((word for word, value in USER_MODES.items() if value == mode), mode)


def keeps_record(routing: dict | None) -> bool:
    """Would a push of this type that is not sent still be listed somewhere the
    person can read: the inbox, or the feed with undelivered pushes?"""
    from .capabilities import feed_on
    from .categories import inbox_enabled
    from .feed import feed_when_undelivered, include_undelivered
    from .routing import _channel_list

    routing = routing or {}
    return inbox_enabled(routing) or (
        feed_on() and include_undelivered() and feed_when_undelivered(routing)
        and "push" in _channel_list(routing)
    )


@dataclass(frozen=True)
class Decision:
    """What quiet hours do to one delivery. ``deliver`` outside the window."""

    mode: str = DELIVER
    #: When a held delivery goes out.
    release_at: dt.datetime | None = None


def decide(user_id, notification_type: str, routing: dict | None, priority: str, channel: str,
           *, deadline: float | None = None, now: dt.datetime | None = None) -> Decision:
    """The mode of one delivery, now. The person's choice, else the type's mode;
    then, never to the recipient's loss:

    * a declared ``drop`` that no inbox and no feed would list is ``silent``.
      The person's own "off" is honoured without one;
    * a push that would expire (``deadline``, Unix seconds) before its release
      is ``silent``;
    * a channel with no silent form (any but push) holds instead.
    """
    if not _governed(routing, priority, channel):
        return Decision()
    mode = mode_of(routing)
    if mode == DELIVER and not offers_choice(routing):
        return Decision()
    row = _enabled_row(user_id)
    release_at = _release_time(row, user_id, now)
    if release_at is None:
        return Decision()
    chosen = chosen_mode(row.modes, notification_type, routing)
    mode = chosen or mode
    if mode == DROP and chosen is None and not keeps_record(routing):
        mode = SILENT
    if (
        mode == HOLD and channel == "push"
        and deadline is not None and deadline <= release_at.timestamp()
    ):
        mode = SILENT
    if mode == SILENT and channel != "push":
        mode = HOLD
    return Decision(mode, release_at)


def _security_class(routing: dict) -> bool:
    from .routing import SECURITY_GROUPS

    return routing.get("group") in SECURITY_GROUPS or bool(routing.get("security"))


def applies(routing: dict | None, priority: str, channel: str) -> bool:
    """Does the type's own declaration let quiet hours touch this delivery?

    Not for a channel outside ``QUIET_HOURS_CHANNELS``; not for
    security-class mail (a passcode is awaited, not unsolicited); not for a
    type that declares ``deliver`` (or ``False``); not for critical priority
    while ``CRITICAL_BYPASSES_QUIET_HOURS`` holds. The person's choice is not
    asked here: see :func:`decide`.
    """
    return _governed(routing, priority, channel) and mode_of(routing) != DELIVER


def _governed(routing: dict | None, priority: str, channel: str) -> bool:
    """The part of the answer no mode changes."""
    if channel not in (notifications_settings.QUIET_HOURS_CHANNELS or []):
        return False
    if _security_class(routing or {}):
        return False
    if priority == "critical" and notifications_settings.CRITICAL_BYPASSES_QUIET_HOURS:
        return False
    return True


__all__ = [
    "DELIVER",
    "DROP",
    "HOLD",
    "MODES",
    "SILENT",
    "USER_MODES",
    "Decision",
    "applies",
    "choice_types",
    "chosen_mode",
    "decide",
    "declared_mode",
    "device_zone",
    "in_window",
    "keeps_record",
    "mode_of",
    "offers_choice",
    "release_time",
    "spread_offset",
    "user_word",
    "valid_timezone",
    "window_end",
    "window_for",
    "zone_for",
]
