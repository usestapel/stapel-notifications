"""Compatibility gate: with the 0.36 switches off, the feed answers as on 0.35.2.

``FEED_INCLUDE_UNDELIVERED`` and ``QUIET_HOURS_RELEASE = "summary"`` are off
by default. A host that sets neither must not be able to tell 0.36 from
0.35.2 on the surfaces they touch: ``GET feed/``, ``POST feed/read/``, the
push payloads (badge, ids), the delivery journal and the quiet-hours release.
One scenario covers a sent push, a muted push, pushes held by quiet hours and
their release, read state; the transcript in
``tests/golden/feed_default_off/transcript.json`` was recorded once on
``v0.35.2`` (``origin/main`` at 836f2fe).

What this cannot see: other configurations than the defaults plus the
categories and quiet hours this scenario declares.

Recording: ``STAPEL_NOTIFICATIONS_GOLDEN_RECORD=1`` on 0.35.2 only.
"""
import datetime as dt
import json
import os
import re
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings

from stapel_notifications import deferred
from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import (
    CategoryPreference,
    DevicePushToken,
    NotificationLog,
    QuietHours,
)
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

GOLDEN = Path(__file__).resolve().parent / "golden" / "feed_default_off" / "transcript.json"
RECORD = os.environ.get("STAPEL_NOTIFICATIONS_GOLDEN_RECORD") == "1"

BERLIN = ZoneInfo("Europe/Berlin")
CONF = {
    "CATEGORIES": {
        "outages": {"title_key": "cat.outages", "default_channels": ["push"]},
        "news": {"title_key": "cat.news", "default_channels": ["push"]},
    },
    "TYPES": {
        "t.outage": {"channels": ["push"], "group": "system", "category": "outages"},
        "t.news": {"channels": ["push"], "group": "system", "category": "news",
                   "inbox": False},
    },
    "PUSH_PROVIDER": "mock",
    "QUIET_HOURS_RELEASE_SPREAD": 0,
    "INBOX_URL": "/notifications",
    "TEXT": {
        "notification.t.outage.push_title": "Outage",
        "notification.t.outage.push_body": "Water is off on {street}",
        "notification.t.news.push_title": "News",
        "notification.t.news.push_body": "{headline}",
    },
}
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
#: The inbox digest's event id hashes the (random) ids of the rows it covers.
_ROW_SET = re.compile(r"digest:[0-9a-f]{32}")


def _at(moment):
    return mock.patch("django.utils.timezone.now", return_value=moment)


def _normalise(value):
    """UUIDs (and row-set hashes) by order of first appearance; everything
    else verbatim."""
    seen: dict = {}
    text = json.dumps(value, sort_keys=False, ensure_ascii=False, default=str)
    text = _UUID.sub(lambda m: seen.setdefault(m.group(0).lower(), f"<uuid-{len(seen)}>"), text)
    text = _ROW_SET.sub(lambda m: seen.setdefault(m.group(0), f"<digest-{len(seen)}>"), text)
    return json.loads(text)


def _body(response) -> str:
    """The response bytes, with rows that tie on ``created_at`` put in a
    fixed order (the page breaks such ties by the random row id) and keys
    sorted (PostgreSQL's jsonb returns ``data`` keys in its own order; the
    CI ``postgres`` job runs this too).

    The re-dump is checked against the raw bytes first, so the transcript is
    the wire byte for byte apart from that order.
    """
    raw = response.content.decode()
    parsed = json.loads(raw)
    assert json.dumps(parsed, ensure_ascii=False, separators=(",", ":")) == raw
    if isinstance(parsed.get("items"), list):
        parsed["items"].sort(key=lambda i: (i["notification_type"], i["title"], i["body"]))
        parsed["items"].sort(key=lambda i: i["created_at"], reverse=True)
    return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _journal(uid):
    rows = NotificationLog.objects.filter(user_id=uid).order_by(
        "created_at", "notification_type", "status", "reason", "title", "body",
    )
    return [
        {
            "id": str(r.id),
            "notification_type": r.notification_type,
            "channel": r.channel,
            "status": r.status,
            "reason": r.reason,
            "title": r.title,
            "body": r.body,
            "data": dict(sorted(r.data.items())),
            "device_count": r.device_count,
            "read": r.read_at is not None,
        }
        for r in rows
    ]


def _send(uid, notification_type, event_id, **variables):
    process_notification(notification_type, str(uid),
                         {"street": "Pine", "headline": "Hello", **variables},
                         event_id=event_id)


def test_default_off_feed_is_byte_identical_to_0_35(authed_client, user):
    uid = user.id
    push_channel.mock_outbox.clear()
    DevicePushToken.objects.create(user_id=uid, token="tok-golden", platform="android")
    transcript = {}
    with override_settings(STAPEL_NOTIFICATIONS=CONF):
        with _at(dt.datetime(2026, 6, 1, 12, 0, tzinfo=BERLIN)):
            _send(uid, "t.outage", "evt-sent", street="Elm")
            CategoryPreference.objects.create(user_id=uid, category="news",
                                              channel="push", enabled=False)
            _send(uid, "t.news", "evt-muted")
            _send(uid, "t.news", "evt-muted")
        QuietHours.objects.create(user_id=uid, enabled=True, start=dt.time(22),
                                  end=dt.time(8), timezone="Europe/Berlin")
        CategoryPreference.objects.filter(user_id=uid).delete()
        with _at(dt.datetime(2026, 6, 1, 23, 30, tzinfo=BERLIN)):
            _send(uid, "t.outage", "evt-held-1", street="Oak")
            _send(uid, "t.outage", "evt-held-2", street="Ash")
            _send(uid, "t.news", "evt-held-3")
            _send(uid, "t.news", "evt-held-3")
            transcript["night_feed"] = _body(authed_client.get("/feed/"))
        with _at(dt.datetime(2026, 6, 2, 8, 1, tzinfo=BERLIN)):
            transcript["release"] = deferred.release_due()
            transcript["release_again"] = deferred.release_due()
            morning = authed_client.get("/feed/")
            transcript["morning_feed"] = _body(morning)
            outage = next(i["id"] for i in morning.json()["items"]
                          if i["notification_type"] == "t.outage")
            transcript["read"] = _body(authed_client.post(
                "/feed/read/", {"ids": [outage]}, format="json"))
            transcript["read_all"] = _body(authed_client.post(
                "/feed/read/", {"all": True}, format="json"))
            transcript["final_feed"] = _body(authed_client.get("/feed/"))
        transcript["pushes"] = [m["message"] for m in push_channel.mock_outbox]
        transcript["journal"] = _journal(uid)
    push_channel.mock_outbox.clear()
    got = _normalise(transcript)

    if RECORD:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(got, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        pytest.skip(f"recorded {GOLDEN}")
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert got == want
