"""Every route axis is reflected in ``GET capabilities/``.

The frontend builds its screens from ``capabilities/``, not from the
configuration. Each ``NOTIFICATIONS_*`` axis has exactly one key; the key is
present whatever the axis says, ``false`` when the block is not mounted, and
is computed from the same gate tuple the URLconf mounts the block with.
"""
import pytest
from django.test import override_settings

from stapel_notifications import urls_v1
from stapel_notifications._capabilities import IS_AXIS, PROVIDER_AXES
from stapel_notifications.conf import DEFAULTS, SURFACE_AXES

#: axis -> (answer key, gate tuple name in urls_v1, block it gates)
REPORTED = {
    "NOTIFICATIONS_PUSH_DEVICES": ("push_devices", "PUSH_DEVICES_FLAGS", "push_devices"),
    "NOTIFICATIONS_FEED": ("feed", "FEED_FLAGS", "feed"),
    "NOTIFICATIONS_INBOX": ("inbox", "INBOX_FLAGS", "inbox"),
    "NOTIFICATIONS_PREFERENCES": ("preferences", "PREFERENCES_FLAGS", "preferences"),
}
KEYS = {"push_devices", "feed", "inbox", "preferences",
        # Behaviour a client renders by (0.36.0), not route axes.
        "feed_undelivered", "quiet_hours_release",
        # 0.37.0, tests/test_quiet_hours_modes.py.
        "quiet_hours_choice", "push_cancel"}
BEHAVIOUR_DEFAULTS = {"feed_undelivered": False, "quiet_hours_release": "digest",
                      "quiet_hours_choice": [], "push_cancel": True}


def _answer(client, config):
    with override_settings(STAPEL_NOTIFICATIONS=config):
        response = client.get("/capabilities/")
    assert response.status_code == 200
    return response.json()


def test_every_route_axis_is_reported():
    bool_axes = {k for k in DEFAULTS if IS_AXIS(k) and isinstance(DEFAULTS[k], bool)}
    assert bool_axes == set(REPORTED) == set(SURFACE_AXES)
    assert set(PROVIDER_AXES) == {k for k in DEFAULTS if IS_AXIS(k)} - bool_axes


@pytest.mark.parametrize("axis", list(REPORTED))
@pytest.mark.parametrize("value", [False, True])
def test_the_key_follows_its_axis_and_every_key_is_there(api_client, axis, value):
    key = REPORTED[axis][0]
    body = _answer(api_client, {axis: value})
    assert set(body) == KEYS
    assert body[key] is value


def test_the_answer_is_exactly_these_keys(api_client):
    body = _answer(api_client, {
        "NOTIFICATIONS_PUSH_DEVICES": True, "NOTIFICATIONS_FEED": False,
        "NOTIFICATIONS_INBOX": True, "NOTIFICATIONS_PREFERENCES": False,
    })
    assert body == {"push_devices": True, "feed": False, "inbox": True, "preferences": False,
                    **BEHAVIOUR_DEFAULTS}


def test_the_shipped_defaults_answer(api_client):
    from stapel_notifications.conf import notifications_settings

    saved = dict(notifications_settings.defaults)
    notifications_settings.defaults.update(DEFAULTS)
    try:
        body = _answer(api_client, {})
    finally:
        notifications_settings.defaults.update(saved)
        notifications_settings.reload()
    assert body == {"push_devices": True, "feed": True, "inbox": False, "preferences": False,
                    **BEHAVIOUR_DEFAULTS}


@pytest.mark.parametrize("axis", list(REPORTED))
def test_the_answer_reads_the_tuple_the_block_is_gated_by(api_client, monkeypatch, axis):
    key, tuple_name, block = REPORTED[axis]
    flags = getattr(urls_v1, tuple_name)
    assert flags == (axis,)
    assert urls_v1.GATE_REGISTRY[block].flags == flags
    # Point the tuple at another switch: the answer follows the tuple, not
    # a second reading of the setting.
    monkeypatch.setattr(urls_v1, tuple_name, ("PROBE_SWITCH",))
    assert _answer(api_client, {axis: False, "PROBE_SWITCH": True})[key] is True


def test_public_without_a_session_and_ignores_credentials(api_client):
    """AllowAny with no authentication classes: a broken token is not a 401."""
    api_client.credentials(HTTP_AUTHORIZATION="Bearer not-a-token")
    response = api_client.get("/capabilities/")
    assert response.status_code == 200
    assert set(response.json()) == KEYS


@pytest.mark.parametrize("config, expected", [
    ({"FEED_INCLUDE_UNDELIVERED": True}, {"feed_undelivered": True}),
    # The feed is not mounted: nothing lists the undelivered pushes.
    ({"FEED_INCLUDE_UNDELIVERED": True, "NOTIFICATIONS_FEED": False}, {"feed_undelivered": False}),
    ({"QUIET_HOURS_RELEASE": "summary"}, {"quiet_hours_release": "summary"}),
    ({"QUIET_HOURS_RELEASE": "each"}, {"quiet_hours_release": "each"}),
    # An unknown mode is released one by one, as 0.35 did (W008), and
    # reported as such; an empty one as "digest".
    ({"QUIET_HOURS_RELEASE": "bogus"}, {"quiet_hours_release": "each"}),
    ({"QUIET_HOURS_RELEASE": ""}, {"quiet_hours_release": "digest"}),
])
def test_the_behaviour_keys_follow_their_settings(api_client, config, expected):
    body = _answer(api_client, config)
    assert set(body) == KEYS
    assert {k: body[k] for k in expected} == expected
