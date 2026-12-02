"""Edges of the 0.32 inbox and quiet-hours release, each pinned by a case that
failed before its fix.

* the inbox row shares the push's identity — the request's event — so a
  ``dedup_key`` reused after its window is a new item, not the old one;
* a parked dispatch replayed after its contact lands writes no second row;
* security-class types never reach the inbox, whatever category a host gives
  them (a passcode is not history);
* a mandatory category is not silenced by the legacy group switch;
* a held delivery honours a mute set while it was held;
* a digest only replaces pushes that are in the inbox — on a host without
  inbox types each held push is released as itself, badge from the feed;
* a held delivery that fails is retried after the claim TTL, not every run;
* a phone number budget is not evaded by writing the number differently.
"""
import datetime as dt
import uuid
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings

from stapel_notifications import contact_gap, deferred, outcomes
from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import (
    CategoryPreference,
    DeferredDelivery,
    DevicePushToken,
    InboxItem,
    NotificationLog,
    ParkedDispatch,
    QuietHours,
    UserContact,
    UserNotificationSettings,
)
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
CATS = {
    "news": {"title_key": "cat.news", "default_channels": ["push", "sms", "email"]},
    "account": {"title_key": "cat.account", "mandatory": True},
}
TYPES = {
    "t.news": {"channels": ["push", "sms"], "group": "system", "category": "news"},
    "t.account": {"channels": ["push"], "group": "system", "category": "account"},
    "t.receipt": {"channels": ["email"], "group": "system", "category": "news",
                  "template": "notifications/email/new_message.html"},
}
BASE = {
    "CATEGORIES": CATS,
    "TYPES": TYPES,
    "PUSH_PROVIDER": "mock",
    "SMS_PROVIDER": "mock",
    "EMAIL_PROVIDER": "mock",
    "QUIET_HOURS_RELEASE_SPREAD": 0,
    "TEXT": {
        "notification.t.news.push_title": "News",
        "notification.t.news.push_body": "{headline}",
        "notification.t.news.sms": "{headline}",
    },
}


def conf(**extra):
    return override_settings(STAPEL_NOTIFICATIONS={**BASE, **extra})


def at(y, m, d, hh, mm):
    return dt.datetime(y, m, d, hh, mm, tzinfo=BERLIN)


def clock(moment):
    return mock.patch("django.utils.timezone.now", return_value=moment)


NIGHT = at(2026, 6, 1, 23, 30)
MORNING = at(2026, 6, 2, 8, 1)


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


@pytest.fixture
def night(uid):
    QuietHours.objects.create(user_id=uid, enabled=True, start=dt.time(22),
                              end=dt.time(8), timezone="Europe/Berlin")


def news(uid, **kw):
    return process_notification(
        "t.news", str(uid), {"headline": kw.pop("headline", "Hi")},
        phone="+15550001111", event_id=kw.pop("event_id", str(uuid.uuid4())), **kw,
    )


# ── inbox identity ─────────────────────────────────────────────────────────


def test_a_dedup_key_reused_by_a_new_event_is_a_new_inbox_item(uid, device, outbox):
    """The intake's dedup window decides whether a request is new; once it
    is, the push goes out with an inbox id — and that id must be a new,
    unread row, not the first one ever sent under that key."""
    with conf():
        first = news(uid, dedup_key="post:7", headline="One comment")
        InboxItem.objects.update(read_at=dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc))
        later = news(uid, dedup_key="post:7", headline="Two more comments")
    assert later.inbox_created
    assert later.inbox_item_id != first.inbox_item_id
    assert InboxItem.objects.filter(user_id=uid, read_at__isnull=True).count() == 1
    assert outbox[-1]["message"]["data"]["inbox_id"] == later.inbox_item_id


def test_the_same_event_redelivered_is_still_one_item(uid):
    with conf():
        news(uid, event_id="evt-1", dedup_key="post:7")
        again = news(uid, event_id="evt-1", dedup_key="post:7")
    assert InboxItem.objects.filter(user_id=uid).count() == 1
    assert again.inbox_created is False


def test_a_parked_dispatch_replayed_writes_no_second_inbox_row(uid):
    with conf(RETRY_ON_CONTACT=["t.receipt"]):
        process_notification("t.receipt", str(uid), {"n": "1"}, dedup_key="r:1")
        assert InboxItem.objects.filter(user_id=uid).count() == 1
        parked = ParkedDispatch.objects.get(user_id=uid)
        UserContact.objects.create(user_id=uid, email="person@example.com")
        assert contact_gap.replay(parked) == "resent"
    assert InboxItem.objects.filter(user_id=uid).count() == 1


# ── what the inbox may hold ────────────────────────────────────────────────


@pytest.mark.parametrize("override", [
    {"channels": ["sms"], "group": "auth", "category": "account"},
    {"channels": ["sms"], "group": "auth", "inbox": True},
])
def test_a_passcode_never_reaches_the_inbox(uid, override):
    with conf(TYPES={**TYPES, "otp_code": override}):
        result = process_notification("otp_code", str(uid), {"code": "482913", "expiry_minutes": 5},
                                      phone="+15550001111")
    assert result.channels["sms"].status == outcomes.SENT
    assert not InboxItem.objects.filter(user_id=uid).exists()


