"""Quiet hours per type: hold, deliver, silent, drop - and the person's choice.

The 0.36 meanings of the key are pinned apart, on a recorded transcript
(``tests/test_quiet_hours_golden_0_36.py``).
"""
import datetime as dt
import json
import uuid
from unittest import mock

import jsonschema
import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from rest_framework.test import APIClient

from stapel_notifications import checks, deferred, outcomes
from stapel_notifications.call_types import CALL_TYPES
from stapel_notifications.channels import push as push_channel
from stapel_notifications.intake import _claim_survives, handle_notification_requested
from stapel_notifications.models import DeferredDelivery, InboxItem, NotificationLog, QuietHours
from stapel_notifications.push_payload import PUSH_PAYLOAD_SCHEMA, compose
from stapel_notifications.quiet_hours import mode_of
from .test_call_delivery import (
    NIGHT,
    T0,
    after,
    at,
    bus_event,
    call_vars,
    cancels,
    conf,
    device,
    request,
    visible,
)

pytestmark = pytest.mark.django_db

MORNING = dt.datetime(2026, 6, 2, 8, 1, tzinfo=dt.timezone.utc)
WORDS = ("hold", "deliver", "silent", "drop")
UNKNOWN = ("Deliver", "False", "never", " ")
#: What 0.36 held without a word: still held, and named.
LEGACY = ("", 0, 1, 0.0, [], {"mode": "silent"})


@pytest.fixture
def outbox():
    push_channel.mock_outbox.clear()
    yield push_channel.mock_outbox
    push_channel.mock_outbox.clear()


@pytest.fixture
def uid():
    return str(uuid.uuid4())


def quiet(uid, **modes):
    """22:00-08:00 UTC; ``modes``: the person's choices, stored as they are."""
    return QuietHours.objects.create(
        user_id=uid, enabled=True, start=dt.time(22), end=dt.time(8), timezone="UTC",
        **({"modes": modes["modes"]} if modes else {}))


def push_type(**kw):
    return {"t.x": {"channels": ["push"], "group": "system", **kw}}


# ── What a declaration means ────────────────────────────────────


@pytest.mark.parametrize("routing,mode", [
    ({}, "hold"), (None, "hold"),
    ({"quiet_hours": True}, "hold"),
    ({"quiet_hours": None}, "hold"),
    ({"quiet_hours": False}, "deliver"),
    *[({"quiet_hours": word}, word) for word in WORDS],
])
def test_one_function_reads_the_key(routing, mode):
    assert mode_of(routing) == mode


@pytest.mark.parametrize("value", LEGACY, ids=repr)
def test_a_legacy_value_is_held_as_before_and_named(uid, outbox, value):
    """An upgrade must not stop a host that worked the day before."""
    (warning,) = quiet_problems(push_type(quiet_hours=value))
    assert warning.id == "stapel_notifications.W018" and warning.level < 40
    assert "'t.x'" in warning.msg and repr(value) in warning.msg
    device(uid)
    quiet(uid)
    with conf(push_type(quiet_hours=value)):
        assert request(uid, "t.x", NIGHT, variables={}).reason("push") == outcomes.QUIET_HOURS


@pytest.mark.parametrize("value", UNKNOWN, ids=repr)
def test_an_unreadable_value_stops_the_boot_and_would_only_hold(uid, outbox, value):
    """The runtime half is a defence for a process that skipped the checks."""
    (error,) = quiet_problems(push_type(quiet_hours=value))
    assert error.id == "stapel_notifications.E015" and error.level >= 40
    device(uid)
    quiet(uid)
    with conf(push_type(quiet_hours=value)):
        assert request(uid, "t.x", NIGHT, variables={}).reason("push") == outcomes.QUIET_HOURS
    assert DeferredDelivery.objects.count() == 1


def quiet_problems(types, **extra):
    with override_settings(STAPEL_NOTIFICATIONS={"TYPES": types, **extra}):
        return checks.check_quiet_hours_modes(None)


