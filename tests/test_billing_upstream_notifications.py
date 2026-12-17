"""The billing letters — upstream for stapel-billing.

Registry-only from this side: no producer lives in this package. stapel-billing
subscribes to its own ``payment.completed`` / ``payment.failed`` /
``subscription.changed`` / ``subscription.duplicate_detected`` facts and
requests these types; everything here is about what happens once one is
requested.

WHAT THE `billing` GROUP IS FOR, AND THE TEST THAT MATTERS MOST

``billing`` is the second MANDATORY group after ``auth``. Before 0.20.0 the
only mandatory group was ``auth``, and ``_should_send`` compared against that
string literal — so any group added beside it was switch-off-able by default.
A receipt for money the platform took is not platform news: a person who
turned ``email_system`` off asked not to hear about features, not to stop
being told when their card is charged. ``test_a_receipt_reaches_someone_who_
turned_system_mail_off`` is the test that would have caught shipping these
three under ``system``.

I18N

en lives in ``translation_keys.NOTIFICATION_KEYS`` (which is also the gettext
msgid); ru and es live in this package's own ``locale/`` catalogues, so a
deployment with no translate service still sends a receipt in the reader's
language. The locale tests below read those catalogues, not fixtures invented
here — a translation test that supplies its own translations proves the
substitution works and nothing about whether the letters are translated.
"""
import re

import pytest
from django.test import override_settings

from stapel_notifications.conf import notifications_settings
from stapel_notifications.models import (
    NotificationLog,
    UserContact,
    UserNotificationSettings,
)
from stapel_notifications.routing import (
    MANDATORY_GROUPS,
    get_channels,
    get_group,
    is_transactional,
    may_carry_unsubscribe,
    registered_types,
)
from stapel_notifications.services import process_notification

CYRILLIC = re.compile(r"[А-Яа-яЁё]")

TYPES = (
    "billing.payment_succeeded",
    "billing.payment_failed",
    "billing.subscription_ending",
    "billing.duplicate_subscription",
)


@pytest.fixture(autouse=True)
def _reload_settings():
    notifications_settings.reload()
    yield
    notifications_settings.reload()


class _CapturingEmailProvider:
    sent = []

    def send(self, recipient, subject, html_body, headers):
        type(self).sent.append({
            "recipient": recipient, "subject": subject,
            "html": html_body, "headers": headers,
        })


CAPTURE = f"{_CapturingEmailProvider.__module__}._CapturingEmailProvider"


@pytest.fixture
def capture_email():
    _CapturingEmailProvider.sent = []
    with override_settings(
        STAPEL_NOTIFICATIONS={"EMAIL_PROVIDER": CAPTURE}
    ):
        yield _CapturingEmailProvider.sent


RECEIPT = {
    "amount": "$21.00",
    "item_name": "Pro",
    "period_start": "2026-09-09",
    "period_end": "2026-10-09",
    "invoice_url": "https://invoice.example/i/abc",
}

DECLINE = {
    "amount": "$15.00",
    "item_name": "Pro",
    "decline_reason": "the card did not have enough available funds",
    "retry_url": "https://app.example/billing",
}

ENDING = {
    "item_name": "Pro",
    "period_end": "2026-09-28",
    "resubscribe_url": "https://app.example/billing",
}

#: What stapel-billing's ``duplicate_subscription_variables`` sends: each
#: name is an absent key when billing does not know the plan, and
#: ``manage_url`` is absent when the host configured no billing page.
DUPLICATE = {
    "kept_item_name": "Pro Annual",
    "loser_item_name": "Basic Monthly",
    "manage_url": "https://app.example/billing",
}


def _text(html: str) -> str:
    return re.sub(r"<[^>]*>", " ", html)


# ── The classification ──────────────────────────────────────────


class TestTheseLettersCannotBeSwitchedOff:

    @pytest.mark.parametrize("ntype", TYPES)
    def test_the_type_is_in_the_billing_group(self, ntype):
        assert get_group(ntype) == "billing"

    def test_the_billing_group_is_mandatory(self):
        assert "billing" in MANDATORY_GROUPS

    @pytest.mark.parametrize("ntype", TYPES)
    def test_the_type_is_transactional(self, ntype):
        assert is_transactional(ntype) is True

    @pytest.mark.parametrize("ntype", TYPES)
    def test_the_type_is_registered_and_routed_to_email(self, ntype):
        assert ntype in registered_types()
        assert get_channels(ntype) == ["email"]

    @pytest.mark.parametrize("ntype", TYPES)
    def test_no_unsubscribe_affordance_is_offered(self, ntype):
        """A one-click opt-out on a receipt is an opt-out from being told
        about charges. RFC 8058 one-click can be pressed by a scanner."""
        assert may_carry_unsubscribe(ntype) is False

    def test_a_mandatory_group_mints_no_preference_field(self):
        """Which is why this needed no column and no migration: there is
        nothing to ask the recipient."""
        from stapel_notifications.services import valid_pref_fields

        assert not [f for f in valid_pref_fields() if f.endswith("_billing")]


