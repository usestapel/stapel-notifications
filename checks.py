"""Django system checks for stapel-notifications.

Policy (docs/library-standard.md §3.7): W-level for a deployment that will
run but will do something the operator did not ask for. A deployment that
cannot ask anybody which language they read in still sends mail — in the
sender's language, to everybody, forever, and the only feedback loop is a
recipient complaining. That belongs in ``manage.py check``, not in a
support ticket.

E-level for the registrations and settings that are defects under every
reading — an unknown group, a channel with no preference field, a provider
name that resolves to nothing, and a host override that demotes a built-in
security type out of its class. Each produces mail a recipient cannot
control, mail nobody sends, or a passcode carrying a one-click opt-out from
all security mail; none has a legitimate use, so they stop the boot rather
than warn.
"""
import re

from django.conf import settings as django_settings
from django.core import checks
from django.core.exceptions import ImproperlyConfigured

from .language import PROFILES_LANGUAGE
from .routing import (
    NOTIFICATION_ROUTING,
    SECURITY_GROUPS,
    SWITCHABLE_GROUPS,
    UNSUBSCRIBABLE_GROUPS,
    VALID_GROUPS,
    _CHANNEL_CONTAINERS,
    _channel_list,
    unsubscribe_allowed,
)

_HINT = (
    "Install/enable stapel-profiles (>= 0.12.1) in this service, or point "
    "STAPEL_COMM['FUNCTION_TRANSPORT'] + ['FUNCTION_ROUTES'] at the service "
    "that owns profiles, or register your own provider for "
    f"'{PROFILES_LANGUAGE}' returning "
    "{'app_language': str|None, 'auto_detected_language': str|None}. "
    "Silence with SILENCED_SYSTEM_CHECKS if this deployment really is "
    "single-language."
)


@checks.register(checks.Tags.compatibility)
def check_recipient_language_is_askable(app_configs, **kwargs):
    """W: can this deployment learn a recipient's language at all?

    Only the in-process transport can be answered here with certainty — a
    remote transport needs a route, which we can check, but liveness of the
    other service is not a boot-time question.
    """
    from stapel_core.comm import comm_setting, function_registry

    transport = comm_setting("FUNCTION_TRANSPORT", "inprocess")

    if transport == "inprocess":
        if PROFILES_LANGUAGE in function_registry.names():
            return []
        return [checks.Warning(
            f"No provider for the '{PROFILES_LANGUAGE}' comm Function, so no "
            "recipient's own language can ever be resolved: every "
            "notification will be sent in the language of whoever triggered "
            "it (delivery rows will read language_source='sender').",
            hint=_HINT,
            id="stapel_notifications.W001",
        )]

    if transport == "http":
        routes = comm_setting("FUNCTION_ROUTES", {}) or {}
        if not any(PROFILES_LANGUAGE.startswith(prefix) for prefix in routes):
            return [checks.Warning(
                f"FUNCTION_TRANSPORT='http' but no STAPEL_COMM['FUNCTION_ROUTES'] "
                f"prefix matches '{PROFILES_LANGUAGE}': the call cannot be routed, "
                "so every notification will be sent in the sender's language.",
                hint=_HINT,
                id="stapel_notifications.W002",
            )]

    return []


# ── Unsubscribe policy: the registration defects (routing.py) ─────────

#: Words that name an account-security or authentication message. Used only
#: to WARN: a type whose name says "passcode" while its group says "bulk
#: mail" is nearly always a misclassification, and the cost of the miss is a
#: recipient one machine-actionable click away from silencing every security
#: email the platform sends them. A false positive is answered by declaring
#: ``"security": True`` — which is the right declaration anyway.
_SECURITY_WORDS = re.compile(
    r"(?:^|[._-])(?:"
    r"otp|passcode|password|passwd|pin|login|logout|signin|signup|session|"
    r"sessions|mfa|2fa|totp|otc|auth|authenticator|verify|verification|"
    r"security|secure|device|devices|credential|credentials|token|recovery|"
    r"reset|unlock|lockout|suspicious|breach|compromise|impersonat\w*"
    r")(?:$|[._-])"
)

_SECURITY_HINT = (
    "Move the type into the 'auth' group (mandatory, never unsubscribable), "
    "or — if the recipient must keep the right to switch it off — leave the "
    "group as it is and add \"security\": True to the routing entry, which "
    "removes the unsubscribe affordance without touching the preference. "
    "Silence with SILENCED_SYSTEM_CHECKS if the name is a false alarm."
)


def _effective_types() -> dict:
    """Every registered type with its EFFECTIVE routing entry."""
    from .conf import notifications_settings

    return {**NOTIFICATION_ROUTING, **(notifications_settings.TYPES or {})}


@checks.register(checks.Tags.compatibility)
def check_notification_groups_are_known(app_configs, **kwargs):
    """E: a type registered under a group nothing in the system knows.

    A group is also the name of the per-channel preference field
    (``email_system``, ``push_messages``, …). A type under 'sistem' has no
    field, so ``_should_send`` falls through to "send" and the recipient can
    never switch it off — mandatory mail that is not security mail. Under
    the old ``group != "auth"`` rule the same typo also handed it a
    one-click unsubscribe.
    """
    errors = []
    for notification_type, routing in sorted(_effective_types().items()):
        group = (routing or {}).get("group")
        if group in VALID_GROUPS:
            continue
        errors.append(checks.Error(
            f"STAPEL_NOTIFICATIONS['TYPES'][{notification_type!r}] has "
            f"group={group!r}, which is not one of {sorted(VALID_GROUPS)}. "
            "The group names the recipient's preference field, so this type "
            "is mail nobody can switch off.",
            hint=(
                "Use 'auth' for mandatory security/authentication mail, "
                "'messages' for user-to-user, 'calls' for calls, 'system' for "
                "everything else. "
                "The set is closed on purpose (routing.VALID_GROUPS)."
            ),
            id="stapel_notifications.E001",
        ))
    return errors


@checks.register(checks.Tags.compatibility)
def check_no_security_type_is_unsubscribable(app_configs, **kwargs):
    """E: a host override that demoted a built-in security type.

    ``get_routing`` lets ``STAPEL_NOTIFICATIONS['TYPES']`` REPLACE a built-in
    entry wholesale — it does not merge. So a host that only wanted to drop
    the SMS channel from ``otp_code``::

        "TYPES": {"otp_code": {"channels": ["email"]}}

    silently dropped ``"group": "auth"`` with it. There is no reading of that
    edit under which a passcode should become unsubscribable, so it is an
    error, not a warning.
    """
    errors = []
    for notification_type, routing in sorted(_effective_types().items()):
        builtin = NOTIFICATION_ROUTING.get(notification_type) or {}
        was_security = builtin.get("group") in SECURITY_GROUPS or builtin.get("security")
        if not was_security:
            continue
        routing = routing or {}
        if routing.get("group") in SECURITY_GROUPS or routing.get("security"):
            continue
        errors.append(checks.Error(
            f"STAPEL_NOTIFICATIONS['TYPES'][{notification_type!r}] overrides a "
            f"built-in security notification (packaged group "
            f"{builtin.get('group')!r}) with group={routing.get('group')!r} and "
            "no \"security\": True. A settings override REPLACES the built-in "
            "entry, it does not merge into it — the security classification "
            "was dropped by the override.",
            hint=(
                "Repeat the classification in the override: "
                f"{{'channels': [...], 'group': {builtin.get('group')!r}}}. " + _SECURITY_HINT
            ),
            id="stapel_notifications.E002",
        ))
    return errors


