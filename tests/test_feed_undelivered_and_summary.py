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
from django.utils import timezone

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
    # The push names the feed item it is. It is still delivered although it
    # was read in the app, and its badge is the feed's count: the item was
    # read, so not counted again.
    data = outbox[0]["message"]["data"]
    assert data["notification_id"] == item["id"]
    assert data["badge"] == "0" == str(after["unread_count"])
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


def test_w015_names_a_summary_that_points_at_nothing():
    from stapel_notifications.checks import check_quiet_hours_settings, check_summary_has_a_centre

    with conf(QUIET_HOURS_RELEASE="summary"):
        found = check_summary_has_a_centre(None)
        assert check_quiet_hours_settings(None) == [], "W008 is about the mode's value only"
    assert [w.id for w in found] == ["stapel_notifications.W015"]
    assert isinstance(found[0], checks.Warning)
    with conf(QUIET_HOURS_RELEASE="summary", FEED_INCLUDE_UNDELIVERED=True):
        assert check_summary_has_a_centre(None) == []
    with conf(QUIET_HOURS_RELEASE="summary", NOTIFICATIONS_INBOX=True):
        assert check_summary_has_a_centre(None) == []
    with conf():
        assert check_summary_has_a_centre(None) == []


def test_w008_says_what_an_unknown_mode_does():
    from stapel_notifications.checks import check_quiet_hours_settings

    with conf(QUIET_HOURS_RELEASE="Each"):
        (warning,) = check_quiet_hours_settings(None)
    assert warning.id == "stapel_notifications.W008"
    assert "one by one" in warning.msg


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


# ── review regressions: one item per event, whatever the redelivery order ──


def _rows(uid):
    return sorted(NotificationLog.objects.filter(user_id=uid, channel="push")
                  .values_list("status", "reason"))


def test_a_delivered_event_redelivered_at_night_is_no_second_item(authed_client, uid, device, outbox):
    """M1: delivered at noon, redelivered at night by the bus: no held item,
    and in the morning one item, delivered, with the right count."""
    day = NIGHT - dt.timedelta(hours=12)
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(day):
        send(uid, event_id="evt-d")
    QuietHours.objects.create(user_id=uid, enabled=True, start=dt.time(22),
                              end=dt.time(8), timezone="Europe/Berlin")
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(NIGHT):
        send(uid, event_id="evt-d")
        assert [i["delivery_state"] for i in page(authed_client)["items"]] == ["delivered"]
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(MORNING + dt.timedelta(days=5)):
        deferred.release_due()
        body = page(authed_client)
    assert [i["delivery_state"] for i in body["items"]] == ["delivered"]
    assert body["unread_count"] == 1 and len(outbox) == 1
    assert DeferredDelivery.objects.count() == 0


def test_a_held_item_whose_event_is_delivered_elsewhere_leaves_the_feed(authed_client, uid, device, night, outbox):
    """M1, the other order: held first, then the same event delivered before
    the release (here: as itself after the window, ahead of the releaser)."""
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(NIGHT):
        send(uid, event_id="evt-r")
        held = page(authed_client)["items"][0]
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(MORNING):
        send(uid, event_id="evt-r")          # redelivered after the window
        deferred.release_due()               # its held copy is a duplicate now
        body = page(authed_client)
    assert [(i["id"], i["delivery_state"]) for i in body["items"]] == [(held["id"], "delivered")]
    assert body["unread_count"] == 1 and len(outbox) == 1


def test_a_redelivery_after_a_mute_is_no_second_item(authed_client, uid, device, outbox):
    """M2: delivered, then the category muted, then the bus redelivers."""
    with conf(**ON):
        send(uid, event_id="evt-x")
    mute(uid)
    with conf(**ON):
        send(uid, event_id="evt-x")
        body = page(authed_client)
    assert [i["delivery_state"] for i in body["items"]] == ["delivered"]