@pytest.mark.django_db
class TestAReceiptReachesSomeoneWhoTurnedOtherMailOff:

    def test_a_receipt_reaches_someone_who_turned_system_mail_off(
        self, user, capture_email
    ):
        """THE test for the group choice. Under `system` this sends nothing."""
        UserContact.objects.create(user_id=user.id, email="u@example.com")
        UserNotificationSettings.objects.create(
            user_id=user.id, email_system=False, email_messages=False
        )

        process_notification(
            notification_type="billing.payment_succeeded",
            user_id=str(user.id),
            variables=dict(RECEIPT),
        )

        assert len(capture_email) == 1, (
            "a payer who switched off system mail was not sent their receipt"
        )

    def test_the_same_recipient_still_does_not_get_system_mail(
        self, user, capture_email
    ):
        """The mirror, so the test above cannot pass by ignoring preferences."""
        UserContact.objects.create(user_id=user.id, email="u@example.com")
        UserNotificationSettings.objects.create(
            user_id=user.id, email_system=False
        )

        process_notification(
            notification_type="listing_expiring",
            user_id=str(user.id),
            variables={"listing_title": "x", "days_remaining": "3"},
        )

        assert capture_email == []


# ── What each letter actually says ──────────────────────────────


@pytest.mark.django_db
class TestTheReceipt:

    def _send(self, user, capture_email, **overrides):
        UserContact.objects.create(user_id=user.id, email="u@example.com")
        variables = dict(RECEIPT)
        variables.update(overrides)
        process_notification(
            notification_type="billing.payment_succeeded",
            user_id=str(user.id),
            variables=variables,
        )
        return capture_email[0]

    def test_it_states_the_amount_and_what_was_bought(self, user, capture_email):
        mail = self._send(user, capture_email)
        body = _text(mail["html"])

        assert "$21.00" in body
        assert "Pro" in body
        assert "$21.00" in mail["subject"]

    def test_it_states_the_period_a_subscription_covers(self, user, capture_email):
        body = _text(self._send(user, capture_email)["html"])

        assert "2026-09-09" in body
        assert "2026-10-09" in body

    def test_it_links_the_invoice(self, user, capture_email):
        assert "https://invoice.example/i/abc" in self._send(
            user, capture_email
        )["html"]

    def test_a_purchase_with_no_period_renders_no_period_line(
        self, user, capture_email
    ):
        """A top-up covers no month; the sentence must not appear half-filled."""
        mail = self._send(user, capture_email, period_start="", period_end="")
        body = _text(mail["html"])

        assert "{period_end}" not in body
        assert "covers the period" not in body
        assert "$21.00" in body, "the receipt itself still went out"

    def test_a_payment_with_no_document_renders_no_button(
        self, user, capture_email
    ):
        mail = self._send(user, capture_email, invoice_url="")

        assert "View your invoice" not in _text(mail["html"])
        assert "$21.00" in _text(mail["html"])


@pytest.mark.django_db
class TestTheDeclineNotice:

    def _send(self, user, capture_email, **overrides):
        UserContact.objects.create(user_id=user.id, email="u@example.com")
        variables = dict(DECLINE)
        variables.update(overrides)
        process_notification(
            notification_type="billing.payment_failed",
            user_id=str(user.id),
            variables=variables,
        )
        return capture_email[0]

    def test_it_says_what_the_bank_said_in_words(self, user, capture_email):
        body = _text(self._send(user, capture_email)["html"])

        assert "did not have enough available funds" in body

    def test_it_offers_the_way_to_fix_it(self, user, capture_email):
        assert "https://app.example/billing" in self._send(
            user, capture_email
        )["html"]

    def test_an_ordinary_decline_promises_another_try(self, user, capture_email):
        body = _text(self._send(user, capture_email)["html"])

        assert "We will try again automatically" in body
        assert "last automatic attempt" not in body

    def test_the_last_attempt_does_not_promise_another_try(
        self, user, capture_email
    ):
        """After the provider's final retry, "we will try again" is false."""
        html = self._send(user, capture_email, final_attempt=True)["html"]
        body = _text(html)

        assert "last automatic attempt" in body
        assert "We will try again automatically" not in body
        assert "https://app.example/billing" in html

    def test_with_no_reason_the_reason_line_is_absent(self, user, capture_email):
        """Not 'Reason given by your bank:' followed by nothing."""
        body = _text(self._send(user, capture_email, decline_reason="")["html"])

        assert "Reason given by your bank" not in body
        assert "$15.00" in body


