"""The erasure receipt, and the probe that proves the path is consumed.

This module has always erased on ``user.deleted`` and always said nothing
about it — the "silent owner" finding. stapel-gdpr's orchestrator does not
self-certify: an ``ErasurePart`` with no receipt keeps the request in
``erasing`` until it times out thirty days later, which is
indistinguishable from an owner whose consumer was never deployed. The pins
here are, in order:

* every erasure answers ``gdpr.section.erased`` with **counts** — "it ran"
  and "it removed a contact, two push tokens and three delivery claims, and
  anonymised four journal rows" are different claims, and only the second
  can be audited;
* the delivery ledger, which is keyed by the raw address and carries no
  ``user_id``, is reached through the contact before that contact is
  destroyed — the one place a lookup order is load-bearing;
* a redelivery erases nothing and still receipts;
* the probe is answered **from this same module**, which is the only reason
  ``gdpr.owner.alive`` is evidence about the erasure path rather than about
  a running container.
"""

import json
import types
import uuid
from pathlib import Path

import jsonschema
import pytest

from django.core.checks import run_checks

from stapel_core.comm import action_registry, subscribe_action
from stapel_core.comm.actions import deliver_to_subscribers
from stapel_core.gdpr import register_gdpr_owner, registered_gdpr_owners
from stapel_notifications.erasure import (
    GDPR_OWNER,
    GDPR_SUBJECT_TYPES,
    erase_account,
    erase_subject,
)
from stapel_notifications.models import (
    DevicePushToken,
    NotificationDelivery,
    NotificationLog,
    UserContact,
    UserNotificationSettings,
)

SCHEMAS = Path(__file__).resolve().parent.parent / "schemas"

#: The registration `apps.ready()` made. Same terms means the helper hands the
#: existing registration back rather than subscribing a second time, so this is
#: both how the tests reach the protocol handlers and an assertion that
#: `ready()` performed the registration with exactly these terms.
NOTIFICATIONS_OWNER = register_gdpr_owner(
    GDPR_OWNER, GDPR_SUBJECT_TYPES, erase_subject
)

#: `gdpr.section.erased` and `gdpr.owner.alive` are core's facts, and core has
#: shipped their schemas since 0.81.0. This module vendored copies that pinned
#: `owner` to `{"const": "notifications"}`, which made a local test pass while
#: the deployed contract refused every other owner's receipt. Validating
#: against the OWNER's schema is the point: it is the one a service loads.
import stapel_core  # noqa: E402

CORE_SCHEMAS = Path(stapel_core.__file__).resolve().parent / "gdpr" / "schemas"


def _schema_path(name: str) -> Path:
    local = SCHEMAS / "emits" / f"{name}.json"
    return local if local.exists() else CORE_SCHEMAS / "emits" / f"{name}.json"


def _validate(payload: dict, name: str) -> None:
    jsonschema.validate(
        payload,
        json.loads(_schema_path(name).read_text()),
        format_checker=jsonschema.FormatChecker(),
    )


def _request(subject_type, subject_key, correlation_id=None):
    return types.SimpleNamespace(
        payload={
            "correlation_id": str(correlation_id or uuid.uuid4()),
            "subject_type": subject_type,
            "subject_key": str(subject_key),
        },
        event_id="evt-1",
        service="gdpr",
    )


@pytest.fixture
def receipts():
    events = []
    subscribe_action("gdpr.section.erased", events.append)
    return events


@pytest.fixture
def alive():
    events = []
    subscribe_action("gdpr.owner.alive", events.append)
    return events


def _seed(user_id):
    """One of everything this module holds about a person."""
    UserContact.objects.create(
        user_id=user_id, email="u@example.com", phone="+45999"
    )
    UserNotificationSettings.objects.create(user_id=user_id, email_system=False)
    DevicePushToken.objects.create(
        user_id=user_id, token=f"tok-{user_id}", platform="ios"
    )
    NotificationDelivery.objects.create(
        event_id="evt-9", channel="email", recipient="u@example.com"
    )
    NotificationDelivery.objects.create(
        event_id="evt-9", channel="sms", recipient="+45999"
    )
    return NotificationLog.objects.create(
        user_id=user_id,
        notification_type="new_message",
        channel="email",
        status="sent",
        language="de",
        recipient="u@example.com",
        title="Hello Ada",
        body="You have a new message",
        error_message="550 no such user u@example.com",
    )


