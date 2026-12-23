"""A ring is not an ordinary notification: it has a deadline, one banner, and an end.

``call_types.CALL_TYPES`` declares it through the per-type keys any host may
use (``delivery_profile``, ``cancellation``); a type that declares none of them
is covered by the golden tests, which this change leaves untouched.
"""
import datetime as dt
import hashlib
import json
import uuid
from unittest import mock

import jsonschema
import pytest
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from stapel_core.bus import Event
from stapel_core.kafka.events import EventType

from stapel_notifications import cancellation, checks, deferred, outcomes
from stapel_notifications.call_types import CALL_TYPES
from stapel_notifications.channels import push as push_channel
from stapel_notifications.delivery_profile import (
    CANCEL_LIFETIME,
    CONTRACT_DATA_KEYS,
    PUSH_DATA_MAX_BYTES,
    parse_deadline,
    tag_of,
)
from stapel_notifications.feed import delivery_state, feed_queryset, unread_count
from stapel_notifications.intake import handle_notification_requested
from stapel_notifications.models import (
    DeferredDelivery,
    DevicePushToken,
    InboxItem,
    NotificationDelivery,
    NotificationLog,
    QuietHours,
    UserNotificationSettings,
)
from stapel_notifications.push_payload import PUSH_PAYLOAD_SCHEMA, compose
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

T0 = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.timezone.utc)
NIGHT = T0.replace(hour=23)


def at(moment):
    return mock.patch("django.utils.timezone.now", return_value=moment)


def after(seconds, base=T0):
    return base + dt.timedelta(seconds=seconds)


def conf(types=None, **extra):
    return override_settings(STAPEL_NOTIFICATIONS={
        "PUSH_PROVIDER": "mock", "NOTIFICATIONS_INBOX": True,
        "QUIET_HOURS_RELEASE_SPREAD": 0,
        "TYPES": {**CALL_TYPES, **(types or {})}, **extra,
    })


@pytest.fixture
def outbox():
    push_channel.mock_outbox.clear()
    yield push_channel.mock_outbox
    push_channel.mock_outbox.clear()


@pytest.fixture
def uid():
    return str(uuid.uuid4())


def device(uid, name="a", platform="android", **kw):
    return DevicePushToken.objects.create(user_id=uid, token=f"{uid}-{name}", platform=platform, **kw)


def call_vars(call_id="c1", now=T0, **extra):
    return {
        "call_id": call_id, "caller_id": str(uuid.uuid4()), "caller_name": "Ann",
        "thread_key": "t-1", "media": "video",
        "expires_at": after(45, now).isoformat(), **extra,
    }


def request(uid, ntype, now=T0, event_id=None, variables=None, **kw):
    with at(now):
        return process_notification(
            ntype, uid, variables if variables is not None else call_vars(),
            event_id=event_id or str(uuid.uuid4()), **kw)


def bus_event(uid, ntype, requested, variables, event_id=None):
    return Event(
        event_type=EventType.NOTIFICATION_REQUESTED, service="video",
        payload={"notification_type": ntype, "user_id": uid, "variables": variables},
        timestamp=int(requested.timestamp() * 1000),
        **({"event_id": event_id} if event_id else {}),
    )


def quiet(uid):
    QuietHours.objects.create(user_id=uid, enabled=True, start=dt.time(22), end=dt.time(8), timezone="UTC")


def cancels(outbox):
    return [e for e in outbox if e["message"]["data"].get("cancel")]


def visible(outbox):
    return [e for e in outbox if not e["message"]["data"].get("cancel")]


# ── The deadline ────────────────────────────────────────────────


def test_a_ring_carries_its_remaining_time_on_every_platform(uid, outbox):
    for platform in ("android", "ios", "web"):
        device(uid, platform, platform)
    with conf():
        assert request(uid, "call.incoming", after(5)).delivered
    sent = {e["platform"]: e["message"] for e in outbox}
    assert sent["android"]["android"]["ttl"] == 40
    assert sent["android"]["android"]["priority"] == "high"
    assert sent["ios"]["apns"]["expiration"] == int(after(45).timestamp())
    assert sent["web"]["webpush"]["headers"]["TTL"] == "40"
    assert sent["web"]["data"]["deadline"] == str(int(after(45).timestamp()))


def test_a_ring_past_its_deadline_is_not_sent(uid, outbox):
    device(uid)
    with conf():
        result = request(uid, "call.incoming", after(45))
    assert result.reason("push") == outcomes.EXPIRED
    assert outbox == []
    row = NotificationLog.objects.get()
    assert (row.status, row.reason) == ("skipped", "expired")


def test_the_deadline_is_asked_again_right_before_the_provider(uid, outbox):
    """It passes between the first check and the send."""
    device(uid)
    clock = mock.Mock(return_value=T0)

    def slow_claim(*args):
        clock.return_value = after(60)
        return True

    with conf(), mock.patch("django.utils.timezone.now", clock), mock.patch(
        "stapel_notifications.services.claim_delivery", slow_claim,
    ):
        result = process_notification("call.incoming", uid, call_vars(), event_id="e1")
    assert result.reason("push") == outcomes.EXPIRED
    assert outbox == []


def test_a_held_ring_is_not_sent_late(uid, outbox):
    device(uid)
    quiet(uid)
    held = {"t.ring": {"channels": ["push"], "group": "system", "expires": "until"}}
    with conf(held):
        # Still good when the window ends; the releaser runs an hour later.
        until = NIGHT + dt.timedelta(hours=9, minutes=5)
        assert request(uid, "t.ring", NIGHT, variables={"until": until.isoformat()}).reason(
            "push") == outcomes.QUIET_HOURS
        with at(NIGHT + dt.timedelta(hours=10)):
            deferred.release_due()
    assert outbox == []
    assert DeferredDelivery.objects.count() == 0
    assert NotificationLog.objects.filter(reason="expired").exists()