@pytest.mark.django_db
class TestTheSubscriptionEndingNotice:

    def _send(self, user, capture_email, **overrides):
        UserContact.objects.create(user_id=user.id, email="u@example.com")
        variables = dict(ENDING)
        variables.update(overrides)
        process_notification(
            notification_type="billing.subscription_ending",
            user_id=str(user.id),
            variables=variables,
        )
        return capture_email[0]

    def test_it_names_the_date_access_stops(self, user, capture_email):
        mail = self._send(user, capture_email)

        assert "2026-09-28" in _text(mail["html"])
        assert "2026-09-28" in mail["subject"]

    def test_it_offers_the_way_back(self, user, capture_email):
        body = _text(self._send(user, capture_email)["html"])

        assert "Keep my subscription" in body


# ── The duplicate-subscription notice ───────────────────────────

DUPLICATE_TYPE = "billing.duplicate_subscription"

#: English plus every language this package ships a catalogue for.
LANGUAGES = ("en", "de", "es", "fr", "it", "nl", "pl", "pt", "ru")

NAME_STATES = {
    "both_names": ("kept_item_name", "loser_item_name"),
    "kept_name_only": ("kept_item_name",),
    "loser_name_only": ("loser_item_name",),
    "no_names": (),
}

#: The three ways a caller can fail to name a plan.
ABSENT_AS = {"missing": None, "empty": "", "none": "none"}

DANGLING = re.compile(r"[:;,\-–—(«“„\"']$")
EMPTY_QUOTES = re.compile(r"\"\s*\"|“\s*”|«\s*»|„\s*“|'\s*'|\(\s*\)")
PLACEHOLDER = re.compile(r"\{[A-Za-z_]+\}")


def _copy(slot: str, language: str) -> str:
    """The slot's text as the runtime resolves it from the shipped catalogue."""
    from stapel_notifications.services import _gettext_default
    from stapel_notifications.translation_keys import NOTIFICATION_KEYS

    english = NOTIFICATION_KEYS[f"notification.{DUPLICATE_TYPE}.{slot}"]
    return english if language == "en" else _gettext_default(english, language)


def _label(slot: str, language: str) -> str:
    """A name slot without its name: the words that must not stand alone."""
    return PLACEHOLDER.sub("", _copy(slot, language)).strip()


def _duplicate_variables(present, absent_as) -> dict:
    variables = {"manage_url": DUPLICATE["manage_url"]}
    for key in ("kept_item_name", "loser_item_name"):
        if key in present:
            variables[key] = DUPLICATE[key]
        elif absent_as == "none":
            variables[key] = None
        elif absent_as is not None:
            variables[key] = absent_as
    return variables


def _lines(html_body: str) -> list[str]:
    import html as html_lib

    text = html_lib.unescape(_text(html_body))
    return [line.strip() for line in text.splitlines() if line.strip()]


