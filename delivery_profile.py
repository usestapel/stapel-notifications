"""What a type declares about HOW it is delivered: deadline, tag, push data.

Read from the type's routing entry, so a host overrides it in
``STAPEL_NOTIFICATIONS["TYPES"]``. A type that declares none of the keys below
is delivered exactly as if this module did not exist. The key names are
spelled here and nowhere else; ``checks.E014`` refuses a malformed one.

``"expires"``
    A variable name holding the deadline (an ISO 8601 string with an offset,
    or Unix seconds), or a number of seconds counted from the bus event that
    made the request. Past it the notification is not sent: ``skipped`` /
    ``expired``. Before it, a push carries the remaining time as its
    time-to-live. A request whose deadline cannot be read is not sent either
    (``skipped`` / ``expires_invalid``): a type that declares a deadline never
    goes out without one.
``"collapse"``
    A template over the request's variables (``"call:{call_id}"``): the tag
    under which a later push replaces this one on the device. It must name
    ONE occurrence, not a stream of them. A placeholder is ``{name}`` in ASCII
    and nothing more (``tag_variables``). A request that leaves one unfilled is
    not pushed (``skipped`` / ``collapse_invalid``): one tag shared by several
    occurrences would let the end of one stop another.
``"push_data"``
    Names of variables added to the push ``data``. No variable is added
    without it. Everything listed goes to the device and to the push provider.
``"cancels"`` / ``"supersedes"``
    See ``cancellation.py``.

Importable from a settings module: nothing here touches Django at import.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

EXPIRES = "expires"
COLLAPSE = "collapse"
PUSH_DATA = "push_data"
CANCELS = "cancels"
SUPERSEDES = "supersedes"

#: ``data`` keys the payload contract owns (``push_payload``).
CONTRACT_DATA_KEYS = frozenset({
    "v", "notification_id", "notification_type", "group", "badge", "url",
    "inbox_id", "category", "priority",
    "chat_url", "listing_url", "notifications_chat_url",
    "tag", "deadline", "cancel", "cancel_title", "silent",
})

#: Names FCM or APNs refuse, or read themselves, in a data map.
_PROVIDER_RESERVED = frozenset({
    "from", "notification", "message_type", "collapse_key", "aps",
})
_PROVIDER_RESERVED_PREFIXES = ("google", "gcm")

#: Bytes (UTF-8, names and values) the declared variables may add to one push.
#: A push payload is limited to about 4 KB in all. Over it the push is refused
#: (``push_data_too_large``), never truncated.
PUSH_DATA_MAX_BYTES = 2048

#: Longest tag sent as it is: the APNs limit for a collapse id, in bytes.
_TAG_MAX = 64
_PLAIN_TAG = re.compile(r"\A[A-Za-z0-9:._-]+\Z")
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

#: Seconds a cancel may wait for a phone that is offline. It shows nothing
#: there, so it does not end with the ring; on web see ``push_payload``.
CANCEL_LIFETIME = 3600

#: FCM refuses a longer time-to-live.
_TTL_MAX = 28 * 24 * 3600


def is_reserved_data_key(name: str) -> bool:
    """May ``push_data`` not name this variable?"""
    return (
        name in CONTRACT_DATA_KEYS
        or name in _PROVIDER_RESERVED
        or name.lower().startswith(_PROVIDER_RESERVED_PREFIXES)
    )


@dataclass(frozen=True)
class DeliveryProfile:
    """One request's delivery facts. The empty profile changes nothing."""

    #: Unix seconds after which the notification is not sent; None: never.
    deadline: float | None = None
    #: The type declares a deadline and this request has no readable one.
    deadline_invalid: bool = False
    #: The replace tag a device sees; "" when the type declares none.
    tag: str = ""
    #: The type declares a tag and this request gives none.
    tag_invalid: bool = False
    #: The declared variables, as they go into the push ``data``.
    push_data: dict = field(default_factory=dict)
    #: The declared variables exceed ``PUSH_DATA_MAX_BYTES``.
    push_data_too_large: bool = False

    def expired(self) -> bool:
        return self.deadline is not None and now_epoch() >= self.deadline


def now_epoch() -> float:
    from django.utils import timezone

    return timezone.now().timestamp()


def profile_of(notification_type: str, routing: dict | None, variables: dict | None,
               requested_at: float | None = None,
               max_lifetime: float | None = None) -> DeliveryProfile:
    """``requested_at``: Unix seconds of the ORIGINAL request (the bus event's
    own time, whatever redelivery this is). ``max_lifetime``: seconds after it
    past which the deadline is capped (``cancellation.MAX_RING_LIFETIME``)."""
    routing = routing or {}
    variables = variables or {}
    deadline, invalid = _deadline(notification_type, routing, variables, requested_at)
    if deadline is not None and max_lifetime:
        deadline = min(deadline, (requested_at or now_epoch()) + max_lifetime)
    push_data = _push_data(routing, variables)
    tag = tag_of(notification_type, routing, variables)
    size = sum(len(k.encode()) + len(v.encode("utf-8", "replace")) for k, v in push_data.items())
    return DeliveryProfile(
        deadline=deadline,
        deadline_invalid=invalid,
        tag=tag,
        tag_invalid=COLLAPSE in routing and not tag,
        push_data=push_data,
        push_data_too_large=size > PUSH_DATA_MAX_BYTES,
    )


