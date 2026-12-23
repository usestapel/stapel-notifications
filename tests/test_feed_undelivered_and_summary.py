"""Undelivered pushes in the feed, and one summary push after quiet hours (0.36.0).

A host app with categories and quiet hours: a person who switched a category
off, or who sleeps through their quiet hours, must still find the event in the
in-app notification centre — muting a category mutes the *push*, not the
record — and must wake to one push, not a burst.

``FEED_INCLUDE_UNDELIVERED`` (off by default) puts the muted and held pushes in
``GET feed/`` with a ``delivery_state``. ``QUIET_HOURS_RELEASE = "summary"``
(the default stays ``"digest"``) sends ONE push for every push held in a
window, exactly once however many releasers run.
"""
import datetime as dt
import uuid
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.core import checks
from django.test import override_settings

from stapel_notifications import deferred, feed, outcomes
from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import (
    CategoryPreference,
    DeferredDelivery,
    DevicePushToken,
    NotificationDelivery,
    NotificationLog,
    QuietHours,
    UserNotificationSettings,
)
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
CATS = {
    "outages": {"title_key": "cat.outages", "default_channels": ["push"]},
    "news": {"title_key": "cat.news", "default_channels": ["push"]},
}
TYPES = {
    "t.outage": {"channels": ["push"], "group": "system", "category": "outages",
                 "priority": "important", "max_priority": "critical"},
    "t.news": {"channels": ["push"], "group": "system", "category": "news",
               "inbox": False},
}
BASE = {
    "CATEGORIES": CATS,
    "TYPES": TYPES,
    "PUSH_PROVIDER": "mock",
    "QUIET_HOURS_RELEASE_SPREAD": 0,
    "NOTIFICATIONS_INBOX": False,
    "TEXT": {
        "notification.t.outage.push_title": "Outage",
        "notification.t.outage.push_body": "Water is off on {street}",
        "notification.t.news.push_title": "News",
        "notification.t.news.push_body": "{headline}",
    },
}
ON = {"FEED_INCLUDE_UNDELIVERED": True}
SUMMARY = {"FEED_INCLUDE_UNDELIVERED": True, "QUIET_HOURS_RELEASE": "summary",
           "INBOX_URL": "/notifications"}


def conf(**extra):
    return override_settings(STAPEL_NOTIFICATIONS={**BASE, **extra})


def at(y, m, d, hh, mm):
    return dt.datetime(y, m, d, hh, mm, tzinfo=BERLIN)


NIGHT = at(2026, 6, 1, 23, 30)
MORNING = at(2026, 6, 2, 8, 1)


def _at(moment):
    return mock.patch("django.utils.timezone.now", return_value=moment)


@pytest.fixture
def outbox():
    push_channel.mock_outbox.clear()
    yield push_channel.mock_outbox
    push_channel.mock_outbox.clear()


@pytest.fixture
def uid(user):
    return user.id


@pytest.fixture
def device(uid):
    return DevicePushToken.objects.create(user_id=uid, token=f"tok-{uid}", platform="android")


@pytest.fixture
def night(uid):
    QuietHours.objects.create(user_id=uid, enabled=True, start=dt.time(22),
                              end=dt.time(8), timezone="Europe/Berlin")


def send(uid, notification_type="t.outage", event_id=None, **variables):
    variables.setdefault("street", "Pine")
    variables.setdefault("headline", "Hello")
    return process_notification(
        notification_type=notification_type,
        user_id=str(uid),
        variables=variables,
        event_id=event_id or str(uuid.uuid4()),
    )


def mute(uid, category="outages"):
    CategoryPreference.objects.create(user_id=uid, category=category, channel="push",
                                      enabled=False)


def page(client):
    response = client.get("/feed/")
    assert response.status_code == 200
    return response.json()


def types_pushed(outbox):
    return [m["message"]["data"]["notification_type"] for m in outbox]


# ── the feed lists what was not delivered ─────────────────────────────────


def test_off_by_default_a_muted_push_is_not_in_the_feed(authed_client, uid, device):
    mute(uid)
    with conf():
        send(uid)
        body = page(authed_client)
    assert body["items"] == [] and body["unread_count"] == 0