def test_a_security_flagged_type_never_reaches_the_inbox(uid):
    types = {**TYPES, "t.alert": {"channels": ["sms"], "group": "system", "security": True,
                                  "category": "account"}}
    with conf(TYPES=types):
        process_notification("t.alert", str(uid), {}, phone="+15550001111")
    assert not InboxItem.objects.filter(user_id=uid).exists()


# ── mandatory ───────────────────────────────────────────────────────────────


def test_a_mandatory_category_is_not_silenced_by_the_group_switch(uid, device):
    UserNotificationSettings.objects.create(user_id=uid, push_system=False)
    with conf():
        result = process_notification("t.account", str(uid), {})
    assert result.channels["push"].status == outcomes.SENT


# ── release ─────────────────────────────────────────────────────────────────


def test_a_mute_set_while_held_is_honoured_at_release(uid, device, outbox, night):
    with conf(), clock(NIGHT):
        news(uid)
    CategoryPreference.objects.create(user_id=uid, category="news", channel="push", enabled=False)
    UserNotificationSettings.objects.create(user_id=uid, sms_system=False)
    with conf(), clock(MORNING):
        counts = deferred.release_due()
    assert outbox == []
    assert not NotificationLog.objects.filter(status="sent").exists()
    assert DeferredDelivery.objects.count() == 0
    assert counts["released"] == 0


def test_a_host_without_inbox_types_gets_each_held_push_with_the_feed_badge(uid, device, outbox, night):
    with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "mock",
                                                 "QUIET_HOURS_RELEASE_SPREAD": 0}):
        with clock(NIGHT):
            process_notification("new_message", str(uid), {"sender_name": "A"})
            process_notification("new_message", str(uid), {"sender_name": "B"})
        assert outbox == []
        with clock(MORNING):
            deferred.release_due()
    assert [m["message"]["data"]["notification_type"] for m in outbox] == ["new_message"] * 2
    assert [m["message"]["data"]["badge"] for m in outbox] == ["1", "2"]


def test_a_failing_held_delivery_is_not_retried_every_run(uid, device, night):
    with conf(SMS_PROVIDER="unconfigured"), clock(NIGHT):
        news(uid)
    with conf(SMS_PROVIDER="unconfigured"), clock(MORNING):
        first = deferred.release_due()
    with conf(SMS_PROVIDER="unconfigured"), clock(MORNING + dt.timedelta(minutes=1)):
        second = deferred.release_due()
    assert first["failed"] == 1
    assert second["failed"] == 0
    assert NotificationLog.objects.filter(channel="sms", status="failed").count() == 1
    with conf(SMS_PROVIDER="mock"), clock(MORNING + dt.timedelta(minutes=16)):
        third = deferred.release_due()
    assert third["released"] == 1 and DeferredDelivery.objects.count() == 0


def test_a_digest_that_raises_does_not_stop_other_recipients(device, outbox):
    users = [uuid.uuid4(), uuid.uuid4()]
    for user in users:
        QuietHours.objects.create(user_id=user, enabled=True, start=dt.time(22),
                                  end=dt.time(8), timezone="Europe/Berlin")
        DevicePushToken.objects.create(user_id=user, token=f"tok-{user}", platform="android")
    with conf(), clock(NIGHT):
        for user in users:
            news(user)
            news(user)
    real = deferred._digest
    calls = []

    def flaky(user_id, rows):
        calls.append(user_id)
        if len(calls) == 1:
            raise RuntimeError("provider exploded")
        return real(user_id, rows)

    with conf(), clock(MORNING), mock.patch.object(deferred, "_digest", side_effect=flaky):
        counts = deferred.release_due()
    assert counts["digests"] == 1 and counts["failed"] == 2


# ── the per-number budget ───────────────────────────────────────────────────


def test_the_number_budget_is_not_evaded_by_formatting():
    spellings = ["+15550002222", "+1 555 000 2222", "+1 (555) 000-2222", "0015550002222"]
    with override_settings(STAPEL_NOTIFICATIONS={"SMS_PROVIDER": "mock"}):
        answers = [
            process_notification(
                "workspace.invitation.phone", None,
                {"workspace_name": "Acme", "inviter_name": "Ann",
                 "accept_url": "https://app.example/invite/x"},
                phone=phone, event_id=str(uuid.uuid4()),
            )
            for phone in spellings
        ]
    assert [a.channels["sms"].status for a in answers] == ["sent", "sent", "sent", "skipped"]


def test_retention_deletes_in_bounded_batches(uid):
    from django.utils import timezone

    from stapel_notifications import inbox

    old = timezone.now() - dt.timedelta(days=40)
    for i in range(5):
        InboxItem.objects.create(user_id=uid, notification_type="t.news", idempotency_key=f"k{i}")
    InboxItem.objects.update(created_at=old)
    with mock.patch.object(InboxItem.objects, "filter", wraps=InboxItem.objects.filter) as spy:
        assert inbox.prune(30, batch=2) == 5
    assert sum(1 for c in spy.call_args_list if "id__in" in c.kwargs) == 3
    assert InboxItem.objects.count() == 0
