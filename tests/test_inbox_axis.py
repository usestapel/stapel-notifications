"""``NOTIFICATIONS_INBOX``: off means off, on means 0.32 behaviour.

With the axis on, an inbox-enabled type writes its row before any channel,
the push names it (``data.inbox_id``) and the badge counts the inbox. With
the axis off none of that happens: no row is written, the push carries no
``inbox_id``, and the badge is the feed's count, as in 0.31.
"""
import datetime as dt
import uuid

import pytest
from django.test import override_settings

from stapel_notifications import inbox
from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import DevicePushToken, InboxItem
from stapel_notifications.services import process_notification

from .test_categories_inbox import BASE

pytestmark = pytest.mark.django_db


def conf(inbox_on, **extra):
    return override_settings(
        STAPEL_NOTIFICATIONS={**BASE, "NOTIFICATIONS_INBOX": inbox_on, **extra}
    )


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


def _history(uid, n):
    """Unread inbox rows written while the axis was on."""
    for i in range(n):
        InboxItem.objects.create(
            user_id=uid, notification_type="t.news", category="news",
            idempotency_key=f"old:{i}", title="old",
        )


def _send(uid, notification_type="t.news"):
    return process_notification(
        notification_type=notification_type,
        user_id=str(uid),
        variables={"headline": "Hello", "street": "Pine"},
        event_id=str(uuid.uuid4()),
    )


# ── on: the 0.32/0.33 behaviour, pinned before the axis existed ──────────────


def test_inbox_on_writes_the_row_and_the_push_names_it(uid, device, outbox):
    with conf(True):
        result = _send(uid)
    item = InboxItem.objects.get(user_id=uid)
    assert result.inbox_item_id == str(item.id)
    assert outbox[0]["message"]["data"]["inbox_id"] == str(item.id)


def test_inbox_on_badge_counts_the_inbox(uid, device, outbox):
    _history(uid, 3)
    with conf(True):
        _send(uid)
    assert outbox[0]["message"]["data"]["badge"] == "4"
    assert outbox[0]["message"]["apns"]["badge"] == 4


def test_inbox_on_replay_keeps_the_inbox_id(uid, device, outbox):
    _history(uid, 1)
    row = InboxItem.objects.get(user_id=uid)
    with conf(True):
        result = process_notification(
            notification_type="t.news", user_id=str(uid),
            variables={"headline": "Hello"}, event_id=str(uuid.uuid4()),
            only_channels=["push"], release=True, inbox_item_id=str(row.id),
        )
    assert result.inbox_item_id == str(row.id)
    assert outbox[0]["message"]["data"]["inbox_id"] == str(row.id)


# ── off: no row, no inbox_id, the feed's badge ──────────────────────────────


def test_inbox_off_writes_no_row(uid, device, outbox):
    with conf(False):
        result = _send(uid)
    assert InboxItem.objects.count() == 0
    assert result.inbox_item_id is None
    assert "inbox_id" not in outbox[0]["message"]["data"]


def test_inbox_off_badge_ignores_the_inbox(uid, device, outbox):
    _history(uid, 3)
    with conf(False):
        _send(uid)
    # The feed's count: no earlier unread push rows, plus this one.
    assert outbox[0]["message"]["data"]["badge"] == "1"
    assert inbox.unread_count(uid) == 3


def test_inbox_off_replay_of_a_held_push_drops_the_inbox_id(uid, device, outbox):
    """A push held while the axis was on is released without naming the row."""
    _history(uid, 1)
    row = InboxItem.objects.get(user_id=uid)
    with conf(False):
        result = process_notification(
            notification_type="t.news", user_id=str(uid),
            variables={"headline": "Hello"}, event_id=str(uuid.uuid4()),
            only_channels=["push"], release=True, inbox_item_id=str(row.id),
        )
    assert result.inbox_item_id is None
    assert "inbox_id" not in outbox[0]["message"]["data"]
    assert outbox[0]["message"]["data"]["badge"] == "1"


def test_inbox_off_held_pushes_form_no_digest_and_go_out_one_by_one(uid, device, outbox):
    """Pushes held while the axis was on carry an inbox row id; released after
    it was turned off they are not folded into a digest (which points at the
    inbox) and none names its row."""
    from stapel_notifications import deferred
    from stapel_notifications.models import QuietHours

    from .test_categories_inbox import _at, at

    QuietHours.objects.create(user_id=uid, enabled=True, start=dt.time(22),
                              end=dt.time(8), timezone="Europe/Berlin")
    with conf(True), _at(at(2026, 6, 1, 23, 30)):
        _send(uid, "t.outage")
        _send(uid, "t.news")
    held = deferred_pushes(uid)
    assert len(held) == 2 and all(r.inbox_item_id for r in held)
    with conf(False), _at(at(2026, 6, 2, 8, 1)):
        counts = deferred.release_due()
    types = sorted(m["message"]["data"]["notification_type"] for m in outbox)
    assert counts["digests"] == 0
    assert types == ["t.news", "t.outage"]
    assert not any("inbox_id" in m["message"]["data"] for m in outbox)


def deferred_pushes(uid):
    from stapel_notifications.models import DeferredDelivery

    return list(DeferredDelivery.objects.filter(user_id=uid, channel="push"))