def test_muted_then_delivered_is_one_item_in_place(authed_client, uid, device, outbox):
    """M2, the reverse order: muted, unmuted, redelivered — the muted item
    becomes the delivered one (same id), and the push names it."""
    mute(uid)
    with conf(**ON):
        send(uid, event_id="evt-y")
        muted = page(authed_client)["items"][0]
    CategoryPreference.objects.filter(user_id=uid).delete()
    with conf(**ON):
        send(uid, event_id="evt-y")
        body = page(authed_client)
    assert [(i["id"], i["delivery_state"]) for i in body["items"]] == [(muted["id"], "delivered")]
    assert outbox[0]["message"]["data"]["notification_id"] == muted["id"]
    assert outbox[0]["message"]["data"]["badge"] == "1" == str(body["unread_count"])


def test_muted_then_held_is_one_item(authed_client, uid, device, night, outbox):
    mute(uid)
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(NIGHT):
        send(uid, event_id="evt-z")
    CategoryPreference.objects.filter(user_id=uid).delete()
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(NIGHT):
        send(uid, event_id="evt-z")
        assert [i["delivery_state"] for i in page(authed_client)["items"]] == ["held"]
    with conf(**ON, QUIET_HOURS_RELEASE="each"), _at(MORNING):
        deferred.release_due()
        body = page(authed_client)
    assert [i["delivery_state"] for i in body["items"]] == ["delivered"] and len(outbox) == 1


def test_a_release_the_budget_refuses_leaves_no_held_item(authed_client, uid, device, night, outbox):
    """Every replay outcome settles the held item: here the destination's
    send budget is spent at release (journal skipped/rate_limited, out of the
    feed like any rate-limited push) — not held for good."""
    settings = {**ON, "QUIET_HOURS_RELEASE": "each"}
    with conf(**settings), _at(NIGHT):
        send(uid)
    with conf(**settings), _at(MORNING), \
            mock.patch("stapel_notifications.services.budget_spent", return_value=True):
        deferred.release_due()
        body = page(authed_client)
    assert body["items"] == [] and outbox == []
    # The replay's own journal row, and the held item settled to the same
    # outcome: nothing is left `deferred`.
    assert set(_rows(uid)) == {("skipped", "rate_limited")}
    assert DeferredDelivery.objects.count() == 0


def test_an_unknown_reason_is_not_a_feed_item_and_has_no_state(authed_client, uid):
    with conf(**ON):
        NotificationLog.objects.create(
            user_id=uid, notification_type="t.outage", channel="push", status="skipped",
            reason="something_new", recipient=str(uid), data={"notification_type": "t.outage"})
        assert page(authed_client)["items"] == []
    row = NotificationLog.objects.get(user_id=uid)
    with pytest.raises(LookupError):
        feed.delivery_state(row)


# ── review regressions: badge and reading the summary ────────────────────


def test_the_summary_badge_is_the_feed_count_with_the_inbox_on(authed_client, uid, device, night, outbox):
    """M4: summary mode, inbox on, one inbox type and two that are not."""
    settings = {**SUMMARY, "NOTIFICATIONS_INBOX": True}
    with conf(**settings), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
        send(uid, "t.news", headline="2")
    with conf(**settings), _at(MORNING):
        deferred.release_due()
        body = page(authed_client)
    assert outbox[0]["message"]["data"]["badge"] == "3" == str(body["unread_count"])


def test_reading_the_summary_push_reads_what_it_summarised(authed_client, uid, device, night, outbox):
    """M4: the summary's notification_id is its own journal row, no feed
    item; POST feed/read/ with it marks the summarized items read."""
    with conf(**SUMMARY), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
    with conf(**SUMMARY), _at(MORNING):
        send(uid, "t.news", headline="after")   # delivered, not summarised
        deferred.release_due()
        nid = next(m["message"]["data"]["notification_id"] for m in outbox
                   if m["message"]["data"]["notification_type"] == "notifications.digest")
        assert nid not in {i["id"] for i in page(authed_client)["items"]}
        answer = authed_client.post("/feed/read/", {"ids": [nid]}, format="json").json()
        body = page(authed_client)
    assert answer == {"marked": 2, "unread_count": 1}
    unread = [i["delivery_state"] for i in body["items"] if i["read_at"] is None]
    assert unread == ["delivered"]


