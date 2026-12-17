"""A dedup claim is held only by a request that was delivered or decided.

``intake`` claims the request's ``dedup_key`` before ``process_notification``
runs, so two identical requests in flight produce one delivery. A request that
ends with nothing delivered and nothing decided (an unregistered type, no
address, a provider that failed without raising) must not keep that key: a
sender who repeats it inside the window — for instance after an upgrade
registered the type — would otherwise be dropped as a duplicate of a letter
that was never sent. A request the recipient's own preference suppressed, or
one held for quiet hours, keeps the key: repeating it must not send it.
"""
import threading
import time
import uuid
from unittest import mock

import pytest
from django.core.cache import cache
from django.test import override_settings

from stapel_core.bus import Event
from stapel_core.kafka.events import EventType

from stapel_notifications.conf import notifications_settings
from stapel_notifications.intake import handle_notification_requested
from stapel_notifications.models import (
    NotificationLog,
    UserContact,
    UserNotificationSettings,
)
from stapel_notifications.outcomes import (
    CATEGORY_MUTED,
    DEFERRED,
    DUPLICATE,
    FAILED,
    NO_ADDRESS,
    PREFERENCE_OFF,
    PROVIDER_FAILED,
    PROVIDER_UNCONFIGURED,
    QUIET_HOURS,
    RATE_LIMITED,
    SENT,
    SKIPPED,
    ChannelOutcome,
    DispatchResult,
)

LATE_TYPE = "example.late_registered"


class _Capture:
    sent: list = []

    def send(self, recipient, subject, html_body, headers):
        type(self).sent.append(recipient)


CAPTURE = f"{__name__}._Capture"

#: How a host registers a type after the first request was made.
LATE_REGISTRATION = {
    "EMAIL_PROVIDER": CAPTURE,
    "TYPES": {
        LATE_TYPE: {
            "channels": ["email"],
            "group": "system",
            "transactional": True,
            "template": "notifications/email/workspace_invitation_declined.html",
        },
    },
}


@pytest.fixture(autouse=True)
def _clean():
    cache.clear()
    _Capture.sent = []
    notifications_settings.reload()
    yield
    cache.clear()
    notifications_settings.reload()


def _event(notification_type, **payload):
    return Event(
        event_type=EventType.NOTIFICATION_REQUESTED,
        service="test",
        payload={
            "notification_type": notification_type,
            "dedup_key": "letter:1",
            "dedup_ttl": 86400,
            **payload,
        },
    )


# ── the defect ──────────────────────────────────────────────────


@pytest.mark.django_db
def test_an_unregistered_type_does_not_hold_the_key_for_its_later_registration():
    """Requested before the type exists, requested again once it does: the
    second request is the first delivery, and a third is a duplicate."""
    request = {"email": "dest@example.com", "variables": {}}

    with override_settings(STAPEL_NOTIFICATIONS={"EMAIL_PROVIDER": CAPTURE}):
        handle_notification_requested(_event(LATE_TYPE, **request))
    assert _Capture.sent == []

    with override_settings(STAPEL_NOTIFICATIONS=LATE_REGISTRATION):
        handle_notification_requested(_event(LATE_TYPE, **request))
        handle_notification_requested(_event(LATE_TYPE, **request))

    assert _Capture.sent == ["dest@example.com"]
    assert NotificationLog.objects.filter(
        notification_type=LATE_TYPE, status="sent"
    ).count() == 1


# ── what still deduplicates ─────────────────────────────────────


@pytest.mark.django_db
def test_a_delivered_request_repeated_is_still_a_duplicate():
    with override_settings(STAPEL_NOTIFICATIONS={"EMAIL_PROVIDER": CAPTURE}):
        for _ in range(3):
            handle_notification_requested(_event(
                "gdpr.export_ready",
                email="dest@example.com",
                variables={"download_url": "https://x/dl"},
            ))

    assert _Capture.sent == ["dest@example.com"]