@pytest.mark.parametrize("value", [None, "", "soon", "2026-06-01T12:00:45", True, 1780315245000, "nan"])
def test_a_ring_without_a_readable_deadline_is_refused_by_name(uid, outbox, value, caplog):
    device(uid)
    with conf(), mock.patch("stapel_core.observability.metrics.counter") as counter:
        result = request(uid, "call.incoming", variables=call_vars(expires_at=value))
    assert result.reason("push") == outcomes.EXPIRES_INVALID
    assert outbox == []
    assert "call.incoming" in caplog.text
    counter.assert_called_once_with(
        "notifications_expires_invalid_total", labels={"type": "call.incoming"})


def test_a_deadline_is_read_as_iso_or_unix_seconds():
    want = after(45).timestamp()
    assert parse_deadline(after(45)) == parse_deadline(after(45).isoformat()) == want
    assert parse_deadline(want) == parse_deadline(str(want)) == want
    assert parse_deadline("2026-06-01T12:00:45Z") == want


SECONDS = {"t.short": {"channels": ["push"], "group": "system", "expires": 60}}


def test_seconds_count_from_the_original_event_on_a_redelivery(uid, outbox):
    device(uid)
    event = bus_event(uid, "t.short", T0, {})
    with conf(SECONDS):
        with at(after(30)), mock.patch.object(
            push_channel._MockPushProvider, "deliver", side_effect=RuntimeError("down"),
        ):
            handle_notification_requested(event)
        with at(after(50)):
            handle_notification_requested(event)
        assert [e["message"]["android"]["ttl"] for e in outbox] == [10]
        outbox.clear()
        late = bus_event(uid, "t.short", T0, {})
        with at(after(61)):
            handle_notification_requested(late)
    assert outbox == []


def test_seconds_count_from_the_original_event_on_a_release(uid, outbox):
    device(uid)
    quiet(uid)
    types = {"t.long": {"channels": ["push"], "group": "system", "expires": 9 * 3600 + 120}}
    with conf(types):
        with at(NIGHT + dt.timedelta(minutes=1)):
            handle_notification_requested(bus_event(uid, "t.long", NIGHT, {}))
        assert outbox == []
        with at(NIGHT + dt.timedelta(hours=9, minutes=1)):
            deferred.release_due()
    assert [e["message"]["android"]["ttl"] for e in outbox] == [60]


@pytest.mark.parametrize("release", ["digest", "summary"])
def test_what_expired_while_held_is_not_counted_in_the_digest(uid, outbox, release):
    device(uid)
    quiet(uid)
    types = {"t.offer": {"channels": ["push"], "group": "system", "inbox": True, "expires": "until"}}
    ends = NIGHT + dt.timedelta(hours=9)
    with conf(types, QUIET_HOURS_RELEASE=release):
        for minutes in (5, 5, 300, 300):
            request(uid, "t.offer", NIGHT,
                    variables={"until": (ends + dt.timedelta(minutes=minutes)).isoformat()})
        with at(ends + dt.timedelta(hours=1)):  # the releaser runs late
            counts = deferred.release_due()
        assert [e["message"]["data"]["notification_type"] for e in outbox] == [deferred.DIGEST_TYPE]
        assert "2" in outbox[0]["message"]["title"] + outbox[0]["message"]["body"]
    assert counts["digests"] == 1 and not DeferredDelivery.objects.exists()
    # "summary" also settles the held journal row it would have marked `digested`.
    assert NotificationLog.objects.filter(status="skipped", reason="expired").count() == (
        2 if release == "digest" else 4)


# ── The tag ─────────────────────────────────────────────────────


def test_a_repeated_ring_and_the_missed_call_share_one_banner(uid, outbox):
    device(uid)
    device(uid, "w", "web")
    device(uid, "i", "ios")
    with conf():
        request(uid, "call.incoming")
        request(uid, "call.incoming", after(3))
        request(uid, "call.missed", after(50))
    assert len(outbox) == 9 and not cancels(outbox)
    assert {e["message"]["data"]["tag"] for e in outbox} == {"call:c1"}
    for entry in outbox:
        message = entry["message"]
        assert message["android"]["tag"] == message["android"]["collapse_key"] == "call:c1"
        assert message["apns"]["collapse_id"] == "call:c1"
        if entry["platform"] == "web":
            assert message["webpush"]["notification"] == {"tag": "call:c1", "renotify": True}
            assert len(message["webpush"]["headers"]["Topic"]) == 32


def test_a_long_or_odd_tag_fits_every_provider():
    routing = {"collapse": "x:{a}"}
    for value in ("y" * 100, "два слова"):
        tag = tag_of("t", routing, {"a": value})
        assert len(tag) == 64 and tag == tag_of("t", routing, {"a": value})
    assert tag_of("t", routing, {}) == ""


def test_two_variables_cannot_run_into_each_other():
    for template in ("x:{a}:{b}", "{a}{b}"):
        pairs = [("1:2", "3"), ("1", "2:3"), ("1", ":23"), ("12", ":3"), ("1.2", "3")]
        assert len({tag_of("t", {"collapse": template}, dict(zip("ab", p))) for p in pairs}) == len(pairs)


