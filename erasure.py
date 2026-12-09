"""Subject-scoped erasure — what this module removes, and how it is counted.

stapel-gdpr 0.5.0 made the subject of an erasure a parameter. This module
holds data about exactly one subject: the ``account``. Notifications are
addressed to a person, never partitioned by workspace or entity, so there is
no second subject to claim — and claiming one this module cannot erase would
be worse than claiming none, because the orchestrator would then wait for a
receipt that means nothing.

:func:`erase_account` is idempotent (delivery is at-least-once) and returns a
``counts`` dict, which is the difference between an owner saying "it ran" and
an owner saying what it did.
"""
from __future__ import annotations

import logging

from django.db import transaction

logger = logging.getLogger(__name__)

#: The name this module answers to in ``STAPEL_GDPR["DATA_OWNERS"]`` — the
#: same name the in-process provider has always registered as, so a host
#: that already declares this owner needs no settings change.
GDPR_OWNER = "notifications"

#: The subject types this module claims.
GDPR_SUBJECT_TYPES = ("account",)

#: Log columns that carry the person rather than the delivery. ``recipient``
#: and ``user_id`` are the identifiers; ``title``/``body`` quote what was
#: written TO them; ``error_message`` is a transport's reply, which routinely
#: quotes the address back ("550 no such user <...>").
_LOG_SCRUB = {
    "recipient": "",
    "user_id": None,
    "title": "",
    "body": "",
    "error_message": "",
}


@transaction.atomic
def erase_account(user_id, *, contacts=()) -> dict[str, int]:
    """Erase everything this module holds about one account.

    Two shapes, deliberately different:

    * The **addressable** rows — contact, push tokens, per-channel settings —
      are destroyed. Nothing is left that could reach the person again.
    * The **journal** is anonymised, not deleted: a delivery audit trail is
      the answer to "did this deployment mail that person about that", and a
      hole in it is not an erasure, it is a missing record. The identifiers
      and every column that quotes the person go; the fact that a
      notification of some type went out on some channel stays.

    ``NotificationDelivery`` is the exception inside that rule. Its rows are
    keyed by the raw ``recipient`` address and carry no ``user_id`` at all,
    so they cannot be anonymised — blanking the address would collide on the
    claim's uniqueness constraint. They are looked up through the person's
    addresses and removed. Removing a claim re-opens that delivery: if the
    same event is redelivered later, it can be sent again. For the account's
    own contact that cannot happen, because the contact is deleted in the
    same transaction. For an address passed in ``contacts`` or shared with
    another account, it can.

    Journal rows written to a bare address — no ``user_id`` (a one-time code
    sent by SMS or flash call before sign-in, a letter to a raw number) — are
    found by that address and anonymised the same way. The provider's
    delivery id (``provider_ref``) goes too, on these rows and on the
    account's own: it names the person at the provider. The addresses are
    the account's ``UserContact`` plus ``contacts``, an optional list of
    further phone numbers or e-mail addresses the caller knows the person
    used (an auth service erasing an account passes the numbers it
    verified).

    Every address is matched only on its own channel family: a phone on
    ``sms`` and ``flash_call`` (verbatim and canonical), an e-mail on
    ``email`` (verbatim and lower-cased), a Telegram chat id on ``telegram``.
    A chat id that happens to spell somebody's phone number therefore
    never touches that person's SMS. Rows that belong to another account
    (``user_id`` set) are never matched by address.
    """
    from .models import (
        CategoryPreference,
        DeferredDelivery,
        DevicePushToken,
        InboxItem,
        NotificationDelivery,
        NotificationLog,
        ParkedDispatch,
        QuietHours,
        UserContact,
        UserNotificationSettings,
    )

    # Read the addresses before the row that holds them is destroyed — this
    # is the only link from the person to their delivery claims.
    addresses = _addresses_by_family(
        UserContact.objects.filter(user_id=user_id), contacts)
    by_address = _match_by_address(addresses)
    deliveries = 0
    if by_address is not None:
        deliveries, _ = NotificationDelivery.objects.filter(by_address).delete()

    # Deleted outright, never anonymised: a parked dispatch holds the
    # caller's raw template variables (the only thing it can be rendered
    # from later), so there is nothing in it worth keeping about a person
    # who asked to be forgotten — and an erasure that left it would leave a
    # letter queued for an address that is being destroyed in the same
    # transaction.
    parked, _ = ParkedDispatch.objects.filter(user_id=user_id).delete()
    # The inbox is the person's copy of what they were told — theirs, not an
    # audit trail of ours (the journal below is that), so it goes. Held
    # deliveries carry raw variables and would reach the person again.
    inbox, _ = InboxItem.objects.filter(user_id=user_id).delete()
    deferred, _ = DeferredDelivery.objects.filter(user_id=user_id).delete()
    switches, _ = CategoryPreference.objects.filter(user_id=user_id).delete()
    quiet, _ = QuietHours.objects.filter(user_id=user_id).delete()
    contacts, _ = UserContact.objects.filter(user_id=user_id).delete()
    tokens, _ = DevicePushToken.objects.filter(user_id=user_id).delete()
    settings, _ = UserNotificationSettings.objects.filter(user_id=user_id).delete()
    logs = _anonymise(NotificationLog, NotificationLog.objects.filter(user_id=user_id))
    if by_address is not None:
        # Only account-less rows: another account's rows to a shared number
        # are that account's, and its own erasure answers for them.
        logs += _anonymise(NotificationLog, NotificationLog.objects.filter(
            by_address, user_id__isnull=True))

    return {
        "contacts": int(contacts),
        "push_tokens": int(tokens),
        "settings": int(settings),
        "delivery_claims": int(deliveries),
        "parked_dispatches": int(parked),
        "inbox_items": int(inbox),
        "deferred_deliveries": int(deferred),
        "category_preferences": int(switches),
        "quiet_hours": int(quiet),
        "log_rows_anonymized": int(logs),
    }


