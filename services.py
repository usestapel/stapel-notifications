"""
Notification service orchestrator.

Resolves language, contact info, translations, and dispatches to channels.
"""

import dataclasses
import functools
import gettext as gettext_module
import logging
import re
import string
import uuid
from pathlib import Path

from stapel_core.notifications.tokens import generate_unsubscribe_token

from .models import (
    UserNotificationSettings,
    UserContact,
    TranslationCache,
    NotificationLog,
)
from .conf import notifications_settings
from .contact_gap import park_dispatch, report_missing_contact
from .delivery import claim as claim_delivery
from .delivery import confirm as confirm_delivery
from .delivery import release as release_delivery
from .labels import labels_for
from .language import resolve as resolve_language
from .raw_content import apply_policy as apply_raw_content_policy
from .realtime import broadcast_feed_item
from .routing import _CHANNEL_CONTAINERS, _channel_list, get_routing, unsubscribe_allowed
from .telemetry import telemetry
from .translation_keys import NOTIFICATION_KEYS, keys_for_type
from .channels.registry import ChannelMessage, get_channel, registered_channels
from .categories import category_allows, request_meta
from .deferred import defer as defer_delivery
from .capabilities import inbox_on, release_mode
from .inbox import idempotency_key as inbox_idempotency_key
from .inbox import record as record_inbox_item
from . import cancellation
from . import feed as feed_rows
from .delivery_profile import (
    EXPIRES,
    PUSH_DATA_MAX_BYTES,
    SUPERSEDES,
    DeliveryProfile,
    now_epoch,
    profile_of,
)
from .outcomes import (
    CANCELLED,
    CATEGORY_MUTED,
    DEFERRED,
    DEVICES_DENIED,
    DUPLICATE,
    EXPIRED,
    COLLAPSE_INVALID,
    EXPIRES_INVALID,
    FAILED,
    NO_ADDRESS,
    PREFERENCE_OFF,
    PROVIDER_FAILED,
    PROVIDER_UNCONFIGURED,
    PUSH_DATA_TOO_LARGE,
    QUIET_HOURS,
    RATE_LIMITED,
    SENT,
    SKIPPED,
    ChannelOutcome,
    DispatchResult,
)
from .push_payload import link_of
from . import quiet_hours
from .rate_limits import budget_spent

logger = logging.getLogger(__name__)


def _get_keys_for_type(notification_type: str) -> list[str]:
    """Get all translation keys for a notification type.

    The naming rule itself lives in ``translation_keys.keys_for_type`` so the
    ``docs/templates.json`` emitter derives the per-type context from the same
    function the runtime uses, not from a second copy of the convention.
    """
    from .routing import registered_types

    return keys_for_type(
        notification_type,
        known_types=registered_types(),
        extra_keys=(notifications_settings.TEXT or {}),
    )


def _is_absolute_url(value: str) -> bool:
    """True for a URL a mail client can actually follow.

    Scheme AND host, because a mail client has no page to resolve a relative
    href against and `List-Unsubscribe` is read by machines. The one place
    this question is asked, so the runtime behaviour and ``checks.E006``
    cannot drift into disagreeing about what "configured" means.
    """
    from urllib.parse import urlparse

    try:
        parsed = urlparse((value or "").strip())
    except ValueError:
        return False
    return bool(parsed.scheme and parsed.netloc)


def _text_overrides() -> dict:
    """``STAPEL_NOTIFICATIONS["TEXT"]`` — the host's copy registry."""
    return notifications_settings.TEXT or {}


def _override_for(key: str, lang: str, overrides: dict) -> tuple[str | None, str | None]:
    """``(pinned, default)`` for one key from the host's TEXT registry.

    ``pinned`` is copy the host declared for THIS language and wins outright:
    a host that spelled out the Russian subject means it, and neither a
    TranslationCache row nor a translate service — both of which only ever saw
    the OLD English — may outvote it.

    ``default`` replaces the built-in English string wherever it is used as a
    default: as the gettext msgid, and as the final fallback. That is what
    keeps an override translatable — a host that overrides in English and
    ships a ``locale/ru`` catalogue keyed on the new msgid still gets Russian,
    so an override can never freeze a notification into one language.
    """
    value = overrides.get(key)
    if value is None:
        return None, None
    if isinstance(value, str):
        return None, value
    if isinstance(value, dict):
        pinned = value.get(lang) or value.get(lang.split("-")[0])
        return pinned, value.get("en")
    logger.warning(
        "STAPEL_NOTIFICATIONS['TEXT'][%r] must be a str or {lang: str}, got %s "
        "— ignored", key, type(value).__name__,
    )
    return None, None


_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _same_placeholders(text: str, source: str) -> bool:
    """May *text* stand for *source*, judged by its ``{placeholders}``?

    No placeholder the source lacks (it would render raw), and not ALL of
    the source's dropped: a translation may leave out ``{company_name}``,
    but one with none of the source's slots is a filler, not a translation.
    """
    have = set(_PLACEHOLDER.findall(text))
    want = set(_PLACEHOLDER.findall(source))
    if not have <= want:
        return False
    return not want or bool(have)


def _echoes_english(text: str, key: str, default: str, lang: str) -> bool:
    """Is *text*, cached for a non-English *lang*, just the English source?"""
    if lang.split("-")[0] == "en":
        return False
    return text in (default, NOTIFICATION_KEYS.get(key))


#: The catalogues this package ships, one per language (``locale/<lang>``).
PACKAGED_LOCALE = Path(__file__).resolve().parent / "locale"


@functools.lru_cache(maxsize=None)
def _packaged_catalogue(lang: str) -> gettext_module.NullTranslations:
    from django.utils.translation import to_locale

    return gettext_module.translation(
        "django", localedir=str(PACKAGED_LOCALE), languages=[to_locale(lang)], fallback=True,
    )


def _gettext_default(default: str, lang: str) -> str | None:
    """The gettext catalogues, asked under ``lang``.

    First Django's merged catalogue, so a host's ``LOCALE_PATHS`` (and any
    app listed before this one) keeps precedence over the words this package
    ships. The English default doubles as the msgid, which is exactly how
    gettext is meant to be used.

    Then this package's own catalogue, read directly: the merged one lets an
    earlier app answer a shared msgid with the msgid itself (a REST framework
    catalogue translates "Username" as "Username" in Italian), which shadows
    the translation shipped here. Returns None when neither has an entry —
    gettext echoes the msgid back, and echoing is not translating.
    """
    from django.utils import translation

    with translation.override(lang):
        translated = translation.gettext(default)
    if translated == default:
        translated = _packaged_catalogue(lang).gettext(default)
    return translated if translated != default else None


