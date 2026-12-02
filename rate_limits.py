"""Per-destination send budgets — the abuse guard for address-keyed channels.

A type may declare how often one destination (a phone number, an address)
may receive it::

    "workspace.invitation.phone": {
        "channels": ["sms"], ...,
        "destination_limits": [[3, 3600], [10, 86400]],   # 3/hour, 10/day
    }

Counted from the journal: ``sent`` rows of this type on this channel to this
recipient inside each window. A spent budget skips the channel with reason
``rate_limited`` — it is not a failure to retry. Types without the key are
not limited here (0.31 behaviour); a producer's own cooldown remains its
first line. Under true concurrency two sends may both see the last free
slot; the bound is exact for sequential traffic and off by at most the
number of in-flight sends otherwise.
"""
from __future__ import annotations

import datetime as dt
import logging

logger = logging.getLogger(__name__)


def limits_of(routing: dict | None) -> list[tuple[int, int]]:
    raw = (routing or {}).get("destination_limits") or []
    out = []
    for item in raw:
        try:
            count, seconds = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if count >= 0 and seconds > 0:
            out.append((count, seconds))
    return out


def budget_spent(notification_type: str, routing: dict | None, channel: str,
                 recipient: str, now: dt.datetime | None = None) -> bool:
    """True when ``recipient`` already received this type its allowed number
    of times in any declared window."""
    from django.utils import timezone

    from .models import NotificationLog

    limits = limits_of(routing)
    if not limits or not recipient or recipient == "unknown":
        return False
    now = now or timezone.now()
    rows = NotificationLog.objects.filter(
        notification_type=notification_type,
        channel=channel,
        recipient=recipient,
        status="sent",
    )
    for count, seconds in limits:
        if rows.filter(created_at__gte=now - dt.timedelta(seconds=seconds)).count() >= count:
            return True
    return False


__all__ = ["budget_spent", "limits_of"]
