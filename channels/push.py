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
(``NotificationLog.device_outcomes``); the built-in ones do. And
``cancel(user_id, data, devices) -> PushReport``, which takes a notification
back from the devices it was sent to (``cancellation.py``); a provider without
it is never asked to.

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


def _planned_devices(user_id: str):
    """The rows a send looks at: ``(pk, token, platform, permission, deliverable)``."""
    from django.db.models import BooleanField, Case, Value, When

    from stapel_notifications.models import DELIVERABLE

    return list(
        DevicePushToken.objects.filter(user_id=user_id).planned()
        .annotate(deliverable=Case(
            When(DELIVERABLE, then=Value(True)),
            default=Value(False), output_field=BooleanField(),
        ))
        .order_by('pk')
        .values_list('pk', 'token', 'platform', 'permission', 'deliverable')
    )


#: Per-device outcomes a built-in provider reports (NotificationLog.device_outcomes).
SENT = "sent"
DENIED = "denied"
NO_TOKEN = "no_token"
DEACTIVATED = "deactivated"
FAILED = "failed"
#: Outcomes that mean "the device cannot show it", not "delivery failed".
UNREACHABLE_BY_CHOICE = frozenset({DENIED, NO_TOKEN})

#: The journal keeps this many per-device entries; the rest are counted in a
#: final ``{"truncated": n}`` entry.
MAX_OUTCOMES = 50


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

    @property
    def all_denied(self) -> bool:
        """Every device the user has reported it cannot show notifications."""
        return bool(self.outcomes) and all(
            o.get("outcome") in UNREACHABLE_BY_CHOICE for o in self.outcomes
        )

    def journal(self) -> list[dict]:
        """The outcomes as ``NotificationLog.device_outcomes`` stores them."""
        if len(self.outcomes) <= MAX_OUTCOMES:
            return list(self.outcomes)
        kept = self.outcomes[:MAX_OUTCOMES]
        return [*kept, {"truncated": len(self.outcomes) - MAX_OUTCOMES}]


def _plan(user_id: str, report: PushReport, devices=None):
    """The devices to send to; a device that cannot show it is recorded and
    skipped. ``devices``: only these rows (a cancel)."""
    targets = []
    for pk, token, platform, permission, deliverable in _planned_devices(user_id):
        if devices is not None and pk not in devices:
            continue
        if deliverable:
            targets.append((pk, token, platform))
        elif permission == DevicePushToken.PERMISSION_DENIED:
            report.add(pk, platform, DENIED)
        else:
            report.add(pk, platform, NO_TOKEN)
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
        return self._deliver(user_id, title, body, data)

    def cancel(self, user_id: str, data: dict, devices) -> PushReport:
        return self._deliver(user_id, "", "", data, devices)

    def _deliver(self, user_id, title, body, data, devices=None) -> PushReport:
        report = PushReport()
        for pk, _token, platform in _plan(user_id, report, devices):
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

    def cancel(self, user_id: str, data: dict, devices) -> PushReport:
        raise ImproperlyConfigured(UNCONFIGURED_MESSAGE.format(setting="PUSH_PROVIDER"))


#: Names of the firebase-admin classes the classification depends on, looked
#: up without a fallback: a release that renames one must fail loudly
#: (``checks.E013`` at boot, AttributeError at send), never degrade to
#: "nothing is permanent".
FCM_ERROR_CLASSES = ("UnregisteredError", "SenderIdMismatchError")


def fcm_error_classes(messaging) -> dict:
    """``{name: class}`` for ``FCM_ERROR_CLASSES``; raises when one is missing."""
    return {name: getattr(messaging, name) for name in FCM_ERROR_CLASSES}