def test_a_muted_push_is_in_the_feed_and_does_not_raise_the_badge(authed_client, uid, device, outbox):
    mute(uid)
    with conf(**ON):
        send(uid, street="Elm")
        send(uid, "t.news", headline="Kept")
        body = page(authed_client)
    assert outbox and types_pushed(outbox) == ["t.news"]
    states = {i["notification_type"]: i["delivery_state"] for i in body["items"]}
    assert states == {"t.outage": "muted", "t.news": "delivered"}
    muted = next(i for i in body["items"] if i["delivery_state"] == "muted")
    assert muted["title"] == "Outage" and muted["body"] == "Water is off on Elm"
    assert muted["data"]["notification_type"] == "t.outage"
    assert body["unread_count"] == 1, "a muted item is listed, not counted"
    # The pushed badge agrees with the page.
    assert outbox[0]["message"]["data"]["badge"] == "1"


def test_the_legacy_group_switch_is_muted_too(authed_client, uid, device, outbox):
    UserNotificationSettings.objects.create(user_id=uid, push_system=False)
    with conf(**ON):
        send(uid)
        body = page(authed_client)
    assert outbox == []
    assert [i["delivery_state"] for i in body["items"]] == ["muted"]


def test_a_redelivered_muted_request_is_one_feed_item(authed_client, uid, device):
    mute(uid)
    with conf(**ON):
        send(uid, event_id="evt-1")
        send(uid, event_id="evt-1")
        body = page(authed_client)
    assert len(body["items"]) == 1
    # The journal still records both attempts; only one is a feed item.
    assert NotificationLog.objects.filter(user_id=uid, reason=outcomes.CATEGORY_MUTED).count() == 2


def test_no_device_is_its_own_state(authed_client, uid):
    with conf(**ON):
        send(uid)
        body = page(authed_client)
    assert [i["delivery_state"] for i in body["items"]] == ["no_device"]
    assert body["unread_count"] == 1


def test_a_technical_failure_is_not_a_feed_item(authed_client, uid, device):
    with conf(**ON), mock.patch.object(push_channel, "deliver_push", side_effect=RuntimeError("down")):
        send(uid)
    with conf(**ON):
        body = page(authed_client)
    assert body["items"] == []
    assert NotificationLog.objects.get(user_id=uid).status == "failed"


def test_mark_all_read_clears_muted_items_too(authed_client, uid, device):
    mute(uid)
    with conf(**ON):
        send(uid)
        send(uid, "t.news")
        answer = authed_client.post("/feed/read/", {"all": True}, format="json").json()
        body = page(authed_client)
    assert answer == {"marked": 2, "unread_count": 0}
    assert all(i["read_at"] for i in body["items"])


def test_rows_written_before_the_switch_stay_journal_only(authed_client, uid, device):
    mute(uid)
    with conf():
        send(uid)
    with conf(**ON):
        body = page(authed_client)
    assert body["items"] == [], "a row without the feed copy is not shown as a blank item"


# ── held by quiet hours: one item, before and after the release ──────────


def test_a_held_push_is_one_item_before_and_after_its_release(authed_client, uid, device, night, outbox):
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(NIGHT):
        send(uid, street="Oak")
        held = page(authed_client)
    assert [i["delivery_state"] for i in held["items"]] == ["held"]
    assert held["unread_count"] == 1, "a held item is news the person has not seen"
    item = held["items"][0]
    assert item["title"] == "Outage" and item["body"] == "Water is off on Oak"
    # Read at night in the app; released in the morning.
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(NIGHT):
        authed_client.post("/feed/read/", {"ids": [item["id"]]}, format="json")
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(MORNING):
        counts = deferred.release_due()
        after = page(authed_client)
    assert counts["released"] == 1 and types_pushed(outbox) == ["t.outage"]
    assert len(after["items"]) == 1, "the release is the same item, not a second one"
    released = after["items"][0]
    assert released["id"] == item["id"] and released["created_at"] == item["created_at"]
    assert released["delivery_state"] == "delivered"
    assert released["read_at"] == item_read_at(authed_client, item["id"])
    assert released["read_at"] is not None, "reading it while held is kept"
    # The push names the feed item it is, and its badge does not count it twice.
    data = outbox[0]["message"]["data"]
    assert data["notification_id"] == item["id"]
    assert data["badge"] == "1"
    assert NotificationLog.objects.filter(user_id=uid, channel="push").count() == 1