@pytest.mark.parametrize("value", [True, False, None, "hold", "deliver", "silent"])
def test_a_readable_value_passes(value):
    assert quiet_problems(push_type(quiet_hours=value)) == []


@pytest.mark.parametrize("types", [
    push_type(quiet_hours_choice="yes"),
    push_type(quiet_hours_choice=1),
    push_type(quiet_hours_choice=True, security=True),
    {"t.x": {"channels": ["push"], "group": "auth", "quiet_hours_choice": True}},
], ids=["string", "one", "security flag", "security group"])
def test_a_choice_that_cannot_work_stops_the_boot(types):
    """Quiet hours never apply to a security-class type: the person's choice
    would be stored and ignored."""
    assert [e.id for e in quiet_problems(types)] == ["stapel_notifications.E015"]


@pytest.mark.parametrize("word,sent,held", [
    ("hold", 0, 1), ("deliver", 1, 0), ("silent", 1, 0), ("drop", 0, 0),
])
def test_a_word_means_what_it_says_and_only_inside_the_window(uid, outbox, word, sent, held):
    device(uid)
    quiet(uid)
    with conf(push_type(quiet_hours=word, inbox=True)):
        request(uid, "t.x", NIGHT, variables={})
        assert (len(outbox), DeferredDelivery.objects.count()) == (sent, held)
        assert InboxItem.objects.count() == 1
        outbox.clear()
        assert request(uid, "t.x", T0, variables={}).delivered
    (entry,) = outbox
    assert "silent" not in entry["message"]["data"]
    assert entry["message"]["apns"]["sound"] == "default"


# ── Silent ──────────────────────────────────────────────────────


def test_silent_makes_no_sound_on_any_platform(uid, outbox):
    for platform in ("android", "ios", "web"):
        device(uid, platform, platform)
    quiet(uid)
    with conf():
        assert request(uid, "call.incoming", NIGHT, variables=call_vars(now=NIGHT)).delivered
    sent = {e["platform"]: e["message"] for e in outbox}
    assert set(sent) == {"android", "ios", "web"}
    validator = jsonschema.Draft202012Validator(PUSH_PAYLOAD_SCHEMA)
    for message in sent.values():
        assert not list(validator.iter_errors(message))
        assert message["data"]["silent"] == "1" and message["data"]["group"] == "calls"
        assert message["android"]["channel_id"] == "calls_silent"
        assert "sound" not in message["apns"]
        assert message["apns"]["interruption_level"] == "passive"
        assert message["title"] and message["body"] == "Ann"
    # Silent is not slow: a ring is still worth something only now.
    assert sent["android"]["android"]["priority"] == "high"
    assert sent["android"]["android"]["ttl"] == 45
    web = sent["web"]["webpush"]["notification"]
    assert web["silent"] is True and "renotify" not in web


def test_silent_wins_over_the_urgent_apns_level():
    apns = compose(title="T", body="B", data={"priority": "critical", "silent": "1"})["apns"]
    assert apns["interruption_level"] == "passive"


def test_a_silent_web_push_needs_no_tag():
    message = compose(title="T", body="B", data={"silent": "1"}, platform="web")
    assert message["webpush"]["notification"]["silent"] is True


def test_fcm_is_handed_a_silent_message():
    messaging = pytest.importorskip("firebase_admin.messaging")
    from firebase_admin._messaging_encoder import MessageEncoder

    payload = compose(title="T", body="B", platform="web",
                      data={"v": "1", "group": "calls", "badge": "1", "tag": "x", "silent": "1"})
    wire = json.loads(json.dumps(
        push_channel._fcm_message(messaging, "tok", payload), cls=MessageEncoder))
    aps = wire["apns"]["payload"]["aps"]
    assert "sound" not in aps and aps["interruption-level"] == "passive"
    assert wire["android"]["notification"]["channel_id"] == "calls_silent"
    assert wire["webpush"]["notification"] == {"silent": True, "tag": "x"}


class OnlySend:
    """A host's provider written against the oldest seam."""

    seen: list = []

    def send(self, user_id, title, body, data):
        self.seen.append(data)
        return 1


