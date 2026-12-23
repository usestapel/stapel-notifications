"""Settings namespace for stapel-notifications.

Everything a host project previously had to fork is an override here::

    STAPEL_NOTIFICATIONS = {
        # add/override notification types without touching routing.py
        "TYPES": {
            "invoice_ready": {
                "channels": ["email", "push"],
                "group": "system",
                "template": "myapp/email/invoice_ready.html",
            },
        },
        # map/override email templates per type (merged over the built-ins)
        "EMAIL_TEMPLATES": {
            "new_message": "myapp/email/new_message.html",
        },
        # channel backends: built-in short name or any dotted path
        "EMAIL_PROVIDER": "myproject.email.SendgridProvider",
        "SMS_PROVIDER": "twilio",
        "PUSH_PROVIDER": "fcm",
        "TELEGRAM_PROVIDER": "myproject.telegram.BotProvider",
    }

Resolution per key: STAPEL_NOTIFICATIONS dict → env → default. The provider
keys are the one special case: the environment may name a SHORT NAME this
package ships (``"resend"``, ``"mock"``, …) but never a dotted path — see
``PROVIDER_SETTINGS`` / ``PROVIDER_ENV_ENUM`` below.
"""
from stapel_core.conf import AppSettings

#: The keys whose value names the CLASS this process imports and runs to put
#: a passcode, a password reset or an account-closure notice on the wire.
#:
#: They are declared to ``AppSettings`` as ``import_strings``, which since
#: stapel-core 0.24.0 makes them implicitly ``no_env``: a same-named
#: environment variable no longer selects the delivery backend. That is the
#: whole point — anything that can set an env var in the pod (a leaked value,
#: a sibling container's config, a stray export in an entrypoint) could
#: otherwise choose which class receives every OTP this service sends. The
#: project's own settings module is trusted and still wins; the environment
#: is not. ``stapel_core.conf.W001`` names such a variable at
#: ``manage.py check`` time, because ignoring one is silent by nature.
#:
#: Since 0.21.0 that closure is NARROWED rather than absolute: the
#: environment may pick among the short names this package ships, because
#: doing so cannot introduce code. It still may not name a dotted path. See
#: ``PROVIDER_ENV_ENUM`` below for why the line is drawn exactly there.
PROVIDER_SETTINGS = (
    "EMAIL_PROVIDER",
    "SMS_PROVIDER",
    "PUSH_PROVIDER",
    "TELEGRAM_PROVIDER",
    "FLASH_CALL_PROVIDER",
)


def _provider_names(module: str):
    """The short names one channel module ships, asked lazily.

    A zero-arg callable rather than a literal because the registry lives in
    the channel module, and importing four channel modules from this file
    would drag them into every import of the package — ``conf`` is imported
    by app configs, checks and services alike.
    """
    def names():
        from importlib import import_module

        return tuple(import_module(module)._PROVIDERS)

    return names


#: The environment MAY choose among the names this library ships, and only
#: those (stapel-core 0.70.0 ``env_enum``).
#:
#: Until this existed the four keys above were flatly env-closed, and that was
#: half-right. The threat is real — anything able to set a variable in the pod
#: would otherwise name an arbitrary dotted path and choose the class that
#: receives every passcode. But the NEED is equally real, and closing the door
#: on it did not make deployments stop: a fleet was found on 2026-09-16 with
#: ``os.getenv('EMAIL_PROVIDER', 'mock')`` hand-written in its own settings
#: module, so the variable this library documents worked there and nowhere
#: else, while ``stapel_core.conf.W001`` truthfully reported it ignored. A
#: documented surface that lies is worse than either honest answer.
#:
#: The enumeration draws the line where the threat actually is. Picking among
#: the providers THIS PACKAGE ships is a deployment choice and belongs in the
#: environment. A dotted path is new code on the privileged path — a trust
#: decision — and stays in the settings module, which only the project can
#: write. ``conf.E003`` reports a rejected value at ``manage.py check``.
PROVIDER_ENV_ENUM = {
    "EMAIL_PROVIDER": _provider_names("stapel_notifications.channels.email"),
    "SMS_PROVIDER": _provider_names("stapel_notifications.channels.sms"),
    "PUSH_PROVIDER": _provider_names("stapel_notifications.channels.push"),
    "TELEGRAM_PROVIDER": _provider_names("stapel_notifications.channels.telegram"),
    "FLASH_CALL_PROVIDER": _provider_names("stapel_notifications.channels.flash_call"),
}


