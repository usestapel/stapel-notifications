"""Action subscriptions of the notifications module.

Handlers must be idempotent: delivery is at-least-once (outbox retries,
broker redelivery).

The erasure protocol is not written here. ``apps.ready()`` registers this
module as a data owner with :func:`stapel_core.gdpr.register_gdpr_owner`,
which subscribes ``gdpr.erasure.requested``, ``gdpr.owner.probe`` and the
deprecated ``user.deleted`` around
:func:`~stapel_notifications.erasure.erase_subject` — one implementation of
the protocol for the fleet, and the probe still answered from the subscriber
that erases.

The account life cycle is still answered as a pair — that registration
erases on ``user.deleted``, ``user.merged`` below re-parents — which core
0.52.x requires of every subscriber of either
(``stapel_core.lifecycle.E001``).
"""
import logging

from django.core.exceptions import ValidationError

from stapel_core.comm import on_action

logger = logging.getLogger(__name__)


def _carry_keyed_rows(model, key_field, scope, event_id_of, from_user_id,
                      into_user_id) -> int:
    """Move a guest's rows that are unique per ``(user, *scope, key)``.

    Rows are compared by the key in today's format, so a row stored under the
    typeless event key (``inbox.untyped_event_key``) and its typed twin are
    one, and two types behind one typeless key are two. A carried typeless
    row is rewritten, or it would collide with the survivor's.
    """
    from .inbox import canonical_key

    def identity(row):
        key = canonical_key(
            getattr(row, key_field), row.notification_type, event_id_of(row),
        )
        return (*(getattr(row, name) for name in scope), key)

    seen = {identity(row) for row in model.objects.filter(user_id=into_user_id).iterator()}
    drop, rekey = [], []
    rows = list(model.objects.filter(user_id=from_user_id))
    # Of two twins the typed one is kept.
    rows.sort(key=lambda row: identity(row)[-1] != getattr(row, key_field))
    for row in rows:
        ident = identity(row)
        if ident in seen:
            drop.append(row.pk)
            continue
        seen.add(ident)
        if ident[-1] != getattr(row, key_field):
            rekey.append((row.pk, ident[-1]))
    model.objects.filter(pk__in=drop).delete()
    for pk, key in rekey:
        model.objects.filter(pk=pk).update(**{key_field: key})
    return model.objects.filter(user_id=from_user_id).update(user_id=into_user_id)


