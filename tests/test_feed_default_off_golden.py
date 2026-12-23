"""Compatibility gate: with the 0.36 switches off, the feed answers as on 0.35.2.

``FEED_INCLUDE_UNDELIVERED`` and ``QUIET_HOURS_RELEASE = "summary"`` are off
by default. A host that sets neither must not be able to tell 0.36 from
0.35.2 on the surfaces they touch: ``GET feed/``, ``POST feed/read/``, the
push payloads (badge, ids), the delivery journal and the quiet-hours release.
One scenario covers a sent push, a muted push, pushes held by quiet hours and
their release, read state. It runs under four configurations — the shipped
default (inbox off), the inbox on with the "digest" release, "each", and an
unknown release mode — and each transcript in
``tests/golden/feed_default_off/<config>.json`` was recorded once on
``v0.35.2`` (``origin/main`` at 836f2fe).

The journal projection is every column but two: ``id`` is replaced by a
placeholder by order of first appearance (random per run), and a device's
primary key inside ``device_outcomes`` likewise (a sequence PostgreSQL does
not roll back between tests).

What this cannot see: configurations other than these four, and the socket
frames (``tests/test_feed_signal.py`` pins those).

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

GOLDEN = Path(__file__).resolve().parent / "golden" / "feed_default_off"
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
    # The suite opens the inbox and the preferences; the shipped product
    # default for the inbox is off.
    "NOTIFICATIONS_INBOX": False,
    "INBOX_URL": "/notifications",
    "TEXT": {
        "notification.t.outage.push_title": "Outage",
        "notification.t.outage.push_body": "Water is off on {street}",
        "notification.t.news.push_title": "News",
        "notification.t.news.push_body": "{headline}",
    },
}
#: Configuration name -> overrides of CONF.
CONFIGS = {
    "shipped_default": {},
    "inbox_digest": {"NOTIFICATIONS_INBOX": True},
    "each": {"NOTIFICATIONS_INBOX": True, "QUIET_HOURS_RELEASE": "each"},
    "unknown_mode": {"NOTIFICATIONS_INBOX": True, "QUIET_HOURS_RELEASE": "Each"},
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
            "user_id": str(r.user_id),
            "notification_type": r.notification_type,
            "channel": r.channel,
            "status": r.status,
            "reason": r.reason,
            "language": r.language,
            "recipient": r.recipient,
            "title": r.title,
            "body": r.body,
            "data": dict(sorted(r.data.items())),
            "error_message": r.error_message,
            "device_count": r.device_count,
            "device_outcomes": [
                {**o, "device": "<device>"} if "device" in o else o
                for o in (r.device_outcomes or [])
            ] if r.device_outcomes is not None else None,
            "library_facts": r.library_facts,
            "created_at": r.created_at.isoformat(),
            "read_at": r.read_at.isoformat() if r.read_at else None,
        }
        for r in rows
    ]


#: Caller variables named like the library's internal journal keys
#: (``telemetry.INTERNAL_KEYS``): 0.35.2 dropped them as undeclared, and the
#: recorded transcripts hold no such key.
PRODUCER_INTERNAL_NAMES = {"sent_at_epoch": 4102444800, "digest_event_id": "digest:x"}


def _send(uid, notification_type, event_id, **variables):
    process_notification(notification_type, str(uid),
                         {"street": "Pine", "headline": "Hello", **variables},
                         event_id=event_id)


@pytest.mark.parametrize("config", list(CONFIGS))
def test_default_off_feed_is_byte_identical_to_0_35(authed_client, user, config):
    uid = user.id
    conf = {**CONF, **CONFIGS[config]}
    push_channel.mock_outbox.clear()
    DevicePushToken.objects.create(user_id=uid, token="tok-golden", platform="android")
    transcript = {}
    with override_settings(STAPEL_NOTIFICATIONS=conf):
        with _at(dt.datetime(2026, 6, 1, 12, 0, tzinfo=BERLIN)):
            _send(uid, "t.outage", "evt-sent", street="Elm", **PRODUCER_INTERNAL_NAMES)
            CategoryPreference.objects.create(user_id=uid, category="news",
                                              channel="push", enabled=False)
            _send(uid, "t.news", "evt-muted")
            _send(uid, "t.news", "evt-muted")
        QuietHours.objects.create(user_id=uid, enabled=True, start=dt.time(22),
                                  end=dt.time(8), timezone="Europe/Berlin")
        CategoryPreference.objects.filter(user_id=uid).delete()
        with _at(dt.datetime(2026, 6, 1, 23, 30, tzinfo=BERLIN)):
            _send(uid, "t.outage", "evt-held-1", street="Oak", **PRODUCER_INTERNAL_NAMES)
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
                          if i["body"] == "Water is off on Elm")
            transcript["read"] = _body(authed_client.post(
                "/feed/read/", {"ids": [outage]}, format="json"))
            transcript["read_all"] = _body(authed_client.post(
                "/feed/read/", {"all": True}, format="json"))
            transcript["final_feed"] = _body(authed_client.get("/feed/"))
        transcript["pushes"] = [m["message"] for m in push_channel.mock_outbox]
        transcript["journal"] = _journal(uid)
    push_channel.mock_outbox.clear()
    got = _normalise(transcript)

    golden = GOLDEN / f"{config}.json"
    if RECORD:
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(json.dumps(got, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        pytest.skip(f"recorded {golden}")
    want = json.loads(golden.read_text(encoding="utf-8"))
    assert got == want
