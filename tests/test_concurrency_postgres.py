"""Real concurrency on PostgreSQL: the races the inbox and quiet hours opened.

Marker ``postgres``, deselected by default; run with
``STAPEL_NOTIFICATIONS_TEST_DATABASE=postgres`` and the libpq ``PG*``
variables (CI job ``postgres``)::

    pytest tests/test_concurrency_postgres.py -m postgres
"""
import datetime as dt
import threading
import uuid

import pytest
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from stapel_notifications import deferred, inbox
from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import (
    DeferredDelivery,
    DevicePushToken,
    InboxItem,
    NotificationLog,
)
from stapel_notifications.services import process_notification

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

ROUNDS = 8
CONF = {
    "CATEGORIES": {"outages": {"title_key": "cat.outages", "default_channels": ["push", "sms"]}},
    "TYPES": {"t.outage": {"channels": ["push", "sms"], "group": "system", "category": "outages"}},
    "PUSH_PROVIDER": "mock",
    "SMS_PROVIDER": "mock",
    "QUIET_HOURS_RELEASE": "each",
    "QUIET_HOURS_RELEASE_SPREAD": 0,
}


@pytest.fixture(autouse=True)
def _on_postgres():
    if connection.vendor != "postgresql":
        pytest.fail("run with STAPEL_NOTIFICATIONS_TEST_DATABASE=postgres (marker 'postgres')")


@pytest.fixture(autouse=True)
def _settings():
    push_channel.mock_outbox.clear()
    with override_settings(STAPEL_NOTIFICATIONS=CONF):
        yield
    push_channel.mock_outbox.clear()


def _race(*jobs):
    """Run ``jobs`` at once; return ``[(result, exception), ...]`` in order."""
    barrier = threading.Barrier(len(jobs))
    out = [None] * len(jobs)

    def run(i, job):
        try:
            barrier.wait()
            out[i] = (job(), None)
        except Exception as exc:  # noqa: BLE001
            out[i] = (None, exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i, j)) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


def _hold(user_id, channel):
    return DeferredDelivery.objects.create(
        user_id=user_id,
        notification_type="t.outage",
        channel=channel,
        key=f"event:{uuid.uuid4()}",
        release_at=timezone.now() - dt.timedelta(minutes=1),
        request={"variables": {}, "phone": "+15550001111", "event_id": str(uuid.uuid4())},
    )


def test_two_releasers_send_each_held_delivery_exactly_once():
    users = [uuid.uuid4() for _ in range(ROUNDS)]
    for user_id in users:
        DevicePushToken.objects.create(user_id=user_id, token=f"tok-{user_id}", platform="ios")
        _hold(user_id, "push")
        _hold(user_id, "sms")

    results = _race(deferred.release_due, deferred.release_due, deferred.release_due)

    assert [exc for _, exc in results] == [None, None, None]
    counts = [res for res, _ in results]
    assert sum(c["released"] for c in counts) == 2 * ROUNDS
    assert sum(c["failed"] for c in counts) == 0
    assert DeferredDelivery.objects.count() == 0
    for user_id in users:
        sent = NotificationLog.objects.filter(user_id=user_id, status="sent")
        assert sent.filter(channel="push").count() == 1
        assert sent.filter(channel="sms").count() == 1
    assert len(push_channel.mock_outbox) == ROUNDS