@pytest.mark.parametrize("template,value,tag", [
    ("call:{call_id}", "c1", "call:c1"),
    ("call:{call_id}", "a:b", "call:a:b"),
    ("{call_id}/{call_id}", "1", hashlib.sha256(b"1/1").hexdigest()),
])
def test_a_tag_of_one_variable_is_the_value_in_its_place(template, value, tag):
    assert tag_of("t", {"collapse": template}, {"call_id": value}) == tag


def test_an_unfilled_tag_stops_the_push_only(uid, outbox, mailoutbox):
    device(uid)
    types = {"t.o": {"channels": ["push", "sms", "email"], "group": "system", "inbox": True,
                     "collapse": "o:{oid}", "template": "notifications/email/new_message.html"}}
    with conf(types, SMS_PROVIDER="mock", EMAIL_PROVIDER="smtp"):
        result = request(uid, "t.o", variables={}, phone="+15005550006", email="a@example.com")
    assert result.reason("push") == outcomes.COLLAPSE_INVALID and outbox == []
    assert result.channels["sms"].status == "sent"
    assert result.channels["email"].status == "sent"
    assert [m.to for m in mailoutbox] == [["a@example.com"]]
    assert InboxItem.objects.get().pk == uuid.UUID(result.inbox_item_id)


def feed_of(uid):
    return [(delivery_state(row), row.reason) for row in feed_queryset(uid)]


FEED = {"NOTIFICATIONS_INBOX": False, "FEED_INCLUDE_UNDELIVERED": True}


def test_a_push_stopped_by_its_tag_is_in_the_feed(uid, outbox):
    device(uid)
    with conf(**FEED):
        for _ in range(2):  # a redelivery adds no second item
            result = request(uid, "call.missed", variables={"caller_name": "Ann"}, event_id="e1")
        assert result.reason("push") == outcomes.COLLAPSE_INVALID and outbox == []
        assert feed_of(uid) == [("no_device", outcomes.COLLAPSE_INVALID)]
        assert unread_count(uid) == 1


@pytest.mark.parametrize("reason", [outcomes.PREFERENCE_OFF, outcomes.QUIET_HOURS])
def test_the_recipients_own_switch_outranks_an_unfilled_tag(uid, outbox, reason):
    device(uid)
    types = {"t.o": {"channels": ["push"], "group": "system", "collapse": "o:{oid}",
                     "quiet_hours": "drop"}}
    if reason == outcomes.PREFERENCE_OFF:
        UserNotificationSettings.objects.create(user_id=uid, push_system=False)
    else:
        quiet(uid)
    with conf(types, **FEED):
        result = request(uid, "t.o", NIGHT, variables={})
        assert result.reason("push") == reason and outbox == []
        assert feed_of(uid) == [("muted", reason)]
        assert unread_count(uid) == 0


#: Read by ``str.format``, not by the renderer: each would stay as written, one
#: tag for every call.
UNREAD_TEMPLATES = ("call:{call_id!s}", "call:{call_id:}", "call:{call_id:>9}", "call:{звонок}",
                    "call:{{call_id}}", "call:{{call_id}}-{media}", "call:{call_id}-{", "call")


@pytest.mark.parametrize("template", UNREAD_TEMPLATES)
def test_a_template_the_renderer_does_not_read_never_becomes_a_tag(uid, outbox, template, caplog):
    assert problems({"t": base(collapse=template)})
    device(uid)
    types = {name: {**t, "collapse": template} for name, t in CALL_TYPES.items()}
    with conf(types):
        ended = request(uid, "call.cancelled", variables=call_vars("c1"))
        assert ended.channels == {} and not NotificationDelivery.objects.exists()
        ring = request(uid, "call.incoming", variables=call_vars("c2"))
    assert ring.reason("push") == outcomes.COLLAPSE_INVALID
    assert outbox == [] and "call.incoming" in caplog.text


def test_a_request_that_does_not_fill_the_tag_is_refused_by_name(uid, outbox):
    device(uid)
    with conf():
        variables = call_vars()
        del variables["call_id"]
        assert request(uid, "call.incoming", variables=variables).reason(
            "push") == outcomes.COLLAPSE_INVALID
        assert request(uid, "call.incoming", variables=call_vars("{c-1}")).delivered
    assert len(outbox) == 1


# ── What goes into data ─────────────────────────────────────────


def test_push_data_carries_the_declared_variables_and_nothing_else(uid, outbox):
    device(uid)
    variables = call_vars(push_url="/call/c1", secret_note="x")
    with conf():
        request(uid, "call.incoming", variables=variables)
    data = outbox[0]["message"]["data"]
    assert {k: data[k] for k in ("call_id", "thread_key", "media", "url")} == {
        "call_id": "c1", "thread_key": "t-1", "media": "video", "url": "/call/c1"}
    assert set(data) - CONTRACT_DATA_KEYS == {"call_id", "thread_key", "media", "expires_at"}
    # Nothing about the caller goes to the provider's data by default; the
    # name is in the visible text.
    assert outbox[0]["message"]["body"] == "Ann"


def test_a_host_adds_the_caller_name_itself(uid, outbox):
    device(uid)
    ring = CALL_TYPES["call.incoming"]
    with conf({"call.incoming": {**ring, "push_data": [*ring["push_data"], "caller_name"]}}):
        request(uid, "call.incoming")
    assert outbox[0]["message"]["data"]["caller_name"] == "Ann"


def test_push_data_values_are_strings_written_one_way(uid, outbox):
    device(uid)
    types = {"t.v": {"channels": ["push"], "group": "system",
                     "push_data": ["flag", "n", "d", "none", "badge", "cancel", "from"]}}
    with conf(types):
        for d in ({"b": 1, "a": 2}, {"a": 2, "b": 1}):
            request(uid, "t.v", variables={"flag": True, "n": 3, "d": d, "none": None, "badge": "99",
                                                "cancel": "1", "from": "x"})
    one, two = (e["message"]["data"] for e in outbox)
    assert (one["flag"], one["n"], one["d"]) == ("true", "3", '{"a":2,"b":1}')
    assert one["d"] == two["d"] and "none" not in one
    # A caller cannot write the contract's keys, present or absent.
    assert one["badge"] == "1" and not {"cancel", "from"} & set(one)


