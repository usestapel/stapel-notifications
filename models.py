"""Models for stapel-notifications service."""

import uuid

from django.db import models

# The light declaration module, not the package root — models load during
# app population (see stapel_core.django.outbox.models for the precedent).
from stapel_core.access.declaration import access


class UserNotificationSettings(models.Model):
    """Per-user channel preferences, synced from profiles.

    Holds no language. It used to mirror ``app_language`` /
    ``auto_detected_language`` here, and the mirror never filled once in its
    lifetime — so every recipient was silently written to in the SENDER's
    language. The language is now ASKED of the module that owns it, at send
    time, through the ``profiles.language`` comm Function (see language.py):
    a call either answers or raises, where a mirror answers ``None`` both
    for "chose nothing" and for "the sync never ran".
    """

    user_id = models.UUIDField(primary_key=True)
    email_messages = models.BooleanField(default=True)
    email_system = models.BooleanField(default=True)
    push_messages = models.BooleanField(default=True)
    push_system = models.BooleanField(default=True)
    sms_messages = models.BooleanField(default=True)
    sms_system = models.BooleanField(default=True)
    telegram_messages = models.BooleanField(default=True)
    telegram_system = models.BooleanField(default=True)
    #: Switches for channels this library does not ship. The concrete
    #: columns above are a closed set — they are columns — so a host that
    #: registers a channel through STAPEL_NOTIFICATIONS["CHANNELS"] has
    #: nowhere to put "this recipient turned the webhook off". Keys are the
    #: same "<channel>_<group>" pairs, values booleans; a missing key means
    #: the built-ins' own default, opted in. Read by services._should_send,
    #: which refuses to send on a preference it cannot read.
    channel_preferences = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User Notification Settings"
        verbose_name_plural = "User Notification Settings"

    def __str__(self):
        return f"Settings({self.user_id})"


class UserContact(models.Model):
    """User contact info synced from auth via Kafka."""

    user_id = models.UUIDField(primary_key=True)
    email = models.CharField(max_length=255, blank=True, default="")
    phone = models.CharField(max_length=20, blank=True, default="")
    telegram_chat_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "Telegram chat id this user can be written to — the address of "
            "the telegram channel, the exact counterpart of email/phone. A "
            "numeric id (the value a bot reads off an incoming update), not "
            "an @username: a username can be changed by its owner and a bot "
            "cannot open a conversation from one."
        ),
    )
    is_active = models.BooleanField(
        default=True,
        help_text=(
            "Soft-deactivated during an account-closure grace period "
            "(user.deletion_initiated); reactivated by the next contact sync. "
            "Inactive contacts are not used as notification recipients."
        ),
    )
    closure_paused_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Set when the account-closure grace period deactivated this row; "
            "user.deletion_cancelled reactivates exactly the stamped rows."
        ),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User Contact"
        verbose_name_plural = "User Contacts"

    def __str__(self):
        return f"Contact({self.user_id})"