@pytest.mark.django_db
class TestTheDuplicateSubscriptionNotice:

    def _send(self, user, capture_email, variables, language="en"):
        UserContact.objects.create(user_id=user.id, email="u@example.com")
        process_notification(
            notification_type=DUPLICATE_TYPE,
            user_id=str(user.id),
            variables=dict(variables),
            language=language,
        )
        assert len(capture_email) == 1, "the duplicate notice was not sent"
        return capture_email[0]

    def test_it_reaches_someone_who_turned_system_mail_off(
        self, user, capture_email
    ):
        UserNotificationSettings.objects.create(
            user_id=user.id, email_system=False, email_messages=False
        )
        mail = self._send(user, capture_email, DUPLICATE)

        assert "List-Unsubscribe" not in (mail["headers"] or {})

    def test_the_consumer_delivers_it_instead_of_dropping_it(
        self, user, capture_email, caplog
    ):
        """The request as stapel-billing publishes it, through the bus
        consumer. An unregistered type is logged as unknown and dropped."""
        from stapel_core.bus import Event
        from stapel_core.kafka.events import EventType

        from stapel_notifications.management.commands.consume_notifications import (
            Command as NotificationsCommand,
        )

        UserContact.objects.create(user_id=user.id, email="u@example.com")
        event = Event(
            event_type=EventType.NOTIFICATION_REQUESTED,
            service="stapel-billing",
            payload={
                "notification_type": DUPLICATE_TYPE,
                "user_id": str(user.id),
                "variables": dict(DUPLICATE),
                "source_service": "stapel-billing",
            },
        )
        with caplog.at_level("INFO"):
            NotificationsCommand().handle_event(event)

        assert not [
            r for r in caplog.records
            if "Unknown notification type" in r.getMessage()
        ]
        row = NotificationLog.objects.get(notification_type=DUPLICATE_TYPE)
        assert row.channel == "email"
        assert row.status == "sent"
        assert len(capture_email) == 1
        assert "Pro Annual" in _text(capture_email[0]["html"])

    def test_it_links_the_billing_page(self, user, capture_email):
        mail = self._send(user, capture_email, DUPLICATE)

        assert "https://app.example/billing" in mail["html"]
        assert "Manage your subscription" in _text(mail["html"])

    def test_without_a_billing_page_there_is_no_button(self, user, capture_email):
        variables = {k: v for k, v in DUPLICATE.items() if k != "manage_url"}
        mail = self._send(user, capture_email, variables)

        assert "Manage your subscription" not in _text(mail["html"])
        assert "Pro Annual" in _text(mail["html"])

    def test_it_promises_no_automatic_refund(self, user, capture_email):
        """The library refunds nothing by itself: the letter sends the
        customer to support and names no amount and no date."""
        mail = self._send(user, capture_email, DUPLICATE)
        text = " ".join(_lines(mail["html"])).lower()

        assert "contact support" in text
        assert "automatic" not in text
        assert "will be refunded" not in text
        assert "$" not in text

    def test_it_claims_neither_a_cancellation_nor_a_credit(
        self, user, capture_email
    ):
        """The letter leaves at commit, before the renewal is turned off at
        the provider, and the subscription runs to its period end; a plan
        without credits is booked without a grant. Only "will not renew" is
        true at the moment of sending."""
        mail = self._send(user, capture_email, DUPLICATE)
        text = " ".join(_lines(mail["html"])).lower()

        assert "will not renew" in text
        assert "cancel" not in text
        assert "credit" not in text

    @pytest.mark.parametrize("absent_as", ABSENT_AS)
    @pytest.mark.parametrize("state", NAME_STATES)
    @pytest.mark.parametrize("language", LANGUAGES)
    def test_it_reads_whole_with_or_without_the_names(
        self, user, capture_email, language, state, absent_as
    ):
        present = NAME_STATES[state]
        mail = self._send(
            user, capture_email,
            _duplicate_variables(present, ABSENT_AS[absent_as]), language,
        )
        lines = _lines(mail["html"])
        text = "\n".join(lines)

        assert mail["subject"] == _copy("subject", language)
        for rendered in (mail["subject"], text):
            assert "None" not in rendered
            assert not PLACEHOLDER.search(rendered), rendered
            assert not EMPTY_QUOTES.search(rendered), rendered
        assert [line for line in lines if DANGLING.search(line)] == []

        for slot in ("heading", "body", "note"):
            assert _copy(slot, language) in text, slot

        for slot, key in (("kept", "kept_item_name"), ("not_renewing", "loser_item_name")):
            if key in present:
                assert _copy(slot, language).replace(
                    "{" + key + "}", DUPLICATE[key]
                ) in lines, slot
            else:
                assert DUPLICATE[key] not in text
                assert _label(slot, language) not in text, slot