def item_read_at(client, item_id):
    with conf(**ON):
        return next(i["read_at"] for i in page(client)["items"] if i["id"] == item_id)


def test_a_redelivered_held_request_is_one_item(authed_client, uid, device, night):
    with conf(**ON), _at(NIGHT):
        send(uid, event_id="evt-h")
        send(uid, event_id="evt-h")
        body = page(authed_client)
    assert len(body["items"]) == 1


def test_a_category_muted_while_held_becomes_a_muted_item(authed_client, uid, device, night, outbox):
    with conf(**ON), _at(NIGHT):
        send(uid)
    mute(uid)
    with conf(**ON), _at(MORNING):
        assert deferred.release_due()["muted"] == 1
        body = page(authed_client)
    assert outbox == []
    assert [i["delivery_state"] for i in body["items"]] == ["muted"]
    assert body["unread_count"] == 0


def test_a_held_push_dropped_past_expiry_leaves_the_feed(authed_client, uid, device, night):
    with conf(**ON), _at(NIGHT):
        send(uid)
    late = MORNING + dt.timedelta(days=2)
    with conf(**ON), _at(late), mock.patch.object(deferred, "_replay", return_value=False):
        assert deferred.release_due()["expired"] == 1
        body = page(authed_client)
    assert body["items"] == []


# ── one summary push after quiet hours ───────────────────────────────────


def test_off_by_default_held_pushes_without_inbox_go_out_one_by_one(uid, device, night, outbox):
    with conf(), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
    with conf(), _at(MORNING):
        deferred.release_due()
    assert types_pushed(outbox) == ["t.outage", "t.news"]


def test_several_held_pushes_wake_the_person_with_one_summary(authed_client, uid, device, night, outbox):
    with conf(**SUMMARY), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
        send(uid, street="Birch")
    with conf(**SUMMARY), _at(MORNING):
        first = deferred.release_due()
        second = deferred.release_due()
        body = page(authed_client)
    assert types_pushed(outbox) == ["notifications.digest"]
    message = outbox[0]["message"]
    assert message["title"] == "You have new notifications"
    assert message["body"] == "New notifications: 3"
    assert message["data"]["url"] == "/notifications"
    assert message["data"]["badge"] == "3", "the summary's badge is the feed's count"
    assert first["digests"] == 1 and first["released"] == 3
    assert second["digests"] == 0 and second["released"] == 0
    assert DeferredDelivery.objects.count() == 0
    assert sorted(i["delivery_state"] for i in body["items"]) == ["summarized"] * 3
    assert body["unread_count"] == 3
    rows = NotificationLog.objects.filter(user_id=uid, reason=outcomes.DIGESTED)
    assert rows.count() == 3 and set(rows.values_list("status", flat=True)) == {"skipped"}


def test_a_single_held_push_goes_out_as_itself(authed_client, uid, device, night, outbox):
    with conf(**SUMMARY), _at(NIGHT):
        send(uid)
    with conf(**SUMMARY), _at(MORNING):
        deferred.release_due()
        body = page(authed_client)
    assert types_pushed(outbox) == ["t.outage"]
    assert [i["delivery_state"] for i in body["items"]] == ["delivered"]


def test_critical_bypasses_and_is_not_summarised(uid, device, night, outbox):
    with conf(**SUMMARY), _at(NIGHT):
        send(uid, priority="critical")
        send(uid)
    assert types_pushed(outbox) == ["t.outage"], "critical went out at night"
    with conf(**SUMMARY), _at(MORNING):
        deferred.release_due()
    assert types_pushed(outbox) == ["t.outage", "t.outage"], "one held push: as itself"


def test_without_a_centre_link_the_summary_links_nowhere(uid, device, night, outbox):
    settings = {**SUMMARY, "INBOX_URL": ""}
    with conf(**settings), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
    with conf(**settings), _at(MORNING):
        deferred.release_due()
    assert types_pushed(outbox) == ["notifications.digest"]
    assert "url" not in outbox[0]["message"]["data"]