def test_the_summary_journals_digested_with_the_feed_switch_off(uid, device, night, outbox):
    """L2: "summary" journals each push it covers skipped/digested in both
    modes of the feed switch."""
    settings = {"QUIET_HOURS_RELEASE": "summary", "INBOX_URL": "/n"}
    with conf(**settings), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
    with conf(**settings), _at(MORNING):
        deferred.release_due()
    assert types_pushed(outbox) == ["notifications.digest"]
    covered = NotificationLog.objects.filter(user_id=uid).exclude(
        notification_type="notifications.digest")
    assert sorted(covered.values_list("status", "reason")) == [("skipped", "digested")] * 2


def test_an_unknown_mode_releases_one_by_one_as_it_did(uid, device, night, outbox):
    """L1: 0.35.2 released any mode but "digest" one by one."""
    settings = {"NOTIFICATIONS_INBOX": True, "QUIET_HOURS_RELEASE": "Each"}
    with conf(**settings), _at(NIGHT):
        send(uid)
        send(uid, street="Ash")
    with conf(**settings), _at(MORNING):
        deferred.release_due()
    assert types_pushed(outbox) == ["t.outage", "t.outage"]


def test_a_summary_with_no_push_outcome_is_not_a_delivery(uid, device, night, outbox):
    """L6: a summary that the push channel gave no outcome for (the digest
    type IS routed to push: a transient answer) is no delivery; the held
    rows are retried, not marked covered."""
    with conf(**SUMMARY), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
    with conf(**SUMMARY), _at(MORNING), \
            mock.patch.object(deferred, "_send_digest", return_value=None):
        counts = deferred.release_due()
    assert counts["digests"] == 0 and counts["failed"] == 2 and outbox == []
    assert DeferredDelivery.objects.filter(user_id=uid).count() == 2
    assert not NotificationLog.objects.filter(user_id=uid, reason=outcomes.DIGESTED).exists()


def test_a_digest_routed_off_push_releases_the_held_pushes_one_by_one(authed_client, uid, device, night, outbox):
    """R2-4: the digest type routed off push is configuration, not a
    transient failure: the window goes out as "each" would, at once, instead
    of being retried for a day and dropped."""
    from stapel_notifications.routing import NOTIFICATION_ROUTING

    types = {**TYPES, "notifications.digest": {**NOTIFICATION_ROUTING["notifications.digest"],
                                               "channels": ["email"]}}
    settings = {**SUMMARY, "TYPES": types}
    with conf(**settings), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
    with conf(**settings), _at(MORNING):
        counts = deferred.release_due()
        body = page(authed_client)
    assert sorted(types_pushed(outbox)) == ["t.news", "t.outage"]
    assert counts["digests"] == 0 and counts["failed"] == 0
    assert DeferredDelivery.objects.filter(user_id=uid).count() == 0
    assert [i["delivery_state"] for i in body["items"]] == ["delivered", "delivered"]


def test_w016_names_a_summary_whose_digest_is_not_pushed():
    from stapel_notifications.checks import check_summary_digest_is_pushed
    from stapel_notifications.routing import NOTIFICATION_ROUTING

    off_push = {**TYPES, "notifications.digest": {**NOTIFICATION_ROUTING["notifications.digest"],
                                                  "channels": ["email"]}}
    with conf(**SUMMARY, TYPES=off_push):
        (warning,) = check_summary_digest_is_pushed(None)
    assert warning.id == "stapel_notifications.W016" and isinstance(warning, checks.Warning)
    with conf(**SUMMARY):
        assert check_summary_digest_is_pushed(None) == []
    with conf(QUIET_HOURS_RELEASE="each", TYPES=off_push):
        assert check_summary_digest_is_pushed(None) == []


