"""Categories, priorities, the inbox independent of push, and quiet hours (0.32.0).

The decision under test, per channel of one request:

    inbox row (always, for an inbox-enabled type)
      → group preference → category switch (mandatory / critical override)
      → quiet hours (held, released later) → destination budget → send
"""
import datetime as dt
import uuid
from zoneinfo import ZoneInfo

import jsonschema
import pytest
from django.test import override_settings
from django.utils import timezone

from stapel_notifications import deferred, inbox, outcomes
from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import (
    CategoryPreference,
    DeferredDelivery,
    DevicePushToken,
    InboxItem,
    NotificationLog,
    QuietHours,
    UserNotificationSettings,
)
from stapel_notifications.quiet_hours import in_window, release_time, spread_offset, window_end
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

CATS = {
    "outages": {"title_key": "cat.outages", "default_channels": ["push", "sms"],
                "critical_overrides_mute": True},
    "news": {"title_key": "cat.news", "default_channels": ["push"]},
    "discussions": {"title_key": "cat.discussions", "default_channels": []},
    "account": {"title_key": "cat.account", "mandatory": True},
}
TYPES = {
    "t.outage": {"channels": ["push", "sms"], "group": "system", "category": "outages",
                 "priority": "important", "max_priority": "critical"},
    "t.news": {"channels": ["push", "email"], "group": "system", "category": "news",
               "priority": "normal"},
    "t.chat": {"channels": ["push"], "group": "messages", "category": "discussions"},
    "t.account": {"channels": ["push"], "group": "system", "category": "account"},
    "t.plain": {"channels": ["push"], "group": "system"},
}
BASE = {
    "CATEGORIES": CATS,
    "TYPES": TYPES,
    "PUSH_PROVIDER": "mock",
    "SMS_PROVIDER": "mock",
    "EMAIL_PROVIDER": "mock",
    "QUIET_HOURS_RELEASE_SPREAD": 0,
    "TEXT": {
        "notification.t.outage.push_title": "Outage",
        "notification.t.outage.push_body": "Water is off on {street}",
        "notification.t.news.push_title": "News",
        "notification.t.news.push_body": "{headline}",
    },
}


def conf(**extra):
    return override_settings(STAPEL_NOTIFICATIONS={**BASE, **extra})


@pytest.fixture
def outbox():
    push_channel.mock_outbox.clear()
    yield push_channel.mock_outbox
    push_channel.mock_outbox.clear()


@pytest.fixture
def uid():
    return uuid.uuid4()


@pytest.fixture
def device(uid):
    return DevicePushToken.objects.create(user_id=uid, token=f"tok-{uid}", platform="android")


def send(uid, notification_type="t.outage", event_id=None, **variables):
    variables.setdefault("street", "Pine")
    variables.setdefault("headline", "Hello")
    return process_notification(
        notification_type=notification_type,
        user_id=str(uid),
        variables=variables,
        phone="+15550001111",
        email="person@example.com",
        event_id=event_id or str(uuid.uuid4()),
    )


# ── 0.31 behaviour is untouched ─────────────────────────────────────────────


def test_a_host_that_declares_nothing_writes_no_inbox_row_and_the_same_payload(uid, device, outbox):
    with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "mock"}):
        result = process_notification("new_message", str(uid), {})
    assert InboxItem.objects.count() == 0
    data = outbox[0]["message"]["data"]
    assert not {"inbox_id", "category", "priority"} & set(data)
    assert "priority" not in outbox[0]["message"]["android"]
    assert result.channels["push"] == outcomes.ChannelOutcome(outcomes.SENT)


# ── D. inbox independent of push ────────────────────────────────────────────


def test_inbox_row_is_written_with_no_device_at_all(uid):
    with conf():
        result = send(uid, scope_key="ws:1", object_type="outage", object_id="7",
                      push_url="/outages/7")
    item = InboxItem.objects.get(user_id=uid)
    assert result.inbox_item_id == str(item.id) and result.inbox_created
    assert (item.category, item.priority, item.scope_key) == ("outages", "important", "ws:1")
    assert (item.object_type, item.object_id, item.url) == ("outage", "7", "/outages/7")
    assert item.title == "Outage" and item.body == "Water is off on Pine"


def test_inbox_row_survives_a_muted_category_and_a_failing_provider(uid, device):
    CategoryPreference.objects.create(user_id=uid, category="outages", channel="push", enabled=False)
    with conf(SMS_PROVIDER="unconfigured"):
        result = send(uid, "t.outage")
    assert InboxItem.objects.filter(user_id=uid).count() == 1
    assert result.channels["push"] == outcomes.ChannelOutcome(outcomes.SKIPPED, outcomes.CATEGORY_MUTED)
    assert result.channels["sms"] == outcomes.ChannelOutcome(
        outcomes.FAILED, outcomes.PROVIDER_UNCONFIGURED
    )
    assert NotificationLog.objects.get(channel="push").reason == "category_muted"


