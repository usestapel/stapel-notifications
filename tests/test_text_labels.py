"""``{sender_label}`` and ``{message_label}``: copy that has a word for nothing."""
from unittest import mock

import pytest

from stapel_notifications import services
from stapel_notifications.channels import push as push_channel
from stapel_notifications.translation_keys import NOTIFICATION_KEYS

from .test_call_delivery import call_vars, conf, device, request

pytestmark = pytest.mark.django_db

UID = "11111111-1111-4111-8111-111111111111"
TYPE = {"t.msg": {"channels": ["push"], "group": "messages"}}
TEXT = {"notification.t.msg.push_title": "{sender_label}",
        "notification.t.msg.push_body": "{message_label}"}


def said(variables, language="en", text=None, **settings):
    push_channel.mock_outbox.clear()
    device(UID)
    with conf(TYPE, TEXT={**TEXT, **(text or {})}, **settings):
        request(UID, "t.msg", variables=variables, language=language)
    (entry,) = push_channel.mock_outbox
    push_channel.mock_outbox.clear()
    return entry["message"]["title"], entry["message"]["body"]


@pytest.mark.parametrize("variables,title,body", [
    ({"sender_name": "Ann", "message_preview": "Hi"}, "Ann", "Hi"),
    ({"caller_name": "Bob", "preview": "Yo"}, "Bob", "Yo"),
    ({}, "Someone", "New message"),
    ({"sender_name": "  ", "message_preview": None}, "Someone", "New message"),
    ({"attachment_kind": "photo"}, "Someone", "Photo"),
    ({"attachment_kind": "photo", "attachment_count": 1}, "Someone", "Photo"),
    ({"attachment_kind": "photo", "attachment_count": "3"}, "Someone", "Photos: 3"),
    ({"attachment_count": 1}, "Someone", "Attachment"),
    ({"attachment_kind": "file", "attachment_count": 2}, "Someone", "Attachments: 2"),
    ({"attachment_kind": "photo", "attachment_count": "many"}, "Someone", "Photo"),
    ({"attachment_count": 0}, "Someone", "New message"),
    # What was written says more than what was attached.
    ({"preview": "Look", "attachment_kind": "photo", "attachment_count": 3}, "Someone", "Look"),
])
def test_what_a_label_says(variables, title, body):
    assert said(variables) == (title, body)


def test_a_label_is_in_the_recipient_s_language():
    assert said({"attachment_kind": "photo", "attachment_count": 3}, "ru") == ("Кто-то", "Фото: 3")


@pytest.mark.parametrize("own", ["A colleague", ""])
def test_a_caller_s_variable_of_the_same_name_wins(own):
    assert said({"sender_label": own, "sender_name": "Ann"})[0] == own


def test_a_host_words_a_label_through_text():
    text = {"notification.label.someone": {"en": "A member"}, "notification.label.photo": "Picture"}
    assert said({"attachment_kind": "photo"}, text=text) == ("A member", "Picture")


def test_a_type_that_uses_no_label_asks_for_none():
    device(UID)
    asked = []
    real = services._resolve_translations

    def spy(keys, lang):
        asked.extend(keys)
        return real(keys, lang)

    with conf(), mock.patch.object(services, "_resolve_translations", spy):
        request(UID, "new_message", variables={"sender_name": "Ann"})
        assert not [k for k in asked if k.startswith("notification.label.")]
        # A sender with a name needs no word for a nameless one.
        request(UID, "call.incoming")
        assert not [k for k in asked if k.startswith("notification.label.")]


@pytest.mark.parametrize("ntype", ["call.incoming", "call.missed"])
def test_a_nameless_caller_leaves_no_empty_push(ntype):
    push_channel.mock_outbox.clear()
    device(UID)
    with conf():
        request(UID, ntype, variables=call_vars(caller_name=""))
    assert push_channel.mock_outbox[0]["message"]["body"] == "Someone"
    push_channel.mock_outbox.clear()


def test_every_label_has_an_english_text():
    assert {k for k in NOTIFICATION_KEYS if k.startswith("notification.label.")} == {
        f"notification.label.{n}"
        for n in ("someone", "message", "photo", "photos", "attachment", "attachments")}