@access.ops  # pure sync cache: populated only by translate.resolve / sync_translations, never staff-authored (AS-5)
class TranslationCache(models.Model):
    """Notification translation keys synced from translate via Kafka."""

    key = models.CharField(
        max_length=255, primary_key=True, help_text="e.g. notification.otp_code.heading"
    )
    values = models.JSONField(
        default=dict, help_text='{"en": "Your verification code", "de": "..."}'
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Translation Cache"
        verbose_name_plural = "Translation Cache"

    def __str__(self):
        return self.key


#: The one channel whose journal rows carry library facts (code_delivery.py).
FLASH_CALL_CHANNEL = "flash_call"


@access.ops  # delivery/audit journal: written by services.py, read-only in admin (AS-5)
class NotificationLog(models.Model):
    """Tracks every notification sent/attempted. Also serves as feed for push."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    user_id = models.UUIDField(null=True, db_index=True)
    notification_type = models.CharField(max_length=50, db_index=True)
    channel = models.CharField(max_length=10)  # email | push | sms | telegram
    status = models.CharField(max_length=10)  # sent | failed | skipped
    language = models.CharField(max_length=5, default="en")
    recipient = models.CharField(max_length=255)
    # Feed-displayable fields (stored at send time for push notifications)
    title = models.CharField(max_length=255, blank=True, default="")
    body = models.TextField(blank=True, default="")
    data = models.JSONField(
        default=dict,
        help_text=(
            "Declared telemetry only — deep link, notification_type, "
            "language_source, event_id. Deny-by-default: see telemetry.py."
        ),
    )
    error_message = models.TextField(blank=True, default="")
    reason = models.CharField(
        max_length=40,
        blank=True,
        default="",
        # The database default lets a process still running the release
        # before 0.32.0 insert a row without this column (rolling deploy).
        db_default="",
        help_text=(
            "Machine reason for a row that is not a plain delivery: "
            "category_muted, quiet_hours, rate_limited, provider_unconfigured, "
            "no_address, preference_off, provider_failed; on a sent push row "
            "devices_denied (every device reported permission denied). Empty "
            "on a plain sent row and on rows written before 0.32.0. See "
            "outcomes.py."
        ),
    )
    device_count = models.IntegerField(
        null=True,
        blank=True,
        help_text=(
            "How many devices a push actually reached. NULL on every other "
            "channel, and on push rows written before 0.22.0. 0 means the row "
            "is in the in-app feed and NO handset was reached — a state "
            "status='sent' cannot express and used to hide. Split delivery "
            "dashboards on this: status='sent' answers 'is it in the feed', "
            "device_count > 0 answers 'did it leave the building'."
        ),
    )
    device_outcomes = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "Per-device result of a push: a list of {device, platform, "
            "outcome[, error]} where outcome is sent, denied (the device "
            "reported permission=denied), deactivated (the provider rejected "
            "the token for good) or failed (a transient or unknown error; "
            "the row stays active). NULL on every other channel, on rows "
            "written before 0.35.0 and for a custom provider that reports "
            "only a count."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When the recipient marked this feed row read (POST feed/read/). "
            "NULL means unread, and unread is the only state a feed row is "
            "born in — the column is about the RECIPIENT's attention, not "
            "about delivery, which `status` already records. Only push rows "
            "are ever read: those are the ones GET feed/ returns."
        ),
    )

    def save(self, *args, **kwargs):
        """The journal filters itself, at the table's own boundary.

        Putting the rule here rather than only at the call site in
        ``services`` is what makes it a property of the TABLE: a host
        writing its own delivery row, a future channel, and a data migration
        all get the same guarantee, and no future call site can opt out of
        it by forgetting. ``title``/``body`` are rendered copy a human reads
        back in the feed, so they are only stripped of credential carriers,
        not filtered by key.
        """
        from .telemetry import redact_text

        self.data = self.filtered_data()
        self.title = redact_text(self.title)
        self.body = redact_text(self.body)
        super().save(*args, **kwargs)

    def filtered_data(self) -> dict:
        """``data`` as the journal keeps it: the filter, then the library's
        own facts. Every path that rewrites ``data`` goes through this —
        ``save()`` and the bulk ``scrub_notification_logs`` command alike."""
        from .telemetry import library_facts, scrub_data

        data = scrub_data(self.notification_type, self.data)
        if self.channel == FLASH_CALL_CHANNEL:
            data.update(library_facts(self.library_facts))
        return data

    @property
    def library_facts(self) -> dict:
        """Facts this library writes about the delivery itself (a provider's
        delivery id), merged into ``data`` after the filter. Set through
        ``NotificationLog(library_facts=...)``; a value placed in ``data``
        directly is filtered like any other key.

        A row read back keeps the facts the library wrote when it saved it,
        so a later ``save()`` (contact_gap's replay, the scrub command) does
        not drop them. They are taken from the row AS STORED — the loaded
        values, or the database when ``channel``/``data`` were deferred —
        never from ``data`` as edited since, and only on a flash-call row:
        on any other channel the same keys came from declared telemetry and
        stay under its rule."""
        if not hasattr(self, "_library_facts"):
            self._library_facts = self._stored_library_facts()
        return self._library_facts

    @library_facts.setter
    def library_facts(self, value) -> None:
        self._library_facts = dict(value or {})

    def _stored_library_facts(self) -> dict:
        from .telemetry import LIBRARY_FACT_KEYS

        if getattr(self, "_stored_channel", FLASH_CALL_CHANNEL) != FLASH_CALL_CHANNEL:
            return {}  # loaded on another channel: no facts, no query
        stored = getattr(self, "_stored_row", None)
        if stored is None and self.pk is not None and not self._state.adding:
            # Loaded with channel or data deferred, or refreshed since: ask
            # the table. One query, only for a row that may be a flash call
            # (a loop over many such rows pays it per row: load channel and
            # data with the rows when that matters).
            stored = type(self)._base_manager.filter(pk=self.pk).values_list(
                "channel", "data").first()
        if not stored:
            return {}
        channel, data = stored
        if channel != FLASH_CALL_CHANNEL or not isinstance(data, dict):
            return {}
        return {k: data[k] for k in LIBRARY_FACT_KEYS if k in data}

    def _forget_stored_row(self) -> None:
        for attr in ("_stored_row", "_stored_channel", "_library_facts"):
            self.__dict__.pop(attr, None)

    def refresh_from_db(self, *args, **kwargs):
        # The snapshot describes the row as it was loaded; after a refresh the
        # table is the truth again (an erasure may have run meanwhile).
        super().refresh_from_db(*args, **kwargs)
        self._forget_stored_row()

    @classmethod
    def from_db(cls, db, field_names, values, **kwargs):
        instance = super().from_db(db, field_names, values, **kwargs)
        loaded = instance.__dict__
        if "channel" in loaded:
            instance._stored_channel = loaded["channel"]
            if "data" in loaded:
                data = loaded["data"]
                # A copy: an in-place edit of row.data must not rewrite history.
                instance._stored_row = (loaded["channel"],
                                        dict(data) if isinstance(data, dict) else data)
        return instance

    class Meta:
        verbose_name = "Notification Log"
        verbose_name_plural = "Notification Logs"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["user_id", "-created_at"],
                name="notif_user_created_idx",
            ),
            # The unread count is read on EVERY feed page (it is part of the
            # envelope), so it must not be a scan of the recipient's whole
            # journal. Partial on the unread rows: the set that shrinks as a
            # person reads, which is the set the count walks.
            models.Index(
                fields=["user_id"],
                condition=models.Q(read_at__isnull=True),
                name="notif_user_unread_idx",
            ),
        ]

    def __str__(self):
        return f"{self.notification_type}/{self.channel} → {self.recipient} ({self.status})"


@access.ops  # delivery ledger: written by services.py, read-only in admin (AS-5)
class NotificationDelivery(models.Model):
    """One row per delivery this deployment has claimed or completed.

    The idempotency key, moved out of a check-then-act on the journal.
    ``process_notification`` used to ask ``NotificationLog.objects.filter(
    data__event_id=..., status="sent").exists()`` before doing anything,
    which is wrong twice:

    * **Not atomic.** Two consumers handed the same event by an at-least-once
      broker both read "no row yet" and both send. The window is the whole
      render+SMTP round trip, which is exactly when a redelivery arrives.
    * **Too coarse.** One ``sent`` row suppressed the WHOLE event. An OTP
      that reached the recipient's email but had no phone number to reach on
      SMS could never be retried on SMS: the email row answered for both.

    A claim is per ``(event_id, channel, recipient, template_version)`` and
    the uniqueness is the database's, not a Python ``if``. ``template_version``
    names the notification type and, where it differs, the rendering
    (``<type>|<template path>``, ``<type>|raw``) — so two types of one event
    are two deliveries, and re-pointing a type at a
    new template does not have its delivery suppressed by a claim taken for
    the old one.

    ``state`` separates "somebody is sending this right now" from "this was
    delivered". A claim is released on failure so a retry can take it again;
    a claim whose process died is taken over after
    ``STAPEL_NOTIFICATIONS["DELIVERY_CLAIM_TTL"]`` seconds, because a crash
    between claim and send must not silence a notification forever.
    """

    CLAIMED = "claimed"
    DELIVERED = "delivered"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    event_id = models.CharField(max_length=255, db_index=True)
    channel = models.CharField(max_length=10)
    recipient = models.CharField(max_length=255)
    template_version = models.CharField(max_length=255, blank=True, default="")
    state = models.CharField(max_length=10, default=CLAIMED)  # claimed | delivered
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Notification Delivery"
        verbose_name_plural = "Notification Deliveries"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["event_id", "channel", "recipient", "template_version"],
                name="notif_delivery_claim_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.event_id}/{self.channel} → {self.recipient} ({self.state})"


#: The rows a push may be handed to: active, holding a token, and not
#: reported ``denied``. The seam a host's own push provider filters on.
DELIVERABLE = (
    models.Q(is_active=True, token__isnull=False)
    & ~models.Q(token="")
    & ~models.Q(permission="denied")
)


class DevicePushTokenQuerySet(models.QuerySet):
    def deliverable(self):
        """Rows a push may be sent to (``DELIVERABLE``)."""
        return self.filter(DELIVERABLE)

    def planned(self):
        """Rows a send looks at: every active row, plus tokenless rows,
        which are kept inactive (so a pre-0.35 process never meets them)
        but still answer for the device in the journal."""
        return self.filter(models.Q(is_active=True) | models.Q(token__isnull=True))


@access.secret  # bearer push token carrier; `token` field auto-masked by StapelModelAdmin (AS-5)
class DevicePushToken(models.Model):
    """FCM tokens for push notifications (iOS, Android, Web)."""

    objects = DevicePushTokenQuerySet.as_manager()

    user_id = models.UUIDField(db_index=True)
    token = models.CharField(
        max_length=500,
        unique=True,
        null=True,
        blank=True,
        help_text=(
            "The provider's device token. NULL on a row an installation "
            "registered with permission=denied and no token: the device "
            "exists and cannot show notifications. Such a row is kept "
            "is_active=False."
        ),
    )
    PLATFORM_CHOICES = [
        ("ios", "iOS"),
        ("android", "Android"),
        ("web", "Web"),
    ]
    platform = models.CharField(max_length=10, choices=PLATFORM_CHOICES)
    is_active = models.BooleanField(default=True)
    device_id = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        db_index=True,
        help_text=(
            "The installation's own stable id (opaque, generated once per "
            "install). One installation holds one row per account: a new "
            "token from the same installation refreshes this row, and the "
            "installation's rows under other accounts are dropped. NULL on "
            "rows registered without one."
        ),
    )
    session_id = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        db_index=True,
        help_text=(
            "The auth session that registered (or last refreshed) this row. "
            "user.session_revoked for that session deletes the row, so a "
            "signed-out handset stops receiving the account's pushes. NULL = "
            "unbound: removed only by unregister, account erasure or the "
            "provider rejecting the token."
        ),
    )
    closure_paused_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Set when the account-closure grace period deactivated this "
            "token; a provider-rejected token is never stamped, so "
            "user.deletion_cancelled does not revive it."
        ),
    )
    PERMISSION_GRANTED = "granted"
    PERMISSION_DENIED = "denied"
    PERMISSION_UNKNOWN = "unknown"
    PERMISSION_CHOICES = [
        (PERMISSION_GRANTED, "Granted"),
        (PERMISSION_DENIED, "Denied"),
        (PERMISSION_UNKNOWN, "Unknown"),
    ]
    permission = models.CharField(
        max_length=16,
        choices=PERMISSION_CHOICES,
        null=True,
        blank=True,
        help_text=(
            "The OS notification permission the installation last reported. "
            "denied: nothing is sent to this row. NULL: never reported (a "
            "client older than 0.35.0), delivered to as before."
        ),
    )
    timezone = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text=(
            "IANA time zone the installation last reported. The user's most "
            "recently seen device zone is a quiet-hours fallback."
        ),
    )
    locale = models.CharField(
        max_length=35,
        null=True,
        blank=True,
        help_text="BCP 47 language tag the installation last reported.",
    )
    app_version = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text="App version string the installation last reported.",
    )
    sender_mismatch_count = models.PositiveIntegerField(
        default=0,
        db_default=0,
        help_text=(
            "Consecutive sends in which the provider refused this token with "
            "a sender-id mismatch and nothing in the send succeeded. Reset "
            "by a delivery. See PUSH_SENDER_MISMATCH_LIMIT."
        ),
    )
    sender_mismatch_since = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the current run of sender-id mismatches began.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(
        auto_now=True,
        db_index=True,
        help_text=(
            "Last registration of this row (last_seen). Rows older than "
            "DEVICE_STALE_DAYS are removed by prune_push_devices."
        ),
    )

    @property
    def token_fingerprint(self) -> str:
        """SHA-256 of the token, hex — the device's identity without the key.

        A caller listing its devices has one question the row's id cannot
        answer: *is this device — the one I am running on right now —
        registered?* The only value both sides hold is the token itself, and
        the token is a bearer credential: whoever has it can address this
        device's push channel, so it is never echoed back out of this service
        (the register/unregister responses carry it only because the caller
        just sent it).

        A digest answers the question and grants nothing: the client hashes
        the token it already has and matches. It is stable, it is not
        reversible, and it is only ever visible to the account the device is
        registered to.
        """
        import hashlib

        if not self.token:
            return None
        return hashlib.sha256(self.token.encode("utf-8")).hexdigest()

    @property
    def deliverable(self) -> bool:
        """Active, holding a token, and not reported denied."""
        return bool(self.is_active and self.token
                    and self.permission != self.PERMISSION_DENIED)

    class Meta:
        verbose_name = "Device Push Token"
        verbose_name_plural = "Device Push Tokens"
        constraints = [
            # A tokenless row is keyed by its installation: one per account.
            models.UniqueConstraint(
                fields=["user_id", "device_id"],
                condition=models.Q(token__isnull=True),
                name="notif_device_tokenless_uniq",
            ),
        ]

    def __str__(self):
        token = f"{self.token[:20]}..." if self.token else "<no token>"
        return f"{self.platform}:{token} (user={self.user_id})"


@access.secret  # carries the caller's raw template variables until it is sent or expires (AS-5)
class ParkedDispatch(models.Model):
    """A transactional notification that found no address — kept so it can
    still be sent when the address arrives.

    **Why the journal could not do this job.** ``NotificationLog`` records
    that a notification was ``skipped`` and why, and that is all it records:
    ``title``/``body``/``data`` are written on a SENT row and left empty on a
    skipped one, and ``telemetry.py`` makes sure the caller's variables never
    reach that table in the first place — for good reason, since for this
    library's own built-in types those variables are a passcode, a sign-in
    link and an initial password. So "re-send the skipped ones" cannot be
    implemented by reading the journal: the letter is not in it, and putting
    it there would turn a delivery log into a credential store.

    What can honestly be retried is the **request**, not the letter. This row
    is the arguments ``process_notification`` was called with, parked at the
    moment the dispatch found no address, and replayed once by
    ``manage.py notifications_reconcile_contacts --resend-skipped`` after the
    contact mirror has been repaired.

    **The narrow gate is the design, not a precaution.** A row here holds raw
    variables, so only types matching ``STAPEL_NOTIFICATIONS["RETRY_ON_CONTACT"]``
    are ever parked, and ``checks.E008`` refuses a boot whose allowlist names
    a security-class type. The default pair — a "your thing is ready" and a
    payment receipt — are exactly the notifications a person is entitled to
    receive late rather than never.

    **Lifetime is short by contract.** A parked row is deleted when it is
    sent and when it ages past
    ``STAPEL_NOTIFICATIONS["RETRY_ON_CONTACT_WINDOW_HOURS"]`` (default 72),
    whichever comes first, and the reconcile command counts both so neither
    is silent. It is erased with its subject like every other user-keyed
    table here (``erasure.py``).

    ``log_id`` is the notification's own key for idempotency: it points at
    the ``NotificationLog`` row that recorded the skip, it is unique, and the
    replay both deletes this row and flips that one to ``sent`` in one
    transaction — so a second ``--resend-skipped`` has nothing left to find,
    whatever the delivery claim does.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    log_id = models.UUIDField(
        unique=True,
        help_text=(
            "The NotificationLog row that recorded the skip. The retry's "
            "idempotency key: replaying deletes this row and flips that one, "
            "in one transaction."
        ),
    )
    user_id = models.UUIDField(db_index=True)
    notification_type = models.CharField(max_length=50, db_index=True)
    channel = models.CharField(max_length=10)
    event_id = models.CharField(max_length=255, blank=True, default="")
    language = models.CharField(max_length=5, blank=True, default="")
    request = models.JSONField(
        default=dict,
        help_text=(
            "The process_notification arguments, verbatim — variables "
            "included, which is why this model is declared secret and why "
            "the type allowlist is narrow. Never rendered into a log line."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Parked Dispatch"
        verbose_name_plural = "Parked Dispatches"
        indexes = [models.Index(fields=["created_at", "notification_type"])]

    def __str__(self):
        # No address, no variables, no rendered copy — an id and a type.
        return f"Parked({self.notification_type} for {self.user_id})"


class CategoryPreference(models.Model):
    """One recipient's switch for one channel of one notification category.

    Owned here, written only through ``PATCH preferences/`` — unlike
    ``UserNotificationSettings``, which is a projection of profiles. A row
    exists only where the recipient moved a switch away from the category's
    declared default (``STAPEL_NOTIFICATIONS["CATEGORIES"][c]["default_channels"]``);
    no row means "the default". ``scope_key`` empty is the recipient's
    answer everywhere; a non-empty one overrides it inside that scope only
    (a workspace, a project — opaque here). Mandatory categories never
    read this table.
    """

    id = models.BigAutoField(primary_key=True, help_text="Row id.")
    user_id = models.UUIDField(db_index=True, help_text="The account the switch belongs to.")
    scope_key = models.CharField(max_length=255, blank=True, default="",
        help_text="The scope the switch applies in; empty for the general answer.",
    )
    category = models.CharField(max_length=64, help_text="A key of the CATEGORIES setting.")
    channel = models.CharField(max_length=32, help_text="Delivery channel the switch controls.")
    enabled = models.BooleanField(help_text="The choice; deleting the row returns to the default.")
    updated_at = models.DateTimeField(auto_now=True, help_text="Last change.")

    class Meta:
        verbose_name = "Category Preference"
        verbose_name_plural = "Category Preferences"
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "scope_key", "category", "channel"],
                name="notif_category_pref_uniq",
            ),
        ]

    def __str__(self):
        scope = f"@{self.scope_key}" if self.scope_key else ""
        return f"{self.category}/{self.channel}{scope}={self.enabled} ({self.user_id})"


class QuietHours(models.Model):
    """One recipient's quiet-hours window.

    ``start``/``end`` are local wall-clock times in ``timezone`` (an IANA
    name); ``start > end`` is a window that crosses midnight, ``start ==
    end`` is an empty window. During it, deliveries on
    ``STAPEL_NOTIFICATIONS["QUIET_HOURS_CHANNELS"]`` are deferred
    (``deferred.py``), or silent, dropped or let through, as the type declares
    or the person chose in ``modes`` (``quiet_hours.decide``). The inbox item is
    written at once regardless.
    """

    user_id = models.UUIDField(primary_key=True, help_text="The account the window belongs to.")
    enabled = models.BooleanField(default=False, help_text="Whether the window is in force.")
    start = models.TimeField(help_text="Local wall-clock start of the window.")
    end = models.TimeField(
        help_text="Local wall-clock end; before start means the window crosses midnight.",
    )
    timezone = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "IANA time zone the window is read in. The host's "
            "TIMEZONE_RESOLVER is asked first; empty: the zone of the most "
            "recently seen device, else QUIET_HOURS_DEFAULT_TIMEZONE, else "
            "settings.TIME_ZONE."
        ),
    )
    modes = models.JSONField(
        default=dict,
        db_default=models.Value({}, models.JSONField()),
        blank=True,
        help_text=(
            "The person's choice per notification type: {type: notify | silent "
            "| off}. Read only for a type declaring quiet_hours_choice; any "
            "other value means the type's declared mode."
        ),
    )
    updated_at = models.DateTimeField(auto_now=True, help_text="Last change.")

    class Meta:
        verbose_name = "Quiet Hours"
        verbose_name_plural = "Quiet Hours"

    def __str__(self):
        return f"QuietHours({self.user_id} {self.start}-{self.end} {self.timezone})"


