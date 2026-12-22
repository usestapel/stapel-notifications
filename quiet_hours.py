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
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .conf import notifications_settings

logger = logging.getLogger(__name__)

UTC = dt.timezone.utc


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


def window_for(user_id):
    """``(start, end, zone)`` when the recipient has an enabled, non-empty
    window, else None."""
    from .models import QuietHours

    if not user_id:
        return None
    row = QuietHours.objects.filter(user_id=user_id, enabled=True).first()
    if row is None or row.start == row.end:
        return None
    return row.start, row.end, zone_for(user_id, row.timezone)


def release_time(user_id, now: dt.datetime | None = None) -> dt.datetime | None:
    """When a delivery requested ``now`` may go out, or None for "now".

    None when the recipient has no enabled window or ``now`` is outside it.
    """
    from django.utils import timezone

    now = now or timezone.now()
    window = window_for(user_id)
    if window is None:
        return None
    start, end, zone = window
    if not in_window(now, start, end, zone):
        return None
    return window_end(now, end, zone) + spread_offset(user_id)


def applies(routing: dict | None, priority: str, channel: str) -> bool:
    """May quiet hours hold this delivery back at all?

    Not for a channel outside ``QUIET_HOURS_CHANNELS``; not for
    security-class mail (a passcode is awaited, not unsolicited); not for a
    type that declares ``"quiet_hours": False``; not for critical priority
    while ``CRITICAL_BYPASSES_QUIET_HOURS`` holds.
    """
    from .routing import SECURITY_GROUPS

    routing = routing or {}
    if channel not in (notifications_settings.QUIET_HOURS_CHANNELS or []):
        return False
    if routing.get("group") in SECURITY_GROUPS or routing.get("security"):
        return False
    if routing.get("quiet_hours") is False:
        return False
    if priority == "critical" and notifications_settings.CRITICAL_BYPASSES_QUIET_HOURS:
        return False
    return True


__all__ = [
    "applies",
    "device_zone",
    "in_window",
    "release_time",
    "spread_offset",
    "valid_timezone",
    "window_end",
    "window_for",
    "zone_for",
]