def test_a_custom_provider_reads_silence_in_data(uid):
    OnlySend.seen.clear()
    quiet(uid)
    with conf(PUSH_PROVIDER=f"{__name__}.OnlySend"):
        request(uid, "call.incoming", T0)
        request(uid, "call.incoming", NIGHT, variables=call_vars("c2", now=NIGHT))
    assert [d.get("silent") for d in OnlySend.seen] == [None, "1"]


def test_a_silent_push_sends_no_socket_alert(uid, outbox):
    device(uid)
    quiet(uid)
    with conf(), mock.patch("stapel_notifications.services.broadcast_feed_item") as frame:
        request(uid, "call.incoming", NIGHT, variables=call_vars(now=NIGHT))
        assert not frame.called
        request(uid, "call.incoming", T0, variables=call_vars("c2"))
        assert frame.called


def test_a_channel_that_cannot_be_silent_holds(uid, outbox):
    """An SMS always sounds."""
    device(uid)
    quiet(uid)
    types = {"t.x": {"channels": ["push", "sms"], "group": "system", "quiet_hours": "silent"}}
    with conf(types, SMS_PROVIDER="mock"):
        result = request(uid, "t.x", NIGHT, variables={}, phone="+15005550006")
    assert result.channels["push"].status == "sent"
    assert result.channels["sms"].status == "deferred"


# ── A deadline inside the window ────────────────────────────────


@pytest.mark.parametrize("until,silent", [
    (NIGHT + dt.timedelta(minutes=1), True),
    (NIGHT + dt.timedelta(hours=9), True),  # the very moment of release
    (NIGHT + dt.timedelta(hours=9, seconds=1), False),
])
def test_what_would_expire_while_held_goes_silent_instead(uid, outbox, until, silent):
    device(uid)
    quiet(uid)
    with conf(push_type(expires="until")):
        result = request(uid, "t.x", NIGHT, variables={"until": until.isoformat()})
    assert result.channels["push"].status == ("sent" if silent else "deferred")
    assert [e["message"]["data"]["silent"] for e in outbox] == ["1"] * silent


def test_the_release_spread_counts_as_part_of_the_window(uid, outbox):
    device(uid)
    quiet(uid)
    until = NIGHT + dt.timedelta(hours=9, seconds=5)
    with conf(push_type(expires="until"), QUIET_HOURS_RELEASE_SPREAD=900), mock.patch(
        "stapel_notifications.quiet_hours.spread_offset", return_value=dt.timedelta(minutes=10),
    ):
        assert request(uid, "t.x", NIGHT, variables={"until": until.isoformat()}).delivered


def test_a_window_reopened_over_a_held_push_asks_the_mode_again(uid, outbox):
    """The person moved the window while a push was held."""
    device(uid)
    window = quiet(uid)
    types = {
        "t.plain": {"channels": ["push"], "group": "system"},
        "t.until": {"channels": ["push"], "group": "system", "expires": "until"},
        "t.choice": {"channels": ["push"], "group": "system", "quiet_hours_choice": True},
    }
    until = {"until": (MORNING + dt.timedelta(minutes=30)).isoformat()}
    with conf(types, FEED_INCLUDE_UNDELIVERED=True):
        for ntype in types:
            assert request(uid, ntype, NIGHT, variables=until).reason("push") == "quiet_hours"
        window.end = dt.time(10)
        window.modes = {"t.choice": "off"}
        window.save()
        with at(MORNING):
            counts = deferred.release_due()
    assert [e["message"]["data"]["notification_type"] for e in outbox] == ["t.until"]
    assert outbox[0]["message"]["data"]["silent"] == "1"
    assert [r.notification_type for r in DeferredDelivery.objects.all()] == ["t.plain"]
    assert (counts["rescheduled"], counts["released"], counts["muted"]) == (1, 1, 1)
    row = NotificationLog.objects.get(notification_type="t.choice")
    assert (row.status, row.reason) == ("skipped", "quiet_hours")