class NotificationsAppSettings(AppSettings):
    """``AppSettings`` whose provider keys are imported by the channel layer.

    ``PROVIDER_SETTINGS`` are ``import_strings`` for the POLICY half of that
    declaration; ``PROVIDER_ENV_ENUM`` then reopens the environment step for
    short names only, so ``W001`` correctly stops reporting these variables
    as ignored and ``E003`` reports a value the registry does not know. The
    IMPORT half stays where it already lives —
    ``channels.sms._resolve_provider_class`` — because a provider value is
    not only a dotted path: it is *either* a built-in short name
    (``"twilio"``, ``"mock"``, the shipped ``"unconfigured"``/``"fcm"``
    defaults) *or* a dotted path. The base class's eager ``import_string``
    would raise on every short-name deployment, and it would also replace a
    typo's ``ImproperlyConfigured`` — the message ``checks.E003`` turns into
    a failed boot — with a bare ``ImportError`` from attribute access.

    So this class hands the raw string through and lets the registry-aware
    resolver do the import. It is a superset of ``import_string``, not a way
    around it: an unknown name and an unimportable path both raise, and a
    dotted path still cannot be chosen by an env var.
    """

    def __getattr__(self, key):
        if key not in PROVIDER_SETTINGS:
            return super().__getattr__(key)
        if key in self._cache:
            return self._cache[key]
        value = self._raw(key)  # _raw applies the env gate; the import does not
        self._cache[key] = value
        return value

