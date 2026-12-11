"""``NOTIFICATIONS_PREFERENCES`` off removes the screen, not the decisions.

Category switches and quiet hours saved while the screen existed keep
deciding delivery: turning the routes off must not re-enable a category a
person switched off, or wake them at night.
"""
import datetime as dt
import uuid

import pytest
from django.test import override_settings

from stapel_notifications import outcomes
from stapel_notifications.models import CategoryPreference, DevicePushToken, QuietHours
from stapel_notifications.services import process_notification

from .test_categories_inbox import BASE

pytestmark = pytest.mark.django_db


@pytest.fixture
def uid():
    uid = uuid.uuid4()
    DevicePushToken.objects.create(user_id=uid, token=f"tok-{uid}", platform="android")
    return uid


@pytest.mark.parametrize("screen", [False, True])
def test_a_stored_category_switch_still_mutes(uid, screen):
    CategoryPreference.objects.create(user_id=uid, category="news", channel="push", enabled=False)
    with override_settings(STAPEL_NOTIFICATIONS={**BASE, "NOTIFICATIONS_PREFERENCES": screen}):
        result = process_notification("t.news", str(uid), {"headline": "Hi"})
    assert result.channels["push"] == outcomes.ChannelOutcome(outcomes.SKIPPED, outcomes.CATEGORY_MUTED)


@pytest.mark.parametrize("screen", [False, True])
def test_stored_quiet_hours_still_hold_the_push(uid, screen):
    now = dt.datetime.now(dt.timezone.utc)
    QuietHours.objects.create(
        user_id=uid, enabled=True, timezone="UTC",
        start=(now - dt.timedelta(hours=1)).time().replace(second=0, microsecond=0),
        end=(now + dt.timedelta(hours=2)).time().replace(second=0, microsecond=0),
    )
    with override_settings(STAPEL_NOTIFICATIONS={**BASE, "NOTIFICATIONS_PREFERENCES": screen}):
        result = process_notification("t.news", str(uid), {"headline": "Hi"})
    assert result.channels["push"] == outcomes.ChannelOutcome(outcomes.DEFERRED, outcomes.QUIET_HOURS)
