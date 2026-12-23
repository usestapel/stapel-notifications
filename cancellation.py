"""Taking a notification back: "this ring is over".

Two declarations on a type, both naming the type they end and both sharing
its ``collapse`` tag:

``"cancels": "<type>"``
    Remove without a replacement. The type is a message to devices, not to a
    person: a data-only push, no journal row, no feed or inbox item, no
    preference, quiet-hours or budget check.
``"supersedes": "<type>"``
    Replace. An ordinary notification that also ends the other one: its push
    takes the banner's place under the same tag, and a device it does not
    reach gets the bare cancel instead.

Either one ends the target for this person and tag:

* a delivery still held is deleted; its feed and inbox items are marked read;
* a cancel goes to exactly the devices the target's push was SENT to
  (``NotificationLog.device_outcomes``), each at most once. A target that was
  held, muted, expired or never sent went nowhere, so nothing is sent;
* a cancel lives no longer than the target could still be delivered. A push
  service accepts a push for a device that is offline, so "sent" is not
  "displayed": a cancel that outlived the target could be the only thing such
  a device receives. Past the target's deadline no cancel is sent at all;
* a target that arrives late (reordering, a redelivery, a send in flight) is
  stopped by a tombstone, ``TOMBSTONE_TTL`` = 86400 s. Rule: it outlives any
  target. A cancellable type must declare ``expires`` (``checks.E014``) and
  its deadline is capped at ``MAX_RING_LIFETIME`` (23 h) after the original
  request, so a target that arrives once the tombstone is gone is past its
  own deadline.

Tombstones and per-device cancel claims are rows of the delivery-claim table
under this module's own ``cancel:`` / ``cancel-push:`` ids. A new tombstone
deletes the outdated rows of its own occurrence; the quiet-hours release run
deletes the rest, a batch at a time (``sweep``).
"""
from __future__ import annotations

import datetime as dt
import logging

from django.db.models import Q
from django.utils import timezone

from .delivery import claim, confirm, release
from .delivery_profile import (
    CANCELS,
    SUPERSEDES,
    DeliveryProfile,
    now_epoch,
    profile_of,
    tag_ref,
)
from .models import DeferredDelivery, InboxItem, NotificationDelivery, NotificationLog
from .outcomes import (
    CANCEL_UNSUPPORTED,
    CANCELLED,
    DUPLICATE,
    EXPIRED,
    FAILED,
    NO_ADDRESS,
    NOT_SHOWN,
    PROVIDER_FAILED,
    PROVIDER_UNCONFIGURED,
    PUSH_DATA_TOO_LARGE,
    SENT,
    SKIPPED,
    ChannelOutcome,
    DispatchResult,
)

logger = logging.getLogger(__name__)

TOMBSTONE_TTL = 24 * 3600
#: One hour less, for clock differences between the requester and this service.
MAX_RING_LIFETIME = TOMBSTONE_TTL - 3600

_TOMBSTONE = "cancel:"
_DEVICE_CLAIM = "cancel-push:"

#: Journal/inbox ``data`` key holding ``tag_ref`` of a cancellable row
#: (``telemetry.INTERNAL_KEYS``: never a caller's, never shown to a client).
TAG_REF_KEY = "push_tag_ref"
#: Unix seconds after which the row's push can no longer be delivered; the
#: second one for web, where ``PUSH_WEB_TTL`` may end it sooner.
DEADLINE_KEY = "push_deadline"
WEB_DEADLINE_KEY = "push_web_deadline"

#: Outdated rows one ``sweep`` deletes.
SWEEP_BATCH = 1000


def facts(profile: DeliveryProfile) -> dict:
    """What the row of a cancellable push keeps for its cancel. Asked before
    the push is sent, so the web deadline is never later than the push's own."""
    from .push_payload import configured_web_ttl

    kept: dict = {TAG_REF_KEY: tag_ref(profile.tag)}
    if profile.deadline is not None:
        kept[DEADLINE_KEY] = profile.deadline
        web_ttl = configured_web_ttl()
        if web_ttl:
            kept[WEB_DEADLINE_KEY] = min(profile.deadline, now_epoch() + web_ttl)
    return kept


def is_cancel(routing: dict | None) -> bool:
    return bool((routing or {}).get(CANCELS))


def cancellable_types() -> frozenset[str]:
    """Every type some registered type cancels or supersedes."""
    from .routing import _effective_types

    return frozenset(
        str(target) for routing in _effective_types().values()
        for target in ((routing or {}).get(CANCELS), (routing or {}).get(SUPERSEDES))
        if target
    )


def is_over(user_id, notification_type: str, tag: str) -> bool:
    """Was this occurrence cancelled or superseded already?"""
    return NotificationDelivery.objects.filter(
        event_id=f"{_TOMBSTONE}{notification_type}:{tag_ref(tag)}",
        channel="push", recipient=str(user_id), created_at__gt=_cutoff(),
    ).exists()