def _resolve_translations(keys: list[str], lang: str) -> dict[str, str]:
    """Resolve translation keys to translated strings.

    Five sources, in order: a language the host PINNED in
    ``STAPEL_NOTIFICATIONS["TEXT"]``, the local TranslationCache, a lazy pull
    through the ``translate.resolve`` comm Function, the host's gettext
    catalogue, and finally the built-in English default — which the host's
    TEXT entry may itself have replaced.

    The gettext step is what makes the library usable without a translate
    service: hosts that already ship .po files get translated notifications
    for free. The last step is a genuine fallback and is now reported as
    such — see the warning below.
    """
    translations = {}
    cached = {tc.key: tc.values for tc in TranslationCache.objects.filter(key__in=keys)}

    # Per (key, LANGUAGE), not per key. A TranslationCache row is a dict of
    # languages, so a key cached in English is still missing in Russian — and
    # the old `k not in cached` read that row as a hit and skipped the lazy
    # pull entirely. The effect was that running this package's OWN documented
    # post-deploy step, `manage.py sync_translations` (which populates every
    # key in `LANGUAGES`, defaulting to `["en"]`), is what broke translation:
    # before it every render missed and resolved correctly; after it every
    # render hit an English-only row, fell through to the built-in default,
    # and mailed English to every recipient — while the journal recorded
    # `language="ru"`, because that column is what was ASKED for, not what was
    # rendered. A deployment that skipped the recommended command worked.
    #
    # Cost: a key the translate service genuinely does not have is re-asked on
    # each render, because nothing gets cached for that language. That is one
    # BATCHED comm call per email (the whole missing list goes in one
    # `translate.resolve`), it stops the moment the translation exists, and it
    # only happens in the state the warning at the bottom of this function is
    # already shouting about. Correctness first: the alternative is the silent
    # wrong-language mail this replaced.
    missing = [k for k in keys if not (cached.get(k) or {}).get(lang)]
    if missing:
        from .translations import resolve_and_cache

        try:
            resolved = resolve_and_cache(missing, lang)
        except Exception as exc:
            logger.debug(
                "lazy translate.resolve failed for %d key(s), trying the "
                "host's gettext catalogue next: %s", len(missing), exc,
            )
        else:
            for key, text in resolved.items():
                # MERGE, never replace. Now that a key already cached in
                # English can be missing in this language, assigning
                # ``{lang: text}`` would drop the English the final fallback
                # below reads — turning a resolved-in-ru key into one with no
                # English left to fall back to if ru ever came back empty.
                cached[key] = {**(cached.get(key) or {}), lang: text}

    def _has_nothing_to_translate(s: str) -> bool:
        """True for a string that is the same in every language.

        "© {company_year} {company_name}" and "{company_address}" carry no
        translatable words — only placeholders and punctuation. gettext
        echoes such a msgid back unchanged, which is indistinguishable
        from "not in the catalogue", so without this they would be
        reported as missing on every single email. A warning that fires
        when nothing is wrong stops being read.
        """
        return not re.search(r"[^\W\d_]", re.sub(r"\{[^}]*\}", "", s))

    overrides = _text_overrides()
    untranslated = []
    refused = []
    for key in keys:
        pinned, override_default = _override_for(key, lang, overrides)
        if pinned:
            translations[key] = pinned
            continue
        default = override_default or NOTIFICATION_KEYS.get(key, key)
        if key in cached:
            text = cached[key].get(lang)
            if text and _echoes_english(text, key, default, lang):
                # translate.resolve answers a key it lacks in `lang` with the
                # default language's text; that is not a translation and must
                # not outvote the packaged catalogue below.
                text = None
            if text and _same_placeholders(text, default):
                translations[key] = text
                continue
            if text:
                refused.append(key)
        text = _gettext_default(default, lang)
        if text and _same_placeholders(text, default):
            translations[key] = text
            continue
        cached_en = (cached.get(key) or {}).get("en")
        translations[key] = (
            cached_en if cached_en and _same_placeholders(cached_en, default)
            else default
        )
        if not _has_nothing_to_translate(default):
            untranslated.append(key)

    if refused:
        # A translation whose {placeholders} differ from the source renders
        # a filler ("(c) 2026 Service company") or a raw brace in every
        # letter; the source text is the honest fallback.
        logger.warning(
            "notifications: %d cached %s translation(s) dropped — their "
            "placeholders differ from the source text. Keys: %s",
            len(refused), lang, ", ".join(refused[:5]),
        )

    if untranslated and lang.split("-")[0] != "en":
        # Not debug: "you asked for ru and are getting English" is the
        # thing an operator needs to see. It looks like success otherwise
        # — the mail sends, it is just in the wrong language.
        logger.warning(
            "notifications: %d/%d string(s) had no %s translation — sent in "
            "the built-in English. Ship a locale/%s catalogue or wire the "
            "translate service. Keys: %s",
            len(untranslated), len(keys), lang, lang.split("-")[0],
            ", ".join(untranslated[:5]),
        )

    return translations


#: Sentinel for "this settings object does not carry the field at all",
#: distinct from a field that carries False. ``getattr(..., True)`` used to
#: paper over the difference by defaulting to send.
_NO_PREFERENCE = object()

#: The concrete boolean columns ``UserNotificationSettings`` carries. A
#: CLOSED set, and it has to be: they are database columns, so a host cannot
#: add one for a channel of its own. That is what
#: ``channel_preferences`` (the JSON half of the same model) is for — see
#: ``_should_send``.
_MODEL_PREF_FIELDS = frozenset({
    "email_messages",
    "email_system",
    "push_messages",
    "push_system",
    "sms_messages",
    "sms_system",
    "telegram_messages",
    "telegram_system",
})


def valid_pref_fields() -> set[str]:
    """Every ``<channel>_<group>`` pair a recipient can be asked about.

    Derived from the channel REGISTRY, not from a literal: opening the
    channel set and leaving the preference vocabulary hardcoded would have
    made every host channel undeliverable by construction (``_should_send``
    refuses a pair it cannot read, deliberately). Built-in channels answer
    from their column; a registered host channel answers from
    ``channel_preferences``.
    """
    from .routing import SWITCHABLE_GROUPS

    return {
        f"{channel}_{group}"
        for channel in registered_channels()
        for group in SWITCHABLE_GROUPS
    }


def _preference_skip(group: str, channel: str, settings_obj, user_id, meta) -> str:
    """The recipient's own "no" for one channel, as an outcome reason, or "".

    A mandatory category is not a preference question on any switch: the
    legacy group switch (``<channel>_<group>``, synced from profiles) does
    not silence it any more than its category switch does.
    """
    from .categories import is_mandatory

    if not is_mandatory(meta.category) and not _should_send(group, channel, settings_obj):
        return PREFERENCE_OFF
    if not category_allows(user_id, meta, channel):
        return CATEGORY_MUTED
    return ""


