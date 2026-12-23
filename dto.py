"""Data Transfer Objects for notifications API."""
from dataclasses import dataclass, field
from typing import Literal, Optional
from uuid import UUID


@dataclass
class DeviceTokenRequest:
    """Register a push token, or report this installation's state.

    Send it on every sign-in, every start, every return to the foreground,
    every permission change and every token refresh, and retry until it is
    acknowledged: a repeat refreshes the same row (that is what moves
    last_seen), and the row is bound to the session that sent it. The four
    state fields are optional; one left out keeps the value stored before.

    Attributes:
        token: FCM device token. Required, except with permission denied and a device_id: such a report records an installation that cannot show notifications. Example: eHh4eHg6dG9rZW4...
        platform: Device platform. Example: ios
        device_id: The installation's stable id, generated once per install (opaque, 16-255 characters of letters, digits and - . _ ~ : + / =). A new token from the same installation refreshes its row instead of adding one, and a token still held by another account is handed over (instead of 409) when that row carries the same device_id. Example: 3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90
        session_id: Only for access tokens without a session claim (issued by stapel-auth before 0.54.0) — the id auth's session list marks is_current. Ignored, not refused, when the token carries the session (sid) or the service can read it itself. When that session is revoked or expires the row is deleted. Example: 550e8400-e29b-41d4-a716-446655440000
        permission: OS notification permission as the installation sees it now; iOS provisional counts as granted. Nothing is sent to a device whose last report is denied. Example: granted
        timezone: The device's IANA time zone. The most recently seen device's zone is the quiet-hours fallback. Example: Europe/Berlin
        locale: The device's BCP 47 language tag. Example: de-DE
        app_version: The app's version string, at most 64 characters. Example: 2.4.1 (812)
    """
    platform: str
    token: Optional[str] = field(default=None, metadata={"serializer_kwargs": {"max_length": 500}})
    device_id: Optional[str] = None
    session_id: Optional[str] = None
    permission: Optional[Literal["granted", "denied", "unknown"]] = None
    timezone: Optional[str] = field(default=None, metadata={"serializer_kwargs": {"max_length": 64}})
    locale: Optional[str] = field(default=None, metadata={"serializer_kwargs": {"max_length": 35}})
    app_version: Optional[str] = field(default=None, metadata={"serializer_kwargs": {"max_length": 64}})


@dataclass
class DeviceTokenResponse:
    """Push token registration result.

    Attributes:
        token: Registered token; empty for a permission=denied report sent without one. Example: eHh4eHg6dG9rZW4...
        platform: Device platform. Example: ios
        device_id: The installation id the row carries, or null. Example: 3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90
        session_bound: True when the row is bound to a session and is deleted when that session is revoked or expires. Example: true
    """
    token: str
    platform: str
    device_id: Optional[str] = None
    session_bound: bool = field(default=False, metadata={"example": True})


@dataclass
class DeviceListItemResponse:
    """One push device registered to the caller.

    The raw token is deliberately absent — see ``token_fingerprint``.

    Attributes:
        id: Device registration id, for DELETE devices/by-id/{id}/. Example: 42
        token_fingerprint: SHA-256 of the device token, hex — hash your own token to find this device. Empty for a device that reported permission denied without a token (match it by device_id). Example: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
        platform: Device platform. Example: ios
        is_active: False once the push provider rejected this token — registered, but no longer delivered to. Example: true
        created_at: ISO 8601 timestamp of the first registration. Example: 2026-03-17T10:30:00Z
        last_seen: ISO 8601 timestamp of the last registration of this token. Example: 2026-03-18T08:02:11Z
        device_id: The installation id this row was registered with, or null. Example: 3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90
        session_bound: True when the row is deleted together with the session that registered it. Example: true
        permission: The notification permission the device last reported (granted, denied, unknown), or null when it never reported one. Example: granted
        timezone: The IANA time zone the device last reported, or null. Example: Europe/Berlin
        locale: The BCP 47 language tag the device last reported, or null. Example: de-DE
        app_version: The app version the device last reported, or null. Example: 2.4.1 (812)
    """
    id: int
    token_fingerprint: str
    platform: str
    is_active: bool
    created_at: str
    last_seen: str
    device_id: Optional[str] = None
    session_bound: bool = field(default=False, metadata={"example": True})
    permission: Optional[Literal["granted", "denied", "unknown"]] = None
    timezone: Optional[str] = None
    locale: Optional[str] = None
    app_version: Optional[str] = None


@dataclass
class DeviceUnregisterRequest:
    """Unregister this installation's push device. Send exactly one of ``token`` or ``device_id``.

    The token travels in the body, never in the URL: it is a bearer value
    and URLs end up in access logs and traces.

    Attributes:
        token: The device token to remove. Example: eHh4eHg6dG9rZW4...
        device_id: The installation id to remove every row of (for the caller's account). Example: 3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90
    """
    token: Optional[str] = None
    device_id: Optional[str] = None