@checks.register(checks.Tags.security)
def check_raw_content_is_a_decision(app_configs, **kwargs):
    """W: this deployment lets a caller supply the body of branded mail.

    Warn-level, not error: there are deployments where every producer is
    first-party and authenticated and the hatch is genuinely wanted. What
    must not happen is inheriting it — a setting somebody turned on for one
    internal tool three releases ago is the difference between "a bug lets
    you send mail" and "a bug lets you send mail *as us*".
    """
    from .raw_content import HTML, mode

    if mode() != HTML:
        return []
    return [checks.Warning(
        "STAPEL_NOTIFICATIONS['RAW_CONTENT']='html': any producer that can "
        "reach the notification bus can send mail rendered inside this "
        "brand's layout, with markup and links of its own choosing, to a "
        "recipient of its own choosing, under a notification type that need "
        "not be registered. That is first-party phishing with valid SPF/DKIM.",
        hint=(
            "Register the types you send with their own templates and set "
            "RAW_CONTENT to 'off', or to 'text' if callers must be able to "
            "supply a one-off body (their markup is reduced to its text). "
            "Silence with SILENCED_SYSTEM_CHECKS once the producers on this "
            "bus are authenticated and scoped."
        ),
        id="stapel_notifications.W004",
    )]


@checks.register(checks.Tags.compatibility)
def check_security_shaped_types_are_classified(app_configs, **kwargs):
    """W: a type whose NAME reads as security mail, in a bulk-mail group.

    Heuristic on purpose, and warn-level on purpose: nobody can decide from
    a string whether 'device_added' is a security notice or a product tour
    step. What is decidable is that the two answers have very different
    costs, and only one of them is silent.
    """
    warnings = []
    for notification_type, routing in sorted(_effective_types().items()):
        if not unsubscribe_allowed(routing):
            continue
        if not _SECURITY_WORDS.search(notification_type):
            continue
        warnings.append(checks.Warning(
            f"Notification type {notification_type!r} is named like an "
            f"account-security message but sits in group "
            f"{(routing or {}).get('group')!r} "
            f"({sorted(UNSUBSCRIBABLE_GROUPS)} carry List-Unsubscribe + "
            "List-Unsubscribe-Post: One-Click). A mail client or an "
            "anti-abuse scanner can POST that URL with no human involved, "
            "and this library's token unsubscribes the recipient from the "
            "whole group — so one automated click stops the mail that tells "
            "them their account is under attack.",
            hint=_SECURITY_HINT,
            id="stapel_notifications.W003",
        ))
    return warnings


# ── The channel a type is routed to must exist ────────────────────────

@checks.register(checks.Tags.compatibility)
def check_notification_channels_have_a_preference(app_configs, **kwargs):
    """E004: a type routed to a channel nothing can deliver on.

    E001 checks the GROUP half of a routing entry; this is the CHANNEL
    half, and it was the half nobody was told about. A type registered as::

        "TYPES": {"invoice_ready": {"channels": ["webhook"], "group": "system"}}

    names a real group, so E001 is silent — and until the channel registry
    existed there was no ``webhook`` anything: no dispatcher, and no
    ``webhook_system`` switch for the recipient. ``_should_send`` refuses a
    preference it cannot read, so the type was silently undeliverable.

    Since the registry, the fix is available to the host rather than only
    upstream: register the channel in ``STAPEL_NOTIFICATIONS["CHANNELS"]``
    and it gains both a dispatcher and a switch (in
    ``UserNotificationSettings.channel_preferences``). What this check now
    refuses is routing to a channel that is registered NOWHERE — including
    a built-in the host explicitly switched off with ``None``, which is the
    same undeliverable state arrived at deliberately.

    ``auth`` is exempt on purpose: that group is mandatory by design and
    deliberately has no preference field.
    """
    from .channels.registry import registered_channels
    from .services import valid_pref_fields

    valid = valid_pref_fields()
    errors = []
    for notification_type, routing in sorted(_effective_types().items()):
        routing = routing or {}
        group = routing.get("group")
        # An unknown group is E001's story, not this one — do not report the
        # same registration twice under two ids.
        if group not in SWITCHABLE_GROUPS:
            continue
        for channel in _channel_list(routing):
            if f"{channel}_{group}" in valid:
                continue
            errors.append(checks.Error(
                f"STAPEL_NOTIFICATIONS['TYPES'][{notification_type!r}] routes to "
                f"channel {channel!r} in group {group!r}, but no channel "
                f"{channel!r} is registered — so nothing can deliver it and "
                "the recipient has no switch for it. _should_send refuses a "
                "preference it cannot read, which makes this type silently "
                "undeliverable on that channel.",
                hint=(
                    f"Register {channel!r} in STAPEL_NOTIFICATIONS['CHANNELS'] "
                    "(channels/registry.py), or drop it from the entry. "
                    "Registered channels: "
                    f"{registered_channels()}."
                ),
                id="stapel_notifications.E004",
            ))
    return errors


@checks.register(checks.Tags.compatibility)
def check_notification_channels_are_a_list(app_configs, **kwargs):
    """E016: a type whose ``channels`` is missing or no list.

    Such a type is sent on no channel. ``[]`` says so on purpose and is
    accepted; an entry that is empty or ``None`` altogether is E001's.
    """
    errors = []
    for notification_type, routing in sorted(_effective_types().items()):
        if not routing or isinstance(routing.get("channels"), _CHANNEL_CONTAINERS):
            continue
        errors.append(checks.Error(
            f"STAPEL_NOTIFICATIONS['TYPES'][{notification_type!r}] has "
            f"channels={routing.get('channels')!r}, which is not a list, so this "
            "type is sent on no channel.",
            hint=(
                "Name the channels, for example \"channels\": [\"push\"], or "
                "declare \"channels\": [] for a type that is sent nowhere."
            ),
            id="stapel_notifications.E016",
        ))
    return errors


