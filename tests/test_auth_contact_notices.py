"""``auth_change_rejected`` and ``auth_contact_released``: security-class
notices about a phone/e-mail that was not changed, or was removed.

The producer passes ``kind`` ("phone" | "email") and never the value.
"""
import uuid

import pytest

from stapel_notifications import feed, quiet_hours
from stapel_notifications.categories import declares_inbox
from stapel_notifications.routing import get_email_template, get_routing, is_security
from stapel_notifications.translation_keys import NOTIFICATION_KEYS

from .test_letter_catalogues import capture  # noqa: F401  (fixture)

TYPES = ("auth_change_rejected", "auth_contact_released")


@pytest.mark.parametrize("notification_type", TYPES)
def test_registered_as_mandatory_security_mail(notification_type):
    routing = get_routing(notification_type)
    assert routing == {"channels": ["email", "sms", "push"], "group": "auth",
                       "summarize": False}
    assert is_security(notification_type)
    assert get_email_template(notification_type)
    assert not feed.summarizable(routing)
    assert not feed.feed_when_undelivered(routing)
    assert not declares_inbox(routing)
    for channel in routing["channels"]:
        assert not quiet_hours.applies(routing, "normal", channel)


@pytest.mark.django_db
@pytest.mark.parametrize("lang", ("en", "ru", "es"))
@pytest.mark.parametrize("kind", ("phone", "email"))
@pytest.mark.parametrize("notification_type", TYPES)
def test_renders_without_a_value(notification_type, kind, lang, capture):  # noqa: F811
    from stapel_notifications.services import process_notification

    process_notification(
        notification_type, str(uuid.uuid4()), {"kind": kind},
        email="reader@example.com", phone="+15550000000", language=lang,
    )
    (mail,), (sms,) = capture.email, capture.sms
    (push,) = capture.push
    rendered = "\n".join([mail["subject"], mail["html"], sms, push["title"], push["body"]])
    assert "{kind}" not in rendered
    assert "reader@example.com" not in mail["subject"] + sms + push["title"] + push["body"]
    assert "+15550000000" not in rendered
    title = NOTIFICATION_KEYS[f"notification.{notification_type}.push_title"]
    assert (push["title"] == title) is (lang == "en")