def test_without_an_event_the_dedup_key_is_the_identity(uid):
    with conf():
        for _ in range(3):
            process_notification("t.outage", str(uid), {"street": "Elm"}, dedup_key="outage:9")
    assert InboxItem.objects.filter(user_id=uid).count() == 1


def test_a_redelivered_event_creates_one_item(uid):
    with conf():
        send(uid, event_id="evt-1")
        again = send(uid, event_id="evt-1")
    assert InboxItem.objects.filter(user_id=uid).count() == 1
    assert again.inbox_created is False


def test_type_can_opt_out_of_and_into_the_inbox(uid):
    types = {**TYPES, "t.news": {**TYPES["t.news"], "inbox": False},
             "t.plain": {**TYPES["t.plain"], "inbox": True}}
    with conf(TYPES=types):
        send(uid, "t.news")
        send(uid, "t.plain")
    assert list(InboxItem.objects.values_list("notification_type", flat=True)) == ["t.plain"]


def test_push_carries_the_inbox_id_and_the_inbox_badge(uid, device, outbox):
    with conf():
        send(uid)
        send(uid)
    data = outbox[-1]["message"]["data"]
    ids = {str(i) for i in InboxItem.objects.values_list("id", flat=True)}
    assert {m["message"]["data"]["inbox_id"] for m in outbox} == ids
    assert data["badge"] == "2"
    assert data["category"] == "outages" and data["priority"] == "important"


def test_unread_counts_mark_read_and_retention(uid):
    with conf():
        send(uid, scope_key="a")
        send(uid, "t.news", scope_key="b")
    assert inbox.unread_count(uid) == 2
    assert inbox.unread_by_category(uid) == {"news": 1, "outages": 1}
    assert inbox.unread_count(uid, scope_key="a") == 1
    marked, remaining = inbox.mark_read(uid, all_items=True, category="news")
    assert (marked, remaining) == (1, 1)
    assert inbox.mark_read(uid, all_items=True, category="news") == (0, 1)
    InboxItem.objects.filter(user_id=uid).update(created_at=timezone.now() - dt.timedelta(days=40))
    assert inbox.prune(30, commit=False) == 2
    assert inbox.prune(30) == 2 and InboxItem.objects.count() == 0


# ── A. category × channel switches ──────────────────────────────────────────


@pytest.mark.parametrize("category_type,channel,expected", [
    ("t.outage", "push", outcomes.SENT),
    ("t.outage", "sms", outcomes.SENT),
    ("t.news", "push", outcomes.SENT),
    ("t.news", "email", outcomes.SKIPPED),   # not in default_channels
    ("t.chat", "push", outcomes.SKIPPED),    # discussions: nothing on by default
    ("t.account", "push", outcomes.SENT),    # mandatory
])
def test_defaults_come_from_the_category(uid, device, category_type, channel, expected):
    with conf():
        result = send(uid, category_type)
    assert result.channels[channel].status == expected


def test_scope_switch_overrides_the_general_one(uid, device):
    CategoryPreference.objects.create(user_id=uid, category="news", channel="push", enabled=False)
    CategoryPreference.objects.create(user_id=uid, scope_key="ws:2", category="news",
                                      channel="push", enabled=True)
    with conf():
        elsewhere = send(uid, "t.news", scope_key="ws:1")
        here = send(uid, "t.news", scope_key="ws:2")
    assert elsewhere.channels["push"].reason == outcomes.CATEGORY_MUTED
    assert here.channels["push"].status == outcomes.SENT


def test_mandatory_category_ignores_a_stored_switch(uid, device):
    CategoryPreference.objects.create(user_id=uid, category="account", channel="push", enabled=False)
    with conf():
        assert send(uid, "t.account").channels["push"].status == outcomes.SENT


def test_group_preference_still_applies_under_a_category(uid, device):
    UserNotificationSettings.objects.create(user_id=uid, push_system=False)
    with conf():
        result = send(uid, "t.news")
    assert result.channels["push"].reason == outcomes.PREFERENCE_OFF
    assert InboxItem.objects.filter(user_id=uid).exists()


# ── B. priorities ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("requested,expected", [
    (None, "important"), ("normal", "normal"), ("critical", "critical"), ("bogus", "important"),
])
def test_priority_is_clamped_to_the_type_ceiling(uid, requested, expected):
    variables = {"priority": requested} if requested else {}
    with conf():
        assert send(uid, **variables).priority == expected


