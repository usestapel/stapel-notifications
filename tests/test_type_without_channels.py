"""A type whose ``channels`` is no list: refused at startup, never a crash."""
import uuid

import pytest
from django.core import checks as django_checks
from django.test import override_settings

from stapel_notifications import checks
from stapel_notifications.deferred import digest_routed_to_push
from stapel_notifications.intake import handle_notification_requested
from stapel_notifications.models import InboxItem, NotificationLog
from stapel_notifications.routing import get_channels
from stapel_notifications.services import process_notification

from .test_call_delivery import bus_event, T0

pytestmark = pytest.mark.django_db

MISSING = object()
NOT_A_LIST = [MISSING, None, "push", 5, {"push": True}]


def entry(channels, **extra):
    routing = {"group": "system", **extra}
    if channels is not MISSING:
        routing["channels"] = channels
    return routing


def conf(channels, **extra):
    return override_settings(STAPEL_NOTIFICATIONS={
        "PUSH_PROVIDER": "mock", "NOTIFICATIONS_INBOX": True,
        "TYPES": {"t.bare": entry(channels, **extra)},
    })


@pytest.mark.parametrize("channels", [*NOT_A_LIST, []])
def test_delivery_has_nothing_to_send_to_and_does_not_raise(channels):
    with conf(channels):
        result = process_notification("t.bare", str(uuid.uuid4()), {}, event_id="e1")
        assert get_channels("t.bare") == []
    assert result.channels == {} and not result.delivered
    assert not NotificationLog.objects.exists()


@pytest.mark.parametrize("channels", [*NOT_A_LIST, []])
def test_the_bus_event_is_consumed_and_the_inbox_row_written(channels):
    uid = str(uuid.uuid4())
    with conf(channels, inbox=True):
        handle_notification_requested(bus_event(uid, "t.bare", T0, {}, event_id=str(uuid.uuid4())))
    assert InboxItem.objects.filter(user_id=uid).count() == 1


@pytest.mark.parametrize("channels", NOT_A_LIST)
def test_startup_refuses_a_type_whose_channels_is_no_list(channels):
    with conf(channels):
        (error,) = checks.check_notification_channels_are_a_list(None)
    assert error.id == "stapel_notifications.E016" and error.level == django_checks.ERROR
    assert "'t.bare'" in error.msg


@pytest.mark.parametrize("channels", [[], ["push"], ("push",), {"push"}, frozenset({"push"})])
def test_a_list_or_a_set_of_names_is_a_declaration(channels):
    with conf(channels):
        assert checks.check_notification_channels_are_a_list(None) == []


@pytest.mark.parametrize("channels", NOT_A_LIST)
def test_every_other_check_survives_it(channels):
    with conf(channels, quiet_hours_choice=True):
        ids = [e.id for e in django_checks.run_checks()]
        assert digest_routed_to_push() is True
    assert "stapel_notifications.E016" in ids
    assert "stapel_notifications.E004" not in ids


def test_a_digest_type_without_channels_is_not_routed_to_push():
    with override_settings(STAPEL_NOTIFICATIONS={
        "TYPES": {"notifications.digest": {"group": "system"}},
    }):
        assert digest_routed_to_push() is False


@pytest.mark.parametrize("kind", [tuple, set, frozenset])
def test_a_tuple_or_a_set_is_sent_like_a_list(kind):
    with conf(kind(["push"])):
        assert get_channels("t.bare") == ["push"]


def test_a_set_gives_one_order_whatever_order_it_iterates_in():
    class Ordered(set):
        def __init__(self, *names):
            super().__init__(names)
            self.names = names

        def __iter__(self):
            return iter(self.names)

    for names in (("sms", "push", "email"), ("push", "email", "sms")):
        with conf(Ordered(*names)):
            assert get_channels("t.bare") == ["email", "push", "sms"]


@pytest.mark.parametrize("channels", [[], (), set(), frozenset()])
def test_an_empty_container_is_no_channels_without_a_complaint(channels, caplog):
    with conf(channels):
        assert process_notification("t.bare", str(uuid.uuid4()), {}).channels == {}
    assert "E016" not in caplog.text


def test_a_missing_list_is_still_named_at_send_time(caplog):
    with conf(MISSING):
        process_notification("t.bare", str(uuid.uuid4()), {})
    assert "E016" in caplog.text