def test_push_data_over_the_limit_refuses_the_push_by_name(uid, outbox, caplog):
    device(uid)
    types = {"t.big": {"channels": ["push"], "group": "system", "push_data": ["blob"]}}
    with conf(types):
        fits = request(uid, "t.big", variables={"blob": "x" * (PUSH_DATA_MAX_BYTES - 4)})
        over = request(uid, "t.big", variables={"blob": "x" * (PUSH_DATA_MAX_BYTES - 3)})
    assert fits.delivered and len(outbox) == 1
    assert over.reason("push") == outcomes.PUSH_DATA_TOO_LARGE
    assert oversize_lines(caplog) == ["t.big"]


def oversize_lines(caplog):
    """The types the services logger named as refused for their ``push_data``."""
    return [
        r.args[0] for r in caplog.records
        if r.name == "stapel_notifications.services" and r.levelname == "ERROR"
        and "over 2048 bytes" in r.getMessage()
    ]


# ── The end of a ring ───────────────────────────────────────────


def cancel(uid, now=None, call_id="c1", **kw):
    return request(uid, "call.cancelled", now or after(10), variables={"call_id": call_id}, **kw)


def test_a_cancel_removes_the_ring_and_closes_its_items(uid, outbox):
    phone = device(uid)
    with conf():
        request(uid, "call.incoming")
        assert InboxItem.objects.get().read_at is None
        result = cancel(uid)
        ring = NotificationLog.objects.get()  # the cancel is no journal row
    assert result.reason("push") == "" and result.delivered
    (entry,) = cancels(outbox)
    assert entry["device"] == phone.pk
    message = entry["message"]
    assert message["data"]["tag"] == "call:c1" and message["data"]["call_id"] == "c1"
    assert message["data"]["badge"] == "0"
    assert ring.read_at is not None and InboxItem.objects.get().read_at is not None


def assert_shows_nothing(message):
    """What makes a native cancel safe at any time: no key a device displays,
    sounds or counts by, in the message and in what FCM is handed."""
    assert set(message) <= {"data", "android", "apns", "webpush"}
    assert set(message["android"]) <= {"priority", "ttl", "collapse_key"}
    assert set(message["apns"]) <= {"content_available", "expiration", "collapse_id"}
    assert set(message.get("webpush", {})) <= {"headers"}
    messaging = pytest.importorskip("firebase_admin.messaging")
    from firebase_admin._messaging_encoder import MessageEncoder

    wire = json.loads(json.dumps(
        push_channel._fcm_message(messaging, "tok", message), cls=MessageEncoder))
    assert "notification" not in wire and "notification" not in wire["android"]
    assert "notification" not in wire.get("webpush", {})
    assert wire["apns"]["payload"] == {"aps": {"content-available": 1}}
    assert wire["apns"]["headers"]["apns-push-type"] == "background"


@pytest.mark.parametrize("seconds", [10, 44, 45, 46, 4000])
def test_a_native_cancel_has_its_own_lifetime_whatever_the_ring_s(uid, outbox, seconds):
    """It shows nothing, so it may outlive the ring: a banner drawn by the
    system stays on the phone until something takes it away."""
    for platform in ("android", "ios"):
        device(uid, platform, platform)
    with conf():
        request(uid, "call.incoming")
        assert cancel(uid, after(seconds)).delivered
    rings, ends = ({e["platform"]: e["message"] for e in kind(outbox)} for kind in (visible, cancels))
    assert CANCEL_LIFETIME == 3600
    assert ends["android"]["android"]["ttl"] == 3600
    assert ends["ios"]["apns"]["expiration"] == int(after(seconds + 3600).timestamp())
    # The same slot: a ring still queued is replaced, not followed.
    assert ends["android"]["android"]["collapse_key"] == rings["android"]["android"]["collapse_key"]
    assert ends["ios"]["apns"]["collapse_id"] == rings["ios"]["apns"]["collapse_id"]
    for message in ends.values():
        assert_shows_nothing(message)
        assert "cancel_title" not in message["data"]


@pytest.mark.parametrize("seconds,ttl", [(10, "35"), (44, "1"), (45, "0"), (46, "0"), (4000, "0")])
def test_a_web_cancel_never_waits_longer_than_the_ring_would(uid, outbox, seconds, ttl):
    """It may carry text. Past the ring's deadline: to an online browser or never."""
    device(uid, platform="web")
    with conf():
        request(uid, "call.incoming")
        assert cancel(uid, after(seconds)).delivered
    ring, end = (e["message"]["webpush"]["headers"] for e in outbox)
    assert end["TTL"] == ttl and end["Topic"] == ring["Topic"]


def test_a_web_cancel_is_also_bounded_by_the_ring_s_own_web_ttl(uid, outbox):
    phone, web = device(uid), device(uid, "w", "web")
    with conf(PUSH_WEB_TTL=20):
        for call_id in ("c1", "c2"):
            request(uid, "call.incoming", variables=call_vars(call_id))
        cancel(uid, after(5))
        cancel(uid, after(20), call_id="c2")
    for call_id, ttl in (("c1", "15"), ("c2", "0")):
        got = {e["device"]: e["message"] for e in cancels(outbox)
               if e["message"]["data"]["call_id"] == call_id}
        assert got[web.pk]["webpush"]["headers"]["TTL"] == ttl
        assert got[phone.pk]["android"]["ttl"] == CANCEL_LIFETIME


