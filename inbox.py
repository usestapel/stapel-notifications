"""The inbox: one row per notification a recipient was sent, whatever the channels did.

Written by ``services.process_notification`` for every request of an
inbox-enabled type (``categories.inbox_enabled``) BEFORE any channel is
tried, so a muted category, quiet hours, a missing device or a provider
outage change what is delivered and never what the person can read. Read at
``GET inbox/``; counted at ``GET inbox/unread-count/``; marked at
``POST inbox/read/``.

Idempotent by the database: ``(user_id, idempotency_key)`` is unique, and
the key is the type and the bus event id (``event+<type length>:<type>:<id>``) — per type,
as the per-channel delivery claim is — so a redelivered request returns the row
it already wrote and its push names that row. ``dedup_key`` is a window the intake enforces
(``dedup_ttl``), not an identity: a request it lets through is new, and gets
a new row. Only a call with no event id falls back to the ``dedup_key``.

Live: ``inbox.new`` / ``inbox.read`` on the recipient's own
``notifications:user:<id>`` stream (``realtime.py``), best-effort, after
commit; the row is the truth.
"""
from __future__ import annotations

import datetime as dt
import logging
import uuid

from django.db import IntegrityError, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

#: Upper bound on ``ids`` in one mark-as-read call (the feed's own bound).
MAX_READ_IDS = 500


def idempotency_key(notification_type: str, dedup_key, event_id) -> str:
    """The row's identity for one recipient: type and event, else dedup key.

    Per type, because one event may notify one person with several types.
    ``event+`` is a prefix no typeless key (``untyped_event_key``) has, and
    the type's length keeps a ``:`` in the event id from reading as a type.
    Also the key of a quiet-hours hold (``deferred.defer``).
    """
    if event_id:
        return f"event+{len(notification_type)}:{notification_type}:{event_id}"[:320]
    if isinstance(dedup_key, str) and dedup_key:
        return f"dedup:{notification_type}:{dedup_key}"[:320]
    return f"once:{uuid.uuid4()}"


def untyped_event_key(event_id) -> str:
    """The key 0.36.0 and older stored for an event, with no type in it. Rows
    carrying it are matched by it AND their ``notification_type``."""
    return f"event:{event_id}"[:320]


def canonical_key(key: str, notification_type: str, event_id) -> str:
    """A stored key in today's format, to compare rows of both formats."""
    if event_id and key == untyped_event_key(event_id):
        return idempotency_key(notification_type, None, event_id)
    return key


def record(*, user_id, notification_type: str, meta, title: str, body: str,
           url: str, data: dict, key: str, event_id) -> tuple[object, bool]:
    """Write the inbox row, or return the one this key already wrote.

    Returns ``(item, created)``. Safe under concurrent redelivery: the
    insert runs in a savepoint and a uniqueness collision reads the winner.
    """
    from .models import InboxItem

    fields = dict(
        notification_type=notification_type,
        category=meta.category,
        priority=meta.priority,
        scope_key=meta.scope_key,
        object_type=meta.object_type,
        object_id=meta.object_id,
        title=(title or "")[:255],
        body=body or "",
        url=(url or "")[:2048],
        data=data or {},
        event_id=str(event_id or "")[:255],
    )
    existing = InboxItem.objects.filter(user_id=user_id, idempotency_key=key).first()
    if existing is None and event_id:
        existing = InboxItem.objects.filter(
            user_id=user_id, idempotency_key=untyped_event_key(event_id),
            notification_type=notification_type,
        ).first()
    if existing is not None:
        return existing, False
    try:
        with transaction.atomic():
            item = InboxItem.objects.create(user_id=user_id, idempotency_key=key, **fields)
    except IntegrityError:
        item = InboxItem.objects.filter(user_id=user_id, idempotency_key=key).first()
        if item is None:  # pragma: no cover - the collision was on another constraint
            raise
        return item, False
    _broadcast_new(item)
    return item, True


def queryset(user_id, *, category: str | None = None, scope_key: str | None = None,
             unread: bool = False):
    from .models import InboxItem

    rows = InboxItem.objects.filter(user_id=user_id)
    if category is not None:
        rows = rows.filter(category=category)
    if scope_key is not None:
        rows = rows.filter(scope_key=scope_key)
    if unread:
        rows = rows.filter(read_at__isnull=True)
    return rows