@checks.register(checks.Tags.compatibility)
def check_channel_registry_resolves(app_configs, **kwargs):
    """E005: a CHANNELS entry that names nothing this process can load.

    Same reasoning as E004 one step earlier: a channel whose dotted path
    does not import is every notification routed to it silently undelivered,
    and the honest moment to find that is boot, not the first passcode.
    """
    from django.core.exceptions import ImproperlyConfigured

    from .channels.registry import _resolve
    from .conf import notifications_settings

    errors = []
    for name, value in (notifications_settings.CHANNELS or {}).items():
        try:
            channel = _resolve(str(name), value)
        except ImproperlyConfigured as exc:
            errors.append(checks.Error(
                str(exc), id="stapel_notifications.E005",
            ))
            continue
        if channel is not None and not callable(channel.deliver):
            errors.append(checks.Error(
                f"STAPEL_NOTIFICATIONS['CHANNELS'][{name!r}] resolves to a "
                f"channel whose deliver is {channel.deliver!r}, not callable.",
                id="stapel_notifications.E005",
            ))
    return errors


# ── Channel providers: what actually happens to a passcode ───────────

#: Short names whose provider accepts a message and delivers it NOWHERE.
#: ``mock`` writes a log line; ``unconfigured`` raises. Both mean "no mail
#: leaves this deployment on this channel".
_NON_DELIVERING = frozenset({"mock", "unconfigured"})


def _provider_axes():
    """(setting key, channel name, provider registry), one per channel.

    Imported lazily: ``channels.push`` imports models at module scope, and
    this module is loaded from ``AppConfig.ready``.
    """
    from .channels.email import _PROVIDERS as EMAIL_PROVIDERS
    from .channels.flash_call import _PROVIDERS as FLASH_CALL_PROVIDERS
    from .channels.push import _PROVIDERS as PUSH_PROVIDERS
    from .channels.sms import _PROVIDERS as SMS_PROVIDERS
    from .channels.telegram import _PROVIDERS as TELEGRAM_PROVIDERS

    return (
        ("EMAIL_PROVIDER", "email", EMAIL_PROVIDERS),
        ("SMS_PROVIDER", "sms", SMS_PROVIDERS),
        ("PUSH_PROVIDER", "push", PUSH_PROVIDERS),
        ("TELEGRAM_PROVIDER", "telegram", TELEGRAM_PROVIDERS),
        ("FLASH_CALL_PROVIDER", "flash_call", FLASH_CALL_PROVIDERS),
    )


@checks.register(checks.Tags.security)
def check_channel_providers_resolve(app_configs, **kwargs):
    """E: a provider setting that names nothing this process can load.

    The resolver used to answer an unknown short name — or a dotted path
    whose import raised — with the channel's MOCK provider and a WARNING.
    The mock returns, and ``services._dispatch`` counts a provider that
    returned as a delivery, so a typo or a missing dependency after a deploy
    downgraded a working mailer to "log the subject, journal it as sent".
    It now raises at send time; asking the same question at boot is what
    turns that into a failed deploy instead of a quiet week of lost OTPs.
    """
    from .channels.sms import _resolve_provider_class
    from .conf import notifications_settings

    errors = []
    for setting, channel, registry in _provider_axes():
        try:
            _resolve_provider_class(
                getattr(notifications_settings, setting), registry, channel, setting
            )
        except ImproperlyConfigured as exc:
            errors.append(checks.Error(
                str(exc),
                hint=(
                    "Fix the value, or install whatever the dotted path needs. "
                    "There is deliberately no fallback: the fallback was a mock "
                    "that reported success."
                ),
                id="stapel_notifications.E003",
            ))
    return errors


@checks.register(checks.Tags.security)
def check_channel_providers_deliver(app_configs, **kwargs):
    """W: a routed channel whose provider sends nothing, outside DEBUG.

    Warn-level, not error: a deployment that never sends SMS, or a staging
    box that must not mail real people, is a legitimate reason to run a
    non-delivering provider — which is exactly why it must not be possible
    to INHERIT one. ``mock`` set for a local checkout three releases ago and
    carried into production is total, silent mail loss on a channel that
    every built-in security type routes to.

    Silent under DEBUG: that deployment has already said it is not
    production.
    """
    from .conf import notifications_settings

    if django_settings.DEBUG:
        return []

    routed = {
        channel
        for routing in _effective_types().values()
        for channel in _channel_list(routing)
    }

    warnings = []
    for setting, channel, _registry in _provider_axes():
        if channel not in routed:
            continue
        name = (getattr(notifications_settings, setting) or "").strip().lower()
        if name not in _NON_DELIVERING:
            continue
        what = (
            "writes a log line and returns"
            if name == "mock"
            else "raises on every send, because no backend was ever chosen"
        )
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['{setting}']={name!r} with DEBUG=False: the "
            f"{channel} provider {what}, so nothing this deployment sends on "
            f"the {channel} channel reaches anybody — including any passcode, "
            "password reset or account-closure notice the effective registry "
            f"routes to {channel}.",
            hint=(
                f"Point {setting} at a real provider (short name or dotted "
                "path). Silence with SILENCED_SYSTEM_CHECKS if this "
                "deployment is deliberately not delivering on this channel."
            ),
            id="stapel_notifications.W005",
        ))
    return warnings


@checks.register(checks.Tags.compatibility)
def check_feed_stream_is_deliverable(app_configs, **kwargs):
    """W006 — a feed socket that accepts clients and never says anything.

    The failure this exists for is the quiet one. ``stapel_realtime`` in
    INSTALLED_APPS means the host meant to serve the feed stream, so its
    consumer connects, authorizes and sits there; but the frames are emitted
    through ``stapel_core.comm.signal()``, which is a **silent no-op** until
    ``STAPEL_COMM["SIGNAL_TRANSPORT"]`` names a transport. Nothing errors and
    nothing logs: the socket is up, the bell never rings, and the only
    symptom is a product that looks like it has realtime and behaves like it
    does not.

    Not having the substrate at all is not a defect and is not reported here
    — this library's feed is complete over REST (see MODULE.md § "Live
    feed"). The warning is for the half-configured middle.
    """
    from django.apps import apps

    if not apps.is_installed("stapel_realtime"):
        return []

    from .capabilities import socket_on

    if not socket_on():  # neither the feed nor the inbox axis routes the socket
        return []

    # The core's own resolution, not a re-reading of the setting: "none", an
    # empty value and an unresolvable dotted path all mean "signals are
    # dropped on this host", and only signal_transport() knows all three.
    from stapel_core.comm import signal_transport

    if signal_transport() is not None:
        return []

    return [checks.Warning(
        "stapel_realtime is installed, so the notifications feed socket "
        "(ws/notifications/inbox) will accept clients — but "
        "STAPEL_COMM['SIGNAL_TRANSPORT'] is unset, so signal() is a no-op "
        "and no feed frame is ever delivered. Every connected client sits on "
        "a silent socket and only learns about a notification when it "
        "re-reads GET /feed/.",
        hint=(
            "Set STAPEL_COMM['SIGNAL_TRANSPORT'] = 'channels' (with "
            "CHANNEL_LAYERS configured), or drop stapel_realtime from "
            "INSTALLED_APPS and let clients poll the feed deliberately."
        ),
        id="stapel_notifications.W006",
    )]