@on_action("user.merged")
def handle_user_merged(event):
    """Carry a merged-away account's notification data to the survivor.

    stapel-auth absorbs an anonymous guest into an existing account and then
    DELETES the guest row. Nothing here is an FK — every user column is a
    bare ``UUIDField`` — so the rows are not cascaded away; they are
    stranded, addressed to an account that can no longer sign in. The person
    signs in and their bell is empty, their device stops receiving pushes,
    and the preferences they set moments earlier are gone.

    Four models carry a user, and they do NOT all move the same way:

    * ``NotificationLog`` — **re-parented**. The feed is the person's own
      history and their unread count; ``user_id`` carries no uniqueness, so
      this is a plain bulk update.
    * ``DevicePushToken`` — **re-parented**. The same physical device is now
      the survivor's. ``token`` is unique across the whole table, not per
      user, so two rows for one device cannot exist and nothing can collide.
    * ``UserNotificationSettings`` — **survivor wins**. ``user_id`` is the
      primary key: one row per person, and a merge is the case where both
      have one. The survivor's preferences are an account's settled choices;
      a guest session's are not allowed to overwrite them, so the guest's row
      is dropped. It is carried over only when the survivor has no row at
      all, where it is the person's most recent explicit choice and the
      alternative is silently reverting them to defaults.
    * ``UserContact`` — **dropped, never carried**. ``user_id`` is the
      primary key here too, but this table is a *projection of auth*, not
      this module's own data: the survivor's address arrives on their own
      contact sync and is authoritative. Re-parenting a guest's row onto an
      account with no synced contact yet would file a stale address under
      the survivor's id and then write to it — sending a person's
      notifications somewhere they do not own. A projection is repaired by
      its source, not by a consumer's guess.

    ``NotificationDelivery`` and ``TranslationCache`` name no user.
    Delivery claims are keyed by ``(event_id, channel, recipient,
    template_version)`` — the address, which a merge does not change — so
    there is nothing there to move and no double-send to cause.

    Idempotent: a redelivery finds nothing left under the guest and reports
    zeroes. There is no "survivor not projected yet" case to retry, unlike
    the modules that hold a real FK — a ``UUIDField`` needs no user row to
    exist before it can be written.
    """
    from django.db import transaction

    from .models import (
        CategoryPreference,
        DeferredDelivery,
        DevicePushToken,
        InboxItem,
        NotificationLog,
        ParkedDispatch,
        QuietHours,
        UserContact,
        UserNotificationSettings,
    )

    payload = event.payload or {}
    from_user_id = payload.get("from_user_id")
    into_user_id = payload.get("into_user_id")
    if not from_user_id or not into_user_id:
        logger.error(
            "user.merged without from/into user id: %s",
            getattr(event, "event_id", "?"),
        )
        return
    if str(from_user_id) == str(into_user_id):
        return

    try:
        with transaction.atomic():
            logs = NotificationLog.objects.filter(user_id=from_user_id).update(
                user_id=into_user_id
            )
            # One row per installation and account: where both accounts hold
            # the same installation, its most recently registered row wins.
            shared = set(DevicePushToken.objects.filter(
                user_id=from_user_id, device_id__isnull=False,
            ).values_list("device_id", flat=True)) & set(DevicePushToken.objects.filter(
                user_id=into_user_id, device_id__isnull=False,
            ).values_list("device_id", flat=True))
            for device_id in shared:
                rows = DevicePushToken.objects.filter(
                    user_id__in=[from_user_id, into_user_id], device_id=device_id,
                ).order_by("-updated_at", "-pk")
                newest = rows.first()
                rows.exclude(pk=newest.pk).delete()
            tokens = DevicePushToken.objects.filter(user_id=from_user_id).update(
                user_id=into_user_id
            )
            # One row per person, so the merge is a choice, not an update.
            settings_kept = 0
            if not UserNotificationSettings.objects.filter(
                user_id=into_user_id
            ).exists():
                settings_kept = UserNotificationSettings.objects.filter(
                    user_id=from_user_id
                ).update(user_id=into_user_id)
            else:
                UserNotificationSettings.objects.filter(
                    user_id=from_user_id
                ).delete()
            # Auth owns this row; the survivor's own sync fills it.
            contacts, _ = UserContact.objects.filter(user_id=from_user_id).delete()
            # Re-parented, unlike the contact above. A parked dispatch is
            # this module's own row, not a projection: it is a letter the
            # SAME PERSON is still owed ("you paid", "your file is ready"),
            # and the account they are owed it on is now the survivor. Its
            # uniqueness is on log_id, which a merge does not touch, so
            # nothing can collide. Dropping it would make a merge the one
            # way to lose a receipt.
            parked = ParkedDispatch.objects.filter(
                user_id=from_user_id
            ).update(user_id=into_user_id)
            # The inbox is the person's own history, like the feed: carried.
            # A notification the survivor already holds is the same one
            # twice — the survivor's copy stays.
            inbox = _carry_keyed_rows(
                InboxItem, "idempotency_key", (), lambda row: row.event_id,
                from_user_id, into_user_id,
            )
            # Held deliveries are owed to the same person: carried, the
            # survivor's copy of a duplicate wins.
            _carry_keyed_rows(
                DeferredDelivery, "key", ("channel",),
                lambda row: (row.request or {}).get("event_id"),
                from_user_id, into_user_id,
            )
            # Switches and the quiet-hours window are choices: the survivor's
            # settled ones win, a guest's fill only what the survivor never set.
            for pref in CategoryPreference.objects.filter(user_id=from_user_id):
                if not CategoryPreference.objects.filter(
                    user_id=into_user_id, scope_key=pref.scope_key,
                    category=pref.category, channel=pref.channel,
                ).exists():
                    CategoryPreference.objects.filter(pk=pref.pk).update(
                        user_id=into_user_id
                    )
            CategoryPreference.objects.filter(user_id=from_user_id).delete()
            settled = QuietHours.objects.select_for_update().filter(user_id=into_user_id).first()
            if settled is None:
                QuietHours.objects.filter(user_id=from_user_id).update(
                    user_id=into_user_id
                )
            else:
                carried = QuietHours.objects.filter(user_id=from_user_id).first()
                if carried is not None and carried.modes:
                    settled.modes = {**carried.modes, **(settled.modes or {})}
                    settled.save(update_fields=["modes"])
                QuietHours.objects.filter(user_id=from_user_id).delete()
    except (TypeError, ValueError, ValidationError):
        # A UUIDField raises ValidationError — NOT a ValueError — for an id
        # that is not a UUID, and an id that cannot address a row here names
        # nothing. Saying so quietly beats a redelivery loop over a payload
        # no retry can fix.
        logger.error(
            "user.merged with unusable user ids: %s",
            getattr(event, "event_id", "?"),
        )
        return

    logger.info(
        "user.merged %s -> %s: %s log row(s), %s push token(s), %s settings "
        "row(s), %s parked dispatch(es), %s inbox item(s) carried over, %s "
        "guest contact row(s) dropped",
        from_user_id, into_user_id, logs, tokens, settings_kept, parked,
        inbox, contacts,
    )


