"""The push payload contract: what a device receives, as data a client can type.

Every push this library sends has the same shape, whichever provider carries
it. ``compose`` builds it; the FCM provider translates it field by field into
``firebase_admin.messaging``; the mock provider records it as is. The JSON
Schema below is committed as ``docs/push.json`` (``make contract``) so a
client generates its types from the same declaration the sender is tested
against (``tests/test_push_payload.py``).

``data`` values are strings: FCM's data map carries strings only, and APNs
custom keys arrive the same way through the Firebase SDK. Numbers that a
client needs as numbers (``badge``) are repeated in the platform blocks.
"""
from __future__ import annotations

from .delivery_profile import CANCEL_LIFETIME, now_epoch, remaining_seconds, tag_ref
from .routing import VALID_GROUPS

#: Version of the payload contract, emitted as ``data.v``. A client that
#: reads a higher major than it knows treats the push as a plain notification.
PAYLOAD_VERSION = "1"

#: Template variables that carried a deep link before ``url`` existed, in the
#: order ``url`` falls back through them. Still sent under their own names.
LEGACY_LINK_KEYS = ("chat_url", "listing_url", "notifications_chat_url")

_GROUPS = sorted(VALID_GROUPS)

#: The Android channel of a silent push is its group's name with this suffix.
SILENT_SUFFIX = "_silent"