# ── Drop ────────────────────────────────────────────────────────


def test_a_dropped_push_is_in_the_inbox_and_never_released(uid, outbox):
    device(uid)
    quiet(uid)
    with conf(push_type(quiet_hours="drop", inbox=True)):
        result = request(uid, "t.x", NIGHT, variables={})
        with at(MORNING):
            deferred.release_due()
    assert result.channels["push"] == outcomes.ChannelOutcome("skipped", "quiet_hours")
    assert outbox == [] and InboxItem.objects.count() == 1


def test_a_dropped_push_is_a_feed_item_without_a_badge(uid, outbox):
    from stapel_notifications import feed

    device(uid)
    quiet(uid)
    with conf(push_type(quiet_hours="drop"), NOTIFICATIONS_INBOX=False,
              FEED_INCLUDE_UNDELIVERED=True):
        request(uid, "t.x", NIGHT, variables={}, event_id="e1")
        request(uid, "t.x", NIGHT, variables={}, event_id="e1")
        (row,) = feed.feed_queryset(uid)
        assert feed.delivery_state(row) == feed.MUTED
        assert feed.unread_count(uid) == 0
    assert outbox == []


NO_RECORD = [
    ({}, {"NOTIFICATIONS_INBOX": False}),
    ({"inbox": True}, {"NOTIFICATIONS_INBOX": False}),
    ({"inbox": False}, {}),
    ({"feed_when_undelivered": False}, {"FEED_INCLUDE_UNDELIVERED": True}),
    ({}, {"FEED_INCLUDE_UNDELIVERED": True, "NOTIFICATIONS_FEED": False}),
]


@pytest.mark.parametrize("keys,settings", NO_RECORD)
def test_a_drop_that_would_leave_no_trace_is_silent_instead(uid, outbox, keys, settings):
    device(uid)
    quiet(uid)
    types = push_type(quiet_hours="drop", **keys)
    with conf(types, **settings):
        assert request(uid, "t.x", NIGHT, variables={}).delivered
    assert outbox[0]["message"]["data"]["silent"] == "1"
    (warning,) = quiet_problems(types, **settings)
    assert warning.id == "stapel_notifications.W017" and "t.x" in warning.msg


@pytest.mark.parametrize("keys,settings", [
    ({"inbox": True}, {"NOTIFICATIONS_INBOX": True}),
    ({}, {"FEED_INCLUDE_UNDELIVERED": True, "NOTIFICATIONS_INBOX": False}),
])
def test_a_drop_with_a_record_passes_the_check(keys, settings):
    assert quiet_problems(push_type(quiet_hours="drop", **keys), **settings) == []


def test_a_dropped_request_keeps_its_dedup_claim():
    result = outcomes.DispatchResult("t.x", {"push": outcomes.ChannelOutcome("skipped", "quiet_hours")})
    assert _claim_survives(result, "t.x", {})


# ── The person's choice ─────────────────────────────────────────


def ring(uid, moment, call_id="c1"):
    handle(uid, "call.incoming", moment, call_vars(call_id, now=moment))


def handle(uid, ntype, moment, variables):
    with at(moment):
        handle_notification_requested(bus_event(uid, ntype, moment, variables, str(uuid.uuid4())))


def shown(outbox):
    """(type, sound?) of what a device displayed."""
    return [(e["message"]["data"]["notification_type"], "silent" not in e["message"]["data"])
            for e in visible(outbox)]


@pytest.mark.parametrize("inbox", [True, False], ids=["inbox", "feed"])
def test_one_call_by_day(uid, outbox, inbox):
    phone = device(uid)
    quiet(uid)
    with conf(NOTIFICATIONS_INBOX=inbox, FEED_INCLUDE_UNDELIVERED=not inbox):
        ring(uid, T0)
        handle(uid, "call.missed", after(46), call_vars())
    assert shown(outbox) == [("call.incoming", True), ("call.missed", True)]
    assert {e["device"] for e in outbox} == {phone.pk}
    assert items(uid, inbox) == ["call.incoming", "call.missed"]