@pytest.mark.django_db
class TestErasure:
    def test_the_addressable_rows_are_destroyed(self):
        uid = uuid.uuid4()
        _seed(uid)

        erase_account(uid)

        assert not UserContact.objects.filter(user_id=uid).exists()
        assert not UserNotificationSettings.objects.filter(user_id=uid).exists()
        assert not DevicePushToken.objects.filter(user_id=uid).exists()

    def test_the_journal_survives_without_the_person(self):
        """A delivery audit trail with a hole in it is not an erasure, it is
        a missing record — so the row stays and every column that names or
        quotes the person goes, ``error_message`` included: a transport's
        reply routinely quotes the address back."""
        uid = uuid.uuid4()
        log = _seed(uid)

        erase_account(uid)

        log.refresh_from_db()
        assert log.status == "sent"
        assert log.notification_type == "new_message"
        assert log.user_id is None
        assert log.recipient == ""
        assert log.title == ""
        assert log.body == ""
        assert log.error_message == ""

    def test_delivery_claims_are_reached_through_the_contact(self):
        """The ledger is keyed by the raw address and has no ``user_id``, so
        the only link from the person to their claims is the contact row
        this erasure is about to destroy."""
        uid = uuid.uuid4()
        _seed(uid)

        counts = erase_account(uid)

        assert NotificationDelivery.objects.count() == 0
        assert counts["delivery_claims"] == 2

    def test_it_counts_what_it_removed(self):
        uid = uuid.uuid4()
        _seed(uid)

        counts = erase_account(uid)

        assert counts == {
            "contacts": 1,
            "push_tokens": 1,
            "settings": 1,
            "delivery_claims": 2,
            "parked_dispatches": 0,
            "inbox_items": 0,
            "deferred_deliveries": 0,
            "category_preferences": 0,
            "quiet_hours": 0,
            "log_rows_anonymized": 1,
        }

    def test_somebody_elses_rows_are_untouched(self):
        doomed = uuid.uuid4()
        kept = uuid.uuid4()
        _seed(doomed)
        UserContact.objects.create(user_id=kept, email="other@example.com")
        NotificationDelivery.objects.create(
            event_id="evt-9", channel="email", recipient="other@example.com"
        )

        erase_account(doomed)

        assert UserContact.objects.filter(user_id=kept).exists()
        assert NotificationDelivery.objects.filter(
            recipient="other@example.com"
        ).exists()


@pytest.mark.django_db
class TestTheReceipt:
    def test_it_receipts_with_counts(self, receipts):
        uid = uuid.uuid4()
        _seed(uid)
        correlation = uuid.uuid4()

        NOTIFICATIONS_OWNER.handle_erasure_requested(_request("account", uid, correlation))

        assert len(receipts) == 1
        payload = receipts[0].payload
        assert payload["correlation_id"] == str(correlation)
        assert payload["owner"] == GDPR_OWNER
        assert payload["subject_type"] == "account"
        assert payload["subject_key"] == str(uid)
        assert payload["counts"]["contacts"] == 1
        assert payload["counts"]["log_rows_anonymized"] == 1
        _validate(payload, "gdpr.section.erased")

    def test_a_redelivery_erases_nothing_and_still_receipts(self, receipts):
        """At-least-once delivery: the second copy must not leave the
        orchestrator's part unconfirmed, and must not claim a second
        erasure either."""
        uid = uuid.uuid4()
        _seed(uid)
        event = _request("account", uid)

        NOTIFICATIONS_OWNER.handle_erasure_requested(event)
        NOTIFICATIONS_OWNER.handle_erasure_requested(event)

        assert len(receipts) == 2
        assert receipts[1].payload["counts"] == {
            "contacts": 0,
            "push_tokens": 0,
            "settings": 0,
            "delivery_claims": 0,
            "parked_dispatches": 0,
            "inbox_items": 0,
            "deferred_deliveries": 0,
            "category_preferences": 0,
            "quiet_hours": 0,
            "log_rows_anonymized": 0,
        }

    def test_a_subject_type_we_do_not_claim_gets_no_receipt(self, receipts):
        """A notification is addressed to a person, never to a workspace. A
        receipt from an owner that erased nothing is worse than silence —
        the orchestrator counts it and finalizes."""
        NOTIFICATIONS_OWNER.handle_erasure_requested(_request("workspace", uuid.uuid4()))

        assert receipts == []

    def test_an_unusable_key_gets_no_receipt(self, receipts, caplog):
        with caplog.at_level("ERROR", logger="stapel_notifications.actions"):
            NOTIFICATIONS_OWNER.handle_erasure_requested(_request("account", "not-a-uuid"))

        assert receipts == []
        assert any("unusable" in r.message for r in caplog.records)

    def test_a_malformed_request_gets_no_receipt(self, receipts):
        NOTIFICATIONS_OWNER.handle_erasure_requested(
            types.SimpleNamespace(
                payload={"subject_type": "account"}, event_id="e9", service="gdpr"
            )
        )

        assert receipts == []