def test_priority_cannot_rise_above_a_type_without_a_ceiling(uid):
    with conf():
        assert send(uid, "t.news", priority="critical").priority == "normal"


def test_critical_overrides_a_mute_only_where_the_category_allows(uid, device):
    CategoryPreference.objects.create(user_id=uid, category="outages", channel="push", enabled=False)
    with conf():
        normal = send(uid, priority="normal")
        critical = send(uid, priority="critical")
    assert normal.channels["push"].reason == outcomes.CATEGORY_MUTED
    assert critical.channels["push"].status == outcomes.SENT


def test_priority_reaches_the_platform_hints(uid, device, outbox):
    with conf():
        send(uid, priority="critical")
        send(uid, "t.news")
    critical, normal = outbox[0]["message"], outbox[1]["message"]
    assert critical["android"]["priority"] == "high"
    assert critical["apns"]["interruption_level"] == "time-sensitive"
    assert "priority" not in normal["android"] and "interruption_level" not in normal["apns"]
    import json
    from pathlib import Path

    contract = json.loads((Path(__file__).resolve().parent.parent / "docs" / "push.json").read_text())
    for message in (critical, normal):
        jsonschema.Draft202012Validator(contract, format_checker=jsonschema.FormatChecker()).validate(message)


# ── C. quiet hours ──────────────────────────────────────────────────────────

BERLIN = ZoneInfo("Europe/Berlin")


def at(y, m, d, hh, mm, zone=BERLIN):
    return dt.datetime(y, m, d, hh, mm, tzinfo=zone)


@pytest.mark.parametrize("start,end,now,inside", [
    (dt.time(22), dt.time(8), at(2026, 6, 1, 23, 30), True),
    (dt.time(22), dt.time(8), at(2026, 6, 2, 7, 59), True),
    (dt.time(22), dt.time(8), at(2026, 6, 2, 8, 0), False),
    (dt.time(22), dt.time(8), at(2026, 6, 1, 21, 59), False),
    (dt.time(13), dt.time(15), at(2026, 6, 1, 14, 0), True),
    (dt.time(13), dt.time(15), at(2026, 6, 1, 15, 0), False),
    (dt.time(9), dt.time(9), at(2026, 6, 1, 9, 0), False),   # empty window
])
def test_window_membership(start, end, now, inside):
    assert in_window(now, start, end, BERLIN) is inside


def test_the_window_is_read_in_the_recipients_zone_not_the_servers():
    # 23:30 in Berlin is 21:30 UTC: inside a Berlin window, outside a UTC one.
    now = at(2026, 6, 1, 23, 30).astimezone(dt.timezone.utc)
    assert in_window(now, dt.time(22), dt.time(8), BERLIN)
    assert not in_window(now, dt.time(22), dt.time(8), ZoneInfo("UTC"))


def test_window_end_across_midnight_and_dst():
    # Night of the spring-forward change (2026-03-29, 02:00 -> 03:00 local).
    end = window_end(at(2026, 3, 28, 23, 0), dt.time(8), BERLIN)
    assert end.astimezone(BERLIN) == at(2026, 3, 29, 8, 0)
    assert end - at(2026, 3, 28, 23, 0) == dt.timedelta(hours=8)  # one hour shorter
    # An end inside the skipped hour resolves after the jump, never before now.
    gap = window_end(at(2026, 3, 29, 1, 0), dt.time(2, 30), BERLIN)
    assert gap > at(2026, 3, 29, 1, 0) and gap.astimezone(BERLIN).hour == 3
    # Fall back (2026-10-25): the night is one hour longer.
    end = window_end(at(2026, 10, 24, 23, 0), dt.time(8), BERLIN)
    assert end - at(2026, 10, 24, 23, 0) == dt.timedelta(hours=10)


def test_release_spread_is_stable_per_person_and_bounded():
    with conf(QUIET_HOURS_RELEASE_SPREAD=600):
        a, b = uuid.uuid4(), uuid.uuid4()
        assert spread_offset(a) == spread_offset(a)
        assert dt.timedelta(0) <= spread_offset(b) < dt.timedelta(seconds=600)


@pytest.fixture
def night(uid):
    """22:00-08:00 Berlin, and a clock at 23:30 Berlin."""
    QuietHours.objects.create(user_id=uid, enabled=True, start=dt.time(22),
                              end=dt.time(8), timezone="Europe/Berlin")
    return at(2026, 6, 1, 23, 30)


def _at(moment):
    from unittest import mock

    return mock.patch("django.utils.timezone.now", return_value=moment)


