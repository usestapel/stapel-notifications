"""Compatibility gate: ``"quiet_hours"`` as 0.36 hosts wrote it means the same.

Before the per-type modes the key had two meanings: ``False`` ignores the
window, ``True`` or no key holds. Each declaration below is written the 0.36
way and driven through one evening, one night and the release after it; the
transcript (outcomes, pushes, journal, held rows, inbox, release counts) in
``tests/golden/quiet_hours_0_36.json`` was recorded once on ``v0.36.1``.

What this cannot see: a non-empty string, the one kind of value that changed
(``tests/test_quiet_hours_modes.py``).

Recording: ``STAPEL_NOTIFICATIONS_GOLDEN_RECORD=1`` on 0.36.1 only.
"""
import datetime as dt
import json
import os
import re
import uuid
from pathlib import Path
from unittest import mock

import pytest
from django.test import override_settings

from stapel_notifications import deferred
from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import (
    DeferredDelivery,
    DevicePushToken,
    InboxItem,
    NotificationLog,
    QuietHours,
)
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

GOLDEN = Path(__file__).resolve().parent / "golden" / "quiet_hours_0_36.json"
RECORD = os.environ.get("STAPEL_NOTIFICATIONS_GOLDEN_RECORD") == "1"
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

_BASE = {"channels": ["push", "sms"], "group": "system"}
TYPES = {
    "t.absent": {**_BASE},
    "t.true": {**_BASE, "quiet_hours": True},
    "t.none": {**_BASE, "quiet_hours": None},
    # Never documented, held all the same (``checks.W018`` names them).
    "t.zero": {**_BASE, "quiet_hours": 0},
    "t.empty": {**_BASE, "quiet_hours": ""},
    "t.one": {**_BASE, "quiet_hours": 1},
    "t.false": {**_BASE, "quiet_hours": False},
    "t.true.inbox": {**_BASE, "quiet_hours": True, "inbox": True},
    "t.false.inbox": {**_BASE, "quiet_hours": False, "inbox": True},
    "t.false.critical": {**_BASE, "quiet_hours": False, "priority": "critical"},
    "t.critical": {**_BASE, "priority": "critical"},
    "t.security": {**_BASE, "security": True},
}
#: Built-in declarations, taken as they are.
BUILT_IN = ("new_message", "notifications.digest")
DAY = dt.datetime(2026, 6, 1, 21, 59, tzinfo=dt.timezone.utc)
NIGHT = dt.datetime(2026, 6, 1, 22, 0, tzinfo=dt.timezone.utc)
MORNING = dt.datetime(2026, 6, 2, 8, 0, tzinfo=dt.timezone.utc)


def _normalise(value):
    seen: dict = {}
    text = json.dumps(value, ensure_ascii=False, default=str)
    return json.loads(
        _UUID.sub(lambda m: seen.setdefault(m.group(0).lower(), f"<uuid-{len(seen)}>"), text))


def _drive(ntype) -> dict:
    uid = str(uuid.uuid4())
    push_channel.mock_outbox.clear()
    for platform in ("android", "ios", "web"):
        DevicePushToken.objects.create(user_id=uid, token=f"{uid}-{platform}", platform=platform)
    QuietHours.objects.create(
        user_id=uid, enabled=True, start=dt.time(22), end=dt.time(8), timezone="UTC")
    story: dict = {}

    def step(name, moment, act):
        with mock.patch("django.utils.timezone.now", return_value=moment):
            story[name] = act()

    def send(event_id):
        result = process_notification(
            ntype, uid, {"sender_name": "Ann", "count": 2}, phone="+15005550006",
            event_id=event_id)
        return {c: [o.status, o.reason] for c, o in result.channels.items()}

    step("evening", DAY, lambda: send("e-day"))
    step("night", NIGHT, lambda: send("e-night"))
    step("night_again", NIGHT, lambda: send("e-night"))
    story["held"] = [
        [r.channel, r.priority, r.release_at.isoformat(), sorted(r.request)]
        for r in DeferredDelivery.objects.filter(user_id=uid).order_by("channel", "release_at")
    ]
    step("release", MORNING, deferred.release_due)
    # A device's key is a sequence: by platform instead.
    story["pushes"] = [[e["platform"], e["message"]] for e in push_channel.mock_outbox]
    story["journal"] = sorted(
        ([r.channel, r.status, r.reason, r.title, r.body, r.device_count, r.created_at.isoformat(),
          dict(sorted(r.data.items()))]
         for r in NotificationLog.objects.filter(user_id=uid)),
        key=lambda row: json.dumps(row),
    )
    story["inbox"] = InboxItem.objects.filter(user_id=uid).count()
    push_channel.mock_outbox.clear()
    return _normalise(story)


@pytest.mark.parametrize("undelivered", [False, True], ids=["feed_sent_only", "feed_undelivered"])
def test_a_0_36_declaration_is_delivered_as_on_0_36(undelivered):
    got = {}
    with override_settings(STAPEL_NOTIFICATIONS={
        "PUSH_PROVIDER": "mock", "SMS_PROVIDER": "mock", "NOTIFICATIONS_INBOX": True,
        "QUIET_HOURS_RELEASE_SPREAD": 0, "FEED_INCLUDE_UNDELIVERED": undelivered,
        "TYPES": TYPES,
    }):
        for ntype in (*TYPES, *BUILT_IN):
            got[ntype] = _drive(ntype)
    key = "feed_undelivered" if undelivered else "feed_sent_only"
    recorded = json.loads(GOLDEN.read_text(encoding="utf-8")) if GOLDEN.exists() else {}
    if RECORD:
        GOLDEN.write_text(json.dumps({**recorded, key: got}, indent=1, ensure_ascii=False,
                                     sort_keys=True) + "\n", encoding="utf-8")
        pytest.skip(f"recorded {GOLDEN}")
    assert got == recorded[key]
    # The transcript covers both meanings, in and out of the window.
    assert got["t.absent"]["night"]["push"] == ["deferred", "quiet_hours"]
    assert got["t.false"]["night"]["push"] == ["sent", ""]
    assert got["t.absent"]["evening"]["push"] == got["t.false"]["evening"]["push"] == ["sent", ""]