def test_a_repeated_ring_is_cancelled_by_its_latest_deadline(uid, outbox):
    device(uid, platform="web")
    with conf():
        request(uid, "call.incoming")
        request(uid, "call.incoming", after(30), variables=call_vars(now=after(30)))
        cancel(uid, after(50))
    assert cancels(outbox)[0]["message"]["webpush"]["headers"]["TTL"] == "25"


def test_a_cancel_without_a_ring_deadline_does_not_wait_for_a_browser():
    """A custom provider may compose one from its own data."""
    message = compose(title="", body="", data={"cancel": "1", "tag": "t"}, platform="web")
    assert message["webpush"]["headers"]["TTL"] == "0"


@pytest.mark.parametrize("seconds", [44, 45, 46])
@pytest.mark.parametrize("platform", ["android", "ios", "web"])
def test_ring_timeout_missed_in_quiet_hours(uid, outbox, seconds, platform):
    """Nobody answers at night: the missed call is held until the morning and the
    ring's banner goes at once, though its deadline is what ended it."""
    phone = device(uid, platform=platform)
    quiet(uid)
    with conf():
        request(uid, "call.incoming", NIGHT, variables=call_vars(now=NIGHT))
        device(uid, "late", platform)
        result = request(uid, "call.missed", after(seconds, NIGHT), variables=call_vars(now=NIGHT))
        assert InboxItem.objects.get(notification_type="call.incoming").read_at is not None
    assert result.reason("push") == outcomes.QUIET_HOURS
    (entry,) = cancels(outbox)
    assert entry["device"] == phone.pk
    assert_shows_nothing(entry["message"])


@pytest.mark.parametrize("change", ["moved", "denied", "gone"])
def test_a_cancel_nobody_received_is_not_reported_as_sent(uid, outbox, change):
    row = DevicePushToken.objects.filter(pk=device(uid).pk)
    with conf():
        request(uid, "call.incoming")
        if change == "moved":
            row.update(user_id=uuid.uuid4())
        elif change == "denied":
            row.update(permission="denied")
        else:
            row.delete()
        result = cancel(uid)
    assert result.channels["push"] == outcomes.ChannelOutcome("skipped", outcomes.NO_ADDRESS)
    assert cancels(outbox) == []


def test_a_cancel_shows_nothing_and_only_web_gets_the_text(uid, outbox):
    for platform in ("android", "ios", "web"):
        device(uid, platform, platform)
    with conf():
        request(uid, "call.incoming")
        cancel(uid, language="ru")
    validator = jsonschema.Draft202012Validator({
        "$ref": "#/$defs/CancelMessage", "$defs": PUSH_PAYLOAD_SCHEMA["$defs"]})
    by_platform = {e["platform"]: e["message"] for e in cancels(outbox)}
    assert set(by_platform) == {"android", "ios", "web"}
    for platform, message in by_platform.items():
        assert not list(validator.iter_errors(message))
        assert "title" not in message and "body" not in message
        assert ("cancel_title" in message["data"]) == (platform == "web")
        assert "Ann" not in json.dumps(message)
    assert by_platform["web"]["data"]["cancel_title"] == "Звонок завершён"


def test_a_cancel_text_with_a_caller_value_is_not_used(uid, outbox):
    device(uid, platform="web")
    with conf(TEXT={"notification.call.cancelled.push_title": "Read this: {call_id}"}):
        request(uid, "call.incoming")
        cancel(uid)
    assert "cancel_title" not in cancels(outbox)[0]["message"]["data"]


def test_a_cancel_reaches_only_the_devices_the_ring_reached(uid, outbox):
    shown = device(uid, "a")
    muted = device(uid, "b", permission="denied")
    with conf():
        request(uid, "call.incoming")
        DevicePushToken.objects.filter(pk=muted.pk).update(permission="granted")
        device(uid, "new")
        cancel(uid)
    assert [e["device"] for e in cancels(outbox)] == [shown.pk]


@pytest.mark.parametrize("why", ["never", "muted", "held", "expired", "refused"])
def test_a_ring_shown_nowhere_gets_no_cancel(uid, outbox, why):
    device(uid)
    moment = NIGHT if why == "held" else T0
    types = {}
    if why == "muted":
        UserNotificationSettings.objects.create(
            user_id=uid, channel_preferences={"push_calls": False})
    if why == "held":
        quiet(uid)
        types = {"call.incoming": {**CALL_TYPES["call.incoming"], "quiet_hours": "hold"}}
    variables = call_vars(now=moment)
    if why == "held":
        variables["expires_at"] = after(11 * 3600, moment).isoformat()
    if why == "expired":
        variables["expires_at"] = after(-1).isoformat()
    if why == "refused":
        variables["thread_key"] = "x" * 4000
    with conf(types, FEED_INCLUDE_UNDELIVERED=True):
        if why != "never":
            assert not request(uid, "call.incoming", moment, variables=variables).delivered
        result = cancel(uid, after(10, moment))
        assert result.reason("push") == outcomes.NOT_SHOWN
        assert DeferredDelivery.objects.count() == 0
        with at(moment + dt.timedelta(hours=12)):
            deferred.release_due()
    assert outbox == []


def test_a_cancel_ignores_mutes_and_quiet_hours_once_the_ring_was_shown(uid, outbox):
    device(uid)
    evening = NIGHT.replace(hour=21, minute=59, second=50)
    quiet(uid)
    with conf():
        request(uid, "call.incoming", evening, variables=call_vars(now=evening))
        UserNotificationSettings.objects.create(
            user_id=uid, channel_preferences={"push_calls": False})
        cancel(uid, after(20, evening))
    assert len(visible(outbox)) == len(cancels(outbox)) == 1