def unread_count(user_id, *, scope_key: str | None = None) -> int:
    if not user_id:
        return 0
    return queryset(user_id, scope_key=scope_key, unread=True).count()


def unread_by_category(user_id, *, scope_key: str | None = None) -> dict[str, int]:
    from django.db.models import Count

    if not user_id:
        return {}
    rows = (
        queryset(user_id, scope_key=scope_key, unread=True)
        .values("category")
        .annotate(n=Count("id"))
        .order_by("category")
    )
    return {row["category"]: row["n"] for row in rows}


def mark_read(user_id, *, ids=None, all_items: bool = False,
              category: str | None = None, scope_key: str | None = None) -> tuple[int, int]:
    """Move rows to read. Returns ``(marked, unread_count_after)``.

    ``marked`` counts what changed; a repeat marks 0. Foreign and unknown ids
    are not matched and not reported.
    """
    if not user_id:
        return 0, 0
    unread = queryset(user_id, category=category, scope_key=scope_key, unread=True)
    if not all_items:
        unread = unread.filter(id__in=list(ids or []))
    with transaction.atomic():
        marked_ids = [] if all_items else list(unread.values_list("id", flat=True))
        marked = unread.update(read_at=timezone.now())
    remaining = unread_count(user_id)
    if marked:
        _broadcast_read(user_id, marked_ids, all_items, remaining)
    return marked, remaining


#: Rows one retention DELETE removes: a first run over a large inbox is many
#: short transactions, not one long lock.
PRUNE_BATCH = 1000


def prune(older_than_days: int, *, now: dt.datetime | None = None, commit: bool = True,
          batch: int = PRUNE_BATCH) -> int:
    """Delete inbox rows older than ``older_than_days``, ``batch`` at a time.
    Returns the count."""
    from .models import InboxItem

    if older_than_days <= 0:
        return 0
    cutoff = (now or timezone.now()) - dt.timedelta(days=older_than_days)
    rows = InboxItem.objects.filter(created_at__lt=cutoff)
    if not commit:
        return rows.count()
    total = 0
    while True:
        ids = list(rows.order_by().values_list("id", flat=True)[:batch])
        if not ids:
            return total
        deleted, _ = InboxItem.objects.filter(id__in=ids).delete()
        total += int(deleted)


def item_payload(item) -> dict:
    """The row as both the REST page and the socket carry it."""
    from .telemetry import client_data

    return {
        "id": str(item.id),
        "notification_type": item.notification_type,
        "category": item.category,
        "priority": item.priority,
        "title": item.title,
        "body": item.body,
        "url": item.url or None,
        "scope_key": item.scope_key or None,
        "object_type": item.object_type or None,
        "object_id": item.object_id or None,
        "data": client_data(item.data),
        "created_at": item.created_at.isoformat(),
        "read_at": item.read_at.isoformat() if item.read_at else None,
    }


def _broadcast_new(item) -> None:
    from .capabilities import inbox_on

    if not inbox_on():
        return
    try:
        from stapel_core.comm import signal

        from .realtime import SIGNAL_INBOX_NEW, user_stream

        signal(user_stream(item.user_id), SIGNAL_INBOX_NEW, item_payload(item))
    except Exception:  # pragma: no cover - a courtesy never breaks a caller
        logger.debug("notifications: inbox signal skipped for %s", item.user_id)


def _broadcast_read(user_id, ids, all_items: bool, unread: int) -> None:
    from .capabilities import inbox_on

    if not inbox_on():
        return
    try:
        from stapel_core.comm import signal

        from .realtime import SIGNAL_INBOX_READ, feed_read_payload, user_stream

        signal(user_stream(user_id), SIGNAL_INBOX_READ, feed_read_payload(ids, all_items, unread))
    except Exception:  # pragma: no cover - a courtesy never breaks a caller
        logger.debug("notifications: inbox read signal skipped for %s", user_id)


__all__ = [
    "MAX_READ_IDS",
    "idempotency_key",
    "item_payload",
    "mark_read",
    "prune",
    "queryset",
    "record",
    "unread_by_category",
    "unread_count",
]