def _preference_skip_for(notification_type: str, user_id, channel: str, variables) -> str:
    """:func:`_preference_skip` for a request known only by its type and
    variables — the quiet-hours releaser asks it again at release time, so a
    switch moved while the delivery was held is honoured."""
    routing = get_routing(notification_type)
    if not routing or not user_id:
        return ""
    settings_obj = UserNotificationSettings.objects.filter(user_id=user_id).first()
    return _preference_skip(
        routing.get("group", ""), channel, settings_obj, user_id,
        request_meta(routing, variables or {}),
    )


def _should_send(group: str, channel: str, settings_obj: UserNotificationSettings | None) -> bool:
    """Check if notification should be sent based on user preferences."""
    # Mandatory groups are not a preference question. This used to compare
    # against the ``"auth"`` literal, which made every future mandatory group
    # switch-off-able by default — ``billing`` (a receipt for money taken)
    # would have been suppressed for anyone who had turned system mail off.
    from .routing import MANDATORY_GROUPS

    if group in MANDATORY_GROUPS:
        return True

    if not settings_obj:
        return True

    # Check channel+group specific preference.
    #
    # An unrecognised pair is REFUSED, not sent. It used to log a warning and
    # return True, which made a mistyped channel or a host-registered type
    # whose channel/group pair has no field into mail the recipient could
    # never switch off — the exact harm checks.E001 refuses at boot for the
    # group half, and checks.E004 now refuses for the channel half. Sending
    # is the half of this decision that cannot be taken back once it is
    # wrong, so the unknown case has to be the quiet one.
    pref_field = f"{channel}_{group}"
    if pref_field not in valid_pref_fields():
        logger.error(
            "No preference field '%s' for channel=%s group=%s — refusing to "
            "send, because a recipient has no way to switch off mail whose "
            "preference does not exist. Route the type to a REGISTERED "
            "channel (see notifications.E004).",
            pref_field, channel, group,
        )
        return False

    if pref_field not in _MODEL_PREF_FIELDS:
        # A registered host channel. Its switch lives in the model's JSON
        # map rather than a column, because a host cannot add a column to a
        # library model — but it is a real switch, written and read the same
        # way, and absent means the built-ins' own default: opted in.
        preferences = getattr(settings_obj, "channel_preferences", None) or {}
        return bool(preferences.get(pref_field, True))

    allowed = getattr(settings_obj, pref_field, _NO_PREFERENCE)
    if allowed is _NO_PREFERENCE:
        # The field is a column name but not on this object: a settings row
        # from a model that has drifted from _MODEL_PREF_FIELDS. Same rule —
        # an unreadable preference is not consent.
        logger.error(
            "%s has no attribute '%s' — refusing to send; the preference "
            "vocabulary and UserNotificationSettings have drifted apart.",
            type(settings_obj).__name__, pref_field,
        )
        return False
    return bool(allowed)


def default_language() -> str:
    """The project's fallback language — never a hardcoded "en".

    A service built for a Russian-speaking market wants `ru` as its last
    resort, and every English string it falls back to is a defect. Reads
    STAPEL_LANGUAGE["DEFAULT"], then Django's LANGUAGE_CODE.
    """
    from stapel_core.language import default_language as _core_default

    return _core_default()


def _active_language() -> str | None:
    """The language this process currently has active, if any.

    In a web process LocaleMiddleware has already resolved it from the
    request; in a consumer process there is usually nothing active and
    this returns the project's LANGUAGE_CODE. Either way it beats a
    hardcoded "en" as a last resort. Returns None when translations are
    deactivated entirely, so the caller can fall through.
    """
    from django.utils.translation import get_language

    return get_language()