@on_action("user.contact.changed")
def handle_user_contact_changed(event):
    """Mirror the account's deliverable address — the projection's apply half.

    ``UserContact`` is a projection of auth, and this is the only writer of
    it that belongs in this module. The producer is one observer in
    ``stapel_auth.contact_projection``, which fires on every write that
    establishes or changes an address: registration, OAuth first login, a
    guest upgrade, an authenticator change, an admin edit, a shell.

    **The history is the reason this handler exists at all.** The fact used
    to travel only on the pre-comm Kafka topic
    ``stapel.auth.user-contact-changed``, produced by exactly one auth flow
    (change-my-address) — so on a Google-first deployment the topic carried
    literally nothing and the mirror stayed empty while every account had an
    e-mail. The transport is now the transactional outbox, like every other
    fact this fleet moves; ``manage.py consume_contacts`` still reads the
    legacy topic and remains correct for a deployment that has not caught
    up, and both paths land in this same idempotent upsert.

    ``email``/``phone`` are written whenever the key is present, including
    when it is empty: an account that gave up an address must stop being
    written to there, and treating "" as "no information" is how a mirror
    keeps mailing a mailbox its owner abandoned. A fresh sync also
    REACTIVATES a contact soft-deactivated during an account-closure grace
    period, matching the legacy consumer.

    Idempotent by construction (update_or_create), which at-least-once
    delivery requires.
    """
    from .models import UserContact

    payload = event.payload or {}
    user_id = payload.get("user_id")
    if not user_id:
        logger.error(
            "user.contact.changed without user_id: %s",
            getattr(event, "event_id", "?"),
        )
        return

    defaults = {}
    for key in ("email", "phone", "telegram_chat_id"):
        if key in payload:
            defaults[key] = str(payload[key] or "")
    if not defaults:
        return
    defaults["is_active"] = True
    defaults["closure_paused_at"] = None

    try:
        _obj, created = UserContact.objects.update_or_create(
            user_id=user_id, defaults=defaults,
        )
    except (TypeError, ValueError, ValidationError):
        # A UUIDField raises ValidationError for an id that is not a UUID,
        # and an id that addresses no row names nobody. Saying so quietly
        # beats a redelivery loop over a payload no retry can fix.
        logger.error(
            "user.contact.changed with an unusable user id: %s",
            getattr(event, "event_id", "?"),
        )
        return
    # Counts and ids only — never the address itself.
    logger.info(
        "contact mirrored for user %s (%s)",
        user_id, "created" if created else "updated",
    )


def _closure_user_id(event, name):
    """The event's user id as a UUID, or None (logged) for an unusable one."""
    import uuid

    raw = (event.payload or {}).get("user_id")
    if not raw:
        logger.error("%s event without user_id: %s", name, event.event_id)
        return None
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        logger.error("%s event with an unusable user_id: %s", name, event.event_id)
        return None