@dataclass
class FeedItemResponse:
    """Notification feed item.

    Attributes:
        id: Notification UUID. Example: 550e8400-e29b-41d4-a716-446655440000
        notification_type: Type. Example: listing_blocked
        title: Notification title. Example: Your listing has been blocked
        body: Notification body. Example: Your listing was blocked for guideline violations.
        data: Extra data (deep links etc). Example: {"listing_id": "8f14e45f-ceea-467f-a0e6-0f2b4c1d9a3e"}
        created_at: ISO 8601 timestamp. Example: 2026-03-17T10:30:00Z
        read_at: ISO 8601 timestamp the recipient marked this read, or null while it is unread. Example: 2026-03-17T11:04:52Z
        delivery_state: What became of the push, present only while FEED_INCLUDE_UNDELIVERED is on — delivered (a device got it), no_device (no device could show it), muted (switched off, or dropped by its quiet-hours mode; not counted in unread_count), held (quiet hours; sent when they end), summarized (sent as part of one digest push after quiet hours). Example: delivered
    """
    id: UUID
    notification_type: str
    title: str
    body: str
    data: dict
    created_at: str
    read_at: Optional[str] = None
    delivery_state: Optional[str] = None


@dataclass
class FeedReadRequest:
    """Mark feed rows read. Send exactly one of ``ids`` or ``all``.

    Attributes:
        ids: Feed item ids to mark read — the ids from GET feed/. Ignored when `all` is true.
        all: Mark every unread row of the caller's feed read. Example: false
    """
    ids: list[UUID] = field(default_factory=list)
    all: bool = False


@dataclass
class FeedReadResponse:
    """What the mark-as-read write actually changed.

    Attributes:
        marked: Rows this call moved from unread to read — 0 on a repeat of the same call. Example: 3
        unread_count: The caller's unread rows remaining after the write. Example: 0
    """
    marked: int
    unread_count: int


@dataclass
class InboxItemResponse:
    """One notification in the caller's inbox.

    Written for every notification of an inbox-enabled type, whether or not a
    push, e-mail or SMS went out — a muted category or quiet hours change
    what is delivered, never what is here.

    Attributes:
        id: Inbox item UUID — mark it read with POST inbox/read/ {ids:[id]}. Example: 550e8400-e29b-41d4-a716-446655440000
        notification_type: Type. Example: news.important
        category: The type's notification category (empty when it declares none). Example: announcements
        priority: normal, important or critical. Example: important
        title: Title. Example: Water supply interrupted
        body: Short text. Example: Water is off on your street from 10:00 to 14:00.
        created_at: ISO 8601 timestamp. Example: 2026-03-17T10:30:00Z
        url: Deep link to the related object, or null. Example: /news/42
        scope_key: The scope (workspace, project…) the notification belongs to, or null. Example: ws:8f14e45f
        object_type: Type of the related object, or null. Example: post
        object_id: Id of the related object, or null. Example: 8f14e45f-ceea-467f-a0e6-0f2b4c1d9a3e
        data: Declared extra data. Example: {}
        read_at: ISO 8601 timestamp the recipient read it, or null while unread. Example: 2026-03-17T11:04:52Z
    """
    id: UUID
    notification_type: str
    category: str
    priority: str
    title: str
    body: str
    created_at: str
    url: Optional[str] = None
    scope_key: Optional[str] = None
    object_type: Optional[str] = None
    object_id: Optional[str] = None
    data: dict = field(default_factory=dict)
    read_at: Optional[str] = None


@dataclass
class InboxUnreadCountResponse:
    """Unread inbox items — the badge, without loading a page.

    Attributes:
        unread_count: Unread items in the caller's inbox (in the scope, when one was asked). Example: 3
        categories: Unread items per category; the key "" counts types without a category. Example: {"announcements": 2, "appeals": 1}
    """
    unread_count: int
    categories: dict = field(default_factory=dict)


@dataclass
class InboxReadRequest:
    """Mark inbox items read. Send exactly one of ``ids`` or ``all``.

    Attributes:
        ids: Inbox item ids to mark read (at most 500).
        all: Mark every unread item read — narrowed by `category` and `scope_key` when given. Example: false
        category: With `all`: only this category. Example: announcements
        scope_key: With `all`: only this scope. Example: ws:8f14e45f
    """
    ids: list[UUID] = field(default_factory=list)
    all: bool = False
    category: Optional[str] = None
    scope_key: Optional[str] = None


@dataclass
class ChannelSwitch:
    """One channel's switch inside one category.

    Attributes:
        channel: Channel name. Example: push
        enabled: Whether this channel delivers this category to the caller (in the scope asked). Example: true
        default: The server-configured default for this switch. Example: true
    """
    channel: str
    enabled: bool
    default: bool


@dataclass
class CategoryPreferenceItem:
    """One notification category as the caller's preferences screen shows it.

    Attributes:
        category: Category key. Example: announcements
        title_key: Translation key of the category's title. Example: settings.notifications.announcements
        mandatory: True for a category the caller cannot switch off. Example: false
        channels: One switch per channel the category's notifications use.
        description_key: Translation key of a longer description, or null. Example: settings.notifications.announcements.hint
    """
    category: str
    title_key: str
    mandatory: bool
    channels: list[ChannelSwitch]
    description_key: Optional[str] = None