def test_a_repeated_cancel_changes_nothing(uid, outbox):
    device(uid)
    with conf():
        request(uid, "call.incoming")
        cancel(uid, event_id="same")
        cancel(uid, event_id="same")
        assert cancel(uid).reason("push") == outcomes.DUPLICATE
    assert len(cancels(outbox)) == 1


def test_a_failed_cancel_can_be_asked_for_again(uid, outbox):
    device(uid)
    with conf():
        request(uid, "call.incoming")
        with mock.patch.object(push_channel._MockPushProvider, "cancel",
                               side_effect=RuntimeError("down")):
            assert cancel(uid).reason("push") == outcomes.PROVIDER_FAILED
        assert cancel(uid).delivered


def test_a_cancel_touches_only_its_own_call_and_person(uid, outbox):
    other = str(uuid.uuid4())
    device(uid)
    device(other)
    with conf():
        request(uid, "call.incoming")
        request(uid, "call.incoming", variables=call_vars("c2"))
        request(other, "call.incoming")
        cancel(uid)
        assert set(InboxItem.objects.filter(read_at=None).values_list(
            "user_id", flat=True)) == {uuid.UUID(uid), uuid.UUID(other)}
    assert [(e["user_id"], e["message"]["data"]["tag"]) for e in cancels(outbox)] == [(uid, "call:c1")]


def test_a_ring_that_arrives_after_its_cancel_is_not_sent(uid, outbox):
    device(uid)
    with conf():
        cancel(uid, T0)
        result = request(uid, "call.incoming", after(1))
        assert result.reason("push") == outcomes.CANCELLED
        assert InboxItem.objects.count() == 0
        assert request(uid, "call.incoming", variables=call_vars("c2")).delivered
    assert len(outbox) == 1


def test_a_ring_after_the_tombstone_is_stopped_by_its_own_deadline(uid, outbox):
    """Even one whose requester gave it a deadline a week away."""
    assert cancellation.TOMBSTONE_TTL == 86400 > cancellation.MAX_RING_LIFETIME == 82800
    device(uid)
    ring = bus_event(uid, "call.incoming", T0,
                     call_vars(expires_at=after(7 * 86400).isoformat()))
    with conf():
        cancel(uid, after(5))
        with at(after(86400 + 6)):
            assert not cancellation.is_over(uid, "call.incoming", "call:c1")
            handle_notification_requested(ring)
    assert outbox == []
    assert NotificationLog.objects.get().reason == outcomes.EXPIRED


def test_an_old_tombstone_of_the_same_call_is_renewed(uid):
    with conf():
        cancel(uid, T0)
        cancel(uid, after(86401))
        with at(after(86402)):
            assert cancellation.is_over(uid, "call.incoming", "call:c1")
    assert NotificationDelivery.objects.count() == 1


def test_a_cancel_deletes_only_rows_of_its_own_call(uid):
    with conf():
        cancel(uid, T0)
        with CaptureQueriesContext(connection) as queries:
            cancel(uid, after(86401), call_id="c2")
    table = NotificationDelivery._meta.db_table
    deletes = [q["sql"] for q in queries.captured_queries if table in q["sql"] and "LIKE" in q["sql"]]
    assert deletes == []
    assert NotificationDelivery.objects.count() == 2


def test_the_release_run_sweeps_old_tombstones_in_batches(uid):
    device(uid)
    with conf():
        for call_id in ("c1", "c2", "c3"):
            request(uid, "call.incoming", variables=call_vars(call_id), event_id=f"cancelled-{call_id}")
            cancel(uid, call_id=call_id)
        cancel(uid, after(86400), call_id="fresh")
        kept = NotificationDelivery.objects.filter(event_id__startswith="cancelled-").count()
        with at(after(86400 + 60)), mock.patch.object(cancellation, "SWEEP_BATCH", 4):
            deferred.release_due()
            assert NotificationDelivery.objects.count() == 3 + 2 + 1
            deferred.release_due()
    left = NotificationDelivery.objects.exclude(event_id__startswith="cancelled-")
    assert kept == 3 and NotificationDelivery.objects.count() == 4
    assert left.get().created_at == after(86400)


def test_a_ring_in_flight_while_cancelled_is_taken_back(uid, outbox):
    phone = device(uid)
    real = push_channel._MockPushProvider.deliver

    def deliver(self, *args):
        report = real(self, *args)
        process_notification("call.cancelled", uid, {"call_id": "c1"}, event_id="cancel")
        return report

    with conf(), mock.patch.object(push_channel._MockPushProvider, "deliver", deliver):
        request(uid, "call.incoming")
    assert [e["device"] for e in cancels(outbox)] == [phone.pk]
    assert_shows_nothing(cancels(outbox)[0]["message"])


def test_a_missed_call_closes_the_ring_and_a_later_cancel_leaves_it_alone(uid, outbox):
    device(uid)
    with conf():
        request(uid, "call.incoming")
        request(uid, "call.missed", after(46))
        cancel(uid, after(47))
        unread = InboxItem.objects.filter(read_at=None)
        assert [i.notification_type for i in unread] == ["call.missed"]
    assert cancels(outbox) == []