#: AppSettings-shaped literal dict (capability-config.md §2): a top-level
#: DEFAULTS lets the capabilities.json emitter introspect axis keys/kinds
#: without re-parsing the AppSettings() call.
DEFAULTS = {
    # Notification-type registry, merged OVER routing.NOTIFICATION_ROUTING.
    # {"<type>": {"channels": [...], "group": "auth|messages|system",
    #             "template": "myapp/email/x.html"}}
    "TYPES": {},
    # Delivery-channel registry, merged OVER the four built-ins
    # (email/push/sms/telegram), last-wins per name — the channel-set
    # counterpart of TYPES. {"<channel>": Channel | "dotted.path" |
    # deliver_callable | None}, where None switches a built-in off.
    #
    # The channel set used to be an if/elif chain in services._dispatch, so
    # an in-app feed, a webhook or a chat gateway was an upstream patch and
    # nothing less. A registered channel gets the same wrapping as email —
    # preference gate, delivery claim, journal row, telemetry allowlist —
    # and becomes switch-off-able through
    # UserNotificationSettings.channel_preferences. See channels/registry.py.
    "CHANNELS": {},
    # Per-type email template overrides, merged over
    # routing.DEFAULT_EMAIL_TEMPLATES.
    "EMAIL_TEMPLATES": {},
    # Host copy registry, merged OVER translation_keys.NOTIFICATION_KEYS.
    # The string counterpart of EMAIL_TEMPLATES: a host could always replace
    # a letter's LAYOUT (template-directory precedence, EMAIL_TEMPLATES) but
    # had no honest way to replace its WORDS — subject above all, which lives
    # in no template. Overriding a whole template to change one subject line
    # is not an option either: the subject is not in the template.
    #
    #   "TEXT": {
    #       # a bare string replaces the English default AND becomes the
    #       # gettext msgid, so a host's own locale/*/django.po keeps
    #       # translating it — an override is never English-only-forever
    #       "notification.otp_code.subject": "{company_name} code: {code}",
    #       # a dict pins specific languages; the rest fall through the
    #       # normal cache -> translate -> gettext -> default chain
    #       "notification.footer.legal": {"en": "...", "ru": "..."},
    #   }
    #
    # Keys for a host's OWN type (registered via TYPES) work too — that type
    # has no entry in NOTIFICATION_KEYS, so TEXT is its only copy source.
    "TEXT": {},
    # Raw-content escape hatch: may a caller supply the body of a branded
    # letter, and may it supply MARKUP? "off" (default) | "text" | "html".
    # Anything a producer can reach can otherwise send byte-perfect
    # first-party phishing — see raw_content.py for the whole reasoning.
    "RAW_CONTENT": "off",
    # Per-type telemetry allowlist for the delivery journal:
    # {"<type>": ["order_id", ...], "*": ["tenant_id"]}. Deny-by-default —
    # a caller variable that nobody declared here (or in the routing entry's
    # "telemetry" key) is not written to NotificationLog.data, and a declared
    # one is still dropped when its VALUE is credential-shaped. See
    # telemetry.py: the journal used to persist passcodes, sign-in links and
    # provisioned passwords verbatim into a table the admin renders.
    "TELEMETRY": {},
    # Seconds after which a delivery claim whose process died is taken over
    # by a redelivery (models.NotificationDelivery). Long enough to cover a
    # slow SMTP round trip, short enough that a crashed consumer does not
    # silence a notification for the rest of the day.
    "DELIVERY_CLAIM_TTL": 900,
    # Window in seconds for a request carrying a dedup_key but no dedup_ttl
    # (request_notification(..., dedup_key=...)). One delivery per
    # (notification_type, dedup_key) per window, claimed in the default cache.
    "DEDUP_DEFAULT_TTL": 86400,
    # Channel backends: short registry name or dotted path to a provider
    # class with .send(...).
    #
    # The email/SMS defaults are "unconfigured", NOT "mock". A mock provider
    # returns, and services._dispatch counts a provider that returned as a
    # delivery — so a zero-config deployment used to write status="sent" into
    # the delivery journal for every OTP, password reset and account-closure
    # notice it had only logged. "unconfigured" raises instead: the same
    # deployment now records status="failed" and escalates through the
    # "NOTIFICATION UNDELIVERABLE" path.
    #
    # Log-only delivery is still available — it is now an explicit act:
    # {"EMAIL_PROVIDER": "mock", "SMS_PROVIDER": "mock"}. checks.W005 warns
    # when that lands in a non-DEBUG deployment.
    #
    # PUSH_PROVIDER keeps "fcm": it already refuses loudly without
    # credentials, so it was never the silent-success shape.
    #
    # TELEGRAM_PROVIDER has no built-in delivering backend at all — the bot
    # token is the deployment's own sending identity, so the client is
    # app-layer by dotted path (channels/telegram.py). "unconfigured" is
    # therefore both the default and the only closed state.
    "EMAIL_PROVIDER": "unconfigured",
    "SMS_PROVIDER": "unconfigured",
    "PUSH_PROVIDER": "fcm",
    "TELEGRAM_PROVIDER": "unconfigured",
    # The provider behind the flash-call channel of the code facade
    # (code_delivery.py, channels/flash_call.py): "mock", "unconfigured" or a
    # dotted path to a code provider. "unconfigured" refuses, like the other
    # channels; until it is set the channel does not exist on this deployment.
    "FLASH_CALL_PROVIDER": "unconfigured",
    # Seconds a code provider may spend on the wire per call, handed to the
    # provider with every request (notifications.deliver_code/check_code).
    "CODE_DELIVERY_TIMEOUT": 10,
    # Provider credentials (read lazily, never frozen at import)
    "RESEND_API_KEY": "",
    "MAILGUN_API_KEY": "",
    "MAILGUN_DOMAIN": "",
    "GATEWAYAPI_TOKEN": "",
    # NO DEFAULT, on purpose (0.22.0). This is the alphanumeric sender id an
    # SMS arrives from, and on most handsets it becomes the permanent thread
    # title for every passcode this deployment will ever send. It used to
    # default to this framework's own name, so a deployment that configured
    # GatewayAPI correctly — the provider raises for a missing TOKEN, so that
    # much is forced — still sent every OTP under a vendor name its customers
    # have never heard of, journalled "sent", with nothing anywhere saying so.
    # checks.E007 refuses the boot instead.
    "GATEWAYAPI_SENDER": "",
    "TWILIO_ACCOUNT_SID": "",
    "TWILIO_AUTH_TOKEN": "",
    "TWILIO_PHONE_NUMBER": "",
    "GOOGLE_APPLICATION_CREDENTIALS": "",
    # ── Web push (the FCM `webpush` block, sent to platform="web" devices) ──
    # HTTPS origin a relative data.url is joined to for the click target
    # (webpush.fcm_options.link), and the origin an absolute data.url must
    # have to become the link. Empty: no link is sent and the service worker
    # routes data.url itself — the right choice when several web apps on
    # different origins share one Firebase project.
    "PUSH_WEB_BASE_URL": "",
    # Further https origins an ABSOLUTE data.url may point a web push click
    # at, besides PUSH_WEB_BASE_URL's own. Any other absolute URL gets no
    # webpush link (the service worker routes data.url).
    "PUSH_WEB_LINK_ORIGINS": [],
    # Notification icon and monochrome badge URLs. Empty: not sent.
    "PUSH_WEB_ICON": "",
    "PUSH_WEB_BADGE": "",
    # Seconds the push service keeps an undelivered web push (TTL header).
    # 0: not sent, the provider's default applies.
    "PUSH_WEB_TTL": 0,
    # Device rows not registered for this many days are removed by
    # `manage.py prune_push_devices --commit`. Every start of the app
    # re-registers, so a row this old belongs to an app that is gone.
    # 0 keeps them.
    "DEVICE_STALE_DAYS": 60,
    # A device whose token belongs to another Firebase project is refused
    # with SenderIdMismatchError on every send. When nothing else in the send
    # succeeds, the row is deactivated only after this many such sends in a
    # row, the first at least PUSH_SENDER_MISMATCH_MIN_HOURS earlier, and
    # only while some push reached a device within that window (a wrong
    # fleet-wide credential never does). A delivery resets the count.
    # LIMIT 0: never deactivate on a mismatch-only send.
    "PUSH_SENDER_MISMATCH_LIMIT": 5,
    "PUSH_SENDER_MISMATCH_MIN_HOURS": 24,
    # Template variables
    #
    # NO DEFAULT, on purpose (0.22.0). COMPANY_NAME is not decoration: it is
    # the subject line ("Your {company_name} verification code"), the header
    # wordmark (rendered as text whenever LOGO_URL is empty, which is also the
    # default), the copyright line, the consent sentence and the SMS body. A
    # deployment that never set it sent passcodes branded with this
    # framework's name — which is the classic phishing signature, and trains
    # recipients to distrust the real mail. Identity is not something to
    # acquire by not reading the docs, so checks.E007 refuses the boot.
    "COMPANY_NAME": "",
    "COMPANY_URL": "",
    # Stays optional, but an empty value now OMITS the footer paragraph
    # instead of rendering an empty block (0.22.0). Some jurisdictions require
    # a postal address in commercial mail; none is served by a blank line
    # where one should be.
    "COMPANY_ADDRESS": "",
    "COMPANY_YEAR": "",
    "FRONTEND_URL": "",
    # Branding: logo + colors, threaded into every email template via
    # the base layout (templates/notifications/email/_base.html).
    # LOGO_URL set   → templates embed <img src="LOGO_URL">. Point it at an
    #                  image you own, served over https. A data: URI does
    #                  NOT work: Gmail and others block data: as an image
    #                  source in mail (measured on a client stand, 2026-07-28).
    # LOGO_URL empty → no image at all; the header renders COMPANY_NAME as
    #                  a text wordmark. This package ships no logo of its
    #                  own — see channels/email.py for why.
    "LOGO_URL": "",
    # SMTP connection/read timeout in seconds, used when the host has not
    # set Django's EMAIL_TIMEOUT. Without one, a slow mail server hangs the
    # request until the reverse proxy gives up.
    "SMTP_TIMEOUT": 15,
    "BRAND_PRIMARY": "#00AEEF",        # logo/accent color
    "BRAND_PRIMARY_DARK": "#2A90D9",   # buttons + links
    "BRAND_BG": "#F5F5F6",             # page background
    "BRAND_TEXT": "#1C1D20",           # headings + body copy
    # Languages to prefetch with `manage.py sync_translations` (the
    # lazy resolve-on-miss path covers anything not listed here).
    "LANGUAGES": ["en"],
    # ── Retry-when-the-address-arrives ──────────────────────────────────
    #
    # Notification types whose dispatch is PARKED — request and all — when
    # it finds no address for the recipient, so that
    # `manage.py notifications_reconcile_contacts --resend-skipped` can send
    # it once the contact mirror catches up. Prefix match on the type name.
    #
    # An empty list (NOT the default: see below) switches the mechanism off
    # and the library's behaviour returns to "skipped is final".
    #
    # Why an allowlist and not "retry everything". A parked row holds the
    # caller's template variables — the only thing a letter can be rendered
    # from later — and telemetry.py exists precisely because those variables
    # are, for this library's own built-in types, a passcode, a sign-in link
    # and an initial password. So the set is narrow by default, and
    # checks.E008 REFUSES a host that puts a security-class type in it: the
    # safety is a property of the boot, not of somebody's discipline.
    #
    # The two defaults are the transactional classes a person is entitled to
    # receive late rather than never — "the thing you paid for is ready" and
    # "we charged your card".
    "RETRY_ON_CONTACT": ["recordings.ready", "billing.payment_"],
    # How long a parked dispatch stays worth sending, in hours. A receipt
    # that arrives three days late is a receipt; one that arrives three
    # weeks late is a confusing artefact of an outage nobody remembers.
    # Parked rows older than this are deleted unsent by the reconcile
    # command, and counted so the deletion is visible rather than silent.
    "RETRY_ON_CONTACT_WINDOW_HOURS": 72,
    # ── Categories, priorities, quiet hours, inbox (0.32.0) ──────────────
    # A host that sets none of these behaves exactly as 0.31: no type has a
    # category, so no inbox row is written, no category switch is read, and
    # nobody has a quiet-hours row to defer by. See categories.py.
    #
    # {"<key>": {"title_key": str, "description_key": str,
    #            "default_channels": [..], "mandatory": bool,
    #            "critical_overrides_mute": bool}} — declaration order is
    # the order the preferences screen lists them in.
    "CATEGORIES": {},
    # Channels quiet hours hold back. Email is silent by nature and is not
    # deferred unless listed here.
    "QUIET_HOURS_CHANNELS": ["push", "sms"],
    # IANA zone for a window saved without one when no resolver answers.
    # Empty: settings.TIME_ZONE.
    "QUIET_HOURS_DEFAULT_TIMEZONE": "",
    # What a recipient gets when their window ends with several pushes held:
    # "digest" (one push naming the count for the held pushes that are in the
    # inbox; the rest go out one by one), "summary" (0.36.0: ONE push naming
    # the count for every held push, inbox or not, linking INBOX_URL; a lone
    # held push goes out as itself) or "each" (every held push, in order).
    "QUIET_HOURS_RELEASE": "digest",
    # Seconds over which releases are spread after the window ends, per
    # recipient and deterministic — 08:00 is not one burst for everybody.
    "QUIET_HOURS_RELEASE_SPREAD": 900,
    # Critical priority is delivered during quiet hours. False holds it too.
    "CRITICAL_BYPASSES_QUIET_HOURS": True,
    # Dotted path or callable (user_id) -> IANA zone | None: where a host
    # keeps the person's time zone, if it keeps one. Asked before the zone
    # saved with the window, so there is one source when there is one.
    "TIMEZONE_RESOLVER": None,
    # Inbox rows older than this many days are removed by
    # `manage.py prune_notification_inbox`. 0 keeps them.
    "INBOX_RETENTION_DAYS": 0,
    # Deep link a digest push opens (the app's notification centre: its
    # inbox or feed screen). Empty: none.
    "INBOX_URL": "",
    # ── Undelivered pushes in the feed (0.36.0) ─────────────────────────
    # Off: the feed is the sent push rows, as before. On: it also lists the
    # pushes the person switched off (muted), held by quiet hours (held) or
    # summarised by a digest, each item with `delivery_state`; muted items do
    # not count toward the badge. See feed.py.
    "FEED_INCLUDE_UNDELIVERED": False,
    # ── Route axes: which blocks of the HTTP surface exist ──────────────
    # A block whose axis is off is not mounted: 404, absent from the OpenAPI
    # schema, reported false by GET capabilities/. Existing surfaces stay
    # on, new surfaces are off. Read from this namespace or a flat Django
    # setting, never from the environment (SURFACE_AXES below): a host that
    # wants an env switch reads its own env and passes a real bool here.
    #
    # devices/, devices/by-id/<id>/, devices/unregister/, devices/<token>/
    "NOTIFICATIONS_PUSH_DEVICES": True,
    # feed/, feed/read/
    "NOTIFICATIONS_FEED": True,
    # inbox/, inbox/unread-count/, inbox/read/. Off also means no inbox row
    # is written at intake, no push names one (data.inbox_id) and the badge
    # counts the feed, not the inbox.
    "NOTIFICATIONS_INBOX": False,
    # preferences/ (GET/PATCH). Off removes the screen only: stored category
    # switches and quiet hours keep deciding delivery.
    "NOTIFICATIONS_PREFERENCES": False,
}

#: The route axes. Booleans are env-closed: an environment value is a
#: string, and "false" is truthy.
SURFACE_AXES = (
    "NOTIFICATIONS_PUSH_DEVICES",
    "NOTIFICATIONS_FEED",
    "NOTIFICATIONS_INBOX",
    "NOTIFICATIONS_PREFERENCES",
)

notifications_settings = NotificationsAppSettings(
    "STAPEL_NOTIFICATIONS",
    defaults=DEFAULTS,
    # Implementation seam. A dotted path is never selected by the
    # environment — that is new code on the privileged path. A short name
    # this package ships may be: see PROVIDER_ENV_ENUM above.
    import_strings=PROVIDER_SETTINGS,
    env_enum=PROVIDER_ENV_ENUM,
    # Names code the process runs; resolved by categories.timezone_resolver.
    no_env=("TIMEZONE_RESOLVER", *SURFACE_AXES),
)

__all__ = [
    "notifications_settings",
    "NotificationsAppSettings",
    "PROVIDER_SETTINGS",
    "PROVIDER_ENV_ENUM",
    "SURFACE_AXES",
]