def process_notification(
    notification_type: str,
    user_id: str | None,
    variables: dict,
    email: str | None = None,
    phone: str | None = None,
    language: str | None = None,
    event_id: str | None = None,
    content_html: str | None = None,
    content_text: str | None = None,
    telegram_chat_id: str | None = None,
    dedup_key: str | None = None,
    *,
    only_channels: list[str] | None = None,
    release: bool = False,
    inbox_item_id: str | None = None,
    feed_item_id: str | None = None,
    requested_at: float | None = None,
    silent: bool = False,
) -> DispatchResult:
    """
    Process a notification request: resolve language, contacts, translations,
    and dispatch to all configured channels.

    ``email`` / ``phone`` / ``telegram_chat_id`` are the direct-address
    arguments, each the address of one channel: they win over the
    ``UserContact`` projection and are what an unauthenticated flow (an OTP
    for somebody with no account yet) has instead of one.

    ``content_html`` / ``content_text`` are the raw-content escape hatch:
    when a deployment has opened it (``STAPEL_NOTIFICATIONS["RAW_CONTENT"]``,
    "off" by default), the email body is rendered from them — wrapped in the
    base brand layout — instead of a registered per-type template, and an
    unregistered ``notification_type`` is allowed (group defaults to
    "system", channels derived from the content given). With the hatch shut
    the content is dropped and an unregistered type is refused, because a
    caller-supplied body inside this brand's letterhead is a phishing kit
    for anything that can reach the bus (see raw_content.py).

    Idempotency is per channel and per recipient, claimed in the database
    before the dispatch rather than checked before the send — see
    ``delivery.claim`` / ``models.NotificationDelivery``.

    For an inbox-enabled type (``categories.inbox_enabled``; never while
    ``NOTIFICATIONS_INBOX`` is off) the inbox row is written first, once per
    ``dedup_key``/event, whatever happens to the channels after it. Each
    channel then passes, in order: the group preference, the recipient's
    category switch, quiet hours (``quiet_hours.decide``: held, silent or
    dropped as the type's mode or the recipient says), the
    destination's send budget (``rate_limits.py``) and the delivery claim.

    Returns a :class:`~stapel_notifications.outcomes.DispatchResult`: one
    typed outcome per channel. ``only_channels`` and ``release`` are the
    quiet-hours releaser's: replay one held channel, past the checks it
    already passed, without writing a second inbox row. ``feed_item_id`` is
    the releaser's too: the held push row that is the feed item
    (``FEED_INCLUDE_UNDELIVERED``) becomes the sent row in place — same id,
    ``created_at`` and ``read_at`` — instead of a second feed item.
    ``requested_at`` is the Unix time of the original request, for a type that
    declares ``expires`` (``delivery_profile``); a replay passes the same one.
    ``silent`` is the releaser's: a push replayed inside a window that opened
    again goes out without sound.
    """
    variables = dict(variables or {})
    result = DispatchResult(notification_type=notification_type)
    content_html, content_text = apply_raw_content_policy(
        notification_type, content_html, content_text
    )
    has_content = bool(content_html or content_text)
    routing = get_routing(notification_type)
    if not routing:
        if not has_content:
            logger.error(
                "Unknown notification type: %s (register it via "
                "STAPEL_NOTIFICATIONS['TYPES'] or pass content_html/"
                "content_text)", notification_type,
            )
            return result
        # Ad-hoc notification: raw content, no registry entry required.
        channels = ["email"]
        if content_text:
            channels += (
                (["push"] if user_id else [])
                + (["sms"] if phone else [])
                + (["telegram"] if telegram_chat_id else [])
            )
        routing = {"channels": channels, "group": "system"}

    if cancellation.is_cancel(routing):
        # A message to devices, not to a person: none of what follows applies.
        return cancellation.process(
            notification_type, routing, user_id=user_id, variables=variables,
            language=language,
        )
    cancellable = notification_type in cancellation.cancellable_types()
    if EXPIRES in routing and requested_at is None:
        requested_at = now_epoch()
    profile = profile_of(
        notification_type, routing, variables, requested_at,
        max_lifetime=cancellation.MAX_RING_LIFETIME if cancellable else None,
    )
    tag_facts = cancellation.facts(profile) if cancellable and profile.tag else {}

    group = routing.get("group", "")
    routed = _channel_list(routing)
    if not isinstance(routing.get("channels"), _CHANNEL_CONTAINERS):
        logger.error(
            "notifications: %s has no list of channels, so it is sent nowhere "
            "(notifications.E016)", notification_type,
        )
    meta = request_meta(routing, variables)
    result.priority = meta.priority
    result.category = meta.category

    # Resolve user settings and contact info
    settings_obj = None
    contact = None
    if user_id:
        settings_obj = UserNotificationSettings.objects.filter(user_id=user_id).first()
        contact = UserContact.objects.filter(user_id=user_id, is_active=True).first()

    # Language: the recipient's own choice (asked of profiles by name, not
    # mirrored here), then the caller's, then the recipient's last observed
    # language, then — as a stated decision for the unregistered invitee —
    # the sender's. The whole chain and its reasoning live in language.py.
    choice = resolve_language(user_id, language)
    lang = choice.language

    # Resolve recipient contact info
    recipient_email = email or (contact.email if contact else None)
    recipient_phone = phone or (contact.phone if contact else None)
    recipient_telegram = telegram_chat_id or (
        contact.telegram_chat_id if contact else None
    )

    # Resolve translations
    keys = _get_keys_for_type(notification_type)
    translations = _resolve_translations(keys, lang)

    # Build template variables: merge translations (short key) + user variables
    prefix = f"notification.{notification_type}."
    all_vars = {}
    for key, value in translations.items():
        # Use short key names for templates (e.g. "heading" instead of "notification.otp_code.heading")
        if key.startswith(prefix):
            short_key = key[len(prefix):]
            all_vars[short_key] = value
        elif key.startswith("notification.footer."):
            short_key = "footer_" + key.split(".")[-1]
            all_vars[short_key] = value

    # Before the caller's variables join: only the type's own texts name a label.
    labels = labels_for(
        list(all_vars.values()), variables, lambda names: _resolve_translations(names, lang))

    # Only allow known variable names — prevent overwriting translation keys
    reserved_keys = set(all_vars.keys())
    for k, v in variables.items():
        if k not in reserved_keys:
            all_vars[k] = v
    all_vars.update(labels)

    # Company branding — used in templates and formatted translation strings
    import datetime
    all_vars.setdefault("company_name", notifications_settings.COMPANY_NAME)
    all_vars.setdefault("company_url", notifications_settings.COMPANY_URL)

    # The footer link shows the HOST, not the brand name again. A brand can
    # run many instances (3571.brand.example, brand.example, a customer's
    # own deployment), and a footer reading the brand for the third time
    # in one email tells the reader nothing about which one wrote to them.
    company_url = all_vars.get("company_url") or ""
    if company_url:
        from urllib.parse import urlparse

        parsed = urlparse(company_url if "//" in company_url else f"//{company_url}")
        all_vars.setdefault("company_host", parsed.netloc or company_url)
    else:
        all_vars.setdefault("company_host", "")
    all_vars.setdefault("company_address", notifications_settings.COMPANY_ADDRESS)
    all_vars.setdefault(
        "company_year",
        str(notifications_settings.COMPANY_YEAR or datetime.date.today().year),
    )

    # Brand colors — consumed by the email base layout (_base.html)
    all_vars.setdefault("brand_primary", notifications_settings.BRAND_PRIMARY)
    all_vars.setdefault("brand_primary_dark", notifications_settings.BRAND_PRIMARY_DARK)
    all_vars.setdefault("brand_bg", notifications_settings.BRAND_BG)
    all_vars.setdefault("brand_text", notifications_settings.BRAND_TEXT)

    # Add unsubscribe/manage URLs — only for a type the policy allows one on.
    #
    # routing.unsubscribe_allowed is the whole rule (allowlisted group, not
    # transactional, not security-class); it is asked here and again in
    # _dispatch, from the same routing entry, so neither the footer nor the
    # header can appear without the other having been granted. No
    # unsubscribe_url means the base layout falls back to the minimal footer,
    # which is the point: the "you agreed to receive messages from us"
    # consent line is a lie on a personal invitation and an absurdity on a
    # passcode.
    # An ABSOLUTE base or no affordance at all. With FRONTEND_URL empty this
    # built "/profiles/notifications/unsubscribe/?token=…" — a relative path,
    # which then became the `List-Unsubscribe` header. That header is not a
    # valid RFC 2369 URL without a scheme, and the visible footer link is a
    # dead relative href in every mail client, so the letter ADVERTISED
    # one-click unsubscribe (including `List-Unsubscribe-Post`) and honoured
    # nothing. Worse than no affordance, which is the honest state: absent,
    # the base layout falls back to the minimal footer and the header is not
    # emitted, because both are guarded on this variable's presence.
    #
    # checks.E006 refuses a deployment that routes unsubscribable mail to
    # email without an absolute FRONTEND_URL, so silence here is the safe
    # runtime half of a condition the boot already named.
    frontend_url = (notifications_settings.FRONTEND_URL or "").rstrip("/")
    if user_id and unsubscribe_allowed(routing) and _is_absolute_url(frontend_url):
        token = generate_unsubscribe_token(user_id, group, "email")
        all_vars["unsubscribe_url"] = f"{frontend_url}/profiles/notifications/unsubscribe/?token={token}"
        all_vars["manage_notifications_url"] = f"{frontend_url}/settings/notifications"
    elif user_id and unsubscribe_allowed(routing):
        logger.warning(
            "notifications: %s may carry an unsubscribe but "
            "STAPEL_NOTIFICATIONS['FRONTEND_URL']=%r is not an absolute URL — "
            "the footer link and the List-Unsubscribe header are OMITTED. An "
            "unsubscribe that cannot be clicked is worse than none. See "
            "notifications.E006.",
            notification_type, notifications_settings.FRONTEND_URL,
        )

    # Logo: whatever the host configured, or nothing. There is no packaged
    # fallback image any more — an empty value makes the header render the
    # company name as text instead of an <img> that cannot load.
    all_vars["logo_url"] = notifications_settings.LOGO_URL

    # Format translation values with variables (e.g. "{code}" → "1234")
    # Uses _SafeFormatter to prevent attribute/index access in format strings
    formatter = _SafeFormatter()
    for key in list(all_vars.keys()):
        val = all_vars[key]
        if isinstance(val, str) and '{' in val:
            try:
                all_vars[key] = formatter.vformat(val, (), _SafeFormatDict(all_vars))
            except (KeyError, ValueError, IndexError):
                pass

    if tag_facts and user_id and cancellation.is_over(user_id, notification_type, profile.tag):
        # Its cancel, or what superseded it, came first.
        for channel in routed:
            if only_channels is None or channel in only_channels:
                _journal_skip(result, notification_type, channel, CANCELLED, user_id, lang)
        return result
    supersedes = routing.get(SUPERSEDES) if user_id and profile.tag and not release else None
    if supersedes:
        cancellation.close(user_id, supersedes, profile.tag)

    # The inbox row, before any channel: what the person can read does not
    # depend on what could be delivered to them.
    key = inbox_idempotency_key(notification_type, dedup_key, event_id)
    inbox_item = None
    if inbox_item_id:
        # A replay (quiet-hours release, a parked dispatch) of a request
        # whose row was written the first time round. With the inbox axis
        # off no push names a row, whenever it was written.
        if inbox_on():
            result.inbox_item_id = str(inbox_item_id)
    elif meta.inbox and user_id and not release:
        inbox_item, created = record_inbox_item(
            user_id=user_id,
            notification_type=notification_type,
            meta=meta,
            title=all_vars.get("inbox_title") or all_vars.get(
                "push_title", all_vars.get("heading", "")
            ),
            body=all_vars.get("inbox_body") or all_vars.get(
                "push_body", all_vars.get("body", content_text or "")
            ),
            url=link_of(all_vars, routing) or "",
            data={**telemetry(notification_type, variables, routing), **tag_facts},
            key=key,
            event_id=event_id,
        )
        result.inbox_item_id = str(inbox_item.id)
        result.inbox_created = created

    # Dispatch to each channel. ``any_delivered`` / ``any_reachability_gap``
    # feed the post-loop check below: a skip caused by "no address on this
    # channel" (or an outright dispatch failure) is a REACHABILITY problem,
    # distinct from a skip caused by the recipient's own notification
    # preference (``_should_send`` False) — the latter is the system working
    # as designed and must stay quiet.
    any_delivered = False
    any_reachability_gap = False
    for channel in routed:
        if only_channels is not None and channel not in only_channels:
            continue
        refusal = _profile_refusal(profile, channel)
        # A refusal of the push alone (its tag, its data) goes on to the skip
        # branch below, where the recipient's own switch and ``drop`` come first.
        if refusal and refusal not in (COLLAPSE_INVALID, PUSH_DATA_TOO_LARGE):
            _journal_skip(result, notification_type, channel, refusal, user_id, lang)
            continue
        # FEED_INCLUDE_UNDELIVERED: the one feed item this event already has
        # for this person (held, muted or summarised), if any. A send turns
        # it into the sent row in place; nothing writes a second one.
        feed_row = feed_item_id
        if (
            feed_row is None and channel == "push" and user_id and event_id
            and feed_rows.include_undelivered()
        ):
            feed_row = _existing_feed_row(user_id, event_id, notification_type)
        msg = ChannelMessage(
            channel=channel,
            notification_type=notification_type,
            routing=routing,
            all_vars=all_vars,
            lang=lang,
            user_id=user_id,
            email=recipient_email,
            phone=recipient_phone,
            telegram_chat_id=recipient_telegram,
            content_html=content_html,
            content_text=content_text,
            log_id=(
                uuid.UUID(str(feed_row)) if feed_row and channel == "push"
                else uuid.uuid4()
            ),
            priority=meta.priority,
            category=meta.category,
            inbox_item_id=result.inbox_item_id,
            profile=profile,
        )
        recipient = _get_recipient(msg)
        skip_reason = "" if release else _preference_skip(
            group, channel, settings_obj, user_id, meta
        )
        decision = quiet_hours.Decision(quiet_hours.SILENT if silent else quiet_hours.DELIVER)
        if not release and not skip_reason:
            decision = quiet_hours.decide(
                user_id, notification_type, routing, meta.priority, channel,
                deadline=profile.deadline,
            )
            if decision.mode == quiet_hours.DROP:
                skip_reason = QUIET_HOURS
        # The recipient's own switch, and a quiet-hours drop, outrank the refusal.
        skip_reason = skip_reason or refusal
        if skip_reason == PUSH_DATA_TOO_LARGE:
            logger.error(
                "notifications: %s not pushed — its push_data is over %d bytes",
                notification_type, PUSH_DATA_MAX_BYTES,
            )
        if channel == "push" and decision.mode == quiet_hours.SILENT:
            msg = dataclasses.replace(msg, silent=True)
        if skip_reason:
            # With FEED_INCLUDE_UNDELIVERED a muted or dropped push is still a
            # feed item: the switch mutes the push, not the record. One item per event:
            # not when the event already has one, or was delivered on push.
            as_feed_item = (
                channel == "push" and user_id and feed_rows.include_undelivered()
                and feed_rows.feed_when_undelivered(routing)
                # A reason the feed does not list claims no item.
                and (SKIPPED, skip_reason) in feed_rows.UNDELIVERED_STATES
                and not feed_row
                and not _push_delivered(event_id, recipient, msg)
                and _first_feed_record(event_id, channel, recipient, notification_type)
            )
            entry = NotificationLog.objects.create(
                user_id=user_id,
                notification_type=notification_type,
                channel=channel,
                status="skipped",
                reason=skip_reason,
                language=lang,
                recipient=recipient,
                **(_feed_copy(notification_type, all_vars, variables, routing, choice, event_id,
                              tag_facts)
                   if as_feed_item else {}),
            )
            # No `notification.new` frame: a muted item is not an alert.
            result.channels[channel] = ChannelOutcome(SKIPPED, skip_reason)
            continue

        if (
            decision.mode == quiet_hours.HOLD
            # A push no device can show is not held: it would wake nobody, and
            # sending it now records the denied devices in the journal.
            and not (channel == "push" and _push_devices_all_denied(user_id))
        ):
            # With FEED_INCLUDE_UNDELIVERED the held push is a feed item
            # now; the release turns this very row into the sent one. An
            # event already delivered on push is no new item (its release
            # will be a duplicate), and an event that already has an item
            # keeps it, now held.
            as_new_item = (
                channel == "push" and feed_rows.include_undelivered()
                and feed_rows.feed_when_undelivered(routing)
                and not feed_row
                and not _push_delivered(event_id, recipient, msg)
            )
            feed_row_id = uuid.uuid4() if as_new_item else (
                uuid.UUID(str(feed_row)) if feed_row and channel == "push" else None
            )
            # "summary" journals each push it covers as `digested`; the
            # releaser needs the held journal row's id for that.
            journal_id = (
                uuid.uuid4() if channel == "push" and not as_new_item
                and release_mode() == "summary" else None
            )
            held = defer_delivery(
                user_id=user_id,
                notification_type=notification_type,
                channel=channel,
                key=key,
                priority=meta.priority,
                inbox_item_id=result.inbox_item_id,
                request={
                    "variables": variables,
                    "inbox_item_id": result.inbox_item_id,
                    "email": email,
                    "phone": phone,
                    "telegram_chat_id": telegram_chat_id,
                    "language": language,
                    "event_id": event_id,
                    "content_html": content_html,
                    "content_text": content_text,
                    "dedup_key": dedup_key,
                    **({"requested_at": requested_at} if EXPIRES in routing else {}),
                    **({"feed_item_id": str(feed_row_id)} if feed_row_id else {}),
                    **({"journal_log_id": str(journal_id)} if journal_id else {}),
                },
                release_at=decision.release_at,
            )
            as_feed_item = bool(as_new_item and held)
            if held and feed_row_id and not as_new_item:
                NotificationLog.objects.filter(id=feed_row_id).update(
                    status=DEFERRED, reason=QUIET_HOURS,
                )
            entry_id = feed_row_id if as_feed_item else (journal_id if held else None)
            NotificationLog.objects.create(
                **({"id": entry_id} if entry_id else {}),
                user_id=user_id,
                notification_type=notification_type,
                channel=channel,
                status=DEFERRED,
                reason=QUIET_HOURS,
                language=lang,
                recipient=recipient,
                **(_feed_copy(notification_type, all_vars, variables, routing, choice, event_id,
                              tag_facts)
                   if as_feed_item else {}),
            )
            # No `notification.new` frame: quiet hours are not the time
            # for an alert. The item is on the next page read.
            result.channels[channel] = ChannelOutcome(DEFERRED, QUIET_HOURS)
            continue

        if budget_spent(notification_type, routing, channel, recipient):
            logger.warning(
                "notifications: %s/%s not sent — the destination's send budget "
                "for this type is spent", notification_type, channel,
            )
            NotificationLog.objects.create(
                user_id=user_id,
                notification_type=notification_type,
                channel=channel,
                status="skipped",
                reason=RATE_LIMITED,
                language=lang,
                recipient=recipient,
            )
            result.channels[channel] = ChannelOutcome(SKIPPED, RATE_LIMITED)
            continue

        template_version = _template_version(msg)
        if _sent_under_untyped_claim(msg, event_id, recipient) or not claim_delivery(
            event_id, channel, recipient, template_version
        ):
            logger.info(
                "Skipping duplicate delivery: event_id=%s channel=%s recipient=%s",
                event_id, channel, recipient,
            )
            result.channels[channel] = ChannelOutcome(SKIPPED, DUPLICATE)
            continue

        if profile.expired():
            # Asked again here: the checks above, and the claim, took time.
            release_delivery(event_id, channel, recipient, template_version)
            _journal_skip(result, notification_type, channel, EXPIRED, user_id, lang)
            continue
        try:
            delivered = _dispatch(msg)
            if not delivered:
                release_delivery(event_id, channel, recipient, template_version)
                # Nothing was handed to a provider — there was no address on
                # this channel for this recipient. Recording that as "sent"
                # (which it was, for years) made the delivery log lie about
                # the single most common shape in the library: an OTP for an
                # email-only recipient still wrote an sms row reading
                # "sent → unknown".
                # INFO: a recipient without an address on one of the routed
                # channels is ordinary (an e-mail-only account and an OTP
                # routed to e-mail + SMS). The case that matters — a known
                # account the mirror lost — is raised to ERROR just below.
                logger.info(
                    "Skipped %s/%s: no %s address for this recipient",
                    notification_type, channel, channel,
                )
                skipped_row = NotificationLog.objects.create(
                    user_id=user_id,
                    notification_type=notification_type,
                    channel=channel,
                    status="skipped",
                    reason=NO_ADDRESS,
                    language=lang,
                    recipient=recipient,
                    error_message=f"no {channel} address for this recipient",
                )
                result.channels[channel] = ChannelOutcome(SKIPPED, NO_ADDRESS)
                # The seam that used to end here. A skip for an account that
                # EXISTS upstream is a broken contact mirror, not a person
                # without an address, and it now says so at ERROR under a
                # stable fingerprint — plus, for the narrow allowlist of
                # transactional types, the request is parked so the mirror's
                # repair can still deliver it. See contact_gap.py.
                report_missing_contact(
                    notification_type=notification_type,
                    channel=channel,
                    user_id=user_id,
                    event_id=event_id,
                )
                park_dispatch(
                    log=skipped_row,
                    user_id=user_id,
                    notification_type=notification_type,
                    channel=channel,
                    event_id=event_id,
                    language=lang,
                    request={
                        "variables": variables,
                        "language": lang,
                        "event_id": event_id,
                        **(
                            {"inbox_item_id": result.inbox_item_id}
                            if result.inbox_item_id else {}
                        ),
                        **({"requested_at": requested_at} if EXPIRES in routing else {}),
                    },
                )
                any_reachability_gap = True
                continue
            # What the channel LEARNED, beyond the boolean. Push records the
            # number of handsets it actually reached; 0 means the row exists
            # in the in-app feed and nothing left the building. That is not a
            # delivery for escalation purposes, even though the row is
            # legitimately "sent" — see NotificationLog.device_count.
            device_count = msg.facts.get("device_count")
            devices_denied = bool(msg.facts.get("all_devices_denied"))
            if devices_denied:
                # Every device reported it cannot show notifications: the
                # person's own setting — neither a delivery nor a gap.
                pass
            elif device_count == 0:
                any_reachability_gap = True
            else:
                any_delivered = True
            confirm_delivery(event_id, channel, recipient, template_version)
            sent_fields = dict(
                status="sent",
                reason=DEVICES_DENIED if devices_denied else "",
                device_count=device_count,
                device_outcomes=msg.facts.get("device_outcomes"),
                language=lang,
                recipient=recipient,
                **_feed_copy(notification_type, all_vars, variables, routing, choice, event_id,
                             tag_facts),
            )
            entry = None
            if feed_row and channel == "push":
                entry = _settle_feed_row(
                    msg.log_id, user_id, sent_fields,
                    {"provider_ref": msg.facts.get("provider_ref")},
                )
            announce = entry is None
            if entry is None:
                entry = NotificationLog.objects.create(
                    id=msg.log_id,
                    user_id=user_id,
                    notification_type=notification_type,
                    channel=channel,
                    **sent_fields,
                    # A channel whose provider names the delivery (a flash
                    # call's id) records it, so a support case can find it.
                    library_facts={"provider_ref": msg.facts.get("provider_ref")},
                )
            # The feed is the push journal (NotificationFeedView reads
            # status="sent", channel="push"), so this row IS the new feed
            # item — tell the recipient's open screens, after the row is
            # durable. A no-op on a host with no signal transport, and
            # best-effort by contract: the row is the truth, the frame is
            # the courtesy.
            result.channels[channel] = ChannelOutcome(
                SENT, DEVICES_DENIED if devices_denied else "",
            )
            # No `notification.new` frame for a silent push: a frame is an alert
            # to an open screen. The item is on the next page read.
            if channel == "push" and announce and not msg.silent:
                broadcast_feed_item(entry)
            if channel == "push" and supersedes:
                cancellation.replaced_on(
                    user_id, supersedes, profile.tag, msg.facts.get("device_outcomes"),
                )
            if channel == "push" and tag_facts and cancellation.is_over(
                user_id, notification_type, profile.tag,
            ):
                # Ended while this push was on its way.
                cancellation.withdraw(
                    user_id, notification_type, profile.tag, variables=variables,
                    language=language, late=True,
                )
        except Exception as e:
            release_delivery(event_id, channel, recipient, template_version)
            from django.core.exceptions import ImproperlyConfigured

            reason = (
                PROVIDER_UNCONFIGURED if isinstance(e, ImproperlyConfigured)
                else PROVIDER_FAILED
            )
            logger.error(
                "Failed to send %s/%s to user %s (%s): %s",
                notification_type, channel, user_id, reason, e,
            )
            NotificationLog.objects.create(
                user_id=user_id,
                notification_type=notification_type,
                channel=channel,
                status="failed",
                reason=reason,
                language=lang,
                recipient=recipient,
                error_message=str(e)[:500],
            )
            result.channels[channel] = ChannelOutcome(FAILED, reason, error=e)
            any_reachability_gap = True

    if supersedes and result.reason("push") != DUPLICATE:
        # Where the replacement did not arrive (held, muted, refused), the
        # banner it was to replace still goes. A duplicate is a replacement
        # that may be on screen already: a cancel would remove it.
        cancellation.withdraw(
            user_id, supersedes, profile.tag, variables=variables, language=language,
        )

    # This is the "must not be able to stay silent" guarantee: a caller
    # that gets an event queued (``request_notification`` returned True, a
    # 201 upstream) has no synchronous signal at all — dispatch happens
    # later, off a Kafka consumer, with nothing to hand a failure back to.
    # Per-channel rows already recorded the "skipped"/"failed" detail above
    # at WARNING; nobody reads NotificationLog proactively. When NONE of
    # the routed channels reached the recipient AND at least one of them
    # failed for a reachability reason (not merely "the recipient opted
    # out"), escalate to ERROR with a distinct, greppable prefix so
    # log-based alerting (Sentry issue capture, a CloudWatch/Loki alarm on
    # this string, etc.) has something to catch. Found live: a workspace
    # invitation got a 201 and created the row, but nobody was ever told —
    # "no email address for this recipient" sat at WARNING in a consumer
    # log and nothing downstream ever looked at it.
    if routed and any_reachability_gap and not any_delivered:
        logger.error(
            "NOTIFICATION UNDELIVERABLE: %s reached no channel at all "
            "(tried %s) for user_id=%s email=%s phone=%s telegram=%s "
            "event_id=%s — the recipient was never notified",
            notification_type, routed, user_id,
            recipient_email, recipient_phone, recipient_telegram, event_id,
        )
    return result