# ── Identity and affordances a deployment must not inherit ───────────


def _delivering_channels() -> set[str]:
    """Routed channels whose provider actually puts something on the wire.

    A deployment that has not chosen a backend for a channel is not yet
    sending anything on it, so it is not yet misrepresenting itself on it
    either — the checks below stay quiet until the channel is real. W005
    already covers the "routed but non-delivering" state.
    """
    from .conf import notifications_settings

    routed = {
        channel
        for routing in _effective_types().values()
        for channel in _channel_list(routing)
    }
    live = set()
    for setting, channel, _registry in _provider_axes():
        if channel not in routed:
            continue
        name = (getattr(notifications_settings, setting) or "").strip().lower()
        if name not in _NON_DELIVERING:
            live.add(channel)
    return live


@checks.register(checks.Tags.security)
def check_sender_identity_is_declared(app_configs, **kwargs):
    """E007 — this deployment would send mail under somebody else's name.

    ``COMPANY_NAME`` and ``GATEWAYAPI_SENDER`` used to default to this
    framework's own name, and nothing reported it. The result was not
    cosmetic: the subject line of every passcode, the header wordmark (text,
    whenever ``LOGO_URL`` is empty — also the default), the copyright line,
    the consent sentence, the SMS body and, on a handset, the permanent
    thread title all named a vendor the recipient has never heard of. That is
    the shape of a phishing mail, and it teaches recipients to distrust the
    real one.

    Error rather than Warning, and unconditional on DEBUG unlike W005: a
    warning is exactly what a default like this survives. There is no reading
    under which sending a customer's passcode under a third party's name is
    the intended configuration, and the fix is one line in a settings file.

    Quiet until a channel that RENDERS the value can actually deliver — a
    deployment still wiring itself up is not yet claiming to be anybody.
    """
    from .conf import notifications_settings

    delivering = _delivering_channels()
    errors = []

    renders_a_name = delivering & {"email", "sms", "telegram"}
    if renders_a_name and not (notifications_settings.COMPANY_NAME or "").strip():
        errors.append(checks.Error(
            "STAPEL_NOTIFICATIONS['COMPANY_NAME'] is empty while "
            f"{sorted(renders_a_name)} can deliver. It is not decoration: it "
            "is the subject line of every passcode, the header wordmark "
            "(rendered as text whenever LOGO_URL is empty), the copyright and "
            "consent lines, and the SMS body. Mail that names nobody — or, "
            "before 0.22.0, named this framework — reads as phishing.",
            hint=(
                "Set STAPEL_NOTIFICATIONS['COMPANY_NAME'] to the name your "
                "recipients know you by. There is deliberately no default: a "
                "deployment must not acquire an identity by not configuring "
                "one."
            ),
            id="stapel_notifications.E007",
        ))

    sms_sender_required = (
        "sms" in delivering
        and (notifications_settings.SMS_PROVIDER or "").strip().lower() == "gatewayapi"
    )
    if sms_sender_required and not (notifications_settings.GATEWAYAPI_SENDER or "").strip():
        errors.append(checks.Error(
            "STAPEL_NOTIFICATIONS['GATEWAYAPI_SENDER'] is empty while the "
            "GatewayAPI SMS provider is configured and routed. That value is "
            "the alphanumeric sender id the message arrives from, and on most "
            "handsets it becomes the permanent thread title for every "
            "passcode this deployment ever sends.",
            hint=(
                "Set STAPEL_NOTIFICATIONS['GATEWAYAPI_SENDER'] to your own "
                "sender id. The provider already refuses a missing "
                "GATEWAYAPI_TOKEN; this is the other half, and it used to be "
                "the silent one."
            ),
            id="stapel_notifications.E007",
        ))
    return errors


@checks.register(checks.Tags.compatibility)
def check_unsubscribe_has_somewhere_to_point(app_configs, **kwargs):
    """E006 — unsubscribable mail with no absolute base to link to.

    With ``FRONTEND_URL`` empty the unsubscribe URL used to be built as a
    bare path, which became the ``List-Unsubscribe`` header. That header is
    machine-read and is not a valid RFC 2369 URL without a scheme, and the
    visible footer link was a dead relative href in every mail client — so
    the letter advertised one-click unsubscribe, complete with
    ``List-Unsubscribe-Post``, and honoured none of it.

    The runtime now OMITS both rather than emitting something invalid
    (``services._is_absolute_url``), which is the honest behaviour but a
    silent one: mail a recipient cannot opt out of is a compliance problem
    whether or not the link is broken. So the condition is named at boot.

    Only for a type that may actually carry an unsubscribe — an auth-only
    deployment never offers one and needs no base URL for it.
    """
    from .conf import notifications_settings
    from .routing import unsubscribe_allowed

    if "email" not in _delivering_channels():
        return []
    unsubscribable = sorted(
        ntype for ntype, routing in _effective_types().items()
        if unsubscribe_allowed(routing)
        and "email" in _channel_list(routing)
    )
    if not unsubscribable:
        return []

    from .services import _is_absolute_url

    if _is_absolute_url(notifications_settings.FRONTEND_URL or ""):
        return []
    return [checks.Error(
        f"{len(unsubscribable)} notification type(s) may carry an unsubscribe "
        f"({', '.join(unsubscribable[:5])}) and route to email, but "
        "STAPEL_NOTIFICATIONS['FRONTEND_URL'] is not an absolute URL. The "
        "footer link and the List-Unsubscribe header are therefore OMITTED "
        "— those recipients have no way to opt out.",
        hint=(
            "Set STAPEL_NOTIFICATIONS['FRONTEND_URL'] to your site's absolute "
            "base (https://app.example.com). A relative value is not a fix: "
            "it produced a List-Unsubscribe header no mail client could "
            "follow while still promising one-click opt-out."
        ),
        id="stapel_notifications.E006",
    )]


