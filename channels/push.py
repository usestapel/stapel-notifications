"""
Push notification channel.

Dispatches to the provider configured via the ``PUSH_PROVIDER`` key of the
``STAPEL_NOTIFICATIONS`` namespace (or the ``PUSH_PROVIDER`` env var):

  fcm   — Firebase Cloud Messaging (default)
  mock  — Log only, no real sending

Besides the short names, any dotted path to a provider class with a
``send(user_id, title, body, data) -> int`` method is accepted — the same
fork-free escape hatch as the email/SMS channels and captcha backends. A
provider may also have ``deliver(user_id, title, body, data) -> PushReport``,
which adds the per-device outcome the journal records
(``NotificationLog.device_outcomes``); the built-in ones do.

Built-in providers send to a user's active rows that hold a token and whose
last permission report is not ``denied``; a denied row is recorded as such.

Every provider receives the same ``data`` map — the push payload contract of
``push_payload`` (``docs/push.json``) — and the built-in ones turn it into one
message per device with ``push_payload.compose``.
"""

import logging
import threading
from dataclasses import dataclass, field

from django.core.exceptions import ImproperlyConfigured

from stapel_notifications.channels.sms import UNCONFIGURED, UNCONFIGURED_MESSAGE
from stapel_notifications.models import DevicePushToken
from stapel_notifications.push_payload import LEGACY_LINK_KEYS, PAYLOAD_VERSION, compose, link_of

logger = logging.getLogger(__name__)

_firebase_lock = threading.Lock()
_app_initialized = False


def _ensure_firebase():
    """Initialize Firebase app once (thread-safe)."""
    global _app_initialized
    if _app_initialized:
        return True

    with _firebase_lock:
        # Double-check after acquiring lock
        if _app_initialized:
            return True
        try:
            import firebase_admin
            from firebase_admin import credentials

            from stapel_notifications.conf import notifications_settings

            cred_path = notifications_settings.GOOGLE_APPLICATION_CREDENTIALS
            if not cred_path:
                logger.warning("GOOGLE_APPLICATION_CREDENTIALS not set, push disabled")
                return False

            if not firebase_admin._apps:
                cred = credentials.Certificate(cred_path)
                firebase_admin.initialize_app(cred)

            _app_initialized = True
            return True
        except Exception as e:
            logger.error("Firebase initialization failed: %s", e)
            return False


def _active_devices(user_id: str):
    """Every active row of the user: ``(pk, token, platform, permission)``."""
    return list(
        DevicePushToken.objects.filter(user_id=user_id, is_active=True)
        .order_by('pk')
        .values_list('pk', 'token', 'platform', 'permission')
    )


#: Per-device outcomes a built-in provider reports (NotificationLog.device_outcomes).
SENT = "sent"
DENIED = "denied"
DEACTIVATED = "deactivated"
FAILED = "failed"


@dataclass
class PushReport:
    """What one ``deliver`` did: how many devices got it, and per device what happened."""

    sent: int = 0
    outcomes: list[dict] = field(default_factory=list)

    def add(self, pk, platform, outcome, error=None):
        entry = {"device": pk, "platform": platform, "outcome": outcome}
        if error:
            entry["error"] = error
        self.outcomes.append(entry)
        if outcome == SENT:
            self.sent += 1


def _plan(user_id: str, report: PushReport):
    """The devices to send to; a denied device is recorded and skipped."""
    targets = []
    for pk, token, platform, permission in _active_devices(user_id):
        if permission == DevicePushToken.PERMISSION_DENIED or not token:
            report.add(pk, platform, DENIED)
        else:
            targets.append((pk, token, platform))
    return targets


# ──────────────────────────────────────────────────────────────────
# Provider classes
# ──────────────────────────────────────────────────────────────────

#: What the mock provider "sent": one entry per device, in order —
#: ``{"user_id", "device": DevicePushToken.pk, "platform", "message"}`` where
#: ``message`` is exactly what FCM would have been handed (``compose``). The
#: push twin of Django's ``mail.outbox``; tests read and clear it.
mock_outbox: list[dict] = []


class _MockPushProvider:
    def deliver(self, user_id: str, title: str, body: str, data: dict | None) -> PushReport:
        report = PushReport()
        for pk, _token, platform in _plan(user_id, report):
            mock_outbox.append({
                "user_id": str(user_id),
                "device": pk,
                "platform": platform,
                "message": compose(title=title, body=body, data=data or {}, platform=platform),
            })
            report.add(pk, platform, SENT)
        logger.info(
            "[mock push] user=%s title=%r active_tokens=%d", user_id, title, report.sent
        )
        return report

    def send(self, user_id: str, title: str, body: str, data: dict | None) -> int:
        return self.deliver(user_id, title, body, data).sent