def _names_the_token(exc: BaseException) -> bool:
    """Does an INVALID_ARGUMENT error point at the registration token?

    Structured first: the response's ``error.details[]`` BadRequest entry
    whose ``fieldViolations[].field`` is ``message.token``. Then the message
    text FCM uses for it ("The registration token is not a valid FCM
    registration token"). Both shapes are taken from the FCM v1 error
    documentation, not observed on live traffic here.
    """
    response = getattr(exc, "http_response", None)
    if response is not None:
        try:
            body = response.json()
        except Exception:  # noqa: BLE001 - not JSON: fall back to the text
            body = None
        details = ((body or {}).get("error") or {}).get("details") if isinstance(body, dict) else None
        for detail in details or ():
            if not isinstance(detail, dict) or not str(detail.get("@type", "")).endswith("google.rpc.BadRequest"):
                continue
            for violation in detail.get("fieldViolations") or ():
                if isinstance(violation, dict) and violation.get("field") == "message.token":
                    return True
    return "registration token" in str(exc).lower()


def classify_fcm_error(exc: BaseException, messaging) -> str:
    """``"unregistered"``, ``"sender_mismatch"``, ``"invalid_token"`` or ``"transient"``.

    A generic ``InvalidArgumentError`` is transient here: it also covers a
    message this library built wrong, and deactivating every device for that
    would silence the user for good. Quota, unavailable, internal, timeout
    and third-party auth errors are transient or configuration faults.
    """
    classes = fcm_error_classes(messaging)
    if isinstance(exc, classes["UnregisteredError"]):
        return "unregistered"
    if isinstance(exc, classes["SenderIdMismatchError"]):
        return "sender_mismatch"
    try:
        from firebase_admin.exceptions import InvalidArgumentError
    except ImportError:
        return "transient"
    if isinstance(exc, InvalidArgumentError) and _names_the_token(exc):
        return "invalid_token"
    return "transient"