def _profile_refusal(profile: DeliveryProfile, channel: str) -> str:
    """Why the type's own declaration keeps this from being sent, or ""."""
    if profile.deadline_invalid:
        return EXPIRES_INVALID
    if profile.expired():
        return EXPIRED
    if channel == "push":
        # Facts of a push; another channel is sent without them.
        if profile.tag_invalid:
            return COLLAPSE_INVALID
        if profile.push_data_too_large:
            return PUSH_DATA_TOO_LARGE
    return ""


def _journal_skip(result, notification_type, channel, reason, user_id, lang) -> None:
    NotificationLog.objects.create(
        user_id=user_id, notification_type=notification_type, channel=channel,
        status=SKIPPED, reason=reason, language=lang,
    )
    result.channels[channel] = ChannelOutcome(SKIPPED, reason)


def _feed_copy(notification_type, all_vars, variables, routing, choice, event_id,
               tag_facts: dict) -> dict:
    """What a feed row shows: title, body and the journal's ``data``."""
    return {
        "title": all_vars.get("push_title", all_vars.get("heading", "")),
        "body": all_vars.get("push_body", all_vars.get("body", "")),
        "data": {
            # Declared telemetry only, and never a credential-shaped
            # value even then: this is a delivery journal, not a copy
            # of the passcode/sign-in link/initial password the
            # letter carried (telemetry.py). The log's own keys below
            # are facts about the delivery and must not be
            # overwritable by a template variable of the same name.
            **telemetry(notification_type, variables, routing),
            "notification_type": notification_type,
            # WHY this letter is in this language. A row reading
            # "sender" is a letter addressed on a guess; counting
            # them is how an operator sees a broken language plane
            # without waiting for someone to complain about the
            # wrong language (SELECT data->>'language_source').
            "language_source": choice.source,
            **({"recipient_language_unaskable": True} if not choice.recipient_reachable else {}),
            **({"event_id": event_id} if event_id else {}),
            **tag_facts,
        },
    }