@checks.register(checks.Tags.security)
def check_retry_allowlist_holds_no_security_type(app_configs, **kwargs):
    """E008 — a parked retry would hold a credential.

    ``RETRY_ON_CONTACT`` names the notification types whose *request* is kept
    when a dispatch finds no address, so it can be sent once the contact
    mirror catches up. A parked row therefore holds the caller's template
    variables verbatim — that is the only thing a letter can be rendered from
    later, and it is precisely what ``telemetry.py`` spends a module keeping
    out of the delivery journal, because for this library's own built-in
    types those variables are a one-time passcode, a sign-in link with its
    token, an invitation URL that creates an account, and an org-provisioned
    account's initial password.

    So a security-class type in this list turns a short-lived recovery table
    into a credential store — and a stale one, since the point of the table
    is that the row waits. The refusal is at boot rather than at the park
    site because a runtime skip is silent by nature: the whole failure being
    repaired here is one that nobody noticed for four months.

    There is nothing to gain either way. A passcode that could not be
    delivered when it was minted has expired long before an address arrives;
    re-sending it is not a fix, it is a second passcode with no request
    behind it.
    """
    from .conf import notifications_settings
    from .routing import is_security

    prefixes = list(notifications_settings.RETRY_ON_CONTACT or [])
    if not prefixes:
        return []

    offenders = sorted(
        ntype for ntype in _effective_types()
        if is_security(ntype) and any(ntype.startswith(p) for p in prefixes)
    )
    if not offenders:
        return []
    return [checks.Error(
        "STAPEL_NOTIFICATIONS['RETRY_ON_CONTACT'] matches security-class "
        f"notification type(s) ({', '.join(offenders[:5])}). A parked retry "
        "keeps the caller's template variables so the letter can be "
        "rendered later — for these types that is a passcode, a sign-in "
        "link or an initial password, waiting in a table.",
        hint=(
            "Narrow the prefixes so no auth-group or security-flagged type "
            "matches. A passcode that could not be delivered has expired by "
            "the time an address arrives; there is nothing to re-send."
        ),
        id="stapel_notifications.E008",
    )]


@checks.register(checks.Tags.compatibility)
def check_dedup_cache(app_configs, **kwargs):
    """W007: dedup keys are claimed in a cache that remembers nothing."""
    from django.core.cache import caches

    backend = type(caches["default"]).__name__
    if backend != "DummyCache":
        return []
    return [
        checks.Warning(
            "The default cache is DummyCache: notification dedup keys are never "
            "remembered, so every request carrying a dedup_key is delivered.",
            hint="Configure a shared cache (Redis/Memcached) for the process "
                 "that consumes notification.requested.",
            id="stapel_notifications.W007",
        )
    ]


#: Keys a CATEGORIES entry may carry. A misspelt key ("mandatroy") would
#: otherwise be silently ignored — and that one decides whether a recipient
#: can switch a category off.
_CATEGORY_KEYS = frozenset({
    "title_key", "description_key", "default_channels", "mandatory",
    "critical_overrides_mute",
})


@checks.register(checks.Tags.compatibility)
def check_categories(app_configs, **kwargs):
    """E009/E010/E011: categories, the types that name them, priorities.

    E009 — a type names a category nobody declared: its inbox rows carry a
    category no preferences screen lists, and no recipient can switch it.
    E010 — a CATEGORIES entry that is malformed: not a dict, an unknown key,
    ``default_channels`` naming a channel nothing registers.
    E011 — a type's ``priority`` / ``max_priority`` outside
    ``normal | important | critical``, or a ceiling below the priority.
    """
    from .categories import PRIORITIES, categories, priority_rank
    from .channels.registry import registered_channels
    from .routing import _effective_types as effective_types

    errors = []
    try:
        declared = categories()
    except Exception as exc:  # pragma: no cover - settings shape
        return [checks.Error(str(exc), id="stapel_notifications.E010")]
    channels = set(registered_channels())
    for key, entry in declared.items():
        where = f"STAPEL_NOTIFICATIONS['CATEGORIES'][{key!r}]"
        if not isinstance(entry, dict):
            errors.append(checks.Error(
                f"{where} must be a dict, got {type(entry).__name__}.",
                id="stapel_notifications.E010",
            ))
            continue
        unknown = sorted(set(entry) - _CATEGORY_KEYS)
        if unknown:
            errors.append(checks.Error(
                f"{where} has unknown key(s) {unknown}.",
                hint=f"Allowed: {sorted(_CATEGORY_KEYS)}.",
                id="stapel_notifications.E010",
            ))
        defaults = entry.get("default_channels")
        if defaults is not None:
            if not isinstance(defaults, (list, tuple)):
                errors.append(checks.Error(
                    f"{where}['default_channels'] must be a list of channel names.",
                    id="stapel_notifications.E010",
                ))
            else:
                stray = sorted(set(defaults) - channels)
                if stray:
                    errors.append(checks.Error(
                        f"{where}['default_channels'] names {stray}, which no "
                        f"channel registry entry delivers ({sorted(channels)}).",
                        id="stapel_notifications.E010",
                    ))
    for notification_type, routing in sorted(effective_types().items()):
        routing = routing or {}
        category = routing.get("category")
        if category and category not in declared:
            errors.append(checks.Error(
                f"STAPEL_NOTIFICATIONS['TYPES'][{notification_type!r}] names "
                f"category {category!r}, which STAPEL_NOTIFICATIONS['CATEGORIES'] "
                "does not declare.",
                hint="Declare it (title_key, default_channels, mandatory) or "
                     "remove the category from the type.",
                id="stapel_notifications.E009",
            ))
        for field in ("priority", "max_priority"):
            value = routing.get(field)
            if value is not None and value not in PRIORITIES:
                errors.append(checks.Error(
                    f"STAPEL_NOTIFICATIONS['TYPES'][{notification_type!r}]"
                    f"[{field!r}]={value!r} is not one of {list(PRIORITIES)}.",
                    id="stapel_notifications.E011",
                ))
        if (
            routing.get("priority") in PRIORITIES
            and routing.get("max_priority") in PRIORITIES
            and priority_rank(routing["max_priority"]) < priority_rank(routing["priority"])
        ):
            errors.append(checks.Error(
                f"STAPEL_NOTIFICATIONS['TYPES'][{notification_type!r}] has a "
                "max_priority below its own priority.",
                id="stapel_notifications.E011",
            ))
    return errors


@checks.register(checks.Tags.compatibility)
def check_quiet_hours_settings(app_configs, **kwargs):
    """W008: a quiet-hours setting that cannot mean what it says."""
    from .conf import notifications_settings
    from .quiet_hours import valid_timezone

    warnings = []
    from .capabilities import RELEASE_MODES

    mode = notifications_settings.QUIET_HOURS_RELEASE
    if mode not in RELEASE_MODES:
        effective = "one by one ('each')" if mode else "as 'digest'"
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['QUIET_HOURS_RELEASE']={mode!r} is not one "
            f"of {list(RELEASE_MODES)}; held pushes are released {effective}.",
            id="stapel_notifications.W008",
        ))
    zone = notifications_settings.QUIET_HOURS_DEFAULT_TIMEZONE
    if zone and not valid_timezone(zone):
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['QUIET_HOURS_DEFAULT_TIMEZONE']={zone!r} is "
            "not an IANA time zone; settings.TIME_ZONE is used instead.",
            id="stapel_notifications.W008",
        ))
    resolver = notifications_settings.TIMEZONE_RESOLVER
    if resolver and not callable(resolver):
        from django.utils.module_loading import import_string

        try:
            import_string(str(resolver))
        except ImportError as exc:
            warnings.append(checks.Warning(
                f"STAPEL_NOTIFICATIONS['TIMEZONE_RESOLVER']={resolver!r} cannot "
                f"be imported ({exc}); quiet hours use the zone saved with the "
                "window.",
                id="stapel_notifications.W008",
            ))
    return warnings