def test_quiet_hours_hold_push_and_sms_but_not_the_inbox(uid, device, outbox, night):
    with conf(), _at(night):
        result = send(uid)
    assert result.channels["push"] == outcomes.ChannelOutcome(outcomes.DEFERRED, outcomes.QUIET_HOURS)
    assert result.channels["sms"].status == outcomes.DEFERRED
    assert InboxItem.objects.filter(user_id=uid).count() == 1
    assert outbox == []
    held = DeferredDelivery.objects.get(user_id=uid, channel="push")
    assert held.release_at.astimezone(BERLIN) == at(2026, 6, 2, 8, 0)


def test_critical_is_not_held_and_security_mail_is_never_held(uid, device, outbox, night):
    with conf(), _at(night):
        critical = send(uid, priority="critical")
        otp = process_notification("otp_code", str(uid), {"code": "1234", "expiry_minutes": 5},
                                   phone="+15550001111")
    assert critical.channels["push"].status == outcomes.SENT
    assert otp.channels["sms"].status == outcomes.SENT


def test_critical_is_held_when_the_host_says_so(uid, device, night):
    with conf(CRITICAL_BYPASSES_QUIET_HOURS=False), _at(night):
        assert send(uid, priority="critical").channels["push"].status == outcomes.DEFERRED


def test_a_redelivered_request_is_held_once(uid, device, night):
    with conf(), _at(night):
        send(uid, event_id="evt-q")
        send(uid, event_id="evt-q")
    assert DeferredDelivery.objects.filter(user_id=uid, channel="push").count() == 1


def test_release_is_exactly_once_and_digests_several_pushes(uid, device, outbox, night):
    with conf(), _at(night):
        send(uid)
        send(uid, "t.news")
    morning = at(2026, 6, 2, 8, 1)
    with conf(), _at(morning):
        first = deferred.release_due()
        second = deferred.release_due()
    assert first["digests"] == 1 and first["released"] == 3   # 2 pushes + 1 sms
    assert second == {"released": 0, "digests": 0, "rescheduled": 0, "failed": 0, "raced": 0,
                      "expired": 0, "muted": 0}
    assert [m["message"]["data"]["notification_type"] for m in outbox] == ["notifications.digest"]
    assert outbox[0]["message"]["data"]["badge"] == "2"
    assert DeferredDelivery.objects.count() == 0


def test_release_each_sends_every_held_push_in_order(uid, device, outbox, night):
    with conf(QUIET_HOURS_RELEASE="each"), _at(night):
        send(uid)
    # A later instant: held rows go out by (release_at, created_at).
    with conf(QUIET_HOURS_RELEASE="each"), _at(night + dt.timedelta(seconds=1)):
        send(uid, "t.news")
    with conf(QUIET_HOURS_RELEASE="each"), _at(at(2026, 6, 2, 8, 1)):
        deferred.release_due()
    assert [m["message"]["data"]["notification_type"] for m in outbox] == ["t.outage", "t.news"]
    assert all("inbox_id" in m["message"]["data"] for m in outbox)
    assert InboxItem.objects.filter(user_id=uid).count() == 2


def test_nothing_is_released_before_the_window_ends(uid, device, outbox, night):
    with conf(), _at(night):
        send(uid)
    with conf(), _at(at(2026, 6, 2, 7, 0)):
        assert deferred.release_due()["released"] == 0
    assert outbox == []


def test_a_moved_window_reschedules_instead_of_sending(uid, device, outbox, night):
    with conf(), _at(night):
        send(uid)
    QuietHours.objects.filter(user_id=uid).update(end=dt.time(10))
    with conf(), _at(at(2026, 6, 2, 8, 30)):
        counts = deferred.release_due()
    assert counts["rescheduled"] == 2 and outbox == []


def test_a_claimed_row_is_not_taken_twice(uid, device, night):
    with conf(), _at(night):
        send(uid)
    row = DeferredDelivery.objects.filter(channel="push").first()
    assert deferred._claim(row, timezone.now())
    assert not deferred._claim(row, timezone.now())


def test_release_time_is_none_without_a_window(uid):
    assert release_time(uid) is None


def test_timezone_resolver_wins_over_the_saved_zone(uid, night):
    # 23:30 in Berlin is 17:30 in New York: outside the window there.
    with conf(TIMEZONE_RESOLVER=lambda user_id: "America/New_York"):
        assert release_time(uid, night) is None
    with conf():
        assert release_time(uid, night) is not None


# ── checks ──────────────────────────────────────────────────────────────────


