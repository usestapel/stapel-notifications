"""One event id may notify one person with several types.

The quiet-hours hold, the inbox row and the delivery claim are per type.
Rows written under the typeless keys of 0.36.0 are still recognised.
"""
# ruff: noqa: F811  (imported fixtures are named again as test parameters)
import datetime as dt
import uuid
from types import SimpleNamespace

import pytest

from stapel_notifications import deferred
from stapel_notifications.actions import handle_user_merged
from stapel_notifications.inbox import idempotency_key
from stapel_notifications.models import (
    DeferredDelivery,
    InboxItem,
    NotificationDelivery,
    NotificationLog,
    UserNotificationSettings,
)
from stapel_notifications.services import process_notification

from .test_categories_inbox import (  # noqa: F401  (fixtures)
    _at,
    conf,
    device,
    night,
    outbox,
    send,
    uid,
)
from .test_letter_catalogues import capture  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db

EVENT = "evt-shared"
EACH = {"QUIET_HOURS_RELEASE": "each"}


def pushed(outbox):
    return sorted(m["message"]["data"]["notification_type"] for m in outbox)


def held(user_id, channel="push"):
    return sorted(
        DeferredDelivery.objects.filter(user_id=user_id, channel=channel)
        .values_list("notification_type", flat=True)
    )


def inboxed(user_id):
    return sorted(
        InboxItem.objects.filter(user_id=user_id)
        .values_list("notification_type", flat=True)
    )


def release(night):
    with _at(night + dt.timedelta(hours=10)):
        deferred.release_due()


def to_old_keys():
    """Rewrite the stored keys into the 0.36.0 format."""
    DeferredDelivery.objects.update(key=f"event:{EVENT}")
    InboxItem.objects.update(idempotency_key=f"event:{EVENT}")


# ── a direct producer reusing one event id for two types ──────────────────


def test_two_types_of_one_event_are_both_held_and_both_released(uid, device, outbox, night):
    with conf(**EACH), _at(night):
        send(uid, "t.outage", event_id=EVENT)
        send(uid, "t.news", event_id=EVENT)
    assert held(uid) == ["t.news", "t.outage"]
    with conf(**EACH):
        release(night)
    assert pushed(outbox) == ["t.news", "t.outage"]


def test_two_types_of_one_event_get_two_inbox_items(uid, device):
    with conf():
        first = send(uid, "t.outage", event_id=EVENT)
        second = send(uid, "t.news", event_id=EVENT)
        again = send(uid, "t.news", event_id=EVENT)
    assert inboxed(uid) == ["t.news", "t.outage"]
    assert first.inbox_item_id != second.inbox_item_id == again.inbox_item_id


def _contact_notice(user_id, notification_type):
    process_notification(
        notification_type, str(user_id), {"kind": "phone"},
        email="reader@example.com", event_id=EVENT,
    )


def test_two_types_sharing_a_template_are_both_mailed(uid, capture):
    for notification_type in ("auth_change_rejected", "auth_contact_released"):
        _contact_notice(uid, notification_type)
        _contact_notice(uid, notification_type)  # a redelivery
    assert [m["subject"] for m in capture.email] == [
        "Contact change not applied", "Contact removed from your account",
    ]


def test_two_types_of_raw_content_are_both_mailed(uid, capture):
    with conf(RAW_CONTENT="html", EMAIL_PROVIDER=f"{capture.__module__}.CaptureEmail"):
        for notification_type in ("t.a", "t.b"):
            process_notification(
                notification_type, str(uid), {}, email="reader@example.com",
                content_html=f"<p>{notification_type}</p>", event_id=EVENT,
            )
    assert len(capture.email) == 2


# ── rows written by 0.36.0 ────────────────────────────────────────────────


def test_held_before_the_upgrade_released_after_exactly_once(uid, device, outbox, night):
    with conf(**EACH), _at(night):
        send(uid, "t.outage", event_id=EVENT)
        to_old_keys()
        send(uid, "t.outage", event_id=EVENT)  # redelivered after the upgrade
        assert held(uid) == ["t.outage"] == held(uid, "sms")
        assert inboxed(uid) == ["t.outage"]
        send(uid, "t.news", event_id=EVENT)    # another type is not swallowed
    assert held(uid) == ["t.news", "t.outage"]
    assert inboxed(uid) == ["t.news", "t.outage"]
    with conf(**EACH):
        release(night)
        release(night)
    assert pushed(outbox) == ["t.news", "t.outage"]
    assert not DeferredDelivery.objects.exists()


def test_an_old_inbox_item_is_not_duplicated(uid, device):
    with conf():
        first = send(uid, "t.outage", event_id=EVENT)
        to_old_keys()
        again = send(uid, "t.outage", event_id=EVENT)
    assert again.inbox_item_id == first.inbox_item_id
    assert inboxed(uid) == ["t.outage"]


def _claim_as_0360():
    NotificationDelivery.objects.filter(channel="email").update(
        template_version="notifications/email/auth_contact_notice.html",
    )