@pytest.mark.django_db
class TestDeprecatedUserDeletedPath:
    """``user.deleted`` fires alongside the new event until gdpr 0.6.0."""

    def test_it_erases_through_the_same_code(self):
        uid = uuid.uuid4()
        _seed(uid)

        NOTIFICATIONS_OWNER.handle_user_deleted(
            types.SimpleNamespace(payload={"user_id": uid}, event_id="e1")
        )

        assert not UserContact.objects.filter(user_id=uid).exists()

    def test_it_receipts_when_the_event_carries_a_correlation(self, receipts):
        """The silent-owner finding: this handler erased and said nothing,
        so a host still on the account-only protocol timed out."""
        uid = uuid.uuid4()
        _seed(uid)
        correlation = uuid.uuid4()

        NOTIFICATIONS_OWNER.handle_user_deleted(
            types.SimpleNamespace(
                payload={"user_id": str(uid), "correlation_id": str(correlation)},
                event_id="e1",
            )
        )

        assert len(receipts) == 1
        assert receipts[0].payload["correlation_id"] == str(correlation)
        assert receipts[0].payload["subject_type"] == "account"
        _validate(receipts[0].payload, "gdpr.section.erased")

    def test_without_a_correlation_it_erases_and_stays_quiet(self, receipts):
        uid = uuid.uuid4()
        _seed(uid)

        NOTIFICATIONS_OWNER.handle_user_deleted(
            types.SimpleNamespace(payload={"user_id": uid}, event_id="e1")
        )

        assert receipts == []


@pytest.mark.django_db
class TestTheProbe:
    def test_it_answers_with_owner_and_subject_types(self, alive):
        NOTIFICATIONS_OWNER.handle_owner_probe(
            types.SimpleNamespace(
                payload={"correlation_id": str(uuid.uuid4())},
                event_id="p1",
                service="gdpr",
            )
        )

        assert len(alive) == 1
        payload = alive[0].payload
        assert payload["owner"] == GDPR_OWNER
        assert payload["subject_types"] == list(GDPR_SUBJECT_TYPES)
        _validate(payload, "gdpr.owner.alive")

    def test_the_claimed_types_are_the_ones_the_eraser_handles(self):
        from stapel_notifications.erasure import ERASERS

        assert set(GDPR_SUBJECT_TYPES) == set(ERASERS)

    def test_it_is_answered_from_the_erasure_subscriber(self):
        """Co-location IS the contract: answering the probe from anywhere
        else would make ``alive`` a statement about a deployed container
        rather than about a consumed erasure path. One registration builds
        both handlers over one ``erase``, which is what keeps them
        together."""
        assert NOTIFICATIONS_OWNER.handle_owner_probe.stapel_gdpr_owner == GDPR_OWNER
        assert (
            NOTIFICATIONS_OWNER.handle_erasure_requested.stapel_gdpr_owner
            == GDPR_OWNER
        )
        assert NOTIFICATIONS_OWNER.erase is erase_subject

    def test_the_owner_name_is_the_providers_section(self):
        from stapel_notifications.gdpr import NotificationsGDPRProvider

        assert NotificationsGDPRProvider.section == GDPR_OWNER


