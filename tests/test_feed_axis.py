"""``NOTIFICATIONS_FEED`` off is off for the feed socket too.

The socket (``ws/notifications/inbox``) carries the feed's events
(``notification.new`` / ``notification.read``) and the inbox's (``inbox.new``
/ ``inbox.read``). It is routed while either axis is on; each event type is
emitted only while its own axis is on.
"""
import uuid

import pytest
from django.test import override_settings

from stapel_notifications import inbox, realtime
from stapel_notifications.models import InboxItem, NotificationLog

pytestmark = pytest.mark.django_db


def axes(feed, inbox_on):
    return override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_FEED": feed, "NOTIFICATIONS_INBOX": inbox_on,
    })


@pytest.fixture
def signals(monkeypatch):
    import stapel_core.comm as comm

    sent = []
    monkeypatch.setattr(comm, "signal", lambda stream, kind, payload: sent.append(kind))
    return sent


def _row(uid):
    return NotificationLog.objects.create(
        user_id=uid, notification_type="new_message", channel="push",
        status="sent", language="en", recipient=str(uid),
    )


def _routes():
    pytest.importorskip("stapel_realtime", reason="stapel-notifications[realtime] not installed")
    from stapel_notifications import routing

    return [str(r.pattern) for r in routing.websocket_urlpatterns]


@pytest.mark.parametrize("feed,inbox_on,routed", [
    (True, False, True), (False, True, True), (True, True, True), (False, False, False),
])
def test_the_socket_is_routed_while_feed_or_inbox_is_on(feed, inbox_on, routed):
    with axes(feed, inbox_on):
        assert _routes() == (["ws/notifications/inbox"] if routed else [])


@pytest.mark.parametrize("feed", [False, True])
def test_feed_events_follow_the_feed_axis(signals, feed):
    uid = uuid.uuid4()
    with axes(feed, True):
        realtime.broadcast_feed_item(_row(uid))
        realtime.broadcast_feed_read(uid, [], True, 0)
    expected = [realtime.SIGNAL_NEW, realtime.SIGNAL_READ] if feed else []
    assert signals == expected


@pytest.mark.parametrize("inbox_on", [False, True])
def test_inbox_events_follow_the_inbox_axis(signals, inbox_on):
    uid = uuid.uuid4()
    item = InboxItem.objects.create(user_id=uid, notification_type="t", idempotency_key="k")
    with axes(True, inbox_on):
        inbox._broadcast_new(item)
        inbox._broadcast_read(uid, [str(item.id)], False, 0)
    expected = [realtime.SIGNAL_INBOX_NEW, realtime.SIGNAL_INBOX_READ] if inbox_on else []
    assert signals == expected


def test_feed_off_still_writes_the_journal_row():
    """The journal is the delivery record (idempotency, admin, GDPR), not the
    feed: feed off removes the routes and the events, never the row."""
    from stapel_notifications.models import DevicePushToken
    from stapel_notifications.services import process_notification

    uid = uuid.uuid4()
    DevicePushToken.objects.create(user_id=uid, token=f"tok-{uid}", platform="android")
    with override_settings(STAPEL_NOTIFICATIONS={"NOTIFICATIONS_FEED": False, "PUSH_PROVIDER": "mock"}):
        process_notification("new_message", str(uid), {})
    assert NotificationLog.objects.filter(user_id=uid, channel="push", status="sent").count() == 1


@pytest.mark.parametrize("feed,inbox_on,warned", [(False, False, False), (True, False, True)])
def test_w006_only_for_a_routed_socket(monkeypatch, feed, inbox_on, warned):
    pytest.importorskip("stapel_realtime", reason="stapel-notifications[realtime] not installed")
    import stapel_core.comm as comm

    from stapel_notifications.checks import check_feed_stream_is_deliverable

    monkeypatch.setattr(comm, "signal_transport", lambda: None)
    with axes(feed, inbox_on):
        found = check_feed_stream_is_deliverable(None)
    assert [f.id for f in found] == (["stapel_notifications.W006"] if warned else [])


# ── the badge: nothing can mark a row read when both axes are off ────────────


@pytest.fixture
def outbox():
    from stapel_notifications.channels import push as push_channel

    push_channel.mock_outbox.clear()
    yield push_channel.mock_outbox
    push_channel.mock_outbox.clear()


def _push(feed, inbox_on, outbox):
    from stapel_notifications.models import DevicePushToken
    from stapel_notifications.services import process_notification

    uid = uuid.uuid4()
    DevicePushToken.objects.create(user_id=uid, token=f"tok-{uid}", platform="ios")
    with override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_FEED": feed, "NOTIFICATIONS_INBOX": inbox_on, "PUSH_PROVIDER": "mock",
    }):
        process_notification("new_message", str(uid), {})
    return outbox[-1]["message"]


def test_both_off_the_badge_is_present_and_zero(outbox):
    """Nothing can mark a row read, so the badge says 0 — in both places, in
    the 0.33.0 string form, and the message still meets docs/push.json."""
    from .test_push_payload import _validate

    message = _push(False, False, outbox)
    assert message["data"]["badge"] == "0"
    assert message["apns"]["badge"] == 0
    _validate(message)


@pytest.mark.parametrize("feed,inbox_on", [(True, False), (False, True), (True, True)])
def test_a_badge_while_something_can_mark_it_read(outbox, feed, inbox_on):
    message = _push(feed, inbox_on, outbox)
    assert message["data"]["badge"] == "1"
    assert message["apns"]["badge"] == 1


def test_a_direct_send_push_without_a_badge_gets_apns_badge_zero(monkeypatch):
    """0.33.0 behaviour of ``send_push(user, title, body, data)`` when the
    caller's data carries no badge: the FCM message says aps.badge = 0."""
    messaging = pytest.importorskip("firebase_admin.messaging")
    from stapel_notifications.channels import push as push_channel
    from stapel_notifications.models import DevicePushToken

    sent = []
    monkeypatch.setattr(push_channel, "_ensure_firebase", lambda: True)
    monkeypatch.setattr(messaging, "send", lambda message: sent.append(message))
    uid = uuid.uuid4()
    DevicePushToken.objects.create(user_id=uid, token=f"tok-{uid}", platform="ios")
    data = {"v": "1", "notification_id": str(uuid.uuid4()),
            "notification_type": "new_message", "group": "messages"}
    with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "fcm"}):
        assert push_channel.send_push(str(uid), "T", "B", data) == 1
    assert sent[0].apns.payload.aps.badge == 0


def test_the_default_surface_sends_the_0_31_1_payload_shape(outbox):
    """Shipped defaults (feed on): the badge and every key in 0.31.1's order."""
    from stapel_notifications.conf import DEFAULTS, notifications_settings
    from stapel_notifications.models import DevicePushToken
    from stapel_notifications.services import process_notification

    saved = dict(notifications_settings.defaults)
    notifications_settings.defaults.update(DEFAULTS)
    try:
        uid = uuid.uuid4()
        DevicePushToken.objects.create(user_id=uid, token=f"tok-{uid}", platform="ios")
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "mock"}):
            process_notification("new_message", str(uid), {})
    finally:
        notifications_settings.defaults.clear()
        notifications_settings.defaults.update(saved)
        notifications_settings.reload()
    message = outbox[-1]["message"]
    assert list(message["data"]) == ["v", "notification_type", "group", "badge", "notification_id"]
    assert message["data"]["badge"] == "1"
    assert message["apns"] == {"badge": 1, "sound": "default", "thread_id": "messages"}