def _fcm_message(messaging, token: str, payload: dict):
    """``firebase_admin.messaging.Message`` for one device, from ``compose``."""
    if payload["data"].get("cancel"):
        return _fcm_cancel_message(messaging, token, payload)
    headers = _apns_headers(payload["apns"])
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
                **({"tag": payload["android"]["tag"]} if "tag" in payload["android"] else {}),
            ),
            **{
                key: payload["android"][key]
                for key in ("priority", "ttl", "collapse_key") if key in payload["android"]
            },
        ),
        apns=messaging.APNSConfig(
            **({"headers": headers} if headers else {}),
            payload=messaging.APNSPayload(
                aps=messaging.Aps(
                    badge=payload["apns"]["badge"],
                    sound=payload["apns"].get("sound"),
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


def _apns_headers(apns: dict) -> dict:
    return {
        header: str(apns[key]) for key, header in (
            ("expiration", "apns-expiration"), ("collapse_id", "apns-collapse-id"),
        ) if key in apns
    }


def _fcm_cancel_message(messaging, token: str, payload: dict):
    """A data-only message: no ``notification`` block on any platform."""
    webpush = payload.get("webpush")
    return messaging.Message(
        token=token,
        data=payload["data"],
        android=messaging.AndroidConfig(
            **{
                key: payload["android"][key]
                for key in ("priority", "ttl", "collapse_key") if key in payload["android"]
            },
        ),
        apns=messaging.APNSConfig(
            headers={
                "apns-push-type": "background", "apns-priority": "5",
                **_apns_headers(payload["apns"]),
            },
            payload=messaging.APNSPayload(aps=messaging.Aps(content_available=True)),
        ),
        **({"webpush": messaging.WebpushConfig(headers=webpush["headers"])} if webpush else {}),
    )


def _mismatch_settings() -> tuple[int, int]:
    from stapel_notifications.conf import notifications_settings

    def number(name):
        try:
            return max(int(getattr(notifications_settings, name)), 0)
        except (TypeError, ValueError):
            return 0

    return number("PUSH_SENDER_MISMATCH_LIMIT"), number("PUSH_SENDER_MISMATCH_MIN_HOURS")


def _record_mismatches(pks) -> set:
    """Count one mismatch-only send against each device; the pks to deactivate.

    A device is let go only when it has been refused in ``LIMIT`` consecutive
    sends, the first of them at least ``MIN_HOURS`` ago, and the fleet is
    otherwise delivering (a push reached a device in that window). A wrong
    credential refuses every device of every user alike, so it never meets the
    last condition; a lone token of another Firebase project does.
    """
    import datetime as dt

    from django.db.models import F
    from django.utils import timezone

    from stapel_notifications.models import NotificationLog

    limit, min_hours = _mismatch_settings()
    now = timezone.now()
    DevicePushToken.objects.filter(pk__in=pks, sender_mismatch_since__isnull=True).update(
        sender_mismatch_since=now,
    )
    DevicePushToken.objects.filter(pk__in=pks).update(
        sender_mismatch_count=F("sender_mismatch_count") + 1,
    )
    if not limit:
        return set()
    window = dt.timedelta(hours=min_hours)
    due = list(DevicePushToken.objects.filter(
        pk__in=pks, sender_mismatch_count__gte=limit,
        sender_mismatch_since__lte=now - window,
    ).values_list("pk", flat=True))
    if due and not NotificationLog.objects.filter(
        channel="push", device_count__gt=0, created_at__gte=now - window,
    ).exists():
        return set()
    return set(due)


def _clear_mismatches(report) -> None:
    """A delivery ends a device's run of mismatches."""
    sent = [o["device"] for o in report.outcomes if o.get("outcome") == SENT]
    if sent:
        DevicePushToken.objects.filter(pk__in=sent, sender_mismatch_count__gt=0).update(
            sender_mismatch_count=0, sender_mismatch_since=None,
        )


class _FCMPushProvider:
    """FCM HTTP v1 through ``firebase_admin``.

    Transient HTTP failures (500/503, connection and read errors) are retried
    inside ``firebase_admin`` itself, a bounded number of times with backoff
    (its ``DEFAULT_RETRY_CONFIG``); what still fails here is recorded as
    ``failed`` for that device and the row stays active.

    ``UnregisteredError`` and an invalid-token ``InvalidArgumentError``
    deactivate the row. ``SenderIdMismatchError`` deactivates at once only
    when another device of the same send succeeded. When every device fails
    that way the likelier cause is this deployment's credential belonging to
    another Firebase project, and deactivating would silence every user the
    moment the wrong key is deployed; such a device is counted instead and
    let go after ``PUSH_SENDER_MISMATCH_LIMIT`` sends over
    ``PUSH_SENDER_MISMATCH_MIN_HOURS``, and only while pushes to other
    devices get through (``_record_mismatches``).
    """

    def deliver(self, user_id: str, title: str, body: str, data: dict | None) -> PushReport:
        return self._deliver(user_id, title, body, data)

    def cancel(self, user_id: str, data: dict, devices) -> PushReport:
        return self._deliver(user_id, "", "", data, devices)

    def _deliver(self, user_id, title, body, data, devices=None) -> PushReport:
        if not _ensure_firebase():
            raise RuntimeError("Firebase not configured")

        from firebase_admin import messaging

        report = PushReport()
        targets = _plan(user_id, report, devices)
        if not targets:
            logger.info("No deliverable push devices for user %s", user_id)
            return report

        payloads: dict[str, dict] = {}
        mismatched = []
        for pk, token, platform in targets:
            if platform not in payloads:
                payloads[platform] = compose(
                    title=title, body=body, data=data or {}, platform=platform,
                )
            try:
                messaging.send(_fcm_message(messaging, token, payloads[platform]))
                report.add(pk, platform, SENT)
            except Exception as e:
                kind = classify_fcm_error(e, messaging)
                if kind in ("unregistered", "invalid_token"):
                    self._deactivate(report, user_id, pk, platform, e)
                elif kind == "sender_mismatch":
                    mismatched.append((pk, platform, e))
                else:
                    logger.error(
                        "Push failed for user %s device %s: %s: %s",
                        user_id, pk, type(e).__name__, e,
                    )
                    report.add(pk, platform, FAILED, type(e).__name__)

        if mismatched and report.sent:
            for pk, platform, e in mismatched:
                self._deactivate(report, user_id, pk, platform, e)
        elif mismatched:
            logger.error(
                "PUSH SENDER ID MISMATCH: every device of user %s (%d) was "
                "refused with SenderIdMismatchError — the service account in "
                "GOOGLE_APPLICATION_CREDENTIALS likely belongs to another "
                "Firebase project than the apps. Devices are deactivated only "
                "after PUSH_SENDER_MISMATCH_LIMIT such sends over "
                "PUSH_SENDER_MISMATCH_MIN_HOURS while other pushes get through.",
                user_id, len(mismatched),
            )
            doomed = _record_mismatches([pk for pk, _p, _e in mismatched])
            for pk, platform, e in mismatched:
                if pk in doomed:
                    self._deactivate(report, user_id, pk, platform, e)
                else:
                    report.add(pk, platform, FAILED, type(e).__name__)
        _clear_mismatches(report)
        return report

    @staticmethod
    def _deactivate(report, user_id, pk, platform, exc):
        logger.info(
            "Deactivating push device %s of user %s: %s", pk, user_id, type(exc).__name__,
        )
        DevicePushToken.objects.filter(pk=pk).update(is_active=False)
        report.add(pk, platform, DEACTIVATED, type(exc).__name__)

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


def cancel_push(user_id: str, data: dict, devices) -> PushReport | None:
    """Take a notification back from ``devices`` (``DevicePushToken`` pks).

    None when the provider has no ``cancel(user_id, data, devices)``: one that
    only knows how to send would show an empty notification."""
    cancel = getattr(_get_provider(), "cancel", None)
    return cancel(user_id, data, devices) if callable(cancel) else None


# ─── The channel object (registry seam) ─────────────────────

from .registry import Channel  # noqa: E402  (kept beside its use)

def _unread_after_this(msg) -> int:
    """The badge: the recipient's unread feed rows plus the one being sent
    (its row is written after the provider returns). The feed's own count
    (``feed.unread_after_push``), so the badge and ``GET feed/`` agree."""
    from stapel_notifications.feed import unread_after_push

    return unread_after_push(msg.user_id, msg.notification_type, msg.log_id)


def _badge(msg) -> int:
    """The inbox's unread count when this push belongs to the inbox (the row
    is already written), else the 0.31 feed count. With the inbox axis off
    no push belongs to it. 0 while neither the feed nor the inbox is on:
    nothing could mark a row read."""
    from stapel_notifications.capabilities import feed_on, inbox_on
    from stapel_notifications.deferred import DIGEST_TYPE
    from stapel_notifications.feed import include_undelivered

    if not (feed_on() or inbox_on()):
        return 0

    # Unreachable while the axis is off today (no inbox_item_id reaches a
    # message and no digest is formed); kept so a new caller cannot reopen it.
    # With FEED_INCLUDE_UNDELIVERED the digest's items are in the feed: its
    # badge is the feed's (feed.unread_after_push), inbox or not.
    if (msg.inbox_item_id or (
        msg.notification_type == DIGEST_TYPE and not include_undelivered()
    )) and inbox_on():
        from stapel_notifications.inbox import unread_count

        return unread_count(msg.user_id)
    return _unread_after_this(msg)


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

    if msg.profile.tag:
        data["tag"] = msg.profile.tag
    if msg.profile.deadline is not None:
        data["deadline"] = str(int(msg.profile.deadline))
    if msg.silent:
        data["silent"] = "1"
    data = {**msg.profile.push_data, **data}

    report = deliver_push(msg.user_id, title, body, data)
    sent_count = report.sent
    if report.outcomes:
        # Whole for a tagged push: a cancel reads it to reach every device.
        msg.facts["device_outcomes"] = (
            list(report.outcomes) if msg.profile.tag else report.journal()
        )
    if report.all_denied:
        # Every device said it cannot show notifications: the person's own
        # setting, not a delivery gap (services reads this fact).
        msg.facts["all_devices_denied"] = True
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
    if sent_count == 0 and not report.all_denied:
        logging.getLogger(__name__).warning(
            "No active push tokens for user %s, notification_type=%s — the "
            "feed row is written, no handset was reached",
            msg.user_id, msg.notification_type,
        )
    return True


#: The registry entry for this channel.
push_channel = Channel(name="push", deliver=_deliver_push)
