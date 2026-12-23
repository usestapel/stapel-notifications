"""Categories, priorities and the per-recipient channel decision.

A **category** is a host-declared bucket of notification types that a
recipient switches per channel ("outages: push on, e-mail off"). It sits
*under* the closed group vocabulary (``routing.VALID_GROUPS``), it does not
replace it: the group still decides the e-mail unsubscribe affordance and
whether mail is mandatory at all, the category adds the finer switch a
settings screen shows::

    STAPEL_NOTIFICATIONS = {
        "CATEGORIES": {
            "announcements": {"title_key": "settings.notifications.announcements",
                              "default_channels": ["push"]},
            "account": {"title_key": "settings.notifications.account",
                        "mandatory": True},
        },
        "TYPES": {
            "news.important": {"channels": ["push"], "group": "system",
                               "category": "announcements",
                               "priority": "important"},
        },
    }

A type with a category is **inbox-enabled** by default (``"inbox": False``
opts out; ``"inbox": True`` opts a category-less type in): while
``NOTIFICATIONS_INBOX`` is on, every request writes an inbox row before any
channel is tried. Security-class types are never inbox-enabled.

**Priority** is ``normal | important | critical`` (ordered). The type
declares it; a request may lower it, and may raise it only up to the type's
``max_priority`` (default: the type's own priority) — the producer is a
service, but a value that travels a bus is not trusted to escalate beyond
what the type was registered for. ``critical`` bypasses quiet hours
(``CRITICAL_BYPASSES_QUIET_HOURS``) and a recipient's mute only in a
category that declares ``"critical_overrides_mute": True``. ``important``
bypasses nothing: it is a delivery hint (high platform priority), not a
licence to wake anybody.

Request metadata travels in ``variables`` under reserved names, because the
``notification.requested`` payload is closed (stapel-core validates it with
``additionalProperties: false``): ``priority``, ``scope_key``,
``object_type``, ``object_id``. A deep link is the existing ``push_url`` (or
the variable the type names under ``link``).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from .conf import notifications_settings

logger = logging.getLogger(__name__)

#: Ordered, lowest first.
PRIORITIES = ("normal", "important", "critical")
DEFAULT_PRIORITY = "normal"

#: ``variables`` keys this module reads as request metadata.
META_KEYS = ("priority", "scope_key", "object_type", "object_id")


def categories() -> dict[str, dict]:
    """The host's category registry, in declaration order."""
    return dict(notifications_settings.CATEGORIES or {})


def get_category(key: str) -> dict | None:
    if not key:
        return None
    return categories().get(key)


def category_of(routing: dict | None) -> str:
    return str((routing or {}).get("category") or "")


def is_mandatory(category: str) -> bool:
    return bool((get_category(category) or {}).get("mandatory"))


def inbox_enabled(routing: dict | None) -> bool:
    """Does a request of this type write an inbox row?

    Only while ``NOTIFICATIONS_INBOX`` is on, and only for a type that
    declares the inbox (``declares_inbox``).
    """
    from .capabilities import inbox_on

    return declares_inbox(routing) and inbox_on()


def declares_inbox(routing: dict | None) -> bool:
    """Does the type ask for an inbox row, whatever the axis says?

    Never for security-class mail (an ``auth``-group or ``"security": True``
    type), whatever category or ``inbox`` flag a host gives it: its copy is a
    passcode, a sign-in link or an account alert, and the inbox keeps what it
    is given for as long as the host retains it.
    """
    from .routing import SECURITY_GROUPS

    routing = routing or {}
    if routing.get("group") in SECURITY_GROUPS or routing.get("security"):
        return False
    if "inbox" in routing:
        return bool(routing["inbox"])
    return bool(routing.get("category"))


def type_priority(routing: dict | None) -> str:
    value = (routing or {}).get("priority") or DEFAULT_PRIORITY
    return value if value in PRIORITIES else DEFAULT_PRIORITY


def priority_rank(priority: str) -> int:
    return PRIORITIES.index(priority) if priority in PRIORITIES else 0