@dataclass
class QuietHoursSetting:
    """The caller's quiet-hours window.

    During it, ordinary pushes and SMS are held and sent when it ends (several
    held pushes arrive as one summary); the inbox fills as usual; critical
    notifications are not held. A type may behave otherwise: quiet_hours_modes.

    Attributes:
        enabled: Whether the window is on. Example: true
        start: Local start time, HH:MM. Example: 22:00
        end: Local end time, HH:MM — earlier than start for a window across midnight. Example: 08:00
        timezone: IANA time zone the times are read in; null uses the server's choice. Example: Europe/Berlin
    """
    enabled: bool
    start: str
    end: str
    timezone: Optional[str] = None


@dataclass
class QuietHoursModeItem:
    """What the quiet-hours window does to one notification type.

    Attributes:
        notification_type: Notification type. Example: call.incoming
        mode: The mode in force — notify (as usual), silent (delivered without sound), off (not delivered; the inbox keeps it) or hold (sent when the window ends; only as a default). Example: silent
        default: The mode without the caller's choice. Example: silent
    """
    notification_type: str
    mode: str
    default: str


@dataclass
class QuietHoursModeRequest:
    """Choose what the quiet-hours window does to one notification type.

    Attributes:
        notification_type: A type listed in quiet_hours_modes. Example: call.incoming
        mode: notify, silent or off; null returns to the default. Example: off
    """
    notification_type: str
    mode: Optional[str] = None


@dataclass
class PreferencesResponse:
    """The caller's notification preferences.

    Attributes:
        categories: Every declared category, in the server's order.
        quiet_hours: The quiet-hours window.
        scope_key: The scope these switches were read for, or null for the caller's general answer. Example: ws:8f14e45f
        quiet_hours_modes: One item per type whose quiet-hours mode the caller may choose; absent when there is none.
    """
    categories: list[CategoryPreferenceItem] = field(metadata={"example": [{
        "category": "announcements",
        "title_key": "settings.notifications.announcements",
        "description_key": None,
        "mandatory": False,
        "channels": [{"channel": "push", "enabled": True, "default": True}],
    }]})
    quiet_hours: QuietHoursSetting = field(metadata={"example": {
        "enabled": True, "start": "22:00", "end": "08:00", "timezone": "Europe/Berlin",
    }})
    scope_key: Optional[str] = None
    quiet_hours_modes: Optional[list[QuietHoursModeItem]] = field(
        default=None, metadata={"example": [
            {"notification_type": "call.incoming", "mode": "silent", "default": "silent"},
        ]})


@dataclass
class PreferenceSwitchRequest:
    """Set one category/channel switch.

    Attributes:
        category: Category key. Example: discussions
        channel: Channel name. Example: push
        enabled: The new value; null removes the caller's choice so the default (or, in a scope, the general answer) applies again. Example: false
    """
    category: str
    channel: str
    enabled: Optional[bool] = None


@dataclass
class PreferencesUpdateRequest:
    """Change switches and/or the quiet-hours window. Omitted parts are unchanged.

    Attributes:
        switches: Switches to set.
        quiet_hours: The new quiet-hours window.
        scope_key: Apply the switches only inside this scope (null: everywhere). Example: ws:8f14e45f
        quiet_hours_modes: Quiet-hours modes to set; the others stay.
    """
    switches: list[PreferenceSwitchRequest] = field(default_factory=list)
    quiet_hours: Optional[QuietHoursSetting] = None
    scope_key: Optional[str] = None
    quiet_hours_modes: list[QuietHoursModeRequest] = field(default_factory=list)


@dataclass
class NotificationCapabilities:
    """Which notification screens this deployment serves. Every key is always present; false means its routes are not mounted.

    Attributes:
        push_devices: devices/ — register, list and unregister the caller's push devices (NOTIFICATIONS_PUSH_DEVICES). Example: true
        feed: feed/ and feed/read/ — the push journal as a feed (NOTIFICATIONS_FEED). Example: true
        inbox: inbox/, inbox/unread-count/, inbox/read/ — the inbox (NOTIFICATIONS_INBOX). Example: false
        preferences: preferences/ — category switches and quiet hours (NOTIFICATIONS_PREFERENCES). Example: false
        feed_undelivered: feed/ also lists muted, held and summarized pushes, each item with delivery_state (FEED_INCLUDE_UNDELIVERED). Example: false
        quiet_hours_release: How pushes held by quiet hours go out when the window ends (QUIET_HOURS_RELEASE) — digest (one push for the held inbox items, the rest one by one), summary (one push for all of them; each feed item reads summarized), each (one by one). Example: digest
        quiet_hours_choice: Notification types whose quiet-hours mode the caller may choose in preferences/; empty when there is none, or preferences/ is not mounted. Example: ["call.incoming"]
        push_cancel: Whether the push provider can take a shown notification back from a device. Example: true
    """
    push_devices: bool
    feed: bool
    inbox: bool
    preferences: bool
    feed_undelivered: bool
    quiet_hours_release: str
    quiet_hours_choice: list[str]
    push_cancel: bool