def test_settling_in_place_keeps_a_concurrent_read(uid):
    """L4: a mark-read that lands while the release settles the row is kept."""
    from stapel_notifications import services

    row = NotificationLog.objects.create(
        user_id=uid, notification_type="t.outage", channel="push", status="deferred",
        reason="quiet_hours", recipient=str(uid), data={"notification_type": "t.outage"})
    real_save = NotificationLog.save

    def racing_save(self, *args, **kwargs):
        NotificationLog.objects.filter(pk=self.pk).update(read_at=timezone.now())
        return real_save(self, *args, **kwargs)

    with mock.patch.object(NotificationLog, "save", racing_save):
        services._settle_feed_row(row.id, uid, {"status": "sent", "reason": "", "device_count": 1},
                                  {"provider_ref": None})
    row.refresh_from_db()
    assert row.status == "sent" and row.read_at is not None


# ── per-type opt-outs and the socket ─────────────────────────────────────


OPTED = {**TYPES,
         "t.promo": {"channels": ["push"], "group": "system", "category": "news",
                     "inbox": False, "feed_when_undelivered": False},
         "t.call": {"channels": ["push"], "group": "system", "category": "outages",
                    "inbox": False, "summarize": False}}


def test_a_type_can_stay_out_of_the_feed_when_undelivered(authed_client, uid, device, night, outbox):
    mute(uid, "news")
    with conf(**ON, TYPES=OPTED):
        send(uid, "t.promo")
        assert page(authed_client)["items"] == []
    CategoryPreference.objects.filter(user_id=uid).delete()
    with conf(**ON, TYPES=OPTED, QUIET_HOURS_RELEASE="each"), _at(NIGHT):
        send(uid, "t.promo")
        assert page(authed_client)["items"] == [], "held, but not listed"
    with conf(**ON, TYPES=OPTED, QUIET_HOURS_RELEASE="each"), _at(MORNING):
        deferred.release_due()
        body = page(authed_client)
    assert types_pushed(outbox) == ["t.promo"]
    assert [i["delivery_state"] for i in body["items"]] == ["delivered"]


def test_a_type_can_opt_out_of_the_summary(authed_client, uid, device, night, outbox):
    settings = {**SUMMARY, "TYPES": OPTED}
    with conf(**settings), _at(NIGHT):
        send(uid, "t.call")
        send(uid)
        send(uid, "t.news")
    with conf(**settings), _at(MORNING):
        deferred.release_due()
        body = page(authed_client)
    assert sorted(types_pushed(outbox)) == ["notifications.digest", "t.call"]
    digest = next(m for m in outbox if m["message"]["data"]["notification_type"] == "notifications.digest")
    assert digest["message"]["body"] == "New notifications: 2"
    states = {i["notification_type"]: i["delivery_state"] for i in body["items"]}
    assert states["t.call"] == "delivered"


def test_one_opted_out_push_and_one_other_is_no_summary(uid, device, night, outbox):
    """The opted-out push is not counted: one summarizable push goes as itself."""
    settings = {**SUMMARY, "TYPES": OPTED}
    with conf(**settings), _at(NIGHT):
        send(uid, "t.call")
        send(uid)
    with conf(**settings), _at(MORNING):
        deferred.release_due()
    assert sorted(types_pushed(outbox)) == ["t.call", "t.outage"]


def test_the_library_declares_its_own_types():
    from stapel_notifications.routing import get_routing

    digest = get_routing("notifications.digest")
    assert not feed.summarizable(digest) and not feed.feed_when_undelivered(digest)
    otp = get_routing("otp_code")
    assert not feed.summarizable(otp) and not feed.feed_when_undelivered(otp)


def test_muted_and_held_items_send_no_alert_frame(uid, device, night):
    from stapel_notifications import services

    with mock.patch.object(services, "broadcast_feed_item") as frame:
        mute(uid)
        with conf(**ON):
            send(uid)
        CategoryPreference.objects.filter(user_id=uid).delete()
        with conf(**ON), _at(NIGHT):
            send(uid)
        assert frame.call_count == 0
        with conf(**ON), _at(MORNING):
            send(uid, "t.news")
        assert frame.call_count == 1, "a delivered push still announces itself"