def items(uid, inbox):
    rows = InboxItem.objects.filter(user_id=uid) if inbox else NotificationLog.objects.filter(
        user_id=uid, data__has_key="notification_type")
    return sorted(rows.values_list("notification_type", flat=True))


@pytest.mark.parametrize("inbox", [True, False], ids=["inbox", "feed"])
@pytest.mark.parametrize("release", ["digest", "summary", "each"])
@pytest.mark.parametrize("choice,rang", [
    (None, [("call.incoming", False)]),
    ("notify", [("call.incoming", True)]),
    ("silent", [("call.incoming", False)]),
    ("off", []),
])
def test_one_call_by_night(uid, outbox, choice, rang, release, inbox):
    """One recipient, one call, every mode: the missed call is always kept, and
    the ring is never part of what goes out in the morning."""
    phone = device(uid)
    quiet(uid, modes={"call.incoming": choice} if choice else {})
    with conf(QUIET_HOURS_RELEASE=release, NOTIFICATIONS_INBOX=inbox,
              FEED_INCLUDE_UNDELIVERED=not inbox):
        ring(uid, NIGHT)
        assert shown(outbox) == rang
        assert not DeferredDelivery.objects.exists()
        late = device(uid, "late")
        handle(uid, "call.missed", after(40, NIGHT), call_vars(now=NIGHT))
        # The held missed call replaces nothing yet: the ring goes at once,
        # from the devices that showed it.
        assert [e["device"] for e in cancels(outbox)] == [phone.pk] * len(rang)
        assert items(uid, inbox) == ["call.incoming", "call.missed"]
        late.delete()
        outbox.clear()
        with at(MORNING):
            deferred.release_due()
        assert shown(outbox) == [("call.missed", True)]
        assert items(uid, inbox) == ["call.incoming", "call.missed"]


def test_a_call_answered_elsewhere_at_night(uid, outbox):
    phone = device(uid)
    quiet(uid)
    with conf():
        ring(uid, NIGHT)
        device(uid, "late")
        handle(uid, "call.cancelled", after(5, NIGHT), {"call_id": "c1"})
        ring(uid, after(6, NIGHT))
    assert shown(outbox) == [("call.incoming", False)]
    assert [e["device"] for e in cancels(outbox)] == [phone.pk]


@pytest.mark.parametrize("choice", [None, "notify", "silent", "off"])
def test_an_expired_ring_is_not_sent_in_any_mode(uid, outbox, choice):
    device(uid)
    quiet(uid, modes={"call.incoming": choice} if choice else {})
    with conf():
        handle(uid, "call.incoming", after(60, NIGHT), call_vars(now=NIGHT))
    assert outbox == []
    assert NotificationLog.objects.get().reason == outcomes.EXPIRED


@pytest.mark.parametrize("stored", ["", "drop", "deliver", "hold", "loud", None, 0, ["off"]], ids=repr)
def test_an_unknown_stored_choice_is_the_declared_mode(uid, outbox, stored):
    device(uid)
    quiet(uid, modes={"call.incoming": stored})
    with conf():
        ring(uid, NIGHT)
    assert shown(outbox) == [("call.incoming", False)]


@pytest.mark.parametrize("stored", [None, [], "off"], ids=repr)
def test_an_unreadable_choice_column_is_no_choice(stored):
    from stapel_notifications.quiet_hours import chosen_mode

    assert chosen_mode(stored, "call.incoming", CALL_TYPES["call.incoming"]) is None


def test_a_choice_counts_only_where_the_type_offers_one(uid, outbox):
    device(uid)
    quiet(uid, modes={"t.x": "off", "call.missed": "off"})
    with conf(push_type(quiet_hours="deliver")):
        assert request(uid, "t.x", NIGHT, variables={}).delivered
        assert request(uid, "call.missed", NIGHT).reason("push") == outcomes.QUIET_HOURS
    assert DeferredDelivery.objects.count() == 1