def test_the_summary_speaks_the_recipient_language_and_the_host_can_reword_it(uid, device, night, outbox):
    with conf(**SUMMARY), _at(NIGHT):
        for kind in ("t.outage", "t.news"):
            process_notification(kind, str(uid), {"street": "x", "headline": "y"},
                                 language="ru", event_id=str(uuid.uuid4()))
    with conf(**SUMMARY), _at(MORNING):
        deferred.release_due()
    assert outbox[0]["message"]["body"] == "Новых уведомлений: 2"

    outbox.clear()
    reworded = {**SUMMARY, "TEXT": {**BASE["TEXT"],
                "notification.notifications.digest.push_body": "{count} while you slept"}}
    with conf(**reworded), _at(NIGHT + dt.timedelta(days=1)):
        send(uid)
        send(uid, "t.news")
    with conf(**reworded), _at(MORNING + dt.timedelta(days=1)):
        deferred.release_due()
    assert outbox[0]["message"]["body"] == "2 while you slept"


def test_the_summary_covers_inbox_items_and_the_rest_in_one_push(uid, device, night, outbox):
    """With the inbox on, "digest" would digest the inbox items and push the
    rest one by one; "summary" is one push for all of them."""
    settings = {**SUMMARY, "NOTIFICATIONS_INBOX": True}
    with conf(**settings), _at(NIGHT):
        send(uid)            # inbox item
        send(uid, "t.news")  # no inbox row
    with conf(**settings), _at(MORNING):
        deferred.release_due()
    assert types_pushed(outbox) == ["notifications.digest"]


def test_the_summary_works_with_the_feed_switch_off(uid, device, night, outbox):
    settings = {"QUIET_HOURS_RELEASE": "summary"}
    with conf(**settings), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
    with conf(**settings), _at(MORNING):
        counts = deferred.release_due()
    assert types_pushed(outbox) == ["notifications.digest"] and counts["digests"] == 1


# ── idempotent under re-runs, crashes and racing releasers ───────────────


def _hold_three(uid):
    with conf(**SUMMARY), _at(NIGHT):
        for _ in range(3):
            send(uid)
    rows = list(DeferredDelivery.objects.filter(user_id=uid).order_by("created_at"))
    assert len(rows) == 3 and len({r.release_at for r in rows}) == 1
    return rows


def test_two_releasers_holding_different_rows_of_one_window_send_one_summary(uid, device, night, outbox):
    """Releaser B took one row of the window; releaser A takes the other two
    and sends the summary. When B gets to its row it must not push it."""
    rows = _hold_three(uid)
    now = MORNING.astimezone(dt.timezone.utc)
    DeferredDelivery.objects.filter(pk=rows[0].pk).update(claimed_at=now)  # B's claim
    with conf(**SUMMARY), _at(MORNING):
        a = deferred.release_due()
    assert a["digests"] == 1 and types_pushed(outbox) == ["notifications.digest"]
    assert outbox[0]["message"]["body"] == "New notifications: 3"
    # B, holding its row, now releases it.
    b_row = DeferredDelivery.objects.get(pk=rows[0].pk)
    counts = {"released": 0, "digests": 0, "rescheduled": 0, "failed": 0, "raced": 0,
              "expired": 0, "muted": 0}
    with conf(**SUMMARY), _at(MORNING):
        left = deferred._release_window(uid, b_row.release_at, [b_row], now, counts)
    assert left == [] and counts["raced"] == 1
    assert types_pushed(outbox) == ["notifications.digest"], "no second summary, no single push"
    assert DeferredDelivery.objects.count() == 0
    assert NotificationLog.objects.filter(user_id=uid, reason=outcomes.DIGESTED).count() == 3


def test_the_releaser_with_the_lone_row_sends_the_summary_when_it_is_first(uid, device, night, outbox):
    rows = _hold_three(uid)
    now = MORNING.astimezone(dt.timezone.utc)
    counts = {"released": 0, "digests": 0, "rescheduled": 0, "failed": 0, "raced": 0,
              "expired": 0, "muted": 0}
    with conf(**SUMMARY), _at(MORNING):
        assert deferred._claim(rows[0], now)
        deferred._release_window(uid, rows[0].release_at, [rows[0]], now, counts)
        rest = deferred.release_due()
    assert counts["digests"] == 1
    assert outbox[0]["message"]["body"] == "New notifications: 3"
    assert types_pushed(outbox) == ["notifications.digest"]
    assert rest["raced"] == 2 and rest["digests"] == 0
    assert DeferredDelivery.objects.count() == 0