#: Prefix of the delivery-claim slot a muted feed row takes, so a
#: redelivered request does not write a second feed item
#: (``template_version`` of the claim: ``feed-record:<type>``). Per type, as
#: a delivery claim is: one event may notify several types.
FEED_RECORD_CLAIM = "feed-record:"


def _first_feed_record(event_id, channel, recipient, notification_type) -> bool:
    """Is this the first muted feed row of this type for this event? Claimed
    in the same table, and by the same unique constraint, as a delivery."""
    slot = FEED_RECORD_CLAIM + notification_type
    if not claim_delivery(event_id, channel, recipient, slot):
        return False
    confirm_delivery(event_id, channel, recipient, slot)
    return True


def _settle_feed_row(row_id, user_id, fields: dict, library_facts: dict):
    """Turn the event's feed row into the sent one, in place; None when it
    is gone (erased, pruned) and a new row has to be written.

    Found by id alone: the id came from this recipient's own held delivery
    or feed row, and an account merge may have re-parented one and not yet
    the other. Only the delivery's columns are written (``update_fields``):
    a ``POST feed/read/`` landing meanwhile keeps its ``read_at``. ``save()``
    still runs, so the journal's own filter applies.

    The row keeps ``created_at`` (when the notification happened: its place
    in the feed) and records the send moment in ``data.sent_at_epoch``, the
    clock the per-destination send budget reads (``rate_limits``).
    """
    from django.utils import timezone

    from .rate_limits import SENT_AT_KEY

    row = NotificationLog.objects.filter(id=row_id, channel="push").first()
    if row is None:
        return None
    fields = {**fields, "data": {**fields.get("data", {}), SENT_AT_KEY: timezone.now().timestamp()}}
    row.user_id = user_id
    for name, value in fields.items():
        setattr(row, name, value)
    row.library_facts = library_facts
    row.save(update_fields=["user_id", *fields])
    return row