def test_the_person_may_silence_a_type_that_ignores_quiet_hours(uid, outbox):
    device(uid)
    quiet(uid, modes={"t.x": "silent"})
    with conf(push_type(quiet_hours="deliver", quiet_hours_choice=True)):
        request(uid, "t.x", NIGHT, variables={})
    assert outbox[0]["message"]["data"]["silent"] == "1"


def test_off_is_honoured_even_without_a_record(uid, outbox):
    """Unlike a declared ``drop``: this one the person asked for."""
    device(uid)
    quiet(uid, modes={"t.x": "off"})
    with conf(push_type(quiet_hours_choice=True), NOTIFICATIONS_INBOX=False):
        assert request(uid, "t.x", NIGHT, variables={}).reason("push") == outcomes.QUIET_HOURS
        assert request(uid, "t.x", T0, variables={}).delivered
    assert len(outbox) == 1
    assert NotificationLog.objects.filter(status="skipped", reason="quiet_hours").count() == 1


# ── The stored column ───────────────────────────────────────────


def test_a_row_written_without_the_column_has_no_choices(uid):
    """A process of the previous release still inserts during a rollout."""
    if connection.vendor != "sqlite":
        pytest.skip("raw insert spelled for sqlite")
    with connection.cursor() as cursor:
        cursor.execute(
            'INSERT INTO "%s" (user_id, enabled, start, "end", timezone, updated_at) '
            "VALUES (%%s, 1, '22:00', '08:00', '', '2026-06-01 00:00:00')"
            % QuietHours._meta.db_table, [uuid.UUID(uid).hex])
    assert QuietHours.objects.get(user_id=uid).modes == {}


def test_export_and_merge_carry_the_choices(uid):
    from stapel_notifications.actions import handle_user_merged
    from stapel_notifications.gdpr import NotificationsGDPRProvider

    survivor = str(uuid.uuid4())
    quiet(uid, modes={"call.incoming": "off", "t.x": "notify"})
    quiet(survivor, modes={"t.x": "silent"})
    assert NotificationsGDPRProvider().export(uid)["quiet_hours"]["modes"] == {
        "call.incoming": "off", "t.x": "notify"}
    handle_user_merged(mock.Mock(payload={"from_user_id": uid, "into_user_id": survivor}))
    (row,) = QuietHours.objects.all()
    assert str(row.user_id) == survivor
    assert row.modes == {"t.x": "silent", "call.incoming": "off"}


# ── The API ─────────────────────────────────────────────────────


@pytest.fixture
def person():
    return get_user_model().objects.create_user(
        username=f"p{uuid.uuid4().hex[:8]}", email="p@example.com", password="x-password-123")


@pytest.fixture
def api(person):
    client = APIClient()
    client.force_authenticate(user=person)
    return client


def modes(answer):
    return {m["notification_type"]: (m["mode"], m["default"])
            for m in answer.json()["quiet_hours_modes"]}


def set_mode(api, mode, ntype="call.incoming", **body):
    return api.patch("/preferences/", {
        "quiet_hours_modes": [{"notification_type": ntype, "mode": mode}], **body}, format="json")


def test_a_host_that_offers_no_choice_reads_the_old_answer(api):
    with override_settings(STAPEL_NOTIFICATIONS={}):
        assert set(api.get("/preferences/").json()) == {"categories", "quiet_hours", "scope_key"}
        assert set(api.patch("/preferences/", {}, format="json").json()) == {
            "categories", "quiet_hours", "scope_key"}


def test_only_the_types_that_offer_it_are_listed(api):
    types = {
        "t.plain": {"channels": ["push"], "group": "system"},
        "t.held": {"channels": ["push"], "group": "system", "quiet_hours_choice": True},
        "t.loud": {"channels": ["push"], "group": "system", "quiet_hours": False,
                   "quiet_hours_choice": True},
        "t.none": {"channels": ["push"], "group": "system", "quiet_hours": "drop", "inbox": True,
                   "quiet_hours_choice": True},
    }
    with conf(types):
        assert modes(api.get("/preferences/")) == {
            "call.incoming": ("silent", "silent"), "t.held": ("hold", "hold"),
            "t.loud": ("notify", "notify"), "t.none": ("off", "off")}