@pytest.mark.django_db
def test_a_request_the_recipient_switched_off_is_not_processed_again(user):
    """Suppression is a decision, not a failure: the repeat is not sent and
    not even re-processed (one journal row, not two)."""
    UserContact.objects.create(user_id=user.id, email="u@example.com")
    UserNotificationSettings.objects.create(user_id=user.id, email_system=False)
    request = {"user_id": str(user.id), "variables": {"invited_email": "x@example.com"}}

    with override_settings(STAPEL_NOTIFICATIONS={"EMAIL_PROVIDER": CAPTURE}):
        handle_notification_requested(_event("workspace.invitation.declined", **request))
        handle_notification_requested(_event("workspace.invitation.declined", **request))

    assert _Capture.sent == []
    rows = NotificationLog.objects.filter(notification_type="workspace.invitation.declined")
    assert [(r.status, r.reason) for r in rows] == [("skipped", PREFERENCE_OFF)]


def test_two_identical_requests_in_flight_are_processed_once():
    """The reason the claim is taken before processing: on the suite's cache
    (LocMemCache, whose ``add`` is atomic under its lock) the second of two
    simultaneous requests finds the key taken while the first is still
    being dispatched."""
    start = threading.Barrier(2)
    calls = []

    def slow_delivery(**kwargs):
        calls.append(kwargs["notification_type"])
        time.sleep(0.2)
        return DispatchResult(
            notification_type=kwargs["notification_type"],
            channels={"email": ChannelOutcome(SENT)},
        )

    def request():
        start.wait()
        handle_notification_requested(_event("gdpr.export_ready", email="d@example.com"))

    with mock.patch(
        "stapel_notifications.services.process_notification", side_effect=slow_delivery
    ):
        threads = [threading.Thread(target=request) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    assert calls == ["gdpr.export_ready"]


# ── every way a request can end, and whether it keeps the key ───

def _failed(error):
    return ChannelOutcome(FAILED, PROVIDER_FAILED, error=error)


class ReadTimeout(Exception):
    """Named like the HTTP clients' timeout, which is how it is recognised."""


_HOLDS = [
    ({"email": ChannelOutcome(SENT)}, "sent"),
    ({"email": ChannelOutcome(DEFERRED, QUIET_HOURS)}, "held for quiet hours"),
    ({"email": ChannelOutcome(SKIPPED, PREFERENCE_OFF)}, "group switched off"),
    ({"email": ChannelOutcome(SKIPPED, CATEGORY_MUTED)}, "category muted"),
    ({"email": ChannelOutcome(SKIPPED, DUPLICATE)}, "another delivery holds it"),
    (
        {"email": ChannelOutcome(SENT), "sms": _failed(RuntimeError("down"))},
        "one channel delivered",
    ),
    (
        {"inbox_item_id": "5", "channels": {"email": ChannelOutcome(SKIPPED, NO_ADDRESS)}},
        "an inbox row was written",
    ),
    ({"inbox_item_id": "5"}, "inbox only"),
    ({"email": _failed(TimeoutError("read timed out"))}, "provider timed out"),
    ({"email": _failed(ReadTimeout("read timed out"))}, "client timeout class"),
]

_RELEASES = [
    ({}, "no channel ran (unregistered type, nothing routed)"),
    ({"email": ChannelOutcome(SKIPPED, NO_ADDRESS)}, "no address"),
    ({"email": ChannelOutcome(SKIPPED, RATE_LIMITED)}, "budget spent"),
    ({"email": _failed(RuntimeError("550 mailbox rejected"))}, "provider refused"),
    ({"email": ChannelOutcome(FAILED, PROVIDER_UNCONFIGURED)}, "no provider"),
    (
        {"email": ChannelOutcome(SKIPPED, NO_ADDRESS), "sms": _failed(RuntimeError("down"))},
        "every channel missed",
    ),
]


def _repeat_reaches_dispatch(channels, notification_type="gdpr.export_ready", **payload):
    if "inbox_item_id" in channels:
        fields = dict(channels)
    else:
        fields = {"channels": channels}
    result = DispatchResult(notification_type=notification_type, **fields)
    with mock.patch(
        "stapel_notifications.services.process_notification", return_value=result
    ) as process:
        handle_notification_requested(_event(notification_type, **payload))
        handle_notification_requested(_event(notification_type, **payload))
    return process.call_count == 2


@pytest.mark.parametrize("channels,case", _HOLDS, ids=[c for _, c in _HOLDS])
def test_a_decided_request_keeps_the_key(channels, case):
    assert not _repeat_reaches_dispatch(channels)


@pytest.mark.parametrize("channels,case", _RELEASES, ids=[c for _, c in _RELEASES])
def test_a_request_that_reached_nobody_releases_the_key(channels, case):
    assert _repeat_reaches_dispatch(channels)


@pytest.mark.django_db
def test_a_request_with_an_inbox_row_keeps_the_key():
    """The inbox row is written before any channel and is keyed on the
    event, so a repeat (a new event) would write a second row. A type with a
    category whose only channel misses (no address) must keep the key."""
    from stapel_notifications.models import InboxItem

    inbox_type = {
        "EMAIL_PROVIDER": CAPTURE,
        "CATEGORIES": {"news": {"title_key": "cat.news"}},
        "TYPES": {LATE_TYPE: {"channels": ["email"], "group": "system",
                              "category": "news",
                              "template": "notifications/email/workspace_invitation_declined.html"}},
    }
    request = {"user_id": str(uuid.uuid4()), "variables": {}}

    with override_settings(STAPEL_NOTIFICATIONS=inbox_type):
        handle_notification_requested(_event(LATE_TYPE, **request))
        handle_notification_requested(_event(LATE_TYPE, **request))

    assert _Capture.sent == []
    assert InboxItem.objects.filter(notification_type=LATE_TYPE).count() == 1


def test_an_expired_and_reclaimed_key_is_not_released_by_its_former_owner():
    """A's processing outlives its window; C claims the key and delivers;
    A then misses. A must not delete C's claim, or D is delivered too."""
    calls = []

    def dispatch(**kwargs):
        calls.append(kwargs["event_id"])
        if len(calls) == 1:
            cache.clear()
            handle_notification_requested(_event("gdpr.export_ready"))
            return DispatchResult(notification_type="gdpr.export_ready")
        return DispatchResult(
            notification_type="gdpr.export_ready",
            channels={"email": ChannelOutcome(SENT)},
        )

    with mock.patch(
        "stapel_notifications.services.process_notification", side_effect=dispatch
    ):
        handle_notification_requested(_event("gdpr.export_ready"))
        handle_notification_requested(_event("gdpr.export_ready"))

    assert len(calls) == 2, "D was dispatched after A deleted C's claim"


@pytest.mark.django_db
def test_a_missing_template_releases_the_key_for_the_fixed_deployment():
    """A template the host forgot is a provider failure on the email
    channel, not a delivery: once the template exists the repeat is sent."""
    broken = {
        "EMAIL_PROVIDER": CAPTURE,
        "TYPES": {LATE_TYPE: {"channels": ["email"], "group": "system",
                              "template": "notifications/email/does_not_exist.html"}},
    }
    request = {"email": "dest@example.com", "variables": {}}

    with override_settings(STAPEL_NOTIFICATIONS=broken):
        handle_notification_requested(_event(LATE_TYPE, **request))
    assert _Capture.sent == []
    assert NotificationLog.objects.get(notification_type=LATE_TYPE).status == "failed"

    with override_settings(STAPEL_NOTIFICATIONS=LATE_REGISTRATION):
        handle_notification_requested(_event(LATE_TYPE, **request))
    assert _Capture.sent == ["dest@example.com"]


@pytest.mark.django_db
def test_a_parked_request_keeps_the_key():
    """No address, but the type is parked for the contact mirror's repair
    (RETRY_ON_CONTACT): the reconcile command will send it, so a repeat must
    not send a second one."""
    channels = {"email": ChannelOutcome(SKIPPED, NO_ADDRESS)}
    assert not _repeat_reaches_dispatch(
        channels, "billing.payment_succeeded", user_id=str(uuid.uuid4())
    )


def test_a_result_that_is_not_a_dispatch_result_keeps_the_key():
    """A host that replaced the dispatcher returns nothing this module can
    read: the claim stays, as it did before."""
    with mock.patch(
        "stapel_notifications.services.process_notification", return_value=None
    ) as process:
        handle_notification_requested(_event("gdpr.export_ready"))
        handle_notification_requested(_event("gdpr.export_ready"))
    assert process.call_count == 1