def close(user_id, target: str, tag: str) -> None:
    """End ``target`` for this person: tombstone, held rows, feed and inbox."""
    # Outdated rows of this very occurrence would pass for new ones.
    NotificationDelivery.objects.filter(
        event_id__in=[f"{prefix}{target}:{tag_ref(tag)}" for prefix in (_TOMBSTONE, _DEVICE_CLAIM)],
        channel="push", recipient=str(user_id), created_at__lte=_cutoff(),
    ).delete()
    NotificationDelivery.objects.get_or_create(
        event_id=f"{_TOMBSTONE}{target}:{tag_ref(tag)}", channel="push",
        recipient=str(user_id), template_version="",
        defaults={"state": NotificationDelivery.DELIVERED},
    )
    _drop_held(user_id, target, tag)
    _mark_read(user_id, target, tag)


def sweep() -> int:
    """Delete up to ``SWEEP_BATCH`` outdated rows of this module; how many."""
    ours = Q(event_id__startswith=_TOMBSTONE) | Q(event_id__startswith=_DEVICE_CLAIM)
    outdated = list(
        NotificationDelivery.objects.filter(ours, created_at__lte=_cutoff())
        .order_by().values_list("pk", flat=True)[:SWEEP_BATCH]
    )
    if outdated:
        NotificationDelivery.objects.filter(pk__in=outdated).delete()
    return len(outdated)


def _cutoff() -> dt.datetime:
    return timezone.now() - dt.timedelta(seconds=TOMBSTONE_TTL)


def _drop_held(user_id, target: str, tag: str) -> None:
    from .deferred import _settle_feed_rows
    from .delivery_profile import tag_of
    from .routing import get_routing

    routing = get_routing(target)
    held = [
        row for row in DeferredDelivery.objects.filter(user_id=user_id, notification_type=target)
        if tag_of(target, routing, (row.request or {}).get("variables")) == tag
    ]
    if held:
        _settle_feed_rows(held, SKIPPED, CANCELLED)
        DeferredDelivery.objects.filter(pk__in=[row.pk for row in held]).delete()


def _mark_read(user_id, target: str, tag: str) -> None:
    from .feed import feed_queryset, unread_count
    from .inbox import mark_read
    from .realtime import broadcast_feed_read

    mine = {"notification_type": target, f"data__{TAG_REF_KEY}": tag_ref(tag)}
    items = list(InboxItem.objects.filter(
        user_id=user_id, read_at__isnull=True, **mine).values_list("id", flat=True))
    if items:
        mark_read(user_id, ids=items)
    rows = list(feed_queryset(user_id).filter(
        read_at__isnull=True, **mine).values_list("id", flat=True))
    if rows and NotificationLog.objects.filter(
        id__in=rows, read_at__isnull=True,
    ).update(read_at=timezone.now()):
        broadcast_feed_read(user_id, rows, False, unread_count(user_id))


def _sent_to(user_id, target: str, tag: str) -> dict:
    """``{device pk: (journal row id, last whole second the push can arrive)}``
    of the devices the target was sent to, by its latest push to each. A row
    without a deadline (``checks.E014`` refuses the declaration) counts as past."""
    rows = NotificationLog.objects.filter(
        user_id=user_id, channel="push", notification_type=target, status=SENT,
        **{f"data__{TAG_REF_KEY}": tag_ref(tag)},
    ).order_by("created_at").values_list("id", "data", "device_outcomes")
    return {
        entry["device"]: (row_id, int(
            (entry.get("platform") == "web" and data.get(WEB_DEADLINE_KEY))
            or data.get(DEADLINE_KEY) or 0
        ))
        for row_id, data, outcomes in rows
        for entry in outcomes or ()
        if entry.get("outcome") == SENT and entry.get("device") is not None
    }


def _device_claim(user_id, target, tag, device, late=False) -> tuple:
    return (
        f"{_DEVICE_CLAIM}{target}:{tag_ref(tag)}", "push", str(user_id),
        f"device:{device}{':late' if late else ''}",
    )


def replaced_on(user_id, target: str, tag: str, device_outcomes) -> None:
    """The superseding push reached these devices: a cancel must not follow
    it there, it would remove the replacement."""
    for entry in device_outcomes or ():
        if entry.get("outcome") == SENT and entry.get("device") is not None:
            key = _device_claim(user_id, target, tag, entry["device"])
            claim(*key)
            confirm(*key)


