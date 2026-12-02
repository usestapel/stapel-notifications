"""``GET/PATCH preferences/`` and the inbox endpoints, beyond the wire contract."""
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APIClient

from stapel_notifications.models import CategoryPreference, InboxItem, QuietHours

pytestmark = pytest.mark.django_db

V1 = ""
CONF = {
    "CATEGORIES": {
        "news": {"title_key": "cat.news", "default_channels": ["push"]},
        "account": {"title_key": "cat.account", "mandatory": True},
    },
    "TYPES": {
        "t.news": {"channels": ["push", "email"], "group": "system", "category": "news"},
        "t.account": {"channels": ["push"], "group": "system", "category": "account"},
    },
}


@pytest.fixture
def person():
    return get_user_model().objects.create_user(
        username=f"p{uuid.uuid4().hex[:8]}", email=f"{uuid.uuid4().hex[:8]}@example.com",
        password="x-password-123",
    )


@pytest.fixture
def api(person):
    client = APIClient()
    client.force_authenticate(user=person)
    return client


def patch(api, body):
    with override_settings(STAPEL_NOTIFICATIONS=CONF):
        return api.patch(f"{V1}/preferences/", body, format="json")


def get(api, query=""):
    with override_settings(STAPEL_NOTIFICATIONS=CONF):
        return api.get(f"{V1}/preferences/{query}")


def switches(body, category):
    item = next(c for c in body["categories"] if c["category"] == category)
    return {s["channel"]: (s["enabled"], s["default"]) for s in item["channels"]}


def test_defaults_are_the_servers(api):
    body = get(api).json()
    assert switches(body, "news") == {"push": (True, True), "email": (False, False)}
    assert switches(body, "account") == {"push": (True, True)}
    assert body["quiet_hours"] == {"enabled": False, "start": "22:00", "end": "08:00", "timezone": None}


def test_a_switch_is_saved_and_survives_a_new_session(api, person):
    assert patch(api, {"switches": [{"category": "news", "channel": "push", "enabled": False}]}).status_code == 200
    other_device = APIClient()
    other_device.force_authenticate(user=person)
    assert switches(get(other_device).json(), "news")["push"] == (False, True)


def test_scope_override_and_reset(api, person):
    patch(api, {"switches": [{"category": "news", "channel": "push", "enabled": False}]})
    patch(api, {"scope_key": "ws:1",
                "switches": [{"category": "news", "channel": "push", "enabled": True}]})
    assert switches(get(api, "?scope_key=ws:1").json(), "news")["push"][0] is True
    assert switches(get(api).json(), "news")["push"][0] is False
    patch(api, {"scope_key": "ws:1",
                "switches": [{"category": "news", "channel": "push", "enabled": None}]})
    assert switches(get(api, "?scope_key=ws:1").json(), "news")["push"][0] is False
    assert CategoryPreference.objects.filter(user_id=person.id).count() == 1


@pytest.mark.parametrize("body,code", [
    ({"switches": [{"category": "nope", "channel": "push", "enabled": False}]},
     "error.400.unknown_notification_category"),
    ({"switches": [{"category": "account", "channel": "push", "enabled": False}]},
     "error.400.notification_category_mandatory"),
    ({"switches": [{"category": "news", "channel": "sms", "enabled": False}]},
     "error.400.unknown_category_channel"),
    ({"quiet_hours": {"enabled": True, "start": "25:00", "end": "08:00"}},
     "error.400.invalid_quiet_hours"),
    ({"quiet_hours": {"enabled": True, "start": "22:00", "end": "08:00", "timezone": "Mars/Base"}},
     "error.400.invalid_timezone"),
])
def test_invalid_changes_are_refused_whole(api, person, body, code):
    body = {**body, "switches": [{"category": "news", "channel": "push", "enabled": False},
                                 *body.get("switches", [])]}
    answer = patch(api, body)
    assert answer.status_code == 400 and code in answer.content.decode()
    assert not CategoryPreference.objects.filter(user_id=person.id).exists()


def test_quiet_hours_round_trip(api, person):
    answer = patch(api, {"quiet_hours": {"enabled": True, "start": "23:00", "end": "07:30",
                                         "timezone": "Europe/Berlin"}})
    assert answer.json()["quiet_hours"] == {"enabled": True, "start": "23:00", "end": "07:30",
                                            "timezone": "Europe/Berlin"}
    assert QuietHours.objects.get(user_id=person.id).enabled


def test_inbox_is_scoped_to_its_owner_and_filters(api, person):
    InboxItem.objects.create(user_id=person.id, notification_type="t.news", category="news",
                             idempotency_key="k1", scope_key="ws:1")
    InboxItem.objects.create(user_id=person.id, notification_type="t.account", category="account",
                             idempotency_key="k2")
    stranger = InboxItem.objects.create(user_id=uuid.uuid4(), notification_type="t.news",
                                        idempotency_key="k3")
    assert len(api.get(f"{V1}/inbox/").json()["items"]) == 2
    assert len(api.get(f"{V1}/inbox/?category=news").json()["items"]) == 1
    assert len(api.get(f"{V1}/inbox/?scope_key=ws:1").json()["items"]) == 1
    read = api.post(f"{V1}/inbox/read/", {"ids": [str(stranger.id)]}, format="json").json()
    assert read == {"marked": 0, "unread_count": 2}
    assert api.post(f"{V1}/inbox/read/", {}, format="json").status_code == 400
    too_many = api.post(f"{V1}/inbox/read/", {"ids": [str(uuid.uuid4()) for _ in range(501)]},
                        format="json")
    assert too_many.status_code == 400
    assert len(api.get(f"{V1}/inbox/?unread=true").json()["items"]) == 2


def test_preferences_are_an_account_question_not_a_workspace_one():
    """The deliberate permission choice (surface-lint SUR002 points at the
    workspace-mandate classes): a person who belongs to no workspace still
    owns their notification switches and quiet hours, so the gate is "a real
    account", not "a member of some workspace". A guest session has nothing
    durable to keep them on."""
    from stapel_core.django.api.permissions import IsNotAnonymousUser

    from stapel_notifications.views import PreferencesView

    assert PreferencesView.permission_classes == [IsNotAnonymousUser]