#: Which channels an address of each kind can be the recipient on.
_CHANNEL_FAMILIES = {
    "phone": ("sms", "flash_call"),
    "email": ("email",),
    "telegram": ("telegram",),
}

#: Recipients that are not an address: the journal's placeholder for a row
#: that had none, and the blank an earlier erasure left.
_NOT_ADDRESSES = {"", "unknown"}


def _addresses_by_family(user_contacts, contacts) -> dict[str, set[str]]:
    """``{family: addresses}`` from the account's contacts and the caller's."""
    from .channels.sms import canonical_phone

    found = {family: set() for family in _CHANNEL_FAMILIES}

    def phone(value):
        found["phone"].update({value, canonical_phone(value) or ""})

    def email(value):
        found["email"].update({value, value.lower()})

    for contact in user_contacts:
        if contact.phone:
            phone(contact.phone)
        if contact.email:
            email(contact.email)
        if contact.telegram_chat_id:
            found["telegram"].add(str(contact.telegram_chat_id))
    for value in contacts or ():
        value = str(value or "").strip()
        if not value:
            continue
        (email if "@" in value else phone)(value)
    for values in found.values():
        values.difference_update(_NOT_ADDRESSES)
        values.discard(None)
    return found


def _match_by_address(addresses: dict[str, set[str]]):
    """A ``Q`` matching (channel family, recipient), or ``None`` for nothing."""
    from django.db.models import Q

    match = None
    for family, values in addresses.items():
        if not values:
            continue
        clause = Q(channel__in=_CHANNEL_FAMILIES[family], recipient__in=sorted(values))
        match = clause if match is None else match | clause
    return match


def _anonymise(NotificationLog, rows) -> int:
    """Blank the person's columns on *rows*; a flash call also loses its
    ``provider_ref``. ``update()``, not ``save()``: nothing may re-merge it."""
    for pk, data in rows.filter(channel="flash_call").values_list("pk", "data"):
        if isinstance(data, dict) and "provider_ref" in data:
            NotificationLog.objects.filter(pk=pk).update(
                data={k: v for k, v in data.items() if k != "provider_ref"})
    return rows.update(**_LOG_SCRUB)


#: subject_type -> the callable that erases it.
ERASERS = {"account": erase_account}


def erase_subject(subject_type: str, subject_key, workspace_id=None) -> dict[str, int] | None:
    """Erase one subject. ``None`` for a type this module does not claim.

    The shape :func:`stapel_core.gdpr.register_gdpr_owner` calls, and the
    contract it states: ``None`` receipts nothing, because an erasure the
    orchestrator opened no part for is not this owner's to confirm.

    ``workspace_id`` is accepted and ignored — a person's contacts, devices
    and preferences are not partitioned by workspace, so narrowing by one
    would leave their rows behind.
    """
    eraser = ERASERS.get(subject_type)
    if eraser is None:
        return None
    return eraser(subject_key)