def withdraw(user_id, target: str, tag: str, *, variables: dict,
             language: str | None = None, late: bool = False) -> ChannelOutcome:
    """Send the bare cancel to every device the target was sent to and can
    still arrive at, unless it was told already or had the target replaced.

    ``late``: the target's push was in flight while it was ended, so it
    arrived after whatever was sent then. That is claimed apart."""
    from django.core.exceptions import ImproperlyConfigured

    from .channels.push import cancel_push
    from .routing import get_routing

    sent_to = _sent_to(user_id, target, tag)
    if not sent_to:
        return ChannelOutcome(SKIPPED, NOT_SHOWN)
    # A time-to-live is a whole second at least.
    earliest = now_epoch() + 1
    sent_to = {pk: row for pk, row in sent_to.items() if row[1] >= earliest}
    if not sent_to:
        return ChannelOutcome(SKIPPED, EXPIRED)
    cancel_type = _cancel_type_of(target)
    routing = get_routing(cancel_type) or {}
    profile = profile_of(cancel_type, {
        k: v for k, v in routing.items() if k == "push_data"}, variables)
    if profile.push_data_too_large:
        logger.error("notifications: %s not sent — its push_data is over the limit", cancel_type)
        return ChannelOutcome(SKIPPED, PUSH_DATA_TOO_LARGE)

    devices = [
        pk for pk in sent_to if claim(*_device_claim(user_id, target, tag, pk, late))
    ]
    if not devices:
        return ChannelOutcome(SKIPPED, DUPLICATE)
    data = {
        **profile.push_data,
        **_contract_data(user_id, target, cancel_type, routing),
        "tag": tag,
        "cancel": "1",
    }
    done: set = set()
    try:
        title = _cancel_title(cancel_type, user_id, language)
        if title:
            data["cancel_title"] = title
        failed = False
        for until in sorted({sent_to[pk][1] for pk in devices}):
            group = [pk for pk in devices if sent_to[pk][1] == until]
            report = cancel_push(str(user_id), {
                **data, "notification_id": str(sent_to[group[-1]][0]), "deadline": str(until),
            }, group)
            if report is None:
                logger.warning(
                    "notifications: %s not sent — the push provider has no cancel()", cancel_type)
                return ChannelOutcome(SKIPPED, CANCEL_UNSUPPORTED)
            if report.outcomes:
                done.update(o["device"] for o in report.outcomes if o.get("outcome") == SENT)
            elif report.sent:
                done.update(group)  # a provider that only counts
            failed = failed or any(o.get("outcome") == FAILED for o in report.outcomes)
        if failed:
            return ChannelOutcome(FAILED, PROVIDER_FAILED)
        # None: the devices are gone, muted or somebody else's by now.
        return ChannelOutcome(SENT) if done else ChannelOutcome(SKIPPED, NO_ADDRESS)
    except Exception as exc:  # noqa: BLE001 - reported as an outcome, like any send
        logger.error("notifications: cancel of %s for %s failed: %s", target, user_id, exc)
        return ChannelOutcome(
            FAILED,
            PROVIDER_UNCONFIGURED if isinstance(exc, ImproperlyConfigured) else PROVIDER_FAILED,
            error=exc,
        )
    finally:
        for pk in devices:
            (confirm if pk in done else release)(*_device_claim(user_id, target, tag, pk, late))


def _cancel_type_of(target: str) -> str:
    """The type that cancels ``target``; the target itself when only a
    superseding type is declared."""
    from .routing import _effective_types

    for name, routing in sorted(_effective_types().items()):
        if (routing or {}).get(CANCELS) == target:
            return name
    return target


def _contract_data(user_id, target, cancel_type, routing) -> dict:
    from .capabilities import feed_on, inbox_on
    from .categories import declares_inbox
    from .feed import unread_count as feed_unread
    from .inbox import unread_count as inbox_unread
    from .push_payload import PAYLOAD_VERSION
    from .routing import get_routing

    if inbox_on() and declares_inbox(get_routing(target)):
        badge = inbox_unread(user_id)
    else:
        badge = feed_unread(user_id) if feed_on() else 0
    return {
        "v": PAYLOAD_VERSION,
        "notification_type": cancel_type,
        "group": routing.get("group") or "system",
        "badge": str(badge),
    }


def _cancel_title(cancel_type: str, user_id, language) -> str:
    """The type's ``push_title`` in the recipient's language, for a web push
    engine that must show something. Fixed copy: a text with a placeholder is
    not used, so no caller value can travel in it."""
    from .language import resolve
    from .services import _get_keys_for_type, _resolve_translations

    if not is_cancel_type(cancel_type):
        return ""
    key = f"notification.{cancel_type}.push_title"
    if key not in _get_keys_for_type(cancel_type):
        return ""
    lang = resolve(user_id, language).language
    text = _resolve_translations([key], lang).get(key) or ""
    return "" if "{" in text else text


def is_cancel_type(notification_type: str) -> bool:
    from .routing import get_routing

    return is_cancel(get_routing(notification_type))


def process(notification_type: str, routing: dict, *, user_id, variables: dict,
            language: str | None = None) -> DispatchResult:
    """One request of a ``"cancels"`` type. Repeating it changes nothing."""
    result = DispatchResult(notification_type=notification_type)
    target = str(routing[CANCELS])
    tag = profile_of(notification_type, {
        k: v for k, v in routing.items() if k == "collapse"}, variables).tag
    if not user_id or not tag:
        logger.error(
            "notifications: %s needs a user_id and the variables of its tag — ignored",
            notification_type,
        )
        return result
    close(user_id, target, tag)
    result.channels["push"] = withdraw(
        user_id, target, tag, variables=variables, language=language)
    return result


__all__ = [
    "DEADLINE_KEY",
    "MAX_RING_LIFETIME",
    "TAG_REF_KEY",
    "TOMBSTONE_TTL",
    "WEB_DEADLINE_KEY",
    "cancellable_types",
    "close",
    "facts",
    "is_cancel",
    "is_over",
    "process",
    "replaced_on",
    "sweep",
    "withdraw",
]