def _existing_feed_row(user_id, event_id, notification_type):
    """The id of this person's undelivered feed item of this type for
    ``event_id`` (one event may notify several types, as its claims do)."""
    from .feed import FEED_MARKER, UNDELIVERED_STATES

    from django.db.models import Q

    states = Q(pk__in=[])
    for status, reason in UNDELIVERED_STATES:
        states |= Q(status=status, reason=reason)
    return (
        NotificationLog.objects.filter(
            states, user_id=user_id, channel="push", data__has_key=FEED_MARKER,
            notification_type=notification_type, data__event_id=event_id,
        ).order_by("created_at").values_list("id", flat=True).first()
    )


def _push_delivered(event_id, recipient, msg) -> bool:
    """Was this event already delivered on push to this recipient, as this
    type? Read from the delivery claim itself, the same row that makes the
    send exactly-once (in either of its formats)."""
    if not event_id:
        return False
    from .models import NotificationDelivery

    return NotificationDelivery.objects.filter(
        event_id=event_id, channel="push", recipient=recipient,
        template_version=_template_version(msg), state=NotificationDelivery.DELIVERED,
    ).exists() or _sent_under_untyped_claim(msg, event_id, recipient)


def _push_devices_all_denied(user_id) -> bool:
    """The user has push devices and every one reported permission denied."""
    from .models import DevicePushToken

    rows = DevicePushToken.objects.filter(user_id=user_id).planned()
    return rows.exists() and not rows.exclude(
        permission=DevicePushToken.PERMISSION_DENIED,
    ).exists()