@checks.register(checks.Tags.compatibility)
def check_quiet_hours_modes(app_configs, **kwargs):
    """E015 — a ``"quiet_hours"`` word or a ``"quiet_hours_choice"`` that means
    nothing; W017 — a ``drop`` that would leave no trace, delivered silently
    instead; W018 — a ``"quiet_hours"`` that is no word at all (``0``, ``""``),
    held as it always was.
    """
    from .quiet_hours import DROP, MODES, declared_mode, keeps_record, offers_choice

    problems = []
    for name, routing in sorted(_effective_types().items()):
        routing = routing or {}
        where = f"STAPEL_NOTIFICATIONS['TYPES'][{name!r}]"
        mode = declared_mode(routing)
        value = routing.get("quiet_hours")
        if mode is None and isinstance(value, str) and value:
            problems.append(checks.Error(
                f"{where}['quiet_hours']={value!r} is neither True, "
                f"False nor one of {list(MODES)}.",
                id="stapel_notifications.E015",
            ))
        elif mode is None:
            problems.append(checks.Warning(
                f"{where}['quiet_hours']={value!r} is neither True, False nor one "
                f"of {list(MODES)}: quiet hours hold this type.",
                hint="Write 'hold', or False ('deliver') if it was meant to ignore them.",
                id="stapel_notifications.W018",
            ))
        elif mode == DROP and not keeps_record(routing):
            problems.append(checks.Warning(
                f"{where}['quiet_hours']='drop', but neither the inbox nor the feed "
                "would list what is dropped: it is delivered silently instead.",
                hint="Give the type \"inbox\": True with NOTIFICATIONS_INBOX on, or turn "
                     "FEED_INCLUDE_UNDELIVERED on; or declare 'silent'.",
                id="stapel_notifications.W017",
            ))
        choice = routing.get("quiet_hours_choice")
        if choice is not None and not isinstance(choice, bool):
            problems.append(checks.Error(
                f"{where}['quiet_hours_choice']={choice!r} is neither True nor False.",
                id="stapel_notifications.E015",
            ))
        elif choice and not offers_choice(routing):
            problems.append(checks.Error(
                f"{where}['quiet_hours_choice'] is True on a security-class type: "
                "quiet hours never apply to it, so a choice would be ignored.",
                id="stapel_notifications.E015",
            ))
    return problems


@checks.register(checks.Tags.compatibility)
def check_inbox_axis(app_configs, **kwargs):
    """W011 — the configuration counts on an inbox the inbox axis turned off.

    With ``NOTIFICATIONS_INBOX`` off no inbox row is written and the inbox
    routes are not mounted, so an ``INBOX_URL`` deep link opens an empty
    screen (unless ``QUIET_HOURS_RELEASE = "summary"`` links it as the feed
    screen) and an inbox-enabled type keeps no history.
    """
    from .capabilities import inbox_on
    from .categories import declares_inbox
    from .conf import notifications_settings
    from .routing import _effective_types as effective_types

    if inbox_on():
        return []
    hint = (
        "Set STAPEL_NOTIFICATIONS['NOTIFICATIONS_INBOX'] = True if this "
        "deployment has an inbox screen; otherwise remove the setting named "
        "above."
    )
    warnings = []
    # A "summary" release links INBOX_URL as the notification centre, which
    # with the inbox off is the feed: the setting is in use.
    from .capabilities import release_mode

    if notifications_settings.INBOX_URL and release_mode() != "summary":
        warnings.append(checks.Warning(
            "STAPEL_NOTIFICATIONS['INBOX_URL'] is set but "
            "STAPEL_NOTIFICATIONS['NOTIFICATIONS_INBOX'] is off: no inbox "
            "is kept and the inbox routes are not mounted.",
            hint=hint, id="stapel_notifications.W011",
        ))
    inboxed = sorted(t for t, r in effective_types().items() if declares_inbox(r or {}))
    if inboxed:
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['TYPES'] {inboxed} are inbox-enabled (a "
            "category, or \"inbox\": True) but "
            "STAPEL_NOTIFICATIONS['NOTIFICATIONS_INBOX'] is off: no inbox row "
            "is written for them.",
            hint=hint + " A type that only needs the category switch takes "
                        "\"inbox\": False.",
            id="stapel_notifications.W011",
        ))
    return warnings


@checks.register(checks.Tags.compatibility)
def check_preferences_axis(app_configs, **kwargs):
    """W012 — a category recipients cannot switch, or a quiet-hours choice they
    cannot make, because the preferences screen is off.

    Stored switches and quiet hours still decide delivery; only the routes
    that change them are gone.
    """
    from stapel_core.django.surface import flags_on

    from .categories import categories
    from .conf import notifications_settings
    from .quiet_hours import choice_types
    from .urls_v1 import PREFERENCES_FLAGS

    if flags_on(notifications_settings, PREFERENCES_FLAGS):
        return []
    switchable = sorted(
        key for key, entry in categories().items()
        if isinstance(entry, dict) and not entry.get("mandatory")
    )
    warnings = []
    choices = choice_types()
    if choices:
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['TYPES'] {choices} declare "
            "\"quiet_hours_choice\", but "
            "STAPEL_NOTIFICATIONS['NOTIFICATIONS_PREFERENCES'] is off: "
            "recipients have no route to choose.",
            hint="Set STAPEL_NOTIFICATIONS['NOTIFICATIONS_PREFERENCES'] = True, or "
                 "drop the key: the declared mode applies.",
            id="stapel_notifications.W012",
        ))
    if not switchable:
        return warnings
    return [*warnings, checks.Warning(
        f"STAPEL_NOTIFICATIONS['CATEGORIES'] declares {switchable} as "
        "switchable, but STAPEL_NOTIFICATIONS['NOTIFICATIONS_PREFERENCES'] is "
        "off: recipients have no route to switch them.",
        hint="Set STAPEL_NOTIFICATIONS['NOTIFICATIONS_PREFERENCES'] = True, or "
             "mark the categories \"mandatory\": True.",
        id="stapel_notifications.W012",
    )]


