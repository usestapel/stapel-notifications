"""Deliveries held by quiet hours, and their release — exactly once, spread out.

``services.process_notification`` calls :func:`defer` instead of a channel
when the recipient's window is open (``quiet_hours.release_time``). The row
keeps the request (variables included — the model is ``access.secret``),
never the rendered letter, and is unique per ``(user_id, channel, key)`` so
a redelivered request defers once.

:func:`release_due` is the other half, run by
``manage.py release_deferred_notifications`` on a schedule (every minute is
fine; it is a no-op with nothing due):

* a row is taken with a compare-and-set ``UPDATE … WHERE claimed_at IS
  NULL`` — two releasers never both take it — and deleted once delivered;
  a claim whose process died is taken over after ``DELIVERY_CLAIM_TTL``;
* a recipient whose window is open again (they moved it) is rescheduled,
  not sent;
* the recipient's switches are asked again: a group or category switched off
  while the delivery was held drops it (counted ``muted``) — the inbox row
  stays;
* ``QUIET_HOURS_RELEASE = "digest"`` sends one push per recipient when
  several pushes that are IN THE INBOX are due (``notifications.digest``: "N
  new notifications", opening ``INBOX_URL``). A held push of a type without
  an inbox row is released as itself — a digest pointing at an inbox that
  does not hold it would be the only trace of it. ``"each"`` sends them all.
  With ``NOTIFICATIONS_INBOX`` off there is no digest: each push is itself.
  Other channels are always released one by one;
* a release that fails keeps its claim, so it is retried once the claim goes
  stale (``DELIVERY_CLAIM_TTL``) rather than on every run, and is dropped
  24 hours past due;
* the replay reuses the request's event id, so the per-channel delivery
  claim (``NotificationDelivery``) is a second gate against a double send.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from .capabilities import inbox_on
from .conf import notifications_settings

logger = logging.getLogger(__name__)

DIGEST_TYPE = "notifications.digest"


def defer(*, user_id, notification_type: str, channel: str, key: str, priority: str,
          inbox_item_id, request: dict, release_at: dt.datetime) -> bool:
    """Hold one channel delivery until ``release_at``. Returns True when a row
    was written, False when this request was already held."""
    from .models import DeferredDelivery

    try:
        with transaction.atomic():
            DeferredDelivery.objects.create(
                user_id=user_id,
                notification_type=notification_type,
                channel=channel,
                key=key[:320],
                priority=priority,
                inbox_item_id=inbox_item_id,
                request=request,
                release_at=release_at,
            )
    except IntegrityError:
        return False
    return True


def _claimable(now):
    from django.db.models import Q

    from .models import DeferredDelivery

    stale = now - dt.timedelta(seconds=int(notifications_settings.DELIVERY_CLAIM_TTL or 900))
    return DeferredDelivery.objects.filter(release_at__lte=now).filter(
        Q(claimed_at__isnull=True) | Q(claimed_at__lt=stale)
    )


def _claim(row, now) -> bool:
    """Compare-and-set on the claim the row was read with."""
    from .models import DeferredDelivery

    return bool(
        DeferredDelivery.objects.filter(pk=row.pk, claimed_at=row.claimed_at)
        .update(claimed_at=now)
    )


def _replay(row) -> bool:
    """Send one held delivery on its own channel. True when it went out (or
    the recipient no longer has anything to send it to)."""
    from .outcomes import FAILED
    from .services import process_notification

    request = dict(row.request or {})
    result = process_notification(
        notification_type=row.notification_type,
        user_id=str(row.user_id),
        only_channels=[row.channel],
        release=True,
        **request,
    )
    outcome = result.channels.get(row.channel) if result else None
    return not (outcome and outcome.status == FAILED)


def _muted_since(row) -> bool:
    """Did the recipient switch this delivery off while it was held?"""
    from .services import _preference_skip_for

    request = row.request or {}
    return bool(_preference_skip_for(
        row.notification_type, str(row.user_id), row.channel, request.get("variables"),
    ))


def _digest(user_id, rows) -> bool:
    from .outcomes import FAILED
    from .services import process_notification

    ids = sorted(str(r.pk) for r in rows)
    event_id = "digest:" + hashlib.sha256("|".join(ids).encode()).hexdigest()[:32]
    variables = {"count": len(rows)}
    if notifications_settings.INBOX_URL:
        variables["push_url"] = notifications_settings.INBOX_URL
    language = next(
        ((r.request or {}).get("language") for r in rows if (r.request or {}).get("language")),
        None,
    )
    result = process_notification(
        notification_type=DIGEST_TYPE,
        user_id=str(user_id),
        variables=variables,
        language=language,
        event_id=event_id,
        release=True,
    )
    outcome = result.channels.get("push") if result else None
    return not (outcome and outcome.status == FAILED)


def release_due(now: dt.datetime | None = None, limit: int = 1000) -> dict[str, int]:
    """Release every held delivery that is due. Returns counts."""
    from .quiet_hours import release_time

    now = now or timezone.now()
    counts = {"released": 0, "digests": 0, "rescheduled": 0, "failed": 0, "raced": 0,
              "expired": 0, "muted": 0}
    due = list(_claimable(now).order_by("release_at", "created_at")[:limit])
    by_user: dict = {}
    for row in due:
        by_user.setdefault(row.user_id, []).append(row)

    for user_id, rows in by_user.items():
        again = release_time(user_id, now)
        if again is not None:
            from .models import DeferredDelivery

            counts["rescheduled"] += DeferredDelivery.objects.filter(
                pk__in=[r.pk for r in rows]
            ).update(release_at=again, claimed_at=None)
            continue
        mine = [r for r in rows if _claim(r, now)]
        counts["raced"] += len(rows) - len(mine)
        muted = [r for r in mine if _muted_since(r)]
        if muted:
            _delete(muted)
            counts["muted"] += len(muted)
        mine = [r for r in mine if r not in muted]
        pushes = [r for r in mine if r.channel == "push"]
        others = [r for r in mine if r.channel != "push"]
        # The digest points at the inbox: none while the inbox axis is off.
        inboxed = [r for r in pushes if r.inbox_item_id] if inbox_on() else []
        if (
            len(inboxed) > 1
            and (notifications_settings.QUIET_HOURS_RELEASE or "digest") == "digest"
        ):
            try:
                ok = _digest(user_id, inboxed)
            except Exception:
                logger.exception("notifications: digest release failed for %s", user_id)
                ok = False
            if ok:
                _delete(inboxed)
                counts["digests"] += 1
                counts["released"] += len(inboxed)
            else:
                _give_up_or_retry(inboxed, now, counts)
            pushes = [r for r in pushes if r not in inboxed]
        for row in pushes + others:
            try:
                ok = _replay(row)
            except Exception:
                logger.exception("notifications: deferred release failed for %s", row.pk)
                ok = False
            if ok:
                _delete([row])
                counts["released"] += 1
            else:
                _give_up_or_retry([row], now, counts)
    return counts


#: A held delivery that still fails this long after it was due is dropped:
#: the inbox already has the item, and a day-old push is noise.
EXPIRE_AFTER = dt.timedelta(hours=24)


def _give_up_or_retry(rows, now, counts) -> None:
    stale = [r for r in rows if r.release_at < now - EXPIRE_AFTER]
    fresh = [r for r in rows if r not in stale]
    if stale:
        logger.warning("notifications: dropping %d held deliveries failing past expiry", len(stale))
        _delete(stale)
        counts["expired"] += len(stale)
    if fresh:
        # The claim is kept: the row becomes claimable again once it is
        # older than DELIVERY_CLAIM_TTL — a back-off, where releasing it
        # here retried a dead provider (and journalled the failure) on every
        # run for a day.
        counts["failed"] += len(fresh)


def _delete(rows) -> None:
    from .models import DeferredDelivery

    DeferredDelivery.objects.filter(pk__in=[r.pk for r in rows]).delete()


__all__ = ["DIGEST_TYPE", "defer", "release_due"]