PUSH_PAYLOAD_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "stapel-notifications/push.json",
    "title": "PushMessage",
    "description": (
        "One push notification as stapel-notifications sends it to one device. "
        "`title`/`body` are the visible notification; `data` is the app's "
        "payload (all values strings); `android` and `apns` are the per-platform "
        "delivery hints the sender sets, and `webpush` is added for a device "
        "registered with platform `web`. A tap opens `data.url` when present "
        "(a deep link the app's link router validates), else the app's feed."
    ),
    "type": "object",
    "required": ["title", "body", "data", "android", "apns"],
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "description": "Notification title."},
        "body": {"type": "string", "description": "Notification body."},
        "data": {"$ref": "#/$defs/PushData"},
        "android": {
            "type": "object",
            "required": ["channel_id"],
            "additionalProperties": False,
            "properties": {
                "channel_id": {
                    "type": "string",
                    "enum": [*_GROUPS, *(g + SILENT_SUFFIX for g in _GROUPS)],
                    "description": (
                        "Android notification channel: equal to data.group, or "
                        "`<data.group>_silent` with data.silent. The app creates both; "
                        "the silent one with importance LOW, no sound, no vibration."
                    ),
                },
                "priority": {
                    "type": "string",
                    "enum": ["high"],
                    "description": (
                        "FCM message priority. `high` for data.priority important "
                        "or critical; absent otherwise (the provider default)."
                    ),
                },
                "ttl": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Seconds left before data.deadline; absent without one.",
                },
                "collapse_key": {
                    "type": "string",
                    "description": "Equal to data.tag: replaces a message still queued for the device.",
                },
                "tag": {
                    "type": "string",
                    "description": "Equal to data.tag: replaces the notification already shown.",
                },
            },
        },
        "apns": {
            "type": "object",
            "required": ["badge", "thread_id"],
            "additionalProperties": False,
            "properties": {
                "badge": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Unread rows in the recipient's feed, this one included.",
                },
                "sound": {
                    "type": "string",
                    "enum": ["default"],
                    "description": "Absent with data.silent.",
                },
                "thread_id": {
                    "type": "string",
                    "enum": _GROUPS,
                    "description": "Notification grouping on iOS: equal to data.group.",
                },
                "interruption_level": {
                    "type": "string",
                    "enum": ["passive", "time-sensitive"],
                    "description": (
                        "iOS interruption level (`aps.interruption-level`): "
                        "`passive` with data.silent; else `time-sensitive` for data.priority critical; absent otherwise."
                    ),
                },
                "expiration": {
                    "type": "integer",
                    "description": "Header `apns-expiration`: data.deadline in whole Unix seconds.",
                },
                "collapse_id": {
                    "type": "string",
                    "maxLength": 64,
                    "description": "Header `apns-collapse-id`: equal to data.tag.",
                },
            },
        },
        "webpush": {
            "type": "object",
            "description": (
                "Web push hints (FCM `webpush`), present only for a device "
                "registered with platform `web`."
            ),
            "required": ["headers"],
            "additionalProperties": False,
            "properties": {
                "headers": {
                    "type": "object",
                    "required": ["Urgency"],
                    "additionalProperties": False,
                    "properties": {
                        "Urgency": {
                            "type": "string",
                            "enum": ["normal", "high"],
                            "description": (
                                "Web Push urgency: `high` for data.priority "
                                "important or critical, `normal` otherwise."
                            ),
                        },
                        "TTL": {
                            "type": "string",
                            "pattern": "^[0-9]+$",
                            "description": (
                                "Seconds the push service keeps an undelivered "
                                "message: PUSH_WEB_TTL or the time left before "
                                "data.deadline, whichever is less; absent: the "
                                "provider default."
                            ),
                        },
                        "Topic": {
                            "type": "string",
                            "pattern": "^[0-9a-f]{32}$",
                            "description": "Digest of data.tag: replaces a message still queued.",
                        },
                    },
                },
                "notification": {
                    "type": "object",
                    "additionalProperties": False,
                    "description": "Present when an icon or a badge is configured, or data.tag or data.silent is set.",
                    "properties": {
                        "icon": {"type": "string", "description": "Notification icon URL (PUSH_WEB_ICON)."},
                        "badge": {
                            "type": "string",
                            "description": "Monochrome status-bar badge URL (PUSH_WEB_BADGE).",
                        },
                        "tag": {
                            "type": "string",
                            "description": "Equal to data.tag: replaces the notification already shown.",
                        },
                        "renotify": {
                            "type": "boolean",
                            "description": "True with a tag: the replacement alerts again. Absent with data.silent.",
                        },
                        "silent": {
                            "type": "boolean",
                            "description": "True with data.silent: no sound, no vibration.",
                        },
                    },
                },
                "fcm_options": {
                    "type": "object",
                    "required": ["link"],
                    "additionalProperties": False,
                    "properties": {
                        "link": {
                            "type": "string",
                            "pattern": "^https://",
                            "description": (
                                "HTTPS page a click opens: a path data.url joined to "
                                "PUSH_WEB_BASE_URL, or an absolute https data.url "
                                "whose origin is that base URL's or one listed in "
                                "PUSH_WEB_LINK_ORIGINS. Absent otherwise; the app's "
                                "service worker then routes data.url itself."
                            ),
                        },
                    },
                },
            },
        },
    },
    "$defs": {
        "CancelMessage": {
            "type": "object",
            "description": (
                "Sent instead of a PushMessage to a device that was sent a "
                "notification which is over: data only, nothing to display. It "
                "replaces that notification if it is still queued, so it may arrive "
                "for one the device never received."
            ),
            "required": ["data", "android", "apns"],
            "additionalProperties": False,
            "properties": {
                "data": {
                    "allOf": [
                        {"$ref": "#/$defs/PushData"},
                        {"type": "object", "required": ["tag", "cancel"]},
                    ],
                },
                "android": {
                    "type": "object",
                    "required": ["priority", "collapse_key"],
                    "additionalProperties": False,
                    "properties": {
                        "priority": {"type": "string", "const": "high"},
                        "ttl": {
                            "type": "integer",
                            "minimum": 1,
                            "description": (
                                f"{CANCEL_LIFETIME}: it shows nothing, so it may outlive data.deadline."
                            ),
                        },
                        "collapse_key": {"type": "string"},
                    },
                },
                "apns": {
                    "type": "object",
                    "required": ["content_available", "collapse_id"],
                    "additionalProperties": False,
                    "properties": {
                        "content_available": {"type": "boolean", "const": True},
                        "expiration": {
                            "type": "integer",
                            "description": f"Header `apns-expiration`: {CANCEL_LIFETIME} s after sending.",
                        },
                        "collapse_id": {"type": "string", "maxLength": 64},
                    },
                },
                "webpush": {
                    "type": "object",
                    "required": ["headers"],
                    "additionalProperties": False,
                    "properties": {
                        "headers": {
                            "type": "object",
                            "description": (
                                "`TTL` is the time left before data.deadline, and \"0\" "
                                "past it: only a browser that is online then receives it."
                            ),
                            "additionalProperties": {"type": "string"},
                        },
                    },
                },
            },
        },
        "PushData": {
            "type": "object",
            "description": "The app's payload. Every value is a string.",
            "required": ["v", "notification_id", "notification_type", "group", "badge"],
            "additionalProperties": {"type": "string"},
            "properties": {
                "v": {"type": "string", "const": PAYLOAD_VERSION, "description": "Payload contract version."},
                "notification_id": {
                    "type": "string",
                    "format": "uuid",
                    "description": (
                        "The feed row this push is (GET feed/ item id): mark it read "
                        "with POST feed/read/ {ids:[notification_id]}. For the "
                        "quiet-hours digest (notifications.digest) with "
                        "FEED_INCLUDE_UNDELIVERED on it is the digest's journal "
                        "row, which is no feed item: reading it marks the "
                        "summarized items it stood for read."
                    ),
                },
                "notification_type": {"type": "string", "description": "Notification type, e.g. new_message."},
                "group": {
                    "type": "string",
                    "enum": _GROUPS,
                    "description": "Routing group: the Android channel and the iOS thread.",
                },
                "url": {
                    "type": "string",
                    "description": "Canonical deep link to open on tap. Absent when the notification links nowhere.",
                },
                "badge": {
                    "type": "string",
                    "pattern": "^[0-9]+$",
                    "description": (
                        "Unread count after this push (decimal string): the "
                        "inbox's when data.inbox_id is present, or for the "
                        "quiet-hours digest (notifications.digest) while "
                        "FEED_INCLUDE_UNDELIVERED is off; else the feed's "
                        "unread_count as GET feed/ reports it once this push is "
                        "written (a feed item already read is not counted "
                        "again). With NOTIFICATIONS_INBOX off it is always the "
                        "feed's. \"0\" while NOTIFICATIONS_FEED and "
                        "NOTIFICATIONS_INBOX are both off: nothing can mark a "
                        "row read."
                    ),
                },
                "inbox_id": {
                    "type": "string",
                    "format": "uuid",
                    "description": (
                        "The inbox item this push belongs to (GET inbox/ item id): "
                        "mark it read with POST inbox/read/ {ids:[inbox_id]}. "
                        "Present for inbox-enabled types only, and only while "
                        "NOTIFICATIONS_INBOX is on."
                    ),
                },
                "category": {
                    "type": "string",
                    "description": "The type's notification category; absent when it declares none.",
                },
                "priority": {
                    "type": "string",
                    "enum": ["normal", "important", "critical"],
                    "description": "Delivery priority; absent for a type that declares none.",
                },
                "tag": {
                    "type": "string",
                    "maxLength": 64,
                    "description": (
                        "Identifies what this push is about, for a type that declares "
                        "`collapse`: a later push with the same tag replaces it, and "
                        "one with `cancel` removes it."
                    ),
                },
                "deadline": {
                    "type": "string",
                    "pattern": "^[0-9]+$",
                    "description": (
                        "Unix seconds after which the notification is worthless; do not "
                        "show it later. Absent for a type that declares no `expires`. "
                        "With `cancel`: when the notification it ends could last arrive; "
                        "carry the cancel out after it too."
                    ),
                },
                "silent": {
                    "type": "string",
                    "const": "1",
                    "description": (
                        "Show it without sound or vibration: the recipient's quiet "
                        "hours. Absent otherwise."
                    ),
                },
                "cancel": {
                    "type": "string",
                    "const": "1",
                    "description": "Remove the notification shown under `tag`; show nothing.",
                },
                "cancel_title": {
                    "type": "string",
                    "description": (
                        "With `cancel`, platform `web` only: text for a service worker "
                        "whose push engine requires a visible notification. Show it "
                        "under `tag`, silent, and close it at once. Otherwise close by "
                        "`tag` and show nothing: the person may never have seen the "
                        "notification it ends."
                    ),
                },
                **{
                    key: {"type": "string", "deprecated": True, "description": "Legacy deep-link key; read `url`."}
                    for key in LEGACY_LINK_KEYS
                },
            },
        },
    },
}