@access.ops  # written only by services.py on dispatch; read-only in admin (AS-5)
class InboxItem(models.Model):
    """One notification in the recipient's inbox — written whatever the channels did.

    The inbox is not the push journal. ``NotificationLog`` (and ``GET feed/``)
    records what a push channel sent; this row records that the recipient
    was notified at all, and it is written for every request of an
    inbox-enabled type before any channel is tried — a muted category, quiet
    hours, a missing device or a failed provider change what is *delivered*,
    never what is *in the inbox*.

    ``idempotency_key`` is unique per recipient: the request's ``dedup_key``
    (namespaced by type) or the bus event id, so a retried or redelivered
    request lands on the same row.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4,
        help_text="Item id, as the client addresses it.",
    )
    user_id = models.UUIDField(help_text="The recipient.")
    notification_type = models.CharField(max_length=50,
        help_text="The registered notification type.",
    )
    category = models.CharField(max_length=64, blank=True, default="",
        help_text="Category resolved from the type at request time; empty when it has none.",
    )
    priority = models.CharField(max_length=16, default="normal",
        help_text="normal, important or critical.",
    )
    scope_key = models.CharField(max_length=255, blank=True, default="",
        help_text="The scope the notification belongs to, if any.",
    )
    object_type = models.CharField(max_length=64, blank=True, default="",
        help_text="Type of the object the notification is about, if any.",
    )
    object_id = models.CharField(max_length=255, blank=True, default="",
        help_text="Id of that object, if any.",
    )
    title = models.CharField(max_length=255, blank=True, default="",
        help_text="Rendered title (redacted like the journal).",
    )
    body = models.TextField(blank=True, default="",
        help_text="Rendered body (redacted like the journal).",
    )
    url = models.CharField(max_length=2048, blank=True, default="",
        help_text="Deep link the item opens.",
    )
    data = models.JSONField(default=dict, blank=True,
        help_text="Scrubbed telemetry of the request.",
    )
    idempotency_key = models.CharField(max_length=320,
        help_text="One item per recipient and key: dedup key, else event id.",
    )
    event_id = models.CharField(max_length=255, blank=True, default="",
        help_text="The bus event that requested it.",
    )
    created_at = models.DateTimeField(auto_now_add=True, help_text="When the item was written.")
    read_at = models.DateTimeField(null=True, blank=True,
        help_text="When the recipient read it; null while unread.",
    )

    def save(self, *args, **kwargs):
        """Same table-level filter as the journal: declared telemetry only,
        credential carriers stripped from the copy a human reads back."""
        from .telemetry import redact_text, scrub_data

        self.data = scrub_data(self.notification_type, self.data)
        self.title = redact_text(self.title)[:255]
        self.body = redact_text(self.body)
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Inbox Item"
        verbose_name_plural = "Inbox Items"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "idempotency_key"],
                name="notif_inbox_idem_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["user_id", "-created_at"], name="notif_inbox_user_idx"),
            models.Index(
                fields=["user_id", "category"],
                condition=models.Q(read_at__isnull=True),
                name="notif_inbox_unread_idx",
            ),
            models.Index(fields=["created_at"], name="notif_inbox_created_idx"),
        ]

    def __str__(self):
        return f"Inbox({self.notification_type} for {self.user_id})"


@access.secret  # carries the caller's raw template variables until released (AS-5)
class DeferredDelivery(models.Model):
    """A channel delivery held back by the recipient's quiet hours.

    The request is kept, not the letter (the same reason as
    ``ParkedDispatch``): it is replayed for this one channel at
    ``release_at`` by ``deferred.release_due``. ``claimed_at`` is the
    exactly-once gate — a releaser takes a row with a compare-and-set
    ``UPDATE … WHERE claimed_at IS NULL``, deletes it once delivered, and a
    claim whose process died is taken over after ``DELIVERY_CLAIM_TTL``.
    Unique per ``(user_id, channel, key)`` so a redelivered request defers
    once.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, help_text="Row id.")
    user_id = models.UUIDField(db_index=True, help_text="The recipient.")
    notification_type = models.CharField(max_length=50,
        help_text="The registered notification type.",
    )
    channel = models.CharField(max_length=32, help_text="The held channel.")
    key = models.CharField(max_length=320,
        help_text="Request key; one held row per recipient, channel and key.",
    )
    priority = models.CharField(max_length=16, default="normal",
        help_text="Priority the request carried.",
    )
    inbox_item_id = models.UUIDField(null=True, blank=True,
        help_text="The inbox item the release links to.",
    )
    request = models.JSONField(
        default=dict,
        help_text=(
            "The process_notification arguments, verbatim — variables "
            "included, which is why this model is declared secret. Never "
            "rendered into a log line."
        ),
    )
    release_at = models.DateTimeField(db_index=True,
        help_text="Earliest moment the delivery may go out.",
    )
    claimed_at = models.DateTimeField(null=True, blank=True,
        help_text="Set by the releaser that took the row; null while free.",
    )
    created_at = models.DateTimeField(auto_now_add=True, help_text="When the delivery was held.")

    class Meta:
        verbose_name = "Deferred Delivery"
        verbose_name_plural = "Deferred Deliveries"
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "channel", "key"],
                name="notif_deferred_uniq",
            ),
        ]

    def __str__(self):
        return f"Deferred({self.notification_type}/{self.channel} for {self.user_id} at {self.release_at})"