class _UnconfiguredPushProvider:
    """Push's half of the "nobody chose a backend" contract.

    Not the shipped default here — ``PUSH_PROVIDER`` still defaults to
    ``fcm``, which already refuses loudly without credentials. It exists so
    ``unconfigured`` means the same thing on every channel and a host can
    close push explicitly.
    """

    def send(self, user_id: str, title: str, body: str, data: dict | None) -> int:
        raise ImproperlyConfigured(UNCONFIGURED_MESSAGE.format(setting="PUSH_PROVIDER"))


def is_permanent_fcm_error(exc: BaseException, messaging) -> bool:
    """Does this FCM error mean the token will never work again?

    ``UnregisteredError`` (the app was uninstalled or the token expired),
    ``SenderIdMismatchError`` (the token belongs to another Firebase
    project) and an ``InvalidArgumentError`` that names the registration
    token. A generic ``InvalidArgumentError`` is not one: it also covers a
    message this library built wrong, and deactivating every device for that
    would silence the user for good. Quota, unavailable, internal, timeout
    and third-party auth errors are transient or configuration faults; the
    token stays.
    """
    permanent = tuple(
        cls for cls in (
            getattr(messaging, "UnregisteredError", None),
            getattr(messaging, "SenderIdMismatchError", None),
        ) if isinstance(cls, type)
    )
    if permanent and isinstance(exc, permanent):
        return True
    try:
        from firebase_admin.exceptions import InvalidArgumentError
    except ImportError:
        return False
    return isinstance(exc, InvalidArgumentError) and "registration token" in str(exc).lower()


def _fcm_message(messaging, token: str, payload: dict):
    """``firebase_admin.messaging.Message`` for one device, from ``compose``."""
    kwargs = {}
    webpush = payload.get("webpush")
    if webpush is not None:
        kwargs["webpush"] = messaging.WebpushConfig(
            headers=webpush.get("headers") or None,
            notification=(
                messaging.WebpushNotification(**webpush["notification"])
                if webpush.get("notification") else None
            ),
            fcm_options=(
                messaging.WebpushFCMOptions(**webpush["fcm_options"])
                if webpush.get("fcm_options") else None
            ),
        )
    return messaging.Message(
        notification=messaging.Notification(
            title=payload["title"], body=payload["body"],
        ),
        token=token,
        data=payload["data"],
        android=messaging.AndroidConfig(
            notification=messaging.AndroidNotification(
                channel_id=payload["android"]["channel_id"],
            ),
            **(
                {"priority": payload["android"]["priority"]}
                if "priority" in payload["android"] else {}
            ),
        ),
        apns=messaging.APNSConfig(
            payload=messaging.APNSPayload(
                aps=messaging.Aps(
                    badge=payload["apns"]["badge"],
                    sound=payload["apns"]["sound"],
                    thread_id=payload["apns"]["thread_id"],
                    **(
                        {"custom_data": {
                            "interruption-level":
                                payload["apns"]["interruption_level"],
                        }}
                        if "interruption_level" in payload["apns"] else {}
                    ),
                ),
            ),
        ),
        **kwargs,
    )


class _FCMPushProvider:
    """FCM HTTP v1 through ``firebase_admin``.

    Transient HTTP failures (500/503, connection and read errors) are retried
    inside ``firebase_admin`` itself, a bounded number of times with backoff
    (its ``DEFAULT_RETRY_CONFIG``); what still fails here is recorded as
    ``failed`` for that device and the row stays active.
    """

    def deliver(self, user_id: str, title: str, body: str, data: dict | None) -> PushReport:
        if not _ensure_firebase():
            raise RuntimeError("Firebase not configured")

        from firebase_admin import messaging

        report = PushReport()
        targets = _plan(user_id, report)
        if not targets:
            logger.info("No deliverable push devices for user %s", user_id)
            return report

        payloads: dict[str, dict] = {}
        for pk, token, platform in targets:
            if platform not in payloads:
                payloads[platform] = compose(
                    title=title, body=body, data=data or {}, platform=platform,
                )
            try:
                messaging.send(_fcm_message(messaging, token, payloads[platform]))
                report.add(pk, platform, SENT)
            except Exception as e:
                if is_permanent_fcm_error(e, messaging):
                    logger.info(
                        "Deactivating push device %s of user %s: %s",
                        pk, user_id, type(e).__name__,
                    )
                    DevicePushToken.objects.filter(pk=pk).update(is_active=False)
                    report.add(pk, platform, DEACTIVATED, type(e).__name__)
                else:
                    logger.error(
                        "Push failed for user %s device %s: %s: %s",
                        user_id, pk, type(e).__name__, e,
                    )
                    report.add(pk, platform, FAILED, type(e).__name__)

        return report

    def send(self, user_id: str, title: str, body: str, data: dict | None) -> int:
        return self.deliver(user_id, title, body, data).sent


# ──────────────────────────────────────────────────────────────────
# Registry + facade
# ──────────────────────────────────────────────────────────────────

_PROVIDERS: dict[str, type] = {
    'fcm':         _FCMPushProvider,
    'mock':        _MockPushProvider,
    UNCONFIGURED:  _UnconfiguredPushProvider,
}