def _dispatch(msg: ChannelMessage) -> bool:
    """Hand one message to the channel that owns it.

    Routing used to be an if/elif chain over four hardcoded names right
    here, so a new channel — an in-app feed, a webhook, a chat gateway —
    was an upstream patch and nothing else. It is now a lookup in the
    channel registry (``STAPEL_NOTIFICATIONS["CHANNELS"]`` merged over the
    built-ins), and everything around this call stays where it was: the
    preference gate, the delivery claim, the journal row and the telemetry
    allowlist wrap a host's channel exactly as they wrap email.

    Returns True when the message was handed to the channel's provider, and
    False when there was nothing to deliver it TO — no email address, no
    phone number, no telegram chat id for this recipient. That distinction
    is the caller's to log: "no address" is not a delivery and must not be
    recorded as one (see ``process_notification``). A provider that is
    reached and then fails raises, as before.
    """
    channel = get_channel(msg.channel)
    if channel is None:
        raise ValueError(f"Unknown channel: {msg.channel}")
    return bool(channel.deliver(msg))


def _template_version(msg: ChannelMessage) -> str:
    """What a delivery claim is claiming: the type and its rendering.

    The type is always in it: one event may notify one recipient with several
    types, and two of them may share a template.
    """
    rendering = _rendering_version(msg)
    if rendering == msg.notification_type:
        return rendering
    return f"{msg.notification_type}|{rendering}"[:255]


def _sent_under_untyped_claim(msg: ChannelMessage, event_id, recipient) -> bool:
    """Was this delivered under the 0.36.0 claim, which named the rendering
    alone (an e-mail template, ``raw``)?

    Such a claim does not say which type it was for, so it counts only when
    the journal shows this type sent. Otherwise the message goes out: a
    repeated letter rather than a lost one.
    """
    rendering = _rendering_version(msg)
    if not event_id or rendering == msg.notification_type:
        return False
    from .models import NotificationDelivery

    if not NotificationDelivery.objects.filter(
        event_id=event_id, channel=msg.channel, recipient=recipient,
        template_version=rendering, state=NotificationDelivery.DELIVERED,
    ).exists():
        return False
    return NotificationLog.objects.filter(
        notification_type=msg.notification_type, channel=msg.channel,
        recipient=recipient, status="sent", data__event_id=event_id,
    ).exists()


def _rendering_version(msg: ChannelMessage) -> str:
    """Which rendering of the notification is being sent.

    Only email renders a template, so only email declares a
    ``template_version``; every other channel composes its text from the
    type's translations and the type itself is the version. A host channel
    that renders something of its own says so the same way, by giving its
    ``Channel`` a ``template_version``.
    """
    if msg.content_html or msg.content_text:
        return "raw"
    channel = get_channel(msg.channel)
    if channel is not None and channel.template_version is not None:
        return channel.template_version(msg)
    return msg.notification_type


def _get_recipient(msg: ChannelMessage) -> str:
    """Recipient identifier for the delivery claim and the journal.

    Half the idempotency key, so it has to be stable for one recipient on
    one channel. The channel owns it: a channel addressed by account rather
    than by contact detail (push, and most host channels) falls back to the
    user id.
    """
    channel = get_channel(msg.channel)
    if channel is None:
        return "unknown"
    return channel.address(msg) or "unknown"


class _SafeFormatDict(dict):
    """Dict that returns {key} for missing keys during format_map."""
    def __missing__(self, key):
        return '{' + key + '}'


class _SafeFormatter(string.Formatter):
    """Formatter that blocks attribute/index access to prevent injection."""

    def get_field(self, field_name, args, kwargs):
        # Only allow simple field names — no dots or brackets
        if '.' in field_name or '[' in field_name:
            raise KeyError(field_name)
        return super().get_field(field_name, args, kwargs)