def test_checks_refuse_undeclared_categories_and_bad_priorities():
    from stapel_notifications.checks import check_categories

    bad = {
        "CATEGORIES": {"x": {"title_key": "x", "mandatroy": True,
                             "default_channels": ["pigeon"]}},
        "TYPES": {"t.a": {"channels": ["push"], "group": "system", "category": "nope"},
                  "t.b": {"channels": ["push"], "group": "system", "priority": "urgent"},
                  "t.c": {"channels": ["push"], "group": "system",
                          "priority": "critical", "max_priority": "normal"}},
    }
    with override_settings(STAPEL_NOTIFICATIONS=bad):
        ids = sorted(e.id for e in check_categories(None))
    assert ids == ["stapel_notifications.E009", "stapel_notifications.E010",
                   "stapel_notifications.E010", "stapel_notifications.E011",
                   "stapel_notifications.E011"]
    with conf():
        assert check_categories(None) == []


def test_quiet_hours_settings_check():
    from stapel_notifications.checks import check_quiet_hours_settings

    with conf(QUIET_HOURS_RELEASE="burst", QUIET_HOURS_DEFAULT_TIMEZONE="Mars/Olympus",
              TIMEZONE_RESOLVER="nowhere.at.all"):
        assert len(check_quiet_hours_settings(None)) == 3
    with conf():
        assert check_quiet_hours_settings(None) == []


# ── lifecycle: merge and erasure cover the new tables ───────────────────────


def test_merge_carries_inbox_and_keeps_the_survivors_choices(uid, night):
    from types import SimpleNamespace

    from stapel_notifications.actions import handle_user_merged

    survivor = uuid.uuid4()
    with conf(), _at(night):
        send(uid, event_id="same")
    InboxItem.objects.create(user_id=survivor, notification_type="t.outage",
                             idempotency_key="event:same", event_id="same")
    CategoryPreference.objects.create(user_id=uid, category="news", channel="push", enabled=False)
    CategoryPreference.objects.create(user_id=survivor, category="news", channel="push", enabled=True)
    handle_user_merged(SimpleNamespace(event_id="m1", payload={
        "from_user_id": str(uid), "into_user_id": str(survivor)}))
    assert InboxItem.objects.filter(user_id=survivor).count() == 1
    assert not InboxItem.objects.filter(user_id=uid).exists()
    assert CategoryPreference.objects.get(user_id=survivor).enabled is True
    assert QuietHours.objects.filter(user_id=survivor).exists()
    assert DeferredDelivery.objects.filter(user_id=survivor).count() == 2


def test_erasure_and_export_cover_the_new_tables(uid, night):
    from stapel_notifications.erasure import erase_account
    from stapel_notifications.gdpr import NotificationsGDPRProvider

    with conf(), _at(night):
        send(uid)
    CategoryPreference.objects.create(user_id=uid, category="news", channel="push", enabled=False)
    exported = NotificationsGDPRProvider().export(uid)
    assert len(exported["inbox"]) == 1 and exported["quiet_hours"]["start"] == "22:00"
    assert len(exported["category_preferences"]) == 1 and len(exported["deferred"]) == 2
    counts = erase_account(uid)
    assert (counts["inbox_items"], counts["deferred_deliveries"],
            counts["category_preferences"], counts["quiet_hours"]) == (1, 2, 1, 1)


def test_a_delivery_failing_a_day_past_due_is_dropped(uid, device, night):
    from unittest import mock

    with conf(), _at(night):
        send(uid)
    with conf(), _at(at(2026, 6, 2, 9, 0)), mock.patch.object(deferred, "_replay", return_value=False):
        assert deferred.release_due()["failed"] == 2
    with conf(), _at(at(2026, 6, 3, 9, 0)), mock.patch.object(deferred, "_replay", return_value=False):
        assert deferred.release_due()["expired"] == 2
    assert DeferredDelivery.objects.count() == 0
    assert InboxItem.objects.filter(user_id=uid).count() == 1


def test_management_commands(uid, device, night):
    import io

    from django.core.management import call_command

    with conf(), _at(night):
        send(uid)
    out = io.StringIO()
    with conf(), _at(at(2026, 6, 2, 8, 30)):
        call_command("release_deferred_notifications", stdout=out)
    assert "released=2" in out.getvalue()
    InboxItem.objects.update(created_at=timezone.now() - dt.timedelta(days=100))
    out = io.StringIO()
    call_command("prune_notification_inbox", "--older-than-days", "90", stdout=out)
    assert "would delete 1" in out.getvalue() and InboxItem.objects.count() == 1
    call_command("prune_notification_inbox", "--older-than-days", "90", "--commit", stdout=out)
    assert InboxItem.objects.count() == 0
