"""The two inbound seams that have a bus-command shape AND an in-process shape.

``notification.requested`` (``stapel_core.notifications.request_notification``)
is a bus publish, not a comm action. On a broker the ``consume_notifications``
command reads it; on an in-process bus no command can run (core refuses to
start one), so this module subscribes the same handler to the bus itself.
``profile.changed`` arrives as a comm action (``actions.py``) and from the
legacy ``consume_profiles`` topic; both call :func:`sync_profile_preferences`.

One function per seam, called by every transport, so the paths cannot drift.
"""
from __future__ import annotations

import logging
import uuid

from stapel_core.kafka.events import EventType
from stapel_core.kafka.topics import TOPIC_NOTIFICATION_REQUESTED

from .outcomes import (
    CANCELLED,
    COLLAPSE_INVALID,
    CATEGORY_MUTED,
    DEFERRED,
    DUPLICATE,
    EXPIRED,
    FAILED,
    NO_ADDRESS,
    PREFERENCE_OFF,
    QUIET_HOURS,
    SENT,
    SKIPPED,
    DispatchResult,
)

logger = logging.getLogger(__name__)

_DEDUP_PREFIX = "stapel_notifications:dedup"


def dedup_cache_key(notification_type: str, dedup_key: str) -> str:
    """The cache key a ``(notification_type, dedup_key)`` claim is held under."""
    return f"{_DEDUP_PREFIX}:{notification_type}:{dedup_key}"


def _dedup_window(payload: dict) -> int:
    from .conf import notifications_settings

    ttl = payload.get("dedup_ttl")
    if isinstance(ttl, int) and not isinstance(ttl, bool) and ttl > 0:
        return ttl
    return int(notifications_settings.DEDUP_DEFAULT_TTL)


def _claim_dedup(notification_type: str, payload: dict) -> tuple[str, str] | None:
    """Claim the request's dedup key.

    Returns ``(cache key, owner token)``, ``("", "")`` when the request
    carries no key, or ``None`` when the key is already claimed. The token
    is the stored value, so a release deletes only this request's claim.
    """
    from django.core.cache import cache

    dedup_key = payload.get("dedup_key")
    if not (isinstance(dedup_key, str) and dedup_key):
        return "", ""
    key = dedup_cache_key(notification_type, dedup_key)
    token = uuid.uuid4().hex
    if cache.add(key, token, _dedup_window(payload)):
        return key, token
    return None


def handle_notification_requested(event) -> None:
    """Dispatch one ``notification.requested`` envelope (any transport)."""
    from .services import process_notification

    if event.event_type != EventType.NOTIFICATION_REQUESTED:
        logger.warning(
            "Unknown event type: %s (event_id=%s)", event.event_type, event.event_id
        )
        return
    payload = event.payload or {}
    notification_type = payload.get("notification_type")
    if not notification_type:
        logger.error(
            "Notification event missing notification_type (event_id=%s)",
            event.event_id,
        )
        return
    claim = _claim_dedup(notification_type, payload)
    if claim is None:
        logger.info(
            "Skipping notification: type=%s, dedup_key already delivered "
            "within its window (event_id=%s)",
            notification_type, event.event_id,
        )
        return
    logger.info(
        "Processing notification: type=%s, event_id=%s",
        notification_type, event.event_id,
    )
    try:
        result = _process(process_notification, notification_type, payload, event)
    except Exception:
        _release(claim)
        raise
    if claim[0] and not _claim_survives(result, notification_type, payload):
        logger.info(
            "Releasing dedup claim: type=%s reached nobody and nothing was "
            "decided (event_id=%s); the same request may be made again",
            notification_type, event.event_id,
        )
        _release(claim)


def _release(claim: tuple[str, str]) -> None:
    """A request that was not delivered must stay deliverable: a repeat
    inside the window would otherwise be swallowed as a duplicate of
    nothing.

    Deletes the key only while it still holds this request's token: when
    processing outlived the window, the key may already belong to a later
    request that delivered. The read and the delete are two cache calls, so
    this narrows that window rather than closing it.
    """
    key, token = claim
    if not key:
        return
    from django.core.cache import cache

    if cache.get(key) == token:
        cache.delete(key)


#: Skips that are the recipient's decision or another delivery's, that the
#: occurrence is over, or that left a feed item (an unfilled tag): repeating the
#: request must not send it or list it again, so these keep the claim.
_DECIDED_SKIPS = frozenset({
    PREFERENCE_OFF, CATEGORY_MUTED, QUIET_HOURS, DUPLICATE, EXPIRED, CANCELLED,
    COLLAPSE_INVALID,
})


