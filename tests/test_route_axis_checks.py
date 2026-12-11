"""W011/W012: a configuration that counts on a surface its axis turned off."""
from django.test import override_settings

from stapel_notifications.checks import check_inbox_axis, check_preferences_axis

CATS = {
    "news": {"title_key": "cat.news", "default_channels": ["push"]},
    "account": {"title_key": "cat.account", "mandatory": True},
}


def _ids(findings):
    return [f.id for f in findings]


# ── W011 inbox ───────────────────────────────────────────────────────────────


def test_w011_inbox_url_while_the_inbox_is_off():
    with override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_INBOX": False, "INBOX_URL": "app://inbox",
    }):
        found = check_inbox_axis(None)
    assert _ids(found) == ["stapel_notifications.W011"]
    assert "INBOX_URL" in found[0].msg and "NOTIFICATIONS_INBOX" in found[0].msg


def test_w011_an_inbox_enabled_type_while_the_inbox_is_off():
    with override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_INBOX": False, "CATEGORIES": CATS,
        "TYPES": {"t.news": {"channels": ["push"], "group": "system", "category": "news"},
                  "t.flagged": {"channels": ["push"], "group": "system", "inbox": True}},
    }):
        found = check_inbox_axis(None)
    assert _ids(found) == ["stapel_notifications.W011"]
    assert "'t.flagged'" in found[0].msg and "'t.news'" in found[0].msg
    assert "NOTIFICATIONS_INBOX" in found[0].msg


def test_w011_silent_for_a_type_that_opts_out():
    with override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_INBOX": False, "CATEGORIES": CATS,
        "TYPES": {"t.news": {"channels": ["push"], "group": "system",
                             "category": "news", "inbox": False}},
    }):
        assert check_inbox_axis(None) == []


def test_w011_silent_while_the_inbox_is_on():
    with override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_INBOX": True, "INBOX_URL": "app://inbox", "CATEGORIES": CATS,
        "TYPES": {"t.news": {"channels": ["push"], "group": "system", "category": "news"}},
    }):
        assert check_inbox_axis(None) == []


def test_w011_silent_for_a_host_that_configured_nothing():
    with override_settings(STAPEL_NOTIFICATIONS={"NOTIFICATIONS_INBOX": False}):
        assert check_inbox_axis(None) == []


# ── W012 preferences ─────────────────────────────────────────────────────────


def test_w012_a_switchable_category_while_preferences_are_off():
    with override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_PREFERENCES": False, "CATEGORIES": CATS,
    }):
        found = check_preferences_axis(None)
    assert _ids(found) == ["stapel_notifications.W012"]
    assert "['news']" in found[0].msg and "NOTIFICATIONS_PREFERENCES" in found[0].msg


def test_w012_silent_when_every_category_is_mandatory():
    with override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_PREFERENCES": False, "CATEGORIES": {"account": CATS["account"]},
    }):
        assert check_preferences_axis(None) == []


def test_w012_silent_while_preferences_are_on():
    with override_settings(STAPEL_NOTIFICATIONS={
        "NOTIFICATIONS_PREFERENCES": True, "CATEGORIES": CATS,
    }):
        assert check_preferences_axis(None) == []


def test_w012_silent_for_a_host_that_configured_nothing():
    with override_settings(STAPEL_NOTIFICATIONS={"NOTIFICATIONS_PREFERENCES": False}):
        assert check_preferences_axis(None) == []