def link_of(all_vars: dict, routing: dict) -> str | None:
    """The notification's canonical deep link.

    ``push_url`` when the caller set one; else the variable the type's routing
    names under ``link``; else the first legacy link key present.
    """
    candidates = ["push_url"]
    if routing.get("link"):
        candidates.append(routing["link"])
    candidates.extend(LEGACY_LINK_KEYS)
    for name in candidates:
        value = all_vars.get(name)
        if value:
            return str(value)
    return None


def _origin(url: str) -> str | None:
    """``https://host[:port]`` of an https URL, lower-cased, else None."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname:
        return None
    port = f":{parts.port}" if parts.port and parts.port != 443 else ""
    return f"https://{parts.hostname.lower()}{port}"


def web_link(url: str | None) -> str | None:
    """The HTTPS page a web push click opens, or None.

    A path is joined to ``PUSH_WEB_BASE_URL``. An absolute URL is used only
    when its origin is the base URL's or one listed in
    ``PUSH_WEB_LINK_ORIGINS``: the click opens a top-level page in the
    browser, so an arbitrary ``data.url`` must not choose where. FCM refuses
    a link that is not https (and fails the whole message), so everything
    else is left to the service worker, which reads ``data.url``.
    """
    from .conf import notifications_settings

    if not url:
        return None
    base = str(notifications_settings.PUSH_WEB_BASE_URL or "").rstrip("/")
    base_origin = _origin(base) if base else None
    if url.startswith("/") and not url.startswith("//") and not url.startswith("/\\"):
        return base + url if base_origin else None
    origin = _origin(url)
    if origin is None:
        return None
    allowed = {o for o in (
        base_origin,
        *(_origin(str(x).rstrip("/")) for x in (notifications_settings.PUSH_WEB_LINK_ORIGINS or ())),
    ) if o}
    return url if origin in allowed else None


def configured_web_ttl() -> int:
    """``PUSH_WEB_TTL`` in seconds; 0: the provider default."""
    from .conf import notifications_settings

    try:
        return max(int(notifications_settings.PUSH_WEB_TTL or 0), 0)
    except (TypeError, ValueError):
        return 0


def _webpush(data: dict, priority: str | None, ttl: int | None = None,
             tag: str | None = None, silent: bool = False) -> dict:
    from .conf import notifications_settings

    headers = {"Urgency": "high" if priority in ("important", "critical") else "normal"}
    limits = [n for n in (configured_web_ttl(), ttl or 0) if n > 0]
    if limits:
        headers["TTL"] = str(min(limits))
    if tag:
        headers["Topic"] = tag_ref(tag)
    webpush: dict = {"headers": headers}
    notification = {
        key: str(value) for key, value in (
            ("icon", notifications_settings.PUSH_WEB_ICON),
            ("badge", notifications_settings.PUSH_WEB_BADGE),
        ) if value
    }
    if tag:
        # Without `renotify` a replacement arrives in silence.
        notification.update(tag=tag, **({} if silent else {"renotify": True}))
    if silent:
        notification["silent"] = True
    if notification:
        webpush["notification"] = notification
    link = web_link(data.get("url"))
    if link:
        webpush["fcm_options"] = {"link": link}
    return webpush


def compose(*, title: str, body: str, data: dict, platform: str | None = None) -> dict:
    """The message for one device, from the ``data`` map the channel built.

    ``data`` must already carry the contract keys (``_deliver_push`` writes
    them); a custom provider gets the same map and can call this to build the
    same message. ``platform="web"`` adds the ``webpush`` block; any other
    platform gets the message without it.
    """
    group = data.get("group") or "system"
    badge = int(data.get("badge") or 0)
    priority = data.get("priority")
    android = {"channel_id": group}
    apns = {"badge": badge, "sound": "default", "thread_id": group}
    if priority in ("important", "critical"):
        android["priority"] = "high"
    if priority == "critical":
        apns["interruption_level"] = "time-sensitive"
    silent = bool(data.get("silent"))
    if silent:
        # The FCM priority stays: silent is not late.
        android["channel_id"] = group + SILENT_SUFFIX
        del apns["sound"]
        apns["interruption_level"] = "passive"
    tag = data.get("tag")
    if data.get("cancel"):
        return _cancel_message(data, tag, platform)
    ttl = remaining_seconds(float(data["deadline"])) if data.get("deadline") else None
    if ttl:
        android["ttl"] = ttl
        apns["expiration"] = int(float(data["deadline"]))
    if tag:
        # `collapse_key` replaces a message still queued for the device, `tag`
        # the banner already on it.
        android["collapse_key"] = android["tag"] = tag
        apns["collapse_id"] = tag
    message = {
        "title": title or "",
        "body": body or "",
        "data": {k: str(v) for k, v in data.items()},
        "android": android,
        "apns": apns,
    }
    if platform == "web":
        message["webpush"] = _webpush(message["data"], priority, ttl=ttl, tag=tag, silent=silent)
    return message


def _cancel_message(data: dict, tag, platform) -> dict:
    """Remove the notification shown under ``tag``: data only, no title, body,
    sound or badge anywhere. ``cancel_title`` is for a web service worker, which
    some engines oblige to show something; no other platform receives it.

    Natively it shows nothing, so it waits ``CANCEL_LIFETIME`` for the device,
    before or after the ring's deadline: a banner the system drew stays until
    something removes it. On web it may carry text, so it waits only while the
    ring itself could still be delivered (``data.deadline``); past that the TTL
    is 0, for a browser that is online now or for none."""
    web = platform == "web"
    now = now_epoch()
    message = {
        "data": {k: str(v) for k, v in data.items() if web or k != "cancel_title"},
        "android": {"priority": "high", "ttl": CANCEL_LIFETIME},
        "apns": {"content_available": True, "expiration": int(now) + CANCEL_LIFETIME},
    }
    if tag:
        message["android"]["collapse_key"] = tag
        message["apns"]["collapse_id"] = tag
    if web:
        wait = int(min(max(float(data.get("deadline") or 0) - now, 0), CANCEL_LIFETIME))
        message["webpush"] = {"headers": {
            "Urgency": "high",
            "TTL": str(wait),
            **({"Topic": tag_ref(tag)} if tag else {}),
        }}
    return message