@checks.register(checks.Tags.compatibility)
def check_flash_call_provider_shape(app_configs, **kwargs):
    """E012 — a flash-call provider the code facade cannot drive.

    Silent while ``FLASH_CALL_PROVIDER`` is ``unconfigured`` (E003 covers a
    value that does not resolve at all). A provider must declare a ``mode``
    the facade knows and a ``deliver``; a ``provider_verify`` provider must
    also ``check``, or every code it sends is one nobody can verify.
    """
    from django.core.exceptions import ImproperlyConfigured

    from .channels.flash_call import _PROVIDERS, SETTING, configured
    from .channels.sms import _resolve_provider_class
    from .code_delivery import MODE_PROVIDER_VERIFY, MODES
    from .conf import notifications_settings

    if not configured():
        return []
    try:
        cls = _resolve_provider_class(
            notifications_settings.FLASH_CALL_PROVIDER, _PROVIDERS, "flash call", SETTING
        )
    except ImproperlyConfigured:
        return []  # E003 reports it
    problems = []
    mode = getattr(cls, "mode", None)
    subject = cls
    if mode is None:
        # Declared per instance (set in __init__): ask an instance. One that
        # cannot be built here (a secret read at construction) is not judged.
        try:
            subject = cls()
        except Exception:
            return []
        mode = getattr(subject, "mode", None)
    if mode not in MODES:
        problems.append(f"declares mode {mode!r}, not one of {list(MODES)}")
    if not callable(getattr(subject, "deliver", None)):
        problems.append("has no deliver(request)")
    if mode == MODE_PROVIDER_VERIFY and not callable(getattr(subject, "check", None)):
        problems.append("is provider_verify but has no check(provider_ref, code)")
    return [checks.Error(
        f"STAPEL_NOTIFICATIONS['{SETTING}']={notifications_settings.FLASH_CALL_PROVIDER!r} "
        f"{'; '.join(problems)}: the code facade cannot deliver or verify a code with it.",
        hint="Implement stapel_notifications.code_delivery.CodeProvider.",
        id="stapel_notifications.E012",
    )] if problems else []


@checks.register(checks.Tags.compatibility)
def check_code_function_timeout(app_configs, **kwargs):
    """W009 — this process calls the code facade with too short a timeout.

    A call to ``notifications.deliver_code`` over HTTP is bounded by the comm
    function timeout, 5 s by default, while a provider may take
    ``provider_timeout()``. A caller that gives up first reports a code that
    was sent as lost.

    Only a process that is a CALLER over a wire is judged: ``http`` transport
    with a ``FUNCTION_ROUTES`` prefix matching the function. The service
    that serves the function has no such route and is never warned; over
    ``nats`` or a custom transport caller and callee look alike, so nothing
    is checked — the caller applies ``recommended_function_timeouts()``
    itself (MODULE.md, "Timeouts"). This check only runs where
    stapel-notifications is installed; a split caller (auth) does not run it.
    """
    from stapel_core.comm.config import comm_setting
    from stapel_core.comm.functions import resolve_timeout

    from .code_delivery import FUNCTION_TIMEOUT_MARGIN, provider_timeout, recommended_function_timeouts

    if comm_setting("FUNCTION_TRANSPORT", "inprocess") != "http":
        return []
    routes = comm_setting("FUNCTION_ROUTES", {}) or {}
    needed = provider_timeout() + FUNCTION_TIMEOUT_MARGIN
    short = {}
    for name in PROVIDER_FUNCTIONS:
        if not any(name.startswith(prefix) for prefix in routes):
            continue
        effective = resolve_timeout(name, None)
        if effective < needed:
            short[name] = effective
    if not short:
        return []
    listed = ", ".join(f"{name} ({seconds:g} s)" for name, seconds in sorted(short.items()))
    return [checks.Warning(
        f"{listed}: called with a function timeout shorter than a code provider may "
        f"take ({provider_timeout():g} s + {FUNCTION_TIMEOUT_MARGIN} s margin); a caller "
        "that gives up first reports a sent code as lost, or a verdict as unavailable.",
        hint=f"STAPEL_COMM['FUNCTION_TIMEOUTS'] = {recommended_function_timeouts()!r}",
        id="stapel_notifications.W009",
    )]


#: The comm functions that wait on a code provider.
PROVIDER_FUNCTIONS = (
    "notifications.check_code",
    "notifications.deliver_code",
    "notifications.report_code_outcome",
)


@checks.register(checks.Tags.compatibility)
def check_code_delivery_timeout_value(app_configs, **kwargs):
    """W010 — ``CODE_DELIVERY_TIMEOUT`` is not a positive number; 10 s is used."""
    from .code_delivery import DEFAULT_CODE_DELIVERY_TIMEOUT, parse_timeout
    from .conf import notifications_settings

    value = notifications_settings.CODE_DELIVERY_TIMEOUT
    if parse_timeout(value) is not None:
        return []
    return [checks.Warning(
        f"STAPEL_NOTIFICATIONS['CODE_DELIVERY_TIMEOUT']={value!r} is not a positive "
        f"number of seconds; {DEFAULT_CODE_DELIVERY_TIMEOUT:g} is used.",
        id="stapel_notifications.W010",
    )]


@checks.register(checks.Tags.compatibility)
def check_push_device_settings(app_configs, **kwargs):
    """W013 — a push-device or web-push setting that cannot mean what it says."""
    from .conf import notifications_settings

    warnings = []
    days = notifications_settings.DEVICE_STALE_DAYS
    if isinstance(days, bool) or not isinstance(days, int) or days < 0:
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['DEVICE_STALE_DAYS']={days!r} is not a "
            "non-negative number of days; prune_push_devices does nothing "
            "until it is (0 keeps every device row).",
            id="stapel_notifications.W013",
        ))
    ttl = notifications_settings.PUSH_WEB_TTL
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl < 0:
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['PUSH_WEB_TTL']={ttl!r} is not a "
            "non-negative number of seconds; no TTL header is sent.",
            id="stapel_notifications.W013",
        ))
    base = notifications_settings.PUSH_WEB_BASE_URL
    if base and not str(base).startswith("https://"):
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['PUSH_WEB_BASE_URL']={base!r} is not an "
            "https URL; FCM accepts only https click links, so relative "
            "data.url values get no webpush link.",
            id="stapel_notifications.W013",
        ))
    origins = notifications_settings.PUSH_WEB_LINK_ORIGINS or []
    if isinstance(origins, str) or not all(str(o).startswith("https://") for o in origins):
        warnings.append(checks.Warning(
            f"STAPEL_NOTIFICATIONS['PUSH_WEB_LINK_ORIGINS']={origins!r} must be a "
            "list of https origins; other entries never match.",
            id="stapel_notifications.W013",
        ))
    return warnings


@checks.register(checks.Tags.compatibility)
def check_fcm_error_classes(app_configs, **kwargs):
    """E013 — the installed firebase-admin lacks a class token hygiene relies on."""
    from .conf import notifications_settings

    if notifications_settings.PUSH_PROVIDER != "fcm":
        return []
    try:
        from firebase_admin import messaging
    except ImportError:
        return []  # not installed: the provider refuses at send time, as before
    from .channels.push import FCM_ERROR_CLASSES

    missing = [name for name in FCM_ERROR_CLASSES if not hasattr(messaging, name)]
    if not missing:
        return []
    return [checks.Error(
        f"firebase_admin.messaging has no {', '.join(missing)}: push token "
        "hygiene cannot tell a dead token from a transient error with this "
        "firebase-admin release.",
        hint="Pin firebase-admin to a release that has them (the [firebase] extra).",
        id="stapel_notifications.E013",
    )]