def test_a_held_missed_call_takes_the_ring_away_at_once(uid, outbox):
    device(uid)
    evening = NIGHT.replace(hour=21, minute=59, second=30)
    quiet(uid)
    with conf():
        request(uid, "call.incoming", evening, variables=call_vars(now=evening))
        result = request(uid, "call.missed", after(46, evening))
        assert result.reason("push") == outcomes.QUIET_HOURS
        assert len(cancels(outbox)) == 1
        with at(NIGHT + dt.timedelta(hours=10)):
            deferred.release_due()
    assert [e["message"]["data"]["notification_type"] for e in visible(outbox)] == [
        "call.incoming", "call.missed"]
    assert len(cancels(outbox)) == 1


def test_a_provider_without_cancel_is_not_handed_an_empty_push(uid, outbox):
    device(uid)
    with conf():
        request(uid, "call.incoming")
        with mock.patch.object(push_channel, "_get_provider", return_value=object()):
            assert cancel(uid).reason("push") == outcomes.CANCEL_UNSUPPORTED


def test_the_tag_digest_is_never_shown_to_a_client(uid, outbox):
    from stapel_notifications.inbox import item_payload
    from stapel_notifications.realtime import feed_item_payload

    device(uid)
    with conf():
        request(uid, "call.incoming", variables=call_vars(push_tag_ref="mine"))
        row, item = NotificationLog.objects.get(), InboxItem.objects.get()
    assert row.data["push_tag_ref"] == item.data["push_tag_ref"] != "mine"
    assert "push_tag_ref" not in feed_item_payload(row)["data"]
    assert "push_tag_ref" not in item_payload(item)["data"]


# ── What FCM is handed ──────────────────────────────────────────


def _fcm(data, platform):
    messaging = pytest.importorskip("firebase_admin.messaging")
    from firebase_admin._messaging_encoder import MessageEncoder

    payload = compose(title="T", body="B", data=data, platform=platform)
    return json.loads(json.dumps(
        push_channel._fcm_message(messaging, "tok", payload), cls=MessageEncoder))


def test_fcm_is_handed_the_deadline_and_the_tag():
    data = {"v": "1", "group": "calls", "badge": "1", "tag": "call:c1",
            "deadline": str(int(after(30).timestamp()))}
    with at(T0):
        wire = _fcm(data, "web")
    assert wire["android"]["ttl"] == "30s"
    assert wire["webpush"]["headers"]["TTL"] == "30"
    assert wire["android"]["collapse_key"] == wire["android"]["notification"]["tag"] == "call:c1"
    assert wire["apns"]["headers"] == {
        "apns-expiration": data["deadline"], "apns-collapse-id": "call:c1"}
    assert wire["webpush"]["notification"]["tag"] == "call:c1"


def test_an_fcm_cancel_has_no_notification_anywhere():
    data = {"v": "1", "group": "calls", "badge": "0", "tag": "call:c1",
            "cancel": "1", "cancel_title": "Call ended",
            "deadline": str(int(after(30).timestamp()))}
    with at(T0):
        wire, web = _fcm(data, "ios"), _fcm(data, "web")
    assert '"notification"' not in json.dumps(wire)
    assert wire["apns"]["payload"] == {"aps": {"content-available": 1}}
    assert wire["apns"]["headers"]["apns-push-type"] == "background"
    assert wire["apns"]["headers"]["apns-expiration"] == str(int(after(3600).timestamp()))
    assert wire["android"]["ttl"] == "3600s"
    assert "cancel_title" not in wire["data"]
    assert web["data"]["cancel_title"] == "Call ended"
    assert web["webpush"]["headers"]["TTL"] == "30"
    with at(after(30)):
        assert _fcm(data, "web")["webpush"]["headers"]["TTL"] == "0"


# ── The declaration ─────────────────────────────────────────────


def problems(types):
    with override_settings(STAPEL_NOTIFICATIONS={"TYPES": types}):
        return [e.msg for e in checks.check_delivery_profiles(None)]


def base(**kw):
    return {"channels": ["push"], "group": "calls", **kw}


RING = base(expires="until", collapse="r:{id}")


def test_the_shipped_declaration_passes_every_check():
    from django.core.checks import run_checks

    with conf():
        ours = [m for m in run_checks() if "call." in m.msg and m.level >= 40]
        assert ours == [] and problems(CALL_TYPES) == []


@pytest.mark.parametrize("types", [
    {"t": base(expires="")},
    {"t": base(expires=0)},
    {"t": base(expires=True)},
    {"t": base(expires=None)},
    {"t": base(expires="in a minute")},
    {"t": base(collapse="fixed")},
    {"t": base(collapse="{")},
    {"t": base(collapse="{a.b}")},
    {"t": base(push_data="call_id")},
    {"t": base(push_data=["badge"])},
    {"t": base(push_data=["url"])},
    {"t": base(push_data=["from"])},
    {"t": base(push_data=["gcm.x"])},
    {"t": base(collapse="r:{id}", cancels="absent")},
    {"t": base(collapse="r:{id}", cancels="t")},
    {"r": RING, "t": base(cancels="r")},
    {"r": base(expires="until"), "t": base(collapse="r:{id}", supersedes="r")},
    {"r": base(collapse="r:{id}"), "t": base(collapse="r:{id}", supersedes="r")},
    {"r": base(collapse="r:{id}", expires=86400), "t": base(collapse="r:{id}", cancels="r")},
    {"r": RING, "t": base(collapse="r:{id}", supersedes="r", cancels="r")},
    {"a": {**RING, "supersedes": "b"}, "b": {**RING, "supersedes": "a"}},
], ids=lambda types: str(sorted(types.items()))[:70])
def test_a_declaration_that_cannot_mean_what_it_says_stops_the_boot(types):
    assert problems(types)