def _claim_survives(result, notification_type: str, payload: dict) -> bool:
    """Does this outcome keep the dedup key taken?

    Yes when the request wrote an inbox row (keyed on the event, so a repeat
    would write a second one), when any channel delivered, is held for
    later (quiet hours, or a parked dispatch the contact reconcile will
    send), was suppressed by the recipient's own switch, or failed in a way
    that may still have delivered (a timeout). No when every channel missed
    for a reason a later identical request could get past — no channel ran
    at all (an unregistered type), no address, a spent send budget, a
    provider that refused or is unconfigured. A result this module cannot
    read (a host that replaced the dispatcher) keeps the claim.
    """
    if not isinstance(result, DispatchResult):
        return True
    if result.inbox_item_id:
        return True
    for outcome in result.channels.values():
        if outcome.status in (SENT, DEFERRED):
            return True
        if outcome.status == FAILED and _may_have_delivered(outcome.error):
            return True
        if outcome.status == SKIPPED and outcome.reason in _DECIDED_SKIPS:
            return True
        if outcome.status == SKIPPED and outcome.reason == NO_ADDRESS and _parked(
            notification_type, payload
        ):
            return True
    return False


def _may_have_delivered(error) -> bool:
    """Is the provider's answer unknown (a timeout), not a refusal?"""
    from .code_delivery import UNKNOWN, classify_failure

    return classify_failure(error)[0] == UNKNOWN


def _parked(notification_type: str, payload: dict) -> bool:
    """Was a no-address skip of this request parked for a later send?"""
    from .contact_gap import is_retry_eligible

    return bool(payload.get("user_id")) and is_retry_eligible(notification_type)


def _process(process_notification, notification_type: str, payload: dict, event):
    return process_notification(
        notification_type=notification_type,
        user_id=payload.get("user_id"),
        variables=payload.get("variables", {}),
        email=payload.get("email"),
        phone=payload.get("phone"),
        telegram_chat_id=payload.get("telegram_chat_id"),
        language=payload.get("language"),
        event_id=event.event_id,
        content_html=payload.get("content_html"),
        content_text=payload.get("content_text"),
        # The inbox row's idempotency key (inbox.idempotency_key): only when
        # the caller set one, so a call shape without it is unchanged.
        **({"dedup_key": payload["dedup_key"]} if payload.get("dedup_key") else {}),
        # The event's own time, the same on every redelivery: what a type's
        # ``expires`` counts from. Only for a type that declares one.
        **_requested_at(notification_type, event),
    )


def _requested_at(notification_type: str, event) -> dict:
    from .delivery_profile import EXPIRES
    from .routing import get_routing

    stamp = getattr(event, "timestamp", None)
    if EXPIRES not in (get_routing(notification_type) or {}) or not stamp:
        return {}
    return {"requested_at": stamp / 1000}


def _deliver_after_commit(event) -> None:
    """The in-process subscriber: send once the publisher's work is durable.

    MemoryBus calls subscribers synchronously inside ``publish()``, i.e.
    inside the caller's request and often inside its transaction. Deferring
    to ``on_commit`` keeps a rolled-back request from mailing anybody and
    keeps the provider call out of the caller's transaction; outside a
    transaction it runs at once. ``robust`` logs a failed send instead of
    raising it into the caller's commit.
    """
    from django.db import transaction

    transaction.on_commit(
        lambda: handle_notification_requested(event), robust=True
    )


def ensure_in_process_consumer(bus=None) -> bool:
    """Subscribe the notification handler for an in-process bus.

    Uses core's persistent subscription (``subscribe_in_process``): it
    survives ``reset_bus()`` and ``MemoryBus.clear()`` and is inert on a
    broker, where the ``consume_notifications`` command reads the topic.
    Idempotent. Returns True when the topic is delivered in this process.
    """
    from stapel_core.bus import carries_in_process, subscribe_in_process

    subscribe_in_process(TOPIC_NOTIFICATION_REQUESTED, _deliver_after_commit)
    return carries_in_process(TOPIC_NOTIFICATION_REQUESTED, bus)


def sync_profile_preferences(payload: dict) -> bool:
    """Apply a profile's channel switches to ``UserNotificationSettings``.

    Returns True when a row was written. The pairs are the channel
    REGISTRY's, not a literal list: a host channel's switch is synced too.
    The recipient's language is not mirrored (asked of profiles at send
    time, see language.py).
    """
    from django.core.exceptions import ValidationError

    from .models import UserNotificationSettings
    from .services import _MODEL_PREF_FIELDS, valid_pref_fields

    user_id = (payload or {}).get("user_id")
    if not user_id:
        return False

    defaults = {}
    channel_preferences = {}
    for field in sorted(valid_pref_fields()):
        if field not in payload:
            continue
        if field in _MODEL_PREF_FIELDS:
            defaults[field] = bool(payload[field])
        else:
            channel_preferences[field] = bool(payload[field])
    if not defaults and not channel_preferences:
        return False

    try:
        if channel_preferences:
            existing = (
                UserNotificationSettings.objects
                .filter(user_id=user_id)
                .values_list("channel_preferences", flat=True)
                .first()
            ) or {}
            defaults["channel_preferences"] = {**existing, **channel_preferences}
        UserNotificationSettings.objects.update_or_create(
            user_id=user_id, defaults=defaults,
        )
    except (TypeError, ValueError, ValidationError):
        logger.error("profile.changed with an unusable user id")
        return False
    logger.info("Synced notification settings for user %s", user_id)
    return True