@on_action("user.deletion_initiated")
def handle_user_deletion_initiated(event):
    """Account-closure grace period started: stop notifying the user.

    Soft and reversible — the contact and the push tokens are only
    deactivated, not erased (full erasure stays on ``user.deleted``). Each
    row deactivated here is stamped ``closure_paused_at`` so
    ``user.deletion_cancelled`` turns back on exactly these rows and never a
    token the push provider rejected or a contact deactivated for another
    reason.
    """
    from django.utils import timezone

    from .models import DevicePushToken, UserContact

    user_id = _closure_user_id(event, "user.deletion_initiated")
    if user_id is None:
        return
    now = timezone.now()
    contacts = UserContact.objects.filter(user_id=user_id, is_active=True).update(
        is_active=False, closure_paused_at=now,
    )
    tokens = DevicePushToken.objects.filter(user_id=user_id, is_active=True).update(
        is_active=False, closure_paused_at=now,
    )
    logger.info(
        "deactivated %d contact(s) and %d push token(s) for user %s "
        "(deletion grace period)", contacts, tokens, user_id,
    )


@on_action("user.deletion_cancelled")
def handle_user_deletion_cancelled(event):
    """Account closure cancelled: undo exactly what the grace period paused.

    Idempotent: a redelivery finds no row still stamped and changes nothing.
    """
    from .models import DevicePushToken, UserContact

    user_id = _closure_user_id(event, "user.deletion_cancelled")
    if user_id is None:
        return
    contacts = UserContact.objects.filter(
        user_id=user_id, closure_paused_at__isnull=False,
    ).update(is_active=True, closure_paused_at=None)
    tokens = DevicePushToken.objects.filter(
        user_id=user_id, closure_paused_at__isnull=False,
    ).update(is_active=True, closure_paused_at=None)
    logger.info(
        "reactivated %d contact(s) and %d push token(s) for user %s "
        "(account closure cancelled)", contacts, tokens, user_id,
    )


@on_action("profile.changed")
def handle_profile_changed(event):
    """A recipient's channel switches changed in profiles (incl. unsubscribe).

    The same function as the legacy ``consume_profiles`` topic command, so
    a monolith (no consumer process) and a fleet apply one rule.
    """
    from .intake import sync_profile_preferences

    sync_profile_preferences(event.payload or {})


@on_action("translations.changed")
def handle_translations_changed(event):
    """Refresh cached ``notification.*`` translations on invalidation.

    The event is a thin invalidation ({language, keys_changed}); the values
    are pulled through the ``translate.resolve`` comm Function. Errors
    propagate so at-least-once delivery retries the sync.
    """
    from .translations import resolve_and_cache

    language = event.payload.get("language")
    keys_changed = event.payload.get("keys_changed") or []
    keys = [
        k for k in keys_changed
        if isinstance(k, str) and k.startswith("notification.")
    ]
    if not language or not keys:
        return
    resolve_and_cache(keys, language)


@on_action("user.session_revoked")
@on_action("user.session_expired")
def handle_user_session_ended(event):
    """A session ended — revoked (sign-out, revoke from another device, admin
    action) or expired: its handset stops receiving this account's pushes.

    Deletes the device rows that session registered (``session_id``, see
    ``device_binding``). Unbound rows (registered before the binding existed,
    or by a client that declared no session) are left alone — they are
    removed by unregister, erasure or the provider rejecting the token.
    Scoped by ``user_id`` as well, so an event can only ever reach the rows
    of the account it names.

    Idempotent: a redelivery finds nothing left and deletes nothing.
    """
    from .models import DevicePushToken

    payload = event.payload or {}
    user_id = payload.get("user_id")
    session_id = payload.get("session_id")
    if not user_id or not session_id:
        logger.error(
            "%s without user_id/session_id: %s",
            getattr(event, "event_type", "session event"),
            getattr(event, "event_id", "?"),
        )
        return
    try:
        deleted, _ = DevicePushToken.objects.filter(
            user_id=user_id, session_id=str(session_id),
        ).delete()
    except (TypeError, ValueError, ValidationError):
        logger.error(
            "%s with an unusable user id: %s",
            getattr(event, "event_type", "session event"),
            getattr(event, "event_id", "?"),
        )
        return
    logger.info(
        "%s: %d push device(s) of session %s (user %s) removed",
        getattr(event, "event_type", "session ended"), deleted, session_id, user_id,
    )
