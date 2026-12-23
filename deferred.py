"""Deliveries held by quiet hours, and their release — exactly once, spread out.

``services.process_notification`` calls :func:`defer` instead of a channel
when the recipient's window is open (``quiet_hours.release_time``). The row
keeps the request (variables included — the model is ``access.secret``),
never the rendered letter, and is unique per ``(user_id, channel, key)`` so
a redelivered request defers once.

:func:`release_due` is the other half, run by
``manage.py release_deferred_notifications`` on a schedule (every minute is
fine; it is a no-op with nothing due):

* what expired while held (a type's ``expires``) is settled first, as
  ``expired``: no digest or summary counts it;
* a row is taken with a compare-and-set ``UPDATE … WHERE claimed_at IS
  NULL`` — two releasers never both take it — and deleted once delivered;
  a claim whose process died is taken over after ``DELIVERY_CLAIM_TTL``;
* a recipient whose window is open again (they moved it) is rescheduled,
  not sent — unless the type's mode, asked again (``quiet_hours.decide``), is
  no longer ``hold``: a push that would expire goes out silently, one the
  person turned off meanwhile is dropped;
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
* ``QUIET_HOURS_RELEASE = "summary"`` (0.36.0) replaces that rule for push:
  when a window ends with more than one push held for a recipient, ONE
  digest goes out for all of them, inbox or not, and each held push is
  marked as covered by it (journal ``skipped``/``digested``, feed switch on
  or off; the feed item reads ``summarized``). A single held push, and any
  push of a type declaring ``"summarize": False``, goes out as itself. The digest
  is keyed on the recipient and the window's release instant
  (``quiet-digest:<user>:<release_at>``) in the delivery-claim table, so a
  re-run, a releaser that died half-way or two releasers holding different
  rows of the same window send it once — and a releaser that finds the
  window's digest claimed treats its rows as covered rather than sending
  them one by one. Critical pushes are never held, so never digested;
* with ``FEED_INCLUDE_UNDELIVERED`` the held push row is the feed item and
  every release outcome settles it: sent turns it into the sent row in
  place, a duplicate / spent budget / nothing routed gives it that outcome
  (out of the feed), a switch moved since marks it muted, a failure keeps it
  held until a delivery dropped past expiry marks it failed (out of the
  feed);
* an unknown ``QUIET_HOURS_RELEASE`` releases one by one, as 0.35 did;
* a release that fails keeps its claim, so it is retried once the claim goes
  stale (``DELIVERY_CLAIM_TTL``) rather than on every run, and is dropped
  24 hours past due;
* the replay reuses the request's event id, so the per-channel delivery
  claim (``NotificationDelivery``) is a second gate against a double send;
* a run ends by deleting outdated cancel records (``cancellation.sweep``).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from .cancellation import sweep as sweep_cancel_records
from .capabilities import inbox_on, release_mode
from .conf import notifications_settings
from .outcomes import (
    DIGESTED,
    DUPLICATE,
    FAILED,
    PROVIDER_FAILED,
    QUIET_HOURS,
    SENT,
    SKIPPED,
)

logger = logging.getLogger(__name__)

DIGEST_TYPE = "notifications.digest"

#: Event-id prefix of the one digest per recipient and window end.
WINDOW_DIGEST_PREFIX = "quiet-digest:"


def defer(*, user_id, notification_type: str, channel: str, key: str, priority: str,
          inbox_item_id, request: dict, release_at: dt.datetime) -> bool:
    """Hold one channel delivery until ``release_at``. Returns True when a row
    was written, False when this request was already held."""
    from .inbox import untyped_event_key
    from .models import DeferredDelivery

    event_id = request.get("event_id")
    if event_id and DeferredDelivery.objects.filter(
        user_id=user_id, channel=channel, key=untyped_event_key(event_id),
        notification_type=notification_type,
    ).exists():
        return False  # held before the key named the type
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


def _replay(row, silent: bool = False) -> bool:
    """Send one held delivery on its own channel. True when it went out (or
    the recipient no longer has anything to send it to)."""
    from .services import process_notification

    request = dict(row.request or {})
    feed_item_id = request.pop("feed_item_id", None)
    request.pop("journal_log_id", None)
    result = process_notification(
        notification_type=row.notification_type,
        user_id=str(row.user_id),
        only_channels=[row.channel],
        release=True,
        feed_item_id=feed_item_id,
        silent=silent,
        **request,
    )
    outcome = result.channels.get(row.channel) if result else None
    if outcome is None or outcome.status not in (SENT, FAILED):
        # Not sent and not to be retried (a duplicate of a delivery made
        # elsewhere, a spent budget, no address, nothing routed): the held
        # row takes that outcome and leaves the feed. A sent one was turned
        # into the sent row by the send itself; a failure stays held until
        # it succeeds or expires.
        _settle_feed_rows(
            [row],
            outcome.status if outcome else SKIPPED,
            outcome.reason if outcome else "",
        )
    return not (outcome and outcome.status == FAILED)


def _mute_reason(row) -> str:
    """The switch the recipient moved while this delivery was held, or ""."""
    from .services import _preference_skip_for

    request = row.request or {}
    return _preference_skip_for(
        row.notification_type, str(row.user_id), row.channel, request.get("variables"),
    ) or ""


def _settle_feed_rows(rows, status: str, reason: str, digest_event_id: str = "") -> None:
    """Move the held journal rows of ``rows`` to their outcome: the feed
    item (``FEED_INCLUDE_UNDELIVERED``) or, under ``"summary"``, the plain
    journal row. A no-op for rows held without either: they name no row,
    as in 0.35.

    ``digest_event_id``: the digest that covered these rows, recorded on
    each (``data.digest_event_id``) so reading that digest reads exactly
    them (``feed.read_queryset``)."""
    from .models import NotificationLog
    from .outcomes import DEFERRED

    ids = [
        (r.request or {}).get("feed_item_id") or (r.request or {}).get("journal_log_id")
        for r in rows
    ]
    ids = [i for i in ids if i]
    if not ids:
        return
    held = NotificationLog.objects.filter(id__in=ids, status=DEFERRED)
    if not digest_event_id:
        held.update(status=status, reason=reason)
        return
    for row_id, data in held.values_list("id", "data"):
        NotificationLog.objects.filter(id=row_id, status=DEFERRED).update(
            status=status, reason=reason,
            data={**(data or {}), "digest_event_id": digest_event_id},
        )


def _digest(user_id, rows) -> str:
    """Send the inbox digest of ``rows``: its event id, or "" when it failed."""
    event_id = _row_set_event_id(rows)
    outcome = _send_digest(user_id, rows, len(rows), event_id)
    return "" if outcome and outcome.status == FAILED else event_id


def _row_set_event_id(rows) -> str:
    ids = sorted(str(r.pk) for r in rows)
    return "digest:" + hashlib.sha256("|".join(ids).encode()).hexdigest()[:32]


def _send_digest(user_id, rows, count: int, event_id: str):
    """Send one digest push; the push channel's outcome (None: no push)."""
    from .services import process_notification

    variables = {"count": count}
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
    return result.channels.get("push") if result else None