def test_a_mail_sent_before_the_upgrade_is_not_sent_again(uid, capture):
    _contact_notice(uid, "auth_change_rejected")
    _claim_as_0360()
    _contact_notice(uid, "auth_change_rejected")
    assert len(capture.email) == 1
    _contact_notice(uid, "auth_contact_released")
    assert len(capture.email) == 2


def test_an_old_claim_the_journal_cannot_attribute_does_not_suppress(uid, capture):
    _contact_notice(uid, "auth_change_rejected")
    _claim_as_0360()
    NotificationLog.objects.all().delete()
    _contact_notice(uid, "auth_change_rejected")
    assert len(capture.email) == 2


# ── account merge across both formats ─────────────────────────────────────


def merge(guest, survivor):
    handle_user_merged(SimpleNamespace(event_id="m1", payload={
        "from_user_id": str(guest), "into_user_id": str(survivor)}))


def _inbox_row(user_id, notification_type, key, event_id=EVENT):
    InboxItem.objects.create(user_id=user_id, notification_type=notification_type,
                             idempotency_key=key, event_id=event_id)


def _held_row(user_id, notification_type, key, event_id=EVENT):
    DeferredDelivery.objects.create(
        user_id=user_id, notification_type=notification_type, channel="push",
        key=key, request={"event_id": event_id},
        release_at=dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc),
    )


OLD = f"event:{EVENT}"


@pytest.mark.parametrize("make, listed", [(_inbox_row, inboxed), (_held_row, held)])
@pytest.mark.parametrize("survivor_rows, guest_rows, expected", [
    # one notification in two formats is one
    ([("t.a", OLD)], [("t.a", idempotency_key("t.a", None, EVENT))], ["t.a"]),
    ([("t.a", idempotency_key("t.a", None, EVENT))], [("t.a", OLD)], ["t.a"]),
    # two types behind one old key are two
    ([("t.a", OLD)], [("t.b", OLD)], ["t.a", "t.b"]),
    # both formats on the guest
    ([], [("t.a", OLD), ("t.a", idempotency_key("t.a", None, EVENT))], ["t.a"]),
])
def test_merge_with_mixed_key_formats(make, listed, survivor_rows, guest_rows, expected):
    survivor, guest = uuid.uuid4(), uuid.uuid4()
    for row in survivor_rows:
        make(survivor, *row)
    for row in guest_rows:
        make(guest, *row)
    merge(guest, survivor)
    assert listed(survivor) == expected
    assert listed(guest) == []


# ── an event id that looks like a type and an id ──────────────────────────


def test_an_old_key_is_never_read_as_a_typed_one(uid, device, outbox, night):
    """Stored by 0.36.0: type t.outage, id "t.news:1". Then t.news, id "1"."""
    with conf(**EACH), _at(night):
        send(uid, "t.outage", event_id="t.news:1")
        DeferredDelivery.objects.update(key="event:t.news:1")
        InboxItem.objects.update(idempotency_key="event:t.news:1")
        send(uid, "t.news", event_id="1")
    assert inboxed(uid) == ["t.news", "t.outage"]
    with conf(**EACH):
        release(night)
    assert pushed(outbox) == ["t.news", "t.outage"]


def test_a_typed_key_is_never_read_as_an_old_one(uid, device, outbox, night):
    """One type, ids "1" and "t.news:1", no rows from before."""
    with conf(**EACH), _at(night):
        send(uid, "t.news", event_id="1")
        send(uid, "t.news", event_id="t.news:1")
    assert inboxed(uid) == ["t.news", "t.news"]
    with conf(**EACH):
        release(night)
    assert pushed(outbox) == ["t.news", "t.news"]


@pytest.mark.parametrize("make, listed", [(_inbox_row, inboxed), (_held_row, held)])
def test_merge_of_an_old_and_a_typed_row_that_look_alike(make, listed):
    survivor, guest = uuid.uuid4(), uuid.uuid4()
    make(survivor, "t.a", "event:t.b:1", "t.b:1")
    make(guest, "t.b", idempotency_key("t.b", None, "1"), "1")
    merge(guest, survivor)
    assert listed(survivor) == ["t.a", "t.b"]


def test_a_raw_push_sent_before_the_upgrade_gets_no_second_feed_item(uid, device, outbox):
    def raw():
        process_notification("t.raw", str(uid), {}, content_text="Hello", event_id=EVENT)

    with conf(RAW_CONTENT="text", FEED_INCLUDE_UNDELIVERED=True):
        raw()
        NotificationDelivery.objects.filter(channel="push").update(template_version="raw")
        UserNotificationSettings.objects.create(user_id=uid, push_system=False)
        raw()
    rows = NotificationLog.objects.filter(user_id=uid, channel="push")
    assert len(outbox) == 1
    # A feed item carries its copy in ``data``; a plain skip row carries none.
    assert sorted((row.status, bool(row.data)) for row in rows) == [
        ("sent", True), ("skipped", False),
    ]
