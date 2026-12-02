"""A request addressed to a raw phone number, through the SMS channel (0.32.0).

The shape a workspace phone invitation arrives in: ``workspace.invitation.phone``
with ``phone=`` and no ``user_id`` (or a ``user_id`` only when an account has
verified that number), variables ``workspace_name``, ``inviter_name``,
``accept_url``. The link is a single-use credential: it reaches the provider
and nothing else — not the journal, not a log line.
"""
import logging
import uuid

import pytest
from django.test import override_settings

from stapel_notifications import outcomes
from stapel_notifications.models import InboxItem, NotificationLog
from stapel_notifications.routing import get_routing
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

TOKEN = "Zk3vQ9xP2mL8wR4tY7uB1nC5hJ6kD0sF"
VARIABLES = {
    "workspace_name": "Acme",
    "inviter_name": "Ann",
    "accept_url": f"https://app.example/invite/{TOKEN}",
}


def invite(phone="+15550002222", user_id=None, **extra):
    return process_notification(
        "workspace.invitation.phone", user_id, dict(VARIABLES),
        phone=phone, event_id=str(uuid.uuid4()), **extra,
    )


def test_the_catalog_routes_the_type_to_sms_with_a_destination_budget():
    routing = get_routing("workspace.invitation.phone")
    assert routing["channels"] == ["sms"] and routing["transactional"] is True
    assert routing["destination_limits"]


def test_a_raw_number_gets_the_sms_and_the_token_is_logged_nowhere(caplog):
    caplog.set_level(logging.DEBUG)
    with override_settings(STAPEL_NOTIFICATIONS={"SMS_PROVIDER": "mock"}):
        result = invite()
    assert result.channels["sms"] == outcomes.ChannelOutcome(outcomes.SENT)
    assert "You are invited to join Acme" in caplog.text
    assert TOKEN not in caplog.text
    row = NotificationLog.objects.get(channel="sms")
    assert row.recipient == "+15550002222" and row.user_id is None
    assert TOKEN not in f"{row.title}{row.body}{row.data}{row.error_message}"
    assert not InboxItem.objects.exists()  # nobody to keep an inbox for


def test_no_provider_is_a_typed_outcome_not_a_send():
    with override_settings(STAPEL_NOTIFICATIONS={}):
        result = invite()
    assert result.channels["sms"] == outcomes.ChannelOutcome(
        outcomes.FAILED, outcomes.PROVIDER_UNCONFIGURED
    )
    assert not result.delivered
    row = NotificationLog.objects.get(channel="sms")
    assert (row.status, row.reason) == ("failed", "provider_unconfigured")


def test_the_destination_budget_stops_the_fourth_sms_in_an_hour():
    with override_settings(STAPEL_NOTIFICATIONS={"SMS_PROVIDER": "mock"}):
        answers = [invite() for _ in range(4)]
        other = invite(phone="+15550003333")
    assert [a.channels["sms"].status for a in answers] == ["sent", "sent", "sent", "skipped"]
    assert answers[-1].channels["sms"].reason == outcomes.RATE_LIMITED
    assert other.channels["sms"].status == outcomes.SENT
    assert NotificationLog.objects.filter(reason="rate_limited").count() == 1


def test_a_verified_account_rides_along_without_changing_the_address():
    user_id = str(uuid.uuid4())
    with override_settings(STAPEL_NOTIFICATIONS={"SMS_PROVIDER": "mock"}):
        result = invite(user_id=user_id)
    assert result.channels["sms"].status == outcomes.SENT
    assert NotificationLog.objects.get(channel="sms").recipient == "+15550002222"


def test_the_bus_request_workspaces_publishes_is_delivered(caplog):
    """The exact call stapel-workspaces 0.41 makes, through the intake."""
    from stapel_core.bus import Event
    from stapel_core.kafka.events import EventType

    from stapel_notifications.intake import handle_notification_requested

    caplog.set_level(logging.INFO)
    event = Event(
        event_type=EventType.NOTIFICATION_REQUESTED,
        service="workspaces",
        payload={
            "notification_type": "workspace.invitation.phone",
            "user_id": None,
            "email": None,
            "phone": "+15550004444",
            "telegram_chat_id": None,
            "language": None,
            "variables": dict(VARIABLES),
        },
        key="+15550004444",
    )
    with override_settings(STAPEL_NOTIFICATIONS={"SMS_PROVIDER": "mock"}):
        handle_notification_requested(event)
    assert NotificationLog.objects.get(channel="sms").status == "sent"
    assert TOKEN not in caplog.text