@checks.register(checks.Tags.compatibility)
def check_push_device_prune_is_scheduled(app_configs, **kwargs):
    """W014 — this process runs a beat schedule without the device prune."""
    from .beat import PRUNE_TASK_NAME
    from .conf import notifications_settings

    schedule = getattr(django_settings, "CELERY_BEAT_SCHEDULE", None) or {}
    if not schedule or not notifications_settings.DEVICE_STALE_DAYS:
        return []
    if any(
        isinstance(entry, dict) and entry.get("task") == PRUNE_TASK_NAME
        for entry in schedule.values()
    ):
        return []
    return [checks.Warning(
        "This process runs a Celery beat schedule, but prune_push_devices is "
        "not in it: push device rows of uninstalled apps are never removed.",
        hint=(
            "Add **get_push_devices_beat_schedule() from "
            "stapel_notifications.beat to CELERY_BEAT_SCHEDULE (the task "
            "registers itself through stapel_notifications.tasks, which "
            "app.autodiscover_tasks() imports), or set "
            "DEVICE_STALE_DAYS=0 and run manage.py prune_push_devices from "
            "another scheduler."
        ),
        id="stapel_notifications.W014",
    )]


@checks.register(checks.Tags.compatibility)
def check_summary_has_a_centre(app_configs, **kwargs):
    """W015 — a quiet-hours summary that points at nothing.

    ``QUIET_HOURS_RELEASE = "summary"`` stands for pushes the person did not
    get one by one; with ``FEED_INCLUDE_UNDELIVERED`` and the inbox both off
    they are listed nowhere, and the summary opens a centre without them.
    """
    from .capabilities import inbox_on, release_mode
    from .conf import notifications_settings

    if (
        release_mode() != "summary"
        or notifications_settings.FEED_INCLUDE_UNDELIVERED
        or inbox_on()
    ):
        return []
    return [checks.Warning(
        "STAPEL_NOTIFICATIONS['QUIET_HOURS_RELEASE']='summary' with "
        "FEED_INCLUDE_UNDELIVERED and NOTIFICATIONS_INBOX off: the pushes a "
        "summary stands for are listed nowhere.",
        hint="Turn FEED_INCLUDE_UNDELIVERED on (or the inbox).",
        id="stapel_notifications.W015",
    )]


@checks.register(checks.Tags.compatibility)
def check_summary_digest_is_pushed(app_configs, **kwargs):
    """W016 — a quiet-hours summary whose digest type is not routed to push.

    ``QUIET_HOURS_RELEASE = "summary"`` sends one ``notifications.digest``
    push per window; a host ``TYPES`` entry that routes the digest off push
    leaves no summary to send, so held pushes are released one by one, as
    ``"each"`` would.
    """
    from .capabilities import release_mode
    from .deferred import DIGEST_TYPE, digest_routed_to_push

    if release_mode() != "summary" or digest_routed_to_push():
        return []
    return [checks.Warning(
        "STAPEL_NOTIFICATIONS['QUIET_HOURS_RELEASE']='summary' but "
        f"{DIGEST_TYPE!r} is not routed to push: held pushes are released "
        "one by one, as 'each'.",
        hint=f"Route {DIGEST_TYPE!r} to push, or set QUIET_HOURS_RELEASE to 'each'.",
        id="stapel_notifications.W016",
    )]


@checks.register(checks.Tags.compatibility)
def check_delivery_profiles(app_configs, **kwargs):
    """E014 — a delivery key of a type that cannot mean what it says.

    ``expires``, ``collapse``, ``push_data``, ``cancels``, ``supersedes``
    (``delivery_profile.py``, ``cancellation.py``).
    """
    from .cancellation import MAX_RING_LIFETIME
    from .delivery_profile import (
        CANCELS, COLLAPSE, EXPIRES, PUSH_DATA, SUPERSEDES,
        is_reserved_data_key, is_seconds, tag_variables,
    )

    types = {name: routing or {} for name, routing in _effective_types().items()}
    errors = []

    def refuse(name, key, problem, hint=None):
        errors.append(checks.Error(
            f"STAPEL_NOTIFICATIONS['TYPES'][{name!r}][{key!r}]={types[name].get(key)!r} {problem}",
            hint=hint, id="stapel_notifications.E014",
        ))

    ends = {}
    for name, routing in sorted(types.items()):
        if EXPIRES in routing:
            value = routing[EXPIRES]
            if not (is_seconds(value) or (isinstance(value, str) and value.isidentifier())):
                refuse(name, EXPIRES, "is neither a variable name nor a positive number of seconds.")
        if COLLAPSE in routing and not tag_variables(routing[COLLAPSE]):
            refuse(name, COLLAPSE, "is not a template naming at least one variable as {name}.",
                   hint="For example 'call:{call_id}': a tag names one occurrence. ASCII names "
                        "only, without a conversion, a format spec or other braces.")
        if PUSH_DATA in routing:
            names = routing[PUSH_DATA]
            if not isinstance(names, (list, tuple)) or not all(
                isinstance(n, str) and n for n in names
            ):
                refuse(name, PUSH_DATA, "is not a list of variable names.")
            else:
                reserved = sorted(n for n in names if is_reserved_data_key(n))
                if reserved:
                    refuse(name, PUSH_DATA, f"names {reserved}, which the payload contract or the "
                                            "push provider owns.",
                           hint="Pass the value under another variable name. The link is "
                                "always sent as `url`.")
        if CANCELS in routing and SUPERSEDES in routing:
            refuse(name, CANCELS, f"together with {SUPERSEDES!r}: a type removes or replaces, not both.")
        for key in (CANCELS, SUPERSEDES):
            if key not in routing:
                continue
            target = routing[key]
            if target == name:
                refuse(name, key, "names the type itself.")
                continue
            if not isinstance(target, str) or target not in types:
                refuse(name, key, "is not a registered type.")
                continue
            ends.setdefault(name, []).append((key, target))
            if COLLAPSE not in routing:
                refuse(name, key, f"needs this type to declare {COLLAPSE!r}: the tag says which one ends.")
            if COLLAPSE not in types[target]:
                refuse(name, key, f"names a type that declares no {COLLAPSE!r}.")
            limit = types[target].get(EXPIRES)
            if EXPIRES not in types[target] or (is_seconds(limit) and limit > MAX_RING_LIFETIME):
                refuse(name, key, f"names a type that must declare {EXPIRES!r} of at most "
                                  f"{MAX_RING_LIFETIME} s: a late one is stopped by its deadline.")

    for name in sorted(ends):
        seen, queue = set(), [target for _key, target in ends[name]]
        while queue:
            current = queue.pop()
            if current == name:
                refuse(name, ends[name][0][0], "is part of a cycle.")
                break
            if current not in seen:
                seen.add(current)
                queue.extend(target for _key, target in ends.get(current, ()))
    return errors