def effective_priority(routing: dict | None, requested) -> str:
    """The priority a request is delivered at.

    Lowering is always allowed. Raising stops at the type's
    ``max_priority`` (default: the type's own priority) and is logged — a
    clamp is not silent.
    """
    declared = type_priority(routing)
    if not requested:
        return declared
    if requested not in PRIORITIES:
        logger.warning("notifications: unknown priority %r ignored", requested)
        return declared
    ceiling = (routing or {}).get("max_priority") or declared
    if ceiling not in PRIORITIES:
        ceiling = declared
    if priority_rank(requested) > priority_rank(ceiling):
        logger.warning(
            "notifications: priority %r above the type's ceiling %r — clamped",
            requested, ceiling,
        )
        return ceiling
    return requested


@dataclass(frozen=True)
class RequestMeta:
    """What a request says about itself beyond its template variables."""

    category: str
    priority: str
    scope_key: str
    object_type: str
    object_id: str
    inbox: bool


def request_meta(routing: dict | None, variables: dict | None) -> RequestMeta:
    variables = variables or {}

    def text(key: str, limit: int) -> str:
        value = variables.get(key)
        return str(value)[:limit] if value not in (None, "") else ""

    return RequestMeta(
        category=category_of(routing),
        priority=effective_priority(routing, variables.get("priority")),
        scope_key=text("scope_key", 255),
        object_type=text("object_type", 64),
        object_id=text("object_id", 255),
        inbox=inbox_enabled(routing),
    )


def category_channels(category: str) -> list[str]:
    """Channels a recipient may switch for one category.

    The union of the channels the category's registered types route to —
    a switch for a channel nothing in the category uses is a switch that
    does nothing.
    """
    from .routing import _effective_types as effective_types
    from .routing import _channel_list

    seen: list[str] = []
    for routing in effective_types().values():
        if category_of(routing) != category:
            continue
        for channel in _channel_list(routing):
            if channel not in seen:
                seen.append(channel)
    return seen


def default_enabled(category: str, channel: str) -> bool:
    entry = get_category(category) or {}
    defaults = entry.get("default_channels")
    if defaults is None:
        return True
    return channel in defaults


def channel_switches(user_id, category: str, scope_key: str = "") -> dict[str, bool]:
    """``{channel: enabled}`` for one recipient, category and scope.

    Scope row → global row → the category's declared default. A mandatory
    category answers its defaults' complement-free "everything on".
    """
    from .models import CategoryPreference

    channels = category_channels(category)
    if is_mandatory(category):
        return {channel: True for channel in channels}
    result = {channel: default_enabled(category, channel) for channel in channels}
    if not user_id:
        return result
    rows = CategoryPreference.objects.filter(
        user_id=user_id, category=category, scope_key__in={"", scope_key or ""},
    ).values_list("scope_key", "channel", "enabled")
    global_rows = {ch: en for sk, ch, en in rows if sk == ""}
    scoped_rows = {ch: en for sk, ch, en in rows if sk and sk == scope_key}
    for channel in channels:
        if channel in scoped_rows:
            result[channel] = scoped_rows[channel]
        elif channel in global_rows:
            result[channel] = global_rows[channel]
    return result


def category_allows(user_id, meta: RequestMeta, channel: str) -> bool:
    """Does the recipient's category switch let ``channel`` through?

    A type without a category answers True (nothing to read). A mandatory
    category answers True. A critical request answers True only in a
    category that declares ``critical_overrides_mute``.
    """
    if not meta.category:
        return True
    entry = get_category(meta.category)
    if entry is None:
        # checks.E009 refuses this at boot; at send time an undeclared
        # category is not consent either way, so the switch is the default.
        return True
    if entry.get("mandatory"):
        return True
    if meta.priority == "critical" and entry.get("critical_overrides_mute"):
        return True
    switches = channel_switches(user_id, meta.category, meta.scope_key)
    if channel in switches:
        return switches[channel]
    return default_enabled(meta.category, channel)


def timezone_resolver():
    """The host's ``TIMEZONE_RESOLVER`` as a callable, or None."""
    value = notifications_settings.TIMEZONE_RESOLVER
    if not value:
        return None
    if callable(value):
        return value
    from django.utils.module_loading import import_string

    return import_string(str(value))


__all__ = [
    "DEFAULT_PRIORITY",
    "META_KEYS",
    "PRIORITIES",
    "RequestMeta",
    "categories",
    "category_allows",
    "category_channels",
    "category_of",
    "channel_switches",
    "declares_inbox",
    "default_enabled",
    "effective_priority",
    "get_category",
    "inbox_enabled",
    "is_mandatory",
    "priority_rank",
    "request_meta",
    "timezone_resolver",
    "type_priority",
]