def is_seconds(value) -> bool:
    """Is this ``expires`` value a number of seconds?"""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _deadline(notification_type, routing, variables, requested_at) -> tuple[float | None, bool]:
    if EXPIRES not in routing:
        return None, False
    declared = routing[EXPIRES]
    if is_seconds(declared):
        return (requested_at or now_epoch()) + float(declared), False
    deadline = parse_deadline(variables.get(declared)) if isinstance(declared, str) else None
    if deadline is None:
        # The value stays out of the log: it is a caller's variable.
        logger.warning(
            "notifications: %s declares %s=%r and this request gives no "
            "readable deadline there (an ISO 8601 time with an offset, or "
            "Unix seconds) — not sent", notification_type, EXPIRES, declared,
        )
        _count_invalid_deadline(notification_type)
    return deadline, deadline is None


def _count_invalid_deadline(notification_type: str) -> None:
    from stapel_core.observability import metrics

    try:
        metrics.counter(
            "notifications_expires_invalid_total",
            labels={"type": notification_type},
        )
    except Exception:  # pragma: no cover - a metrics backend is optional
        logger.debug("notifications: metrics backend unavailable", exc_info=True)


def parse_deadline(value) -> float | None:
    """Unix seconds of a deadline variable, or None when it cannot be read.

    A time without an offset is unreadable: guessing its zone could be hours
    off. So is a number no date in seconds has (milliseconds, NaN)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        try:
            value = float(text)
        except ValueError:
            try:
                value = dt.datetime.fromisoformat(text)
            except ValueError:
                return None
    if isinstance(value, dt.datetime):
        return value.timestamp() if value.tzinfo is not None else None
    if isinstance(value, (int, float)) and 0 < value < 32503680000:
        return float(value)
    return None


def tag_variables(template) -> tuple[str, ...]:
    """The variables a ``collapse`` template names; none when it is no template.

    The one definition of a placeholder: ``tag_of`` fills exactly these and
    ``checks.E014`` refuses a template without any. A brace left over is a
    conversion, a format spec, an escape or a non-ASCII name."""
    if not isinstance(template, str):
        return ()
    rest = _PLACEHOLDER.sub("", template)
    return () if "{" in rest or "}" in rest else tuple(_PLACEHOLDER.findall(template))


def tag_of(notification_type: str, routing: dict | None, variables: dict | None) -> str:
    """The rendered ``collapse`` template, or "" when there is none to give."""
    routing = routing or {}
    if COLLAPSE not in routing:
        return ""
    template = routing[COLLAPSE]
    names = tag_variables(template)
    if not names:
        logger.warning(
            "notifications: %s declares %s=%r, which names no variable as {name} — no tag",
            notification_type, COLLAPSE, template,
        )
        return ""
    variables = variables or {}
    missing = [n for n in names if variables.get(n) in (None, "")]
    if missing:
        logger.warning(
            "notifications: %s declares %s but the request has no %s — no tag",
            notification_type, COLLAPSE, ", ".join(missing),
        )
        return ""
    values = {n: str(variables[n]) for n in names}
    if len(values) > 1:
        # Length first, so no value can run into the next: 1:2 + 3 is not 1 + 2:3.
        values = {n: f"{len(v)}.{v}" for n, v in values.items()}
    text = _PLACEHOLDER.sub(lambda m: values[m.group(1)], template)
    if len(text) <= _TAG_MAX and _PLAIN_TAG.match(text):
        return text
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tag_ref(tag: str) -> str:
    """32 hex characters standing for a tag: what the database keeps, and the
    Web Push ``Topic`` (which allows no more)."""
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()[:32] if tag else ""


def remaining_seconds(deadline: float) -> int:
    """The time-to-live of a push sent now."""
    return int(min(max(deadline - now_epoch(), 1), _TTL_MAX))


def _as_text(value) -> str:
    """One variable as a push ``data`` string; equal values, equal strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, default=str)
    return str(value)


def _push_data(routing, variables) -> dict:
    names = routing.get(PUSH_DATA) or ()
    if isinstance(names, str):
        names = (names,)
    # A reserved name is E014; skipped here so it cannot overwrite the contract.
    return {
        str(name): _as_text(variables[name]) for name in names
        if not is_reserved_data_key(str(name)) and variables.get(name) is not None
    }


__all__ = [
    "CANCELS",
    "CANCEL_LIFETIME",
    "COLLAPSE",
    "CONTRACT_DATA_KEYS",
    "DeliveryProfile",
    "EXPIRES",
    "PUSH_DATA",
    "PUSH_DATA_MAX_BYTES",
    "SUPERSEDES",
    "is_reserved_data_key",
    "is_seconds",
    "now_epoch",
    "parse_deadline",
    "profile_of",
    "remaining_seconds",
    "tag_of",
    "tag_ref",
    "tag_variables",
]