@pytest.mark.parametrize("key", sorted(CONTRACT_DATA_KEYS))
def test_no_contract_key_can_be_declared_as_push_data(key):
    assert problems({"t": base(push_data=[key])})


def test_the_reserved_names_are_the_schema_s():
    assert CONTRACT_DATA_KEYS == set(PUSH_PAYLOAD_SCHEMA["$defs"]["PushData"]["properties"])


def test_calls_and_messages_have_separate_switches(uid, outbox):
    device(uid)
    UserNotificationSettings.objects.create(user_id=uid, push_messages=False)
    with conf():
        assert request(uid, "call.incoming").delivered
        UserNotificationSettings.objects.update(
            push_messages=True, channel_preferences={"push_calls": False})
        assert request(uid, "call.incoming").reason("push") == outcomes.PREFERENCE_OFF
        assert request(uid, "new_message", variables={}).reason("push") == ""


def test_undeclared_call_types_are_still_dropped(uid, outbox):
    device(uid)
    with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "mock"}):
        assert request(uid, "call.incoming").channels == {}
    assert outbox == []


# ── Repeats, neighbours and ordering ────────────────────────────


class Killed(BaseException):
    """The process dies: no handler below the caller catches this."""


def test_a_redelivered_missed_call_does_not_take_its_own_banner_down(uid, outbox):
    """It died after the provider accepted the push and before the claim was confirmed."""
    device(uid)
    with conf():
        request(uid, "call.incoming")
        with mock.patch("stapel_notifications.services.confirm_delivery", side_effect=Killed):
            with pytest.raises(Killed):
                request(uid, "call.missed", after(46), event_id="m")
        again = request(uid, "call.missed", after(47), event_id="m")
    assert again.reason("push") == outcomes.DUPLICATE
    assert cancels(outbox) == [] and len(visible(outbox)) == 2


def test_new_event_ids_under_one_dedup_key_add_one_feed_item(uid, outbox):
    device(uid)
    payload = {"notification_type": "call.missed", "user_id": uid,
               "variables": {"caller_name": "Ann"}, "dedup_key": "missed-1"}
    with conf(**FEED):
        for n in range(3):
            handle_notification_requested(Event(
                event_type=EventType.NOTIFICATION_REQUESTED, service="video",
                payload=payload, event_id=f"retry-{n}"))
        assert feed_of(uid) == [("no_device", outcomes.COLLAPSE_INVALID)]
        assert unread_count(uid) == 1


@pytest.mark.parametrize("reason", [outcomes.PREFERENCE_OFF, outcomes.QUIET_HOURS])
def test_the_recipients_own_switch_outranks_oversized_push_data(uid, outbox, reason, caplog):
    device(uid)
    types = {"t.big": {"channels": ["push"], "group": "system", "push_data": ["blob"],
                       "quiet_hours": "drop"}}
    if reason == outcomes.PREFERENCE_OFF:
        UserNotificationSettings.objects.create(user_id=uid, push_system=False)
    else:
        quiet(uid)
    with conf(types, **FEED):
        result = request(uid, "t.big", NIGHT, variables={"blob": "x" * PUSH_DATA_MAX_BYTES})
        assert result.reason("push") == reason and outbox == []
        assert feed_of(uid) == [("muted", reason)]
    assert oversize_lines(caplog) == []


def test_oversized_push_data_claims_no_feed_item(uid, outbox):
    """A redelivery that is then muted still gets its item."""
    device(uid)
    types = {"t.big": {"channels": ["push"], "group": "system", "push_data": ["blob"]}}
    with conf(types, **FEED):
        variables = {"blob": "x" * PUSH_DATA_MAX_BYTES}
        first = request(uid, "t.big", variables=variables, event_id="e1")
        assert first.reason("push") == outcomes.PUSH_DATA_TOO_LARGE and feed_of(uid) == []
        UserNotificationSettings.objects.create(user_id=uid, push_system=False)
        request(uid, "t.big", variables=variables, event_id="e1")
        assert feed_of(uid) == [("muted", outcomes.PREFERENCE_OFF)]


def test_an_unfilled_tag_is_not_held(uid, outbox):
    device(uid)
    quiet(uid)
    types = {"t.o": {"channels": ["push"], "group": "system", "collapse": "o:{oid}"}}
    with conf(types, **FEED):
        result = request(uid, "t.o", NIGHT, variables={})
        assert result.reason("push") == outcomes.COLLAPSE_INVALID
        assert not DeferredDelivery.objects.exists() and outbox == []
        assert feed_of(uid) == [("no_device", outcomes.COLLAPSE_INVALID)]


def test_one_persons_cancel_does_not_stop_the_ring_of_another(uid, outbox):
    other = str(uuid.uuid4())
    device(other)
    with conf():
        cancel(uid)
        assert request(other, "call.incoming").delivered
    assert len(visible(outbox)) == 1


def test_a_cancel_looks_only_at_what_its_own_person_was_sent(uid, outbox):
    other = str(uuid.uuid4())
    device(other)
    with conf():
        request(other, "call.incoming")
        assert cancel(uid).reason("push") == outcomes.NOT_SHOWN
    assert cancels(outbox) == []


def test_a_repeated_ring_in_flight_while_cancelled_is_taken_back_again(uid, outbox):
    """The cancel sent for the first ring does not count for the one behind it."""
    device(uid)
    real = push_channel._MockPushProvider.deliver

    def deliver(self, *args):
        report = real(self, *args)
        cancel(uid)
        return report

    with conf():
        request(uid, "call.incoming")
        with mock.patch.object(push_channel._MockPushProvider, "deliver", deliver):
            request(uid, "call.incoming", after(5))
    assert len(cancels(outbox)) == 2