def _get_provider():
    from stapel_notifications.channels.sms import _resolve_provider
    from stapel_notifications.conf import notifications_settings

    return _resolve_provider(
        notifications_settings.PUSH_PROVIDER, _PROVIDERS, "push", "PUSH_PROVIDER"
    )


def send_push(user_id: str, title: str, body: str, data: dict | None = None) -> int:
    """
    Send push notification to all active devices for a user.

    Args:
        user_id: Target user UUID
        title: Notification title
        body: Notification body
        data: Optional data payload (deep links, etc.)

    Returns:
        Number of successfully sent messages.
    """
    return _get_provider().send(user_id, title, body, data)


def deliver_push(user_id: str, title: str, body: str, data: dict | None = None) -> PushReport:
    """``send_push`` with the per-device outcome when the provider reports one.

    A provider with a ``deliver`` method returns a ``PushReport``; one with
    only ``send`` (a host's own, written against the older seam) gets a
    report carrying its count and no outcomes.
    """
    provider = _get_provider()
    deliver = getattr(provider, "deliver", None)
    if callable(deliver):
        return deliver(user_id, title, body, data)
    return PushReport(sent=int(provider.send(user_id, title, body, data) or 0))


# ─── The channel object (registry seam) ─────────────────────

from .registry import Channel  # noqa: E402  (kept beside its use)

def _unread_after_this(user_id) -> int:
    """The badge: the recipient's unread feed rows plus the one being sent
    (its row is written after the provider returns)."""
    from stapel_notifications.models import NotificationLog

    return NotificationLog.objects.filter(
        user_id=user_id, status="sent", channel="push", read_at__isnull=True,
    ).count() + 1


def _badge(msg) -> int:
    """The inbox's unread count when this push belongs to the inbox (the row
    is already written), else the 0.31 feed count. With the inbox axis off
    no push belongs to it. 0 while neither the feed nor the inbox is on:
    nothing could mark a row read."""
    from stapel_notifications.capabilities import feed_on, inbox_on
    from stapel_notifications.deferred import DIGEST_TYPE

    if not (feed_on() or inbox_on()):
        return 0

    # Unreachable while the axis is off today (no inbox_item_id reaches a
    # message and no digest is formed); kept so a new caller cannot reopen it.
    if (msg.inbox_item_id or msg.notification_type == DIGEST_TYPE) and inbox_on():
        from stapel_notifications.inbox import unread_count

        return unread_count(msg.user_id)
    return _unread_after_this(msg.user_id)


def _deliver_push(msg) -> bool:
    """Hand the push payload contract (``docs/push.json``) to the provider."""
    import logging

    if not msg.user_id:
        raise ValueError("No user_id for push notification")

    all_vars = msg.all_vars
    title = all_vars.get(
        "push_title", all_vars.get("heading", all_vars.get("company_name", ""))
    )
    body = all_vars.get("push_body", msg.body)
    data = {
        "v": PAYLOAD_VERSION,
        "notification_type": msg.notification_type,
        "group": msg.routing.get("group") or "system",
        "badge": str(_badge(msg)),
    }
    if msg.log_id is not None:
        data["notification_id"] = str(msg.log_id)
    # Present only for a type that declares them, so a host that declares
    # nothing new sends byte-for-byte the 0.31 payload.
    if msg.inbox_item_id:
        data["inbox_id"] = str(msg.inbox_item_id)
    if msg.category:
        data["category"] = msg.category
    if "priority" in msg.routing or msg.category or msg.priority != "normal":
        data["priority"] = msg.priority
    url = link_of(all_vars, msg.routing)
    if url:
        data["url"] = url
    for key in LEGACY_LINK_KEYS:
        if key in all_vars:
            data[key] = str(all_vars[key])

    report = deliver_push(msg.user_id, title, body, data)
    sent_count = report.sent
    if report.outcomes:
        msg.facts["device_outcomes"] = report.outcomes
    # The count, always — not only when it is zero. `True` means "the provider
    # was reached", and on this channel that is not the same as "a handset got
    # it": the in-app feed IS this journal (views.NotificationFeedView reads
    # `status="sent", channel="push"`), so a web-only user must keep the row.
    # Returning False would delete their feed item to make a number honest.
    #
    # So the row stays `sent` and carries the number instead. `device_count=0`
    # is "it is in the feed and on no handset" — a state the journal could not
    # previously express, which made delivery dashboards overcount and hid the
    # gap from the undeliverable escalation. See services._dispatch and
    # NotificationLog.device_count.
    msg.facts["device_count"] = sent_count
    if sent_count == 0:
        logging.getLogger(__name__).warning(
            "No active push tokens for user %s, notification_type=%s — the "
            "feed row is written, no handset was reached",
            msg.user_id, msg.notification_type,
        )
    return True


#: The registry entry for this channel.
push_channel = Channel(name="push", deliver=_deliver_push)