# ── review round 2 ───────────────────────────────────────────────────────

TWO_TYPES = {**TYPES, "t.alert": {"channels": ["push"], "group": "system",
                                  "category": "news", "inbox": False}}
TWO_TEXT = {**BASE["TEXT"], "notification.t.alert.push_title": "Alert",
            "notification.t.alert.push_body": "Check {street}"}


def two(**extra):
    return conf(TYPES=TWO_TYPES, TEXT=TWO_TEXT, **extra)


def _items(client):
    return sorted((i["notification_type"], i["title"], i["delivery_state"])
                  for i in page(client)["items"])


def test_two_types_sharing_an_event_id_stay_two_items(authed_client, uid, device, outbox):
    """R2-1: the delivery claim keys on the type, so one business event may
    notify several types. A delivered t.alert must not take over the muted
    t.outage item of the same event id, in either order."""
    mute(uid, "outages")
    with two(**ON):
        send(uid, "t.outage", event_id="order:1")   # muted: a feed item
        send(uid, "t.alert", event_id="order:1")    # delivered
        assert _items(authed_client) == [
            ("t.alert", "Alert", "delivered"), ("t.outage", "Outage", "muted"),
        ]
        send(uid, "t.alert", event_id="order:2")    # delivered first
        send(uid, "t.outage", event_id="order:2")   # then muted: still listed
        assert _items(authed_client) == [
            ("t.alert", "Alert", "delivered"), ("t.alert", "Alert", "delivered"),
            ("t.outage", "Outage", "muted"), ("t.outage", "Outage", "muted"),
        ]


def test_reading_a_summary_does_not_read_an_earlier_windows_items(authed_client, uid, device, night, outbox):
    """R2-2: today's summary reads the items it covered; last week's unread
    summarized items stay unread."""
    week = dt.timedelta(days=7)
    with conf(**SUMMARY), _at(NIGHT - week):
        send(uid)
        send(uid, "t.news")
    with conf(**SUMMARY), _at(MORNING - week):
        deferred.release_due()
    with conf(**SUMMARY), _at(NIGHT):
        send(uid, street="New")
        send(uid, "t.news", headline="New")
    with conf(**SUMMARY), _at(MORNING):
        deferred.release_due()
        today = outbox[-1]["message"]["data"]["notification_id"]
        answer = authed_client.post("/feed/read/", {"ids": [today]}, format="json").json()
        body = page(authed_client)
    assert types_pushed(outbox) == ["notifications.digest"] * 2
    assert answer == {"marked": 2, "unread_count": 2}
    unread = sorted(i["body"] for i in body["items"] if i["read_at"] is None)
    assert unread == ["Hello", "Water is off on Pine"]


LIMITED_TYPES = {**TYPES, "t.limited": {"channels": ["push"], "group": "system",
                                        "category": "outages", "inbox": False,
                                        "destination_limits": [[1, 3600]]}}


@pytest.mark.parametrize("feed_switch", [False, True])
def test_the_send_budget_counts_by_send_time_with_the_feed_switch_on_or_off(uid, device, night, outbox, feed_switch):
    """R2-3: a type limited to 1 push an hour, two pushes held overnight,
    released "each": one goes out and the second is rate-limited, as in
    0.35 — also when the first is a held feed item sent in place (its
    created_at is the night; it was SENT at 08:01)."""
    settings = {"TYPES": LIMITED_TYPES, "QUIET_HOURS_RELEASE": "each",
                "FEED_INCLUDE_UNDELIVERED": feed_switch}
    with conf(**settings), _at(NIGHT):
        send(uid, "t.limited")
        send(uid, "t.limited")
    with conf(**settings), _at(MORNING):
        deferred.release_due()
    assert len(outbox) == 1
    assert ("skipped", "rate_limited") in _rows(uid)
    with conf(**settings), _at(MORNING + dt.timedelta(minutes=61)):
        send(uid, "t.limited")
    assert len(outbox) == 2, "the hour since the SEND has passed"