def _summarizable(notification_type: str) -> bool:
    from .feed import summarizable
    from .routing import get_routing

    return summarizable(get_routing(notification_type))


def _unsummarizable_types() -> list[str]:
    from .routing import registered_types

    return [t for t in registered_types() if not _summarizable(t)]


def digest_routed_to_push() -> bool:
    """Does the digest type route to push? A configuration fact: a summary
    it cannot push is no summary, and its rows go out one by one."""
    from .routing import get_channels

    return "push" in get_channels(DIGEST_TYPE)


def window_digest_event_id(user_id, release_at: dt.datetime) -> str:
    """The one digest of one recipient's window end."""
    instant = release_at.astimezone(dt.timezone.utc).isoformat()
    return f"{WINDOW_DIGEST_PREFIX}{user_id}:{instant}"


def _window_digest_claimed(event_id: str, delivered_only: bool = False) -> bool:
    from .models import NotificationDelivery

    rows = NotificationDelivery.objects.filter(event_id=event_id, channel="push")
    if delivered_only:
        rows = rows.filter(state=NotificationDelivery.DELIVERED)
    return rows.exists()


def _release_window(user_id, release_at, rows, now, counts) -> list:
    """``QUIET_HOURS_RELEASE = "summary"``: one digest for this recipient's
    window end.

    ``rows`` are the held pushes of the window THIS releaser claimed; another
    releaser may hold the rest. Returns the rows to release one by one: a
    window holding a single push and no digest, and every window while the
    digest type is not routed to push (``W016``) — as ``"each"`` would,
    rather than retry a summary that cannot be pushed until the rows expire.
    """
    from .models import DeferredDelivery

    if not digest_routed_to_push():
        return rows
    event_id = window_digest_event_id(user_id, release_at)
    # Counted before the claim is asked: a digest deletes its rows only after
    # its claim exists, so "one row left" with no claim really is one push.
    held = DeferredDelivery.objects.filter(
        user_id=user_id, channel="push", release_at=release_at,
    ).exclude(notification_type__in=_unsummarizable_types()).count()
    if max(held, len(rows)) <= 1 and not _window_digest_claimed(event_id):
        return rows
    try:
        outcome = _send_digest(user_id, rows, max(held, len(rows)), event_id)
    except Exception:
        logger.exception("notifications: digest release failed for %s", user_id)
        outcome = None
        failed = True
    else:
        # No push outcome at all is no delivery: the rows are retried, not
        # marked covered (routed off push was answered above).
        failed = outcome is None or outcome.status == FAILED
    if outcome is not None and outcome.status == SKIPPED and outcome.reason == DUPLICATE:
        if _window_digest_claimed(event_id, delivered_only=True):
            # Another releaser sent this window's digest: these are covered.
            _settle_feed_rows(rows, SKIPPED, DIGESTED, event_id)
            _delete(rows)
            counts["raced"] += len(rows)
        else:
            # Its digest is in flight elsewhere. Hand the rows back for the
            # next run: by then it is delivered (covered) or released (this
            # run's successor sends it).
            DeferredDelivery.objects.filter(
                pk__in=[r.pk for r in rows], claimed_at=now,
            ).update(claimed_at=None)
            counts["raced"] += len(rows)
        return []
    if failed:
        _give_up_or_retry(rows, now, counts)
        return []
    _settle_feed_rows(rows, SKIPPED, DIGESTED, event_id)
    _delete(rows)
    counts["digests"] += 1
    counts["released"] += len(rows)
    return []