def test_racing_releasers_send_one_summary_per_window_and_no_single_push():
    """``QUIET_HOURS_RELEASE = "summary"``: three held pushes per recipient,
    three releasers at once. Whatever rows each one wins, every recipient gets
    exactly one summary and none of the held pushes on its own."""
    users = [uuid.uuid4() for _ in range(ROUNDS)]
    release_at = timezone.now() - dt.timedelta(minutes=1)
    for user_id in users:
        DevicePushToken.objects.create(user_id=user_id, token=f"tok-{user_id}", platform="ios")
        for _ in range(3):
            row = _hold(user_id, "push")
            DeferredDelivery.objects.filter(pk=row.pk).update(release_at=release_at)

    with override_settings(STAPEL_NOTIFICATIONS={**CONF, "QUIET_HOURS_RELEASE": "summary"}):
        results = _race(deferred.release_due, deferred.release_due, deferred.release_due)

    assert [exc for _, exc in results] == [None, None, None]
    counts = [res for res, _ in results]
    # A releaser that met a summary still in flight hands its rows back; the
    # next run finds them covered.
    with override_settings(STAPEL_NOTIFICATIONS={**CONF, "QUIET_HOURS_RELEASE": "summary"}):
        counts.append(deferred.release_due())
    assert sum(c["digests"] for c in counts) == ROUNDS
    assert sum(c["failed"] for c in counts) == 0
    assert DeferredDelivery.objects.count() == 0
    kinds = [m["message"]["data"]["notification_type"] for m in push_channel.mock_outbox]
    assert kinds == ["notifications.digest"] * ROUNDS
    assert sorted(m["user_id"] for m in push_channel.mock_outbox) == sorted(map(str, users))


def test_concurrent_duplicate_requests_write_one_inbox_item():
    for _ in range(ROUNDS):
        user_id = uuid.uuid4()
        event_id = str(uuid.uuid4())

        def request():
            # One event delivered to four workers at once.
            return process_notification(
                "t.outage", str(user_id), {}, phone="+15550001111",
                event_id=event_id, dedup_key="outage:42",
            )

        results = _race(*[request] * 4)

        assert [exc for _, exc in results] == [None] * 4
        assert InboxItem.objects.filter(user_id=user_id).count() == 1
        assert sum(1 for res, _ in results if res.inbox_created) == 1
        assert len({res.inbox_item_id for res, _ in results}) == 1


def test_unread_counter_under_concurrent_reads_and_a_new_item():
    from stapel_notifications.categories import RequestMeta

    for _ in range(ROUNDS):
        user_id = uuid.uuid4()
        rows = [
            InboxItem.objects.create(user_id=user_id, notification_type="t.outage",
                                     category="outages", idempotency_key=f"k{i}")
            for i in range(6)
        ]
        meta = RequestMeta(category="outages", priority="normal", scope_key="",
                           object_type="", object_id="", inbox=True)

        results = _race(
            lambda: inbox.mark_read(user_id, all_items=True),
            lambda: inbox.mark_read(user_id, ids=[r.id for r in rows[:3]]),
            lambda: inbox.mark_read(user_id, all_items=True, category="outages"),
            lambda: inbox.record(user_id=user_id, notification_type="t.outage", meta=meta,
                                 title="", body="", url="", data={}, key="k-new", event_id=""),
        )

        assert [exc for _, exc in results] == [None] * 4
        marked = sum(res[0] for res, _ in results[:3])
        read_now = InboxItem.objects.filter(user_id=user_id, read_at__isnull=False).count()
        assert marked == read_now  # every row moved to read exactly once
        assert read_now >= 6
        assert inbox.unread_count(user_id) == 7 - read_now
        # Each call's ``unread_count`` is read after its own commit, while the
        # others may not have committed yet: a snapshot between 0 and the 7
        # rows, not the final figure (asserted above).
        for res, _ in results[:3]:
            assert 0 <= res[1] <= 7


def _registrar(user, body):
    from rest_framework.test import APIClient

    def register():
        client = APIClient()
        client.force_authenticate(user=user)
        return client.post("/devices/", body, format="json").status_code

    return register


@pytest.mark.parametrize("body", [
    {"token": "tok-race", "platform": "ios", "device_id": "3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90",
     "permission": "granted", "timezone": "Europe/Berlin"},
    {"platform": "web", "device_id": "3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90",
     "permission": "denied"},
])
def test_concurrent_registrations_of_one_installation_keep_one_row(body):
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.create_user(
        username=f"racer-{uuid.uuid4().hex[:8]}", email="racer@example.com", password="x",
    )
    for _ in range(ROUNDS):
        DevicePushToken.objects.filter(user_id=user.id).delete()  # every round races the insert
        results = _race(*[_registrar(user, body)] * 4)

        assert [exc for _, exc in results] == [None] * 4
        assert [res for res, _ in results] == [201] * 4
        rows = DevicePushToken.objects.filter(user_id=user.id)
        assert rows.count() == 1
        assert rows.get().permission == body["permission"]