@pytest.mark.django_db
class TestTheRegistration:
    """What ``apps.ready()`` put on the bus, and what one fan-out produces."""

    def test_the_owner_claims_the_account_and_nothing_else(self):
        assert registered_gdpr_owners()[GDPR_OWNER] == tuple(GDPR_SUBJECT_TYPES)

    def test_the_three_protocol_actions_are_subscribed(self):
        assert action_registry.handlers("gdpr.erasure.requested")
        assert action_registry.handlers("gdpr.owner.probe")
        # The deprecated account signal, until stapel-gdpr 0.6.0 drops it.
        assert action_registry.handlers("user.deleted")

    def test_boot_reports_no_second_answerer_and_no_stranded_section(self):
        """``manage.py check`` on this module's settings.

        ``gdpr.W012`` is core's bridge naming a library that answers the
        protocol by hand beside it; ``gdpr.E011`` is a registered provider
        nothing in the process answers for. This module must raise neither:
        one registration, one answerer, one receipt per part.
        """
        ids = {message.id for message in run_checks()}

        assert "stapel_core.gdpr.W012" not in ids
        assert "stapel_core.gdpr.E011" not in ids

    def test_one_fan_out_writes_exactly_one_receipt(self, receipts):
        """Every subscriber of the action, delivered as the bus delivers it.

        Core's provider bridge is subscribed too and would answer for a
        section nothing else claims — one part, two receipts, two deletions
        asserted where one happened.
        """
        uid = uuid.uuid4()
        _seed(uid)
        handlers = action_registry.handlers("gdpr.erasure.requested")

        failures = deliver_to_subscribers(_request("account", uid), handlers)

        assert failures == []
        assert len(receipts) == 1
        assert receipts[0].payload["owner"] == GDPR_OWNER
        assert receipts[0].payload["counts"]["contacts"] == 1

    def test_a_second_fan_out_removes_nothing_and_still_receipts(self, receipts):
        uid = uuid.uuid4()
        _seed(uid)
        handlers = action_registry.handlers("gdpr.erasure.requested")
        event = _request("account", uid)

        deliver_to_subscribers(event, handlers)
        deliver_to_subscribers(event, handlers)

        assert len(receipts) == 2
        assert receipts[1].payload["counts"]["contacts"] == 0
        assert receipts[1].payload["receipt_id"] == receipts[0].payload["receipt_id"]


class TestTheReceiptContractIsNotThisModulesSubset:
    """This module vendored a copy of `gdpr.section.erased` until 0.23.1.

    `stapel_core.comm` registers ONE schema per action name for the whole
    process, so whichever copy a service loaded became the contract for every
    emitter in it. This module's copy pinned `owner` to
    `{"const": "notifications"}` and required four fields core leaves optional
    — so in any service that loaded it, a receipt from a different owner was
    rejected. The receipt is emitted inside the erasure's own transaction, so
    the rejection rolled the erasure back while the orchestrator counted a
    success.
    """

    def test_another_owners_receipt_validates(self):
        """The one the vendored copy refused."""
        _validate(
            {
                "correlation_id": "c1",
                "owner": "identity_mirror:svc-notifications",
                "subject_type": "account",
                "subject_key": "u1",
                "receipt_id": "identity_mirror:account:u1:c1",
                "counts": {"identity_mirror": 1},
            },
            "gdpr.section.erased",
        )

    def test_the_legacy_account_only_form_validates(self):
        """Owners still on {user_id, service} must not be refused either."""
        _validate(
            {"correlation_id": "c1", "user_id": "u1", "service": "notifications"},
            "gdpr.section.erased",
        )

    def test_this_module_ships_no_copy_of_cores_facts(self):
        for action in ("gdpr.section.erased", "gdpr.owner.alive"):
            assert not (SCHEMAS / "emits" / f"{action}.json").exists(), (
                f"{action} is emitted by stapel_core, which ships its schema. "
                f"A copy here becomes the contract for every emitter in any "
                f"service that loads it."
            )