def test_a_muted_item_sent_in_place_by_a_redelivery_spends_the_budget(uid, device, outbox):
    """R2-3: a week-old muted item that a redelivery now sends counts at its
    send time."""
    settings = {**ON, "TYPES": LIMITED_TYPES}
    mute(uid)
    with conf(**settings), _at(NIGHT - dt.timedelta(days=7)):
        send(uid, "t.limited", event_id="evt-old")
    CategoryPreference.objects.filter(user_id=uid).delete()
    with conf(**settings), _at(MORNING):
        send(uid, "t.limited", event_id="evt-old")
    with conf(**settings), _at(MORNING + dt.timedelta(minutes=5)):
        send(uid, "t.limited")
    assert len(outbox) == 1
    assert ("skipped", "rate_limited") in _rows(uid)


# ── review round 3: the library's internal journal keys ──────────────────

INTERNAL = {"sent_at_epoch": 4102444800, "digest_event_id": "digest:x"}   # the year 2100


@pytest.mark.parametrize("feed_switch", [False, True])
def test_a_caller_cannot_write_the_internal_journal_keys(authed_client, uid, device, outbox, feed_switch):
    """N1: a producer variable named like an internal key is not journalled
    and not in the feed, declared as telemetry or not, switch off or on."""
    declared = {**TYPES, "t.outage": {**TYPES["t.outage"], "telemetry": list(INTERNAL)}}
    with conf(FEED_INCLUDE_UNDELIVERED=feed_switch, TYPES=declared):
        send(uid, **INTERNAL)
        mute(uid, "news")
        send(uid, "t.news", **INTERNAL)
        body = page(authed_client)
    for row in NotificationLog.objects.filter(user_id=uid):
        assert not set(INTERNAL) & set(row.data), row.data
    for item in body["items"]:
        assert not set(INTERNAL) & set(item["data"]), item["data"]


@pytest.mark.parametrize("feed_switch", [False, True])
def test_a_future_dated_caller_value_does_not_pin_the_budget(uid, device, outbox, feed_switch):
    """N2: a producer's sent_at_epoch far in the future cannot keep a
    rate-limited type's budget spent."""
    settings = {"TYPES": LIMITED_TYPES, "FEED_INCLUDE_UNDELIVERED": feed_switch}
    with conf(**settings), _at(MORNING):
        send(uid, "t.limited", **INTERNAL)
    with conf(**settings), _at(MORNING + dt.timedelta(days=30)):
        send(uid, "t.limited")
    assert len(outbox) == 2


def test_clients_never_see_the_internal_keys(authed_client, uid, device, night, outbox):
    """N3: the journal keeps sent_at_epoch / digest_event_id; the feed item's
    data and the socket frame leave them out."""
    from stapel_notifications import realtime

    with conf(**SUMMARY), _at(NIGHT):
        send(uid)
        send(uid, "t.news")
    with conf(**SUMMARY), _at(MORNING):
        deferred.release_due()                    # two items summarized
    mute(uid, "outages")
    with conf(**ON):
        send(uid, event_id="evt-in-place")        # muted item
    CategoryPreference.objects.filter(user_id=uid).delete()
    with conf(**ON), _at(MORNING + dt.timedelta(hours=2)):
        send(uid, event_id="evt-in-place")        # sent in place
        body = page(authed_client)
        rows = list(NotificationLog.objects.filter(user_id=uid, channel="push"))
        frames = [realtime.feed_item_payload(r) for r in rows]
    journal_keys = set().union(*(r.data for r in rows))
    assert set(INTERNAL) <= journal_keys, "the library still writes both"
    assert len(body["items"]) == 3
    for data in [i["data"] for i in body["items"]] + [f["data"] for f in frames]:
        assert not set(INTERNAL) & set(data), data