def _deadline_profile(row):
    """The held request's profile, its deadline only."""
    from .cancellation import MAX_RING_LIFETIME, cancellable_types
    from .delivery_profile import EXPIRES, profile_of
    from .routing import get_routing

    routing = get_routing(row.notification_type) or {}
    request = row.request or {}
    return profile_of(
        row.notification_type, {k: v for k, v in routing.items() if k == EXPIRES},
        request.get("variables"), request.get("requested_at"),
        max_lifetime=MAX_RING_LIFETIME if row.notification_type in cancellable_types() else None,
    )


def _decide_again(row, now):
    """The quiet-hours decision for a held row whose recipient's window is open."""
    from .quiet_hours import decide
    from .routing import get_routing

    return decide(row.user_id, row.notification_type, get_routing(row.notification_type) or {},
                  row.priority, row.channel, deadline=_deadline_profile(row).deadline, now=now)


def _settle_expired(rows, now, counts) -> list:
    """Release the rows past their deadline on their own (the send refuses and
    journals them); the rest are returned."""
    alive = []
    for row in rows:
        profile = _deadline_profile(row)
        if profile.deadline_invalid or profile.expired():
            _replay_or_retry(row, now, counts)
        else:
            alive.append(row)
    return alive


def _release_into_window(rows, again, now, counts) -> None:
    """The recipient's window is open again: hold on to what is still held, and
    settle one by one what no longer is."""
    from .models import DeferredDelivery
    from .quiet_hours import DROP, HOLD, SILENT

    decided = [(row, _decide_again(row, now).mode) for row in rows]
    counts["rescheduled"] += DeferredDelivery.objects.filter(
        pk__in=[row.pk for row, mode in decided if mode == HOLD]
    ).update(release_at=again, claimed_at=None)
    for row, mode in decided:
        if mode == HOLD:
            continue
        if not _claim(row, now):
            counts["raced"] += 1
            continue
        reason = _mute_reason(row) or (QUIET_HOURS if mode == DROP else "")
        if reason:
            _settle_feed_rows([row], SKIPPED, reason)
            _delete([row])
            counts["muted"] += 1
        else:
            _replay_or_retry(row, now, counts, silent=mode == SILENT)