def test_a_releaser_that_died_after_sending_does_not_send_again(uid, device, night, outbox):
    _hold_three(uid)
    with conf(**SUMMARY), _at(MORNING), mock.patch.object(deferred, "_delete"):
        deferred.release_due()  # sent, then "died" before deleting its rows
    assert types_pushed(outbox) == ["notifications.digest"]
    later = MORNING + dt.timedelta(hours=1)  # past DELIVERY_CLAIM_TTL: rows claimable again
    with conf(**SUMMARY), _at(later):
        counts = deferred.release_due()
    assert types_pushed(outbox) == ["notifications.digest"]
    assert counts["raced"] == 3 and DeferredDelivery.objects.count() == 0


def test_a_summary_in_flight_elsewhere_is_waited_for_not_duplicated(uid, device, night, outbox):
    rows = _hold_three(uid)
    event_id = deferred.window_digest_event_id(uid, rows[0].release_at)
    NotificationDelivery.objects.create(event_id=event_id, channel="push", recipient=str(uid),
                                        template_version="notifications.digest")
    with conf(**SUMMARY), _at(MORNING):
        counts = deferred.release_due()
    assert outbox == [] and counts["raced"] == 3
    kept = DeferredDelivery.objects.filter(user_id=uid)
    assert kept.count() == 3 and not kept.filter(claimed_at__isnull=False).exists(), (
        "handed back for the next run, not held until the claim goes stale")
    # The other releaser delivers it; the next run finds the rows covered.
    NotificationDelivery.objects.filter(event_id=event_id).update(
        state=NotificationDelivery.DELIVERED)
    with conf(**SUMMARY), _at(MORNING + dt.timedelta(minutes=1)):
        counts = deferred.release_due()
    assert outbox == [] and counts["raced"] == 3 and kept.count() == 0


def test_a_failed_summary_is_retried_later_not_split(uid, device, night, outbox):
    _hold_three(uid)
    with conf(**SUMMARY), _at(MORNING), \
            mock.patch.object(push_channel, "deliver_push", side_effect=RuntimeError("down")):
        assert deferred.release_due()["failed"] == 3
    assert outbox == []
    with conf(**SUMMARY), _at(MORNING + dt.timedelta(hours=1)):
        counts = deferred.release_due()
    assert counts["digests"] == 1 and types_pushed(outbox) == ["notifications.digest"]


# ── configuration ────────────────────────────────────────────────────────


def test_w008_names_a_summary_that_points_at_nothing():
    from stapel_notifications.checks import check_quiet_hours_settings

    with conf(QUIET_HOURS_RELEASE="summary"):
        found = check_quiet_hours_settings(None)
    assert [w.id for w in found] == ["stapel_notifications.W008"]
    assert isinstance(found[0], checks.Warning)
    with conf(QUIET_HOURS_RELEASE="summary", FEED_INCLUDE_UNDELIVERED=True):
        assert check_quiet_hours_settings(None) == []
    with conf(QUIET_HOURS_RELEASE="summary", NOTIFICATIONS_INBOX=True):
        assert check_quiet_hours_settings(None) == []


def test_the_feed_switch_can_come_from_the_environment(monkeypatch):
    from stapel_notifications.conf import notifications_settings

    names = notifications_settings.env_var_names("FEED_INCLUDE_UNDELIVERED")
    with override_settings(STAPEL_NOTIFICATIONS={}):
        for name in names:
            monkeypatch.setenv(name, "false")
        notifications_settings.reload()
        assert feed.include_undelivered() is False
        for name in names:
            monkeypatch.setenv(name, "true")
        notifications_settings.reload()
        assert feed.include_undelivered() is True
    monkeypatch.undo()
    notifications_settings.reload()


def test_delivery_states_are_the_documented_vocabulary():
    assert feed.DELIVERY_STATES == ("delivered", "no_device", "muted", "held", "summarized")


def test_w011_accepts_the_centre_link_a_summary_uses():
    from stapel_notifications.checks import check_inbox_axis

    plain = {"NOTIFICATIONS_INBOX": False, "INBOX_URL": "/notifications"}
    with override_settings(STAPEL_NOTIFICATIONS=plain):
        assert [w.id for w in check_inbox_axis(None)] == ["stapel_notifications.W011"]
    with override_settings(STAPEL_NOTIFICATIONS={**plain, "QUIET_HOURS_RELEASE": "summary"}):
        assert check_inbox_axis(None) == []