# ── i18n ────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestTheLettersAreWrittenInTheRecipientsLanguage:
    """Reads this package's own locale catalogues — the ru and es a
    deployment gets with no translate service at all."""

    def _send(self, user, capture_email, ntype, variables, language):
        UserContact.objects.create(user_id=user.id, email="u@example.com")
        process_notification(
            notification_type=ntype,
            user_id=str(user.id),
            variables=dict(variables),
            language=language,
        )
        return capture_email[0]

    def test_the_receipt_in_russian(self, user, capture_email):
        mail = self._send(
            user, capture_email, "billing.payment_succeeded", RECEIPT, "ru"
        )
        body = _text(mail["html"])

        assert CYRILLIC.search(mail["subject"]), mail["subject"]
        assert "Платёж получен" in mail["subject"]
        assert "Мы получили ваш платёж" in body
        assert "$21.00" in body, "the amount is not translated, it is data"

    def test_the_receipt_in_spanish(self, user, capture_email):
        mail = self._send(
            user, capture_email, "billing.payment_succeeded", RECEIPT, "es"
        )
        body = _text(mail["html"])

        assert "Pago recibido" in mail["subject"]
        assert "Hemos recibido tu pago" in body
        assert CYRILLIC.search(body) is None

    def test_the_receipt_in_english(self, user, capture_email):
        mail = self._send(
            user, capture_email, "billing.payment_succeeded", RECEIPT, "en"
        )

        assert "Payment received" in mail["subject"]
        assert "We received your payment" in _text(mail["html"])

    @pytest.mark.parametrize("language,needle", [
        ("ru", "Не удалось списать оплату"),
        ("es", "No hemos podido cobrar tu pago"),
        ("en", "We could not take your payment"),
    ])
    def test_the_decline_notice_in_each_language(
        self, user, capture_email, language, needle
    ):
        mail = self._send(
            user, capture_email, "billing.payment_failed", DECLINE, language
        )
        assert needle in _text(mail["html"])

    @pytest.mark.parametrize("language,needle", [
        ("ru", "последняя автоматическая попытка"),
        ("es", "último intento automático"),
        ("en", "last automatic attempt"),
    ])
    def test_the_last_attempt_notice_in_each_language(
        self, user, capture_email, language, needle
    ):
        mail = self._send(
            user, capture_email, "billing.payment_failed",
            {**DECLINE, "final_attempt": True}, language,
        )
        assert needle in _text(mail["html"])

    @pytest.mark.parametrize("language,needle", [
        ("ru", "Подписка не будет продлена"),
        ("es", "Tu suscripción no se renovará"),
        ("en", "Your subscription will not renew"),
    ])
    def test_the_ending_notice_in_each_language(
        self, user, capture_email, language, needle
    ):
        mail = self._send(
            user, capture_email, "billing.subscription_ending", ENDING, language
        )
        assert needle in _text(mail["html"])

    @pytest.mark.parametrize("language,needle", [
        ("ru", "Лишняя подписка"),
        ("es", "Una suscripción de más"),
        ("en", "An extra subscription"),
    ])
    def test_the_duplicate_notice_in_each_language(
        self, user, capture_email, language, needle
    ):
        mail = self._send(
            user, capture_email, "billing.duplicate_subscription", DUPLICATE,
            language,
        )
        assert needle in _text(mail["html"])

    def test_every_slot_of_every_billing_letter_has_ru_and_es(self):
        """Parity over the catalogues, so a slot added later cannot ship
        English inside a Russian letter — the 2026-08-08 defect, which was
        one untranslated badge in an otherwise translated template."""
        from django.utils import translation

        from stapel_notifications.translation_keys import (
            NOTIFICATION_KEYS,
            keys_for_type,
        )
        from stapel_notifications.routing import registered_types

        missing = []
        for ntype in TYPES:
            for key in keys_for_type(ntype, known_types=registered_types()):
                if key.startswith("notification.footer."):
                    continue
                english = NOTIFICATION_KEYS[key]
                for language in ("ru", "es"):
                    with translation.override(language):
                        if translation.gettext(english) == english:
                            missing.append(f"{key} [{language}]")
        assert missing == [], f"untranslated billing copy: {missing}"


# ── The journal ─────────────────────────────────────────────────


@pytest.mark.django_db
class TestTheDeliveryIsJournalled:

    def test_a_receipt_leaves_a_row_naming_the_type_and_the_outcome(
        self, user, capture_email
    ):
        """The evidence an operator reads back when a payer says they got
        nothing — and the row that was absent for every one of the six
        charges this release was opened on."""
        UserContact.objects.create(user_id=user.id, email="u@example.com")
        process_notification(
            notification_type="billing.payment_succeeded",
            user_id=str(user.id),
            variables=dict(RECEIPT),
        )

        row = NotificationLog.objects.get(
            notification_type="billing.payment_succeeded"
        )
        assert row.channel == "email"
        assert row.status == "sent"
        assert str(row.user_id) == str(user.id)