def _replay_or_retry(row, now, counts, silent: bool = False) -> None:
    try:
        ok = _replay(row, silent)
    except Exception:
        logger.exception("notifications: deferred release failed for %s", row.pk)
        ok = False
    if ok:
        _delete([row])
        counts["released"] += 1
    else:
        _give_up_or_retry([row], now, counts)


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
            _release_into_window(rows, again, now, counts)
            continue
        mine = [r for r in rows if _claim(r, now)]
        counts["raced"] += len(rows) - len(mine)
        muted = []
        for row in mine:
            reason = _mute_reason(row)
            if reason:
                _settle_feed_rows([row], SKIPPED, reason)
                muted.append(row)
        if muted:
            _delete(muted)
            counts["muted"] += len(muted)
        mine = _settle_expired([r for r in mine if r not in muted], now, counts)
        pushes = [r for r in mine if r.channel == "push"]
        others = [r for r in mine if r.channel != "push"]
        summary = release_mode() == "summary"
        if summary:
            windows: dict = {}
            singles = []
            for row in pushes:
                if _summarizable(row.notification_type):
                    windows.setdefault(row.release_at, []).append(row)
                else:
                    singles.append(row)
            pushes = singles + [
                single
                for release_at, held in windows.items()
                for single in _release_window(user_id, release_at, held, now, counts)
            ]
        # The digest points at the inbox: none while the inbox axis is off.
        inboxed = [r for r in pushes if r.inbox_item_id] if inbox_on() else []
        if (
            not summary
            and len(inboxed) > 1
            and release_mode() == "digest"
        ):
            try:
                digest_event_id = _digest(user_id, inboxed)
            except Exception:
                logger.exception("notifications: digest release failed for %s", user_id)
                digest_event_id = ""
            if digest_event_id:
                _settle_feed_rows(inboxed, SKIPPED, DIGESTED, digest_event_id)
                _delete(inboxed)
                counts["digests"] += 1
                counts["released"] += len(inboxed)
            else:
                _give_up_or_retry(inboxed, now, counts)
            pushes = [r for r in pushes if r not in inboxed]
        for row in pushes + others:
            _replay_or_retry(row, now, counts)
    sweep_cancel_records()
    return counts


#: A held delivery that still fails this long after it was due is dropped:
#: the inbox already has the item, and a day-old push is noise.
EXPIRE_AFTER = dt.timedelta(hours=24)


def _give_up_or_retry(rows, now, counts) -> None:
    stale = [r for r in rows if r.release_at < now - EXPIRE_AFTER]
    fresh = [r for r in rows if r not in stale]
    if stale:
        logger.warning("notifications: dropping %d held deliveries failing past expiry", len(stale))
        _settle_feed_rows(stale, FAILED, PROVIDER_FAILED)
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


__all__ = ["DIGEST_TYPE", "defer", "release_due", "window_digest_event_id"]