def test_a_choice_is_saved_apart_from_the_window(api, person):
    window = {"enabled": True, "start": "23:00", "end": "07:00", "timezone": "Europe/Berlin"}
    with conf():
        assert modes(set_mode(api, "off")) == {"call.incoming": ("off", "silent")}
        row = QuietHours.objects.get(user_id=person.id)
        assert (row.enabled, row.start, row.end) == (False, dt.time(22), dt.time(8))
        answer = api.patch("/preferences/", {"quiet_hours": window}, format="json")
        assert answer.json()["quiet_hours"] == window
        assert modes(answer) == {"call.incoming": ("off", "silent")}
        answer = set_mode(api, "notify")
        assert answer.json()["quiet_hours"] == window
        assert QuietHours.objects.get().modes == {"call.incoming": "notify"}
        assert modes(set_mode(api, None)) == {"call.incoming": ("silent", "silent")}
        assert QuietHours.objects.get().modes == {}


def test_both_in_one_request(api):
    with conf():
        answer = set_mode(api, "off", quiet_hours={"enabled": True, "start": "21:00", "end": "09:00"})
    assert answer.json()["quiet_hours"]["start"] == "21:00"
    assert modes(answer) == {"call.incoming": ("off", "silent")}


@pytest.mark.parametrize("ntype,mode", [
    ("call.incoming", "drop"), ("call.incoming", "deliver"), ("call.incoming", "hold"),
    ("call.incoming", "OFF"),
    ("call.missed", "off"), ("no.such.type", "off"),
])
def test_only_the_three_modes_of_a_type_that_offers_them(api, ntype, mode):
    with conf():
        answer = set_mode(api, mode, ntype,
                          quiet_hours={"enabled": True, "start": "21:00", "end": "09:00"})
    assert answer.status_code == 400
    assert "error.400.invalid_quiet_hours_mode" in answer.content.decode()
    assert not QuietHours.objects.exists()


def test_a_stale_choice_is_kept_and_not_shown(api, person):
    """A type that stops offering the choice does not lose the others."""
    QuietHours.objects.create(user_id=person.id, start=dt.time(22), end=dt.time(8),
                              modes={"t.gone": "off"})
    with conf():
        assert modes(set_mode(api, "off")) == {"call.incoming": ("off", "silent")}
    assert QuietHours.objects.get().modes == {"t.gone": "off", "call.incoming": "off"}


# ── Capabilities ────────────────────────────────────────────────


def capabilities(api_client, **settings):
    with override_settings(STAPEL_NOTIFICATIONS=settings):
        return api_client.get("/capabilities/").json()


def test_capabilities_name_the_types_that_offer_a_choice(api_client):
    types = {**CALL_TYPES, **push_type(quiet_hours_choice=True)}
    assert capabilities(api_client, TYPES=types)["quiet_hours_choice"] == ["call.incoming", "t.x"]
    assert capabilities(api_client)["quiet_hours_choice"] == []
    # No route to choose with.
    assert capabilities(
        api_client, TYPES=types, NOTIFICATIONS_PREFERENCES=False)["quiet_hours_choice"] == []


@pytest.mark.parametrize("provider,can", [
    ("mock", True), ("fcm", True), ("unconfigured", False), ("no-such-provider", False),
    (f"{__name__}.OnlySend", False),
])
def test_capabilities_say_whether_a_shown_push_can_be_taken_back(api_client, provider, can):
    assert capabilities(api_client, PUSH_PROVIDER=provider)["push_cancel"] is can


def test_a_choice_nobody_can_make_is_named():
    with override_settings(STAPEL_NOTIFICATIONS={
        "TYPES": CALL_TYPES, "NOTIFICATIONS_PREFERENCES": False}):
        (warning,) = checks.check_preferences_axis(None)
    assert warning.id == "stapel_notifications.W012" and "call.incoming" in warning.msg
