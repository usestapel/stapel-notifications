# stapel-notifications — MODULE.md

Agent-facing map of this module: what it provides, its fork-free extension
points, and the anti-patterns those extension points make unnecessary. Use it
to classify a desired change as **app-layer override** (use an extension point
below, no fork) vs **upstream contribution** (change to this package via the
contribution pipeline — see `docs/stdlib-contribution-pipeline.md` and
system-design §8.6). Stapel modules never import each other; all cross-module
interaction goes through `stapel_core.comm` (events + functions) and the bus.

- pip package: `stapel-notifications` (import `stapel_notifications`), depends only on `stapel-core`
- Django app label: `notifications` (`stapel_notifications.apps.NotificationsConfig`)
- Optional extras: `[firebase]` (push via FCM), `[kafka]` (bus consumers), `[realtime]` (the live feed socket — see § Live feed)

## What this module provides

| Area | Details |
|---|---|
| Multi-channel dispatch | `services.process_notification` resolves language → contacts → translations → templates and dispatches to `email` / `sms` / `push` / `telegram` channels, with per-channel `NotificationLog` rows (`sent` / `failed` / `skipped`) and `event_id` idempotency |
| Type → channel routing | `routing.NOTIFICATION_ROUTING` built-in catalog (56 types: `otp_code`, `auth_change_*`, `auth_contact_released`, `magic_link_login`, `new_device_login`, `suspicious_login`, `all_sessions_revoked`, `gdpr.*` (incl. `gdpr.dsar.received`/`gdpr.dsar.opened`), `new_message`, `report_reviewed`, `listing_expiring`, `listing_blocked`, `moderation.report_received`, `moderation.sanction_issued`, `moderation.appeal_resolved` (stapel-moderation upstream, registry-only — no producer in this package), `workspace.invitation` + `.new_user`/`.reminder`/`.decline_confirmed`/`.declined`, `workspace.provisioned_account`, `workspace.mfa_*`, `workspace.member_password_reset`, `workspace.invitation.phone` (SMS to a raw number), `notifications.digest` (quiet-hours release)) in groups `auth` (mandatory) / `messages` / `system` (user-mutable) |
| User preferences | `UserNotificationSettings` (per channel×group booleans — `{email,push,sms,telegram}_{messages,system}`; **no language** — see §5), enforced in `services._should_send`; `auth` group always sends |
| Contact projection | `UserContact` (email/phone/telegram_chat_id synced from auth via bus; `is_active` soft-off during account-closure grace period) |
| Push tokens + feed | `DevicePushToken` model; REST API: `GET/POST devices/`, `POST devices/unregister/` (token or installation id in the body), `DELETE devices/{token}/` (deprecated: token in the URL), `DELETE devices/by-id/{id}/`, `GET feed/` (push log as feed — rows carry `read_at`, the envelope carries `unread_count`), `POST feed/read/` (mark rows or the whole feed read), `GET notification-keys/` (translation-key export for the translate collector) |
| Live feed (optional) | `notifications:user:<id>` Signal stream carrying `notification.new` and `notification.read` on the v1 envelope; socket `ws/notifications/inbox` behind the `[realtime]` extra — see § Live feed |
| Branded email layer | `templates/notifications/email/_base.html` shared shell + 25 per-type templates + `_raw_content.html` escape hatch; branding driven entirely by settings |
| i18n | `TranslationCache` model, lazy pull through the `translate.resolve` comm Function, English defaults in `translation_keys.NOTIFICATION_KEYS`, packaged gettext catalogues for de/es/fr/it/nl/pl/pt/ru covering every slot (§6) |
| GDPR | `NotificationsGDPRProvider` (section `notifications`) registered in `apps.ready()` on `stapel_core.gdpr.gdpr_registry` — export + erase |
| Categories, priorities, inbox, quiet hours (0.32.0) | host-declared `CATEGORIES` over the groups; per-user, per-scope category × channel switches (`GET/PATCH preferences/`); `normal`/`important`/`critical` priority with a per-type ceiling; an `InboxItem` for every request of an inbox-enabled type whatever the channels did (`GET inbox/`, `GET inbox/unread-count/`, `POST inbox/read/`); quiet hours held in `DeferredDelivery` and released exactly once — see § Categories, inbox and quiet hours |
| Ops commands | `consume_notifications`, `consume_contacts`, `consume_profiles` (bus consumers), `sync_translations` (prefetch), `check_notifications` (CI gate: every literal `request_notification` call site must reference a registered type), `eject_notification_templates` (copy packaged templates into the host project) |

Public API (`stapel_notifications.__all__`, PEP 562 lazy):
`notifications_settings`, `request_notification` (re-export of
`stapel_core.notifications.request_notification` — the publish side lives in
core so any module can request without importing this one),
`process_notification`, `get_channels`, `get_group`, `get_email_template`,
`registered_types`.

## Extension points (fork-free)

### 1. Settings — the `STAPEL_NOTIFICATIONS` namespace (`conf.py`)

`notifications_settings = NotificationsAppSettings("STAPEL_NOTIFICATIONS", ...)`.
Resolution per key: `settings.STAPEL_NOTIFICATIONS[key]` → environment
variable → default. Values are read
lazily (never frozen at import) and reload on `setting_changed` in tests.

See [CONFIG.MD](CONFIG.MD) for the complete registry — every key with its type,
source (`env`/`vault`), purpose and default, in the format
`stapel-config-manifest` aggregates into a generated project's root registry.
The table below is the same surface, annotated for a reader of this document.

**Exception — the `*_PROVIDER` keys are never read from the
environment.** They are declared `import_strings`, which stapel-core (≥0.24.0)
treats as implicitly `no_env`: such a key names the class the process imports
and runs to deliver a passcode, so a stray or leaked env var must not choose
it. Resolution for them is `settings.STAPEL_NOTIFICATIONS[key]` → flat Django
setting → default; a same-named env var is ignored and reported by
`manage.py check` as `stapel_core.conf.W001`. A deployment that really must
select a provider per environment adds that key to `env_overridable=` in
`conf.py` — deliberately not preconfigured.

| Key | Default | Purpose |
|---|---|---|
| `TYPES` | `{}` | Notification-type registry, merged **over** built-ins (see §2) |
| `CHANNELS` | `{}` | Delivery-channel registry, merged **over** `email`/`push`/`sms`/`telegram` (see §3) — a `Channel`, a dotted path, a `deliver` callable, or `None` to switch a built-in off |
| `EMAIL_TEMPLATES` | `{}` | Per-type email template map, merged over `DEFAULT_EMAIL_TEMPLATES` |
| `TEXT` | `{}` | Per-key copy registry, merged **over** `NOTIFICATION_KEYS` — the string counterpart of `EMAIL_TEMPLATES` (see §4a) |
| `EMAIL_PROVIDER` | `"unconfigured"` | `resend` / `smtp` / `mailgun` / `mock` / `unconfigured` or dotted path (see §4) |
| `SMS_PROVIDER` | `"unconfigured"` | `gatewayapi` / `twilio` / `mock` / `unconfigured` or dotted path |
| `PUSH_PROVIDER` | `"fcm"` | `fcm` / `mock` / `unconfigured` or dotted path |
| `TELEGRAM_PROVIDER` | `"unconfigured"` | `mock` / `unconfigured` or dotted path — **no built-in delivering backend**, the bot client is app-layer (see §4) |
| `RESEND_API_KEY` | `""` | Resend credentials |
| `MAILGUN_API_KEY`, `MAILGUN_DOMAIN` | `""` | Mailgun credentials |
| `GATEWAYAPI_TOKEN`, `GATEWAYAPI_SENDER` | `""`, `"Stapel"` | GatewayAPI credentials + sender name |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` | `""` | Twilio credentials |
| `GOOGLE_APPLICATION_CREDENTIALS` | `""` | FCM service-account file path |
| `PUSH_SENDER_MISMATCH_LIMIT`, `PUSH_SENDER_MISMATCH_MIN_HOURS` | `5`, `24` | consecutive mismatch-only sends, spanning at least this many hours and while other pushes get through, after which a device whose token belongs to another Firebase project is deactivated; limit `0`: never |
| `PUSH_WEB_BASE_URL` | `""` | HTTPS origin a relative `data.url` is joined to for a web push click (`webpush.fcm_options.link`), and the origin an absolute `data.url` must have; empty: no link |
| `PUSH_WEB_LINK_ORIGINS` | `[]` | Further https origins an absolute `data.url` may open |
| `PUSH_WEB_ICON`, `PUSH_WEB_BADGE` | `""` | Web push notification icon / monochrome badge URLs; empty: not sent |
| `PUSH_WEB_TTL` | `0` | Seconds a web push waits for an offline browser (`TTL` header); `0`: the provider default |
| `DEVICE_STALE_DAYS` | `60` | `prune_push_devices --commit` deletes device rows not registered for this many days; `0` keeps them |
| `COMPANY_NAME` | `"Stapel"` | Template variable `company_name` |
| `COMPANY_URL`, `COMPANY_ADDRESS`, `COMPANY_YEAR` | `""` | Footer/legal template variables (`COMPANY_YEAR` empty → current year) |
| `FRONTEND_URL` | `""` | Base for `unsubscribe_url` / `manage_notifications_url` |
| `LOGO_URL` | `""` | Set → emails embed `<img src="LOGO_URL">`, no attachment. Empty → packaged static logo attached inline, referenced as `cid:logo` |
| `BRAND_PRIMARY` | `"#00AEEF"` | Logo/accent color (template var `brand_primary`) |
| `BRAND_PRIMARY_DARK` | `"#2A90D9"` | Buttons + links (`brand_primary_dark`) |
| `BRAND_BG` | `"#F5F5F6"` | Page background (`brand_bg`) |
| `BRAND_TEXT` | `"#1C1D20"` | Headings + body copy (`brand_text`) |
| `LANGUAGES` | `["en"]` | Languages prefetched by `manage.py sync_translations` (lazy resolve-on-miss covers the rest) |
| `RAW_CONTENT` | `"off"` | May a caller supply the body of a branded letter? `off` / `text` (body yes, markup no) / `html` (trusted producers only, boot-warns `W004`) — see §2a |
| `TELEMETRY` | `{}` | Per-type journal allowlist, `{"<type>": [...], "*": [...]}` — deny-by-default, see §2b |
| `DELIVERY_CLAIM_TTL` | `900` | Seconds after which a delivery claim whose process died may be taken over by a redelivery (§2c) |
| `NOTIFICATIONS_PUSH_DEVICES` | `True` | Mounts the device registry (`devices/…`) — see § Route axes |
| `NOTIFICATIONS_FEED` | `True` | Mounts the feed (`feed/`, `feed/read/`) — see § Route axes |
| `NOTIFICATIONS_INBOX` | `False` | Mounts the inbox (`inbox/…`) **and** writes inbox rows at intake; off: no row, no `data.inbox_id`, the badge counts the feed — see § Route axes |
| `NOTIFICATIONS_PREFERENCES` | `False` | Mounts the preferences screen (`preferences/`); stored switches and quiet hours apply either way — see § Route axes |

The four `NOTIFICATIONS_*` axes are booleans and are **never read from the
environment** (`no_env`): an env value is a string and `"false"` is truthy. A
host that wants an env switch reads its own env in its settings module and
passes a real bool.

Note: the `*_PROVIDER` dotted paths are resolved at send time by
`channels.sms._resolve_provider` (shared by every channel) rather than eagerly
by `AppSettings`, because a provider value is *either* a built-in short name
*or* a dotted path — see `conf.NotificationsAppSettings`.

### 2. Notification types registry (`routing.py`) — the key extension point

Open registry, read through `get_routing(type)` / `get_channels(type)` /
`get_group(type)` / `get_email_template(type)` / `registered_types()`.
`STAPEL_NOTIFICATIONS["TYPES"]` is merged **over** `NOTIFICATION_ROUTING`; an
entry with the same key replaces the built-in wholesale.

Add a new type (no fork, no code in this package):

```python
STAPEL_NOTIFICATIONS = {
    "TYPES": {
        "invoice_ready": {
            "channels": ["email", "push"],          # any of email|sms|push|telegram
            "group": "system",                       # auth|messages|system
            "template": "myapp/email/invoice_ready.html",
        },
        # override a built-in:
        "new_message": {"channels": ["push"], "group": "messages"},
    },
}
```

- Email template precedence per type: routing entry `"template"` key →
  `EMAIL_TEMPLATES[type]` → `DEFAULT_EMAIL_TEMPLATES[type]` (built-in).
- Group semantics: the vocabulary is **closed** (`routing.VALID_GROUPS`), and
  an unknown or missing group is `notifications.E001` at boot — the group also
  names the recipient's preference field, so mail under a misspelled group is
  mail nobody can switch off. `auth` = mandatory security/authentication mail;
  `messages` / `system` = per-channel user preference checked.
- The **channel** half of the same pair is `notifications.E004`: a non-`auth`
  type routed to a channel that is registered nowhere
  (`{"channels": ["webhook"], "group": "system"}` passes E001 and still has
  nothing to deliver it and no switch for the recipient). `_should_send`
  refuses a preference it cannot read rather than defaulting to send. The fix
  is a host-side one since the channel registry below: register `webhook` and
  it gains both. `services.valid_pref_fields()` is the readable form of the
  answer.
- `notifications.E016`: a type whose `channels` is missing or no list (a list,
  tuple or set is one; a string or a dict is not). At send time such a type goes to no channel and raises
  nothing: an error is logged, and the inbox row of an inbox-enabled type is
  still written. `"channels": []` is accepted: a type sent nowhere on purpose.
  `get_channels(type)` returns a list for every type.
- **Unsubscribe policy** (`routing.unsubscribe_allowed`, one decision behind
  both the footer and the `List-Unsubscribe` / `List-Unsubscribe-Post:
  One-Click` headers): an **allowlist** — the group must be in
  `UNSUBSCRIBABLE_GROUPS` (`messages`, `system`) and the type must be neither
  `"transactional": True` nor `"security": True`. Everything else, including a
  type whose group is missing or misspelled, gets nothing. Two orthogonal
  flags, both affordance-only (the group still decides the preference):
  `transactional` = one-to-one mail triggered by a named human;
  `security` = account-security mail that must nevertheless stay
  switch-off-able. Boot gates: `E001` unknown group, `E002` a settings
  override that drops a built-in security type's classification (an override
  REPLACES the built-in entry, it does not merge), `W003` a type named like
  security mail sitting in a bulk-mail group.
- Ad-hoc escape hatch: `request_notification(..., content_html=/content_text=)`
  renders the given body inside the brand layout (`_raw_content.html`) and
  permits an **unregistered** type (group defaults to `system`) — **only where
  the deployment opened it**, `RAW_CONTENT` is `"off"` by default (§2a).
- Dedup key: `request_notification(..., dedup_key="post:7", dedup_ttl=300)`
  (stapel-core >= 0.95.3) delivers at most one request per
  `(notification_type, dedup_key)` within the window, claimed atomically in
  the default cache by the consumer every transport calls; no `dedup_ttl` →
  `DEDUP_DEFAULT_TTL` (86400 s). The claim is kept when the request wrote
  an inbox row, a channel delivered, the delivery is held (quiet hours, a
  parked dispatch), the recipient's own switch suppressed it, or a provider
  timed out. A request that reached nobody (an unregistered type, no
  address, a spent budget, a refusing or unconfigured provider) or raised
  releases it, so the same request can be made again. The claim's value is
  an owner token; a release deletes only its own claim.
  `W007`: the default cache is `DummyCache`, so nothing is deduplicated.
  The claim is only as good as the cache. It needs an atomic `add` and a
  cache shared by every worker. The file cache does a read-then-write `add`,
  and `LocMemCache` is per process, so separate workers never see each
  other's claims. With either, two identical requests can both be
  delivered.
- CI gate: `manage.py check_notifications` statically verifies literal
  `request_notification` call sites against the effective registry, and
  follows `RAW_CONTENT`: with the hatch shut a `content_html=` call site on an
  unregistered type is an error, because it sends nothing.

**Contact notices.** `auth_change_rejected` (a pending phone/e-mail change
was not applied) and `auth_contact_released` (an unconfirmed phone/e-mail was
removed because someone else confirmed it) are `auth`-group mail on
email/SMS/push. The one variable is `kind` (`"phone"` | `"email"`); the copy
is neutral and the address or number is never passed. The types carry no
destination override: the producer chooses the recipient.

**Producer contract for `auth_contact_released`: it must never reach the
released contact.** With a `user_id`, every destination the request does not
pass is read from the `UserContact` projection (`email or contact.email`,
`phone or contact.phone`), and an empty value counts as not passed, so a
channel cannot be switched off from the request. The projection is synced on
its own topic and may still hold the released address or number. So:

- Request it **without `user_id`**, passing only a destination that remains on
  the account and is not the released one (`email=` when `kind` is `"phone"`,
  `phone=` when `kind` is `"email"`), plus `language=`. Nothing is read from
  the projection; only that channel delivers (the routed push has no
  recipient and is journalled `failed`).
- With `user_id` (push to the account's devices too), pass **both** `email=`
  and `phone=` as the account's current confirmed contacts. If the account
  has none of the kind named by `kind`, use this form only once the
  projection is known to have dropped the released one.
- An account with no other contact has no safe explicit destination.

### 2a. `RAW_CONTENT` — who may compose branded mail (`raw_content.py`)

Caller-supplied markup rendered with `|safe` inside this brand's layout, for a
notification type that need not be registered, is a phishing kit for anything
that can reach the bus (security audit 2026-08-11, NOTIFY-02). No sanitiser
answers it — `<a href="https://not-us.example/login">` is valid markup and is
the attack — so the hatch is a declaration, not a default:

| `RAW_CONTENT` | Unregistered types | Caller markup |
|---|---|---|
| `"off"` (default) | refused, ERROR names the setting | ignored |
| `"text"` | allowed | reduced to its text, escaped by the layout |
| `"html"` | allowed | rendered as given; boot-warns `W004` |

An unrecognised value falls back to `"off"`. Authenticating and scoping the
producers on the bus is the deployment's job — this setting removes the value
of reaching the bus, it does not replace producer authentication.

### 2b. `TELEMETRY` — what the delivery journal may remember (`telemetry.py`)

`NotificationLog.data` used to hold every scalar the caller passed, which for
the built-in types means passcodes, sign-in links, invitation URLs and
provisioned passwords (NOTIFY-01). It is now deny-by-default in two layers:
a **key** is journalled only where declared — the routing entry's
`"telemetry": [...]`, `STAPEL_NOTIFICATIONS["TELEMETRY"]`, or the deep links
the push feed needs (`chat_url`, `listing_url`, `notifications_chat_url`) —
and a declared key is still replaced by `[redacted]` when its **value** is
credential-shaped (token links, JWTs, opaque runs, 4–10 digit runs). UUIDs,
numbers and prose survive; `title`/`body` are stripped of credential carriers
rather than filtered by key, because a human reads them back in the feed.

Both layers run in `NotificationLog.save()`, so this is a property of the
table: host code and future channels get it without opting in. Rows written
before the change are rewritten by `manage.py scrub_notification_logs`
(dry run by default; `--commit`, `--older-than-days`, `--delete-older-than-days`).

### 2c. Delivery claims (`delivery.py`, `models.NotificationDelivery`)

Idempotency is a row, not a `.exists()` check: a claim unique on
`(event_id, channel, recipient, template_version)` taken before the dispatch
(`template_version` names the notification type, and the rendering where it
differs: `<type>|<template path>`, `<type>|raw`),
confirmed when the provider accepts the message, released when nothing was
delivered. Per channel and recipient, so one channel's success no longer
suppresses another channel's retry; atomic, so two consumers handed the same
event cannot both send. A claim whose process died is taken over after
`DELIVERY_CLAIM_TTL` seconds.

One event id may notify one person with several types: the claim, the inbox
row (`event+<type length>:<type>:<event_id>`), the quiet-hours hold (same key) and the feed
item are all per type. Keys written by 0.36.0 and older, without the type, are
still matched together with the row's `notification_type`; an untyped e-mail
claim counts only when the journal shows that type sent.

### 3. Channel registry (`channels/registry.py`) — the channel SET

`STAPEL_NOTIFICATIONS["CHANNELS"]` merged **over** the four built-ins
(`email`, `push`, `sms`, `telegram`), last-wins per name — the channel-set
counterpart of `TYPES`. Read through `get_channel(name)` / `channels()` /
`registered_channels()`.

Until 0.16.0 the channel set was an `if/elif` over four hardcoded names in
`services._dispatch`, plus two more chains beside it (`_get_recipient`,
`_template_version`). An in-app feed, a webhook or a chat gateway was an
upstream patch — or a reimplementation of `process_notification` that lost
the preference gate, the delivery claim and the journal with it.

```python
STAPEL_NOTIFICATIONS = {
    "CHANNELS": {
        "webhook": "myproject.notify.webhook_channel",   # a Channel
        "sms": "myproject.notify.my_sms_deliver",        # override a built-in
        "telegram": None,                                # or switch one off
    },
    "TYPES": {"invoice_ready": {"channels": ["webhook"], "group": "system"}},
}
```

A value is a `Channel`, a dotted path to one, a bare
`deliver(msg: ChannelMessage) -> bool` callable, or `None`. `deliver` returns
`True` when the message reached a provider and `False` when there was no
address for this recipient — that difference is what keeps "no address" out
of the journal as a delivery. A provider that is reached and fails raises.
A `Channel` may also carry `address` (the recipient identifier, half the
delivery-claim key; default: the user id) and `template_version` (only email
renders a template, so only email declares one).

**A registered channel opts out of nothing.** The preference gate, the
per-`(event, channel, recipient, template_version)` claim, the journal row
and the telemetry allowlist wrap it exactly as they wrap email — and the
recipient gets a real switch: the `<channel>_<group>` pairs come from the
registry (`valid_pref_fields()`), stored in
`UserNotificationSettings.channel_preferences` because the concrete boolean
columns are a closed set a host cannot add to. `notifications.E005` refuses
at boot a `CHANNELS` entry that does not resolve.

Distinguish this from the seam below: **CHANNELS is which channels exist**,
`*_PROVIDER` is **which backend a channel sends through**.

### 4. Channel providers — dotted paths (`channels/{email,sms,push,telegram}.py`)

Each channel resolves its provider per send via `_resolve_provider(name_or_path,
registry, kind, setting)`: built-in short name, else any dotted path imported
with `django.utils.module_loading.import_string`, else **raise**
`ImproperlyConfigured`. `checks.E003` asks the same question at boot.

There is no mock fallback. It used to answer a typo — and an `ImportError`
from inside a working provider module — with the channel's mock, which logs a
line and RETURNS; `_dispatch` counts a provider that returned as a delivery, so
the misconfiguration was recorded in the journal as `status="sent"`.

For the same reason `EMAIL_PROVIDER`/`SMS_PROVIDER`/`TELEGRAM_PROVIDER` default
to `unconfigured`, a provider that raises on every send, rather than to `mock`.
Log-only delivery is still one setting away — it is just no longer what you get
by saying nothing, and `checks.W005` warns when a non-delivering provider is in
force with `DEBUG=False` **on a channel the effective registry routes to**.

| Channel | Setting | Built-ins | Provider duck type |
|---|---|---|---|
| Email | `EMAIL_PROVIDER` | `resend`, `smtp`, `mailgun`, `mock`, `unconfigured` | `.send(recipient, subject, html_body, headers: dict \| None) -> None` |
| SMS | `SMS_PROVIDER` | `gatewayapi`, `twilio`, `mock`, `unconfigured` | `.send(phone, body) -> None` |
| Push | `PUSH_PROVIDER` | `fcm`, `mock`, `unconfigured` | `.send(user_id, title, body, data: dict \| None) -> int` (count sent); optionally `.deliver(...) -> channels.push.PushReport` for the per-device outcome in `NotificationLog.device_outcomes` |
| Telegram | `TELEGRAM_PROVIDER` | `mock`, `unconfigured` — **no delivering built-in** | `.send(chat_id, text) -> None` |
| Flash call | `FLASH_CALL_PROVIDER` | `mock`, `unconfigured` — **no delivering built-in** | `code_delivery.CodeProvider`: `mode`, `code_length`, `.deliver(CodeRequest) -> CodeDelivery`, `.check(...)` in `provider_verify` mode — see **The code facade** below |

A new provider (SendGrid, Postmark, APNs direct, a Bot API client, …) is a
class in the **host project** with the matching `send` signature plus
`STAPEL_NOTIFICATIONS["EMAIL_PROVIDER"] = "myproject.email.SendgridProvider"`.
Facades are `send_email` / `send_sms` / `send_push` / `send_telegram` — same
pattern as `stapel_core` captcha backends. A reference provider may also ship
as its own package and be pointed at by dotted path, which is what
`stapel-mailtrap` does to the email seam; nothing about that is privileged.

**Telegram carries no built-in client on purpose.** A bot token is not a
subscription like a Resend key — it *is* the deployment's sending identity, and
whoever holds it can write to every chat the bot was ever added to. Shipping a
token-reading class would ask every host to hand that identity to code it did
not write, for a channel most hosts do not run. So the channel ships the seam,
the preference fields, the address and the closed default; the client is
app-layer:

```python
# myproject/telegram.py
class BotProvider:
    def send(self, chat_id: str, text: str) -> None:
        ...  # your Bot API call, your token

STAPEL_NOTIFICATIONS = {
    "TELEGRAM_PROVIDER": "myproject.telegram.BotProvider",
    "TYPES": {"shift_reminder": {"channels": ["telegram"], "group": "system"}},
}
```

Its recipient address is `UserContact.telegram_chat_id` — the numeric chat id,
synced from the auth contact projection exactly like `email`/`phone`, and
overridable per send with `process_notification(..., telegram_chat_id=...)`.
Copy comes from the type's `telegram` translation key, falling back to `body`
(the `sms` string is deliberately NOT a fallback: it was shortened for a
carrier, not for a chat window). Nothing built-in routes to telegram, so a
deployment that says nothing about it never writes to Telegram at all.

### 5. Template overrides — Django loader mechanics + branding

All packaged templates live under the namespaced path
`templates/notifications/email/` (so host `email/*` templates cannot collide).
Standard Django app-directories loading applies: a template with the **same
relative path** in a project-level `DIRS` template directory (searched before
app directories) overrides the packaged one — no setting in this module needed.

- `manage.py eject_notification_templates --out templates/ [--only otp_code,new_message] [--dry-run] [--force]`
  copies packaged templates (always including `_base.html`,
  `_footer_unsubscribe.html`, `_raw_content.html`) to the same namespaced path
  in the host project for on-site editing.
- `_base.html` is the shared shell (header/logo, body slot, footer). Blocks to
  override in per-type templates: `content` (required), `preheader` (defaults
  to `{{ subject }}`), `footer`, `head_extra`. The footer auto-switches to the
  unsubscribe variant whenever `unsubscribe_url` is present — which only a
  type `routing.unsubscribe_allowed` grants one to ever gets.
- Branding without touching any template: `LOGO_URL` + `BRAND_PRIMARY` /
  `BRAND_PRIMARY_DARK` / `BRAND_BG` / `BRAND_TEXT` + `COMPANY_*` are threaded
  into every render as `logo_url` / `brand_*` / `company_*` variables by
  `services.process_notification`; templates use `|default:` fallbacks for the
  colors.
- Pointing a type at a fully custom template needs no ejection at all:
  `EMAIL_TEMPLATES = {"new_message": "myapp/email/new_message.html"}` or the
  `"template"` key of a `TYPES` entry.
- **Gate your override against `docs/templates.json`.** It declares, per type,
  the template path and every context variable this module passes, with its
  provenance. Without it an override rests on honour twice over: rename a
  variable here and Django's `string_if_invalid = ''` renders your letter with
  a blank space; rename a template FILE here and your override shadows nothing
  — while a "does my template resolve from my folder?" test stays green,
  because it asserts a name you chose yourself and that file still exists.

  ```python
  from pathlib import Path
  import stapel_notifications
  from stapel_tools.template_contract import declared_for, load_contract, scan_template

  CONTRACT = load_contract(Path(stapel_notifications.__file__).parent)

  def test_my_override_is_still_an_override():
      path = "notifications/email/otp_code.html"
      declared = declared_for(CONTRACT, path)          # raises if the path is gone
      scan = scan_template(MY_TEMPLATES / path, name=path)
      assert set(scan.variables) <= declared           # raises if a variable is gone
  ```

  Pair it with `stapel_core.templates.strict_template_variables(TEMPLATES)` in
  your TEST settings: an unresolved variable then renders as a visible marker
  and `assert_no_missing_variables(html)` fails the test that rendered it. The
  marker is the net (it catches what a test exercised); the contract is the
  closure.

### 4a. Copy overrides — `TEXT`, the string counterpart of `EMAIL_TEMPLATES`

A host can replace a letter's layout; `TEXT` replaces its words. The subject is
the case that forces it: it lives in no template at all, and
`process_notification` refuses a caller `variables` key that collides with a
translation key, so it cannot be passed per-send either.

```python
STAPEL_NOTIFICATIONS = {
    "TEXT": {
        # a bare string replaces the English default AND becomes the gettext
        # msgid, so your own locale/*/django.po keeps translating it
        "notification.workspace.invitation.subject": "Join {workspace_name}",
        # a dict pins languages outright; the rest fall through the normal
        # cache -> translate service -> gettext -> default chain
        "notification.footer.legal": {"en": "...", "ru": "..."},
    },
}
```

Keys for a type YOU registered through `TYPES` work too — such a type has no
entry in `NOTIFICATION_KEYS`, so `TEXT` is its only copy source.

### 4b. Labels — `{sender_label}`, `{message_label}` (`labels.py`)

Words for a variable that may be empty, usable in any type's text:

| Placeholder | Is |
|---|---|
| `{sender_label}` | `sender_name`, else `caller_name`, else "Someone" |
| `{message_label}` | `message_preview`, else `preview`, else by `attachment_kind` (`photo`, or anything else) and `attachment_count`: "Photo", "Photos: 3", "Attachment", "Attachments: 2"; else "New message" |

Resolved only for a text that names one; a request variable of the same name
wins, empty or not. Reword them through `TEXT` (`notification.label.someone`,
`.message`, `.photo`, `.photos`, `.attachment`, `.attachments`); shipped in every
packaged language. Placeholders of `TEXT` copy, not template variables.

### 6. i18n — integration with the translate module (no import)

- Values are pulled through the comm Function **`translate.resolve`**
  (`translations.resolve_and_cache`): input `{"keys": [...], "language": "de"}`,
  output `{"values": {key: text}}`; results merged per-key into
  `TranslationCache.values` (`{"en": ..., "de": ...}`).
- The translate module emits a thin **`translations.changed`** invalidation
  event (`{language, keys_changed}`); the `actions.py` subscriber re-resolves
  the affected `notification.*` keys.
- Render path, per key: a language the host pinned in `TEXT` → cache → lazy
  `translate.resolve` on miss → gettext (Django's merged catalogue, so the
  host's `LOCALE_PATHS` and earlier apps win, then this package's own
  `locale/` read directly) → cached `en` value → built-in English default from
  `translation_keys.NOTIFICATION_KEYS` (also served at
  `GET notification-keys/` for the translate collector,
  `source='backend:notifications'`). A cached value for a non-English
  language that is just the English source (translate answers a key it lacks
  with the default language's text) does not count as a translation.
- **Packaged catalogues:** `locale/{de,es,fr,it,nl,pl,pt,ru}/LC_MESSAGES/django.po`
  (+ compiled `.mo`) cover every slot of every built-in type — email
  subject/body/footer, SMS and push. The msgid is the English default, the
  `#:` lines name the keys that use it. Gates in `tests/test_letter_catalogues.py`:
  full coverage, same `{placeholders}`/line breaks/markup as English, `.mo` ==
  `.po`, and a letter of every type in every shipped language with no English
  slot left. After editing a `.po`: `msgfmt --check-format -o django.mo
  django.po` in its directory, then `make messages-check`. A new key needs its
  entry in all eight catalogues or the coverage gate fails.
- Language resolution order per notification (`language.py`, ordered by
  *whose statement each step is*): the recipient's **chosen** language,
  asked of profiles at send time via the `profiles.language` comm Function
  → the caller's `language` argument (an anonymous OTP answers a request
  the recipient just made) → the recipient's last **observed** language
  (also from `profiles.language`) → the **sender's** active language, a
  stated decision for the unregistered invitee who has no profile and never
  will until they accept → the project default. Every delivery row records
  which step decided it (`NotificationLog.data["language_source"]`), and a
  deployment that cannot ask at all is flagged at boot
  (`notifications.W001/W002`) and per send (`RECIPIENT LANGUAGE UNASKABLE`).
  This module keeps **no copy** of the language: the mirror it used to keep
  in `UserNotificationSettings` was empty for 100% of users for its entire
  lifetime, and a mirror cannot distinguish "chose nothing" from "the sync
  never ran". Translation strings are `{var}`-formatted with a
  `_SafeFormatter` that blocks attribute/index access.
- **Where the language applies.** Two mechanisms, and a host needs to know
  which one its template uses. (a) Every string this library owns is resolved
  per recipient into the template context before the render — the packaged
  templates carry no prose of their own (gated by
  `tests/test_no_hardcoded_copy_in_templates.py`), so they are per-recipient
  by construction. (b) The render itself runs inside
  `translation.override(lang)` (`services._dispatch`), so `{% trans %}`,
  `{% blocktrans %}`, `|date` and every other locale-sensitive tag in a
  **host** template resolves against the recipient's language rather than the
  language the process happens to have active (a consumer's leftover, or the
  sender's). **The limit:** `get_email_template(notification_type)` takes no
  language argument — there is one template per type — so prose typed
  literally into a template is frozen in the language it was typed in. A host
  whose letters are hardcoded markup gets nothing from either mechanism until
  the words move into `{% trans %}`, `STAPEL_NOTIFICATIONS["TEXT"]` or the
  key registry.

### 7. Events & functions (comm surface)

Action subscriptions (`actions.py`, via `stapel_core.comm.on_action`;
in-process in a monolith, bus consumer in microservices — transport chosen by
`STAPEL_COMM`). Handlers are idempotent (at-least-once delivery):

| Event consumed | Handler behavior |
|---|---|
| `gdpr.erasure.requested` | Erase the named subject and receipt with counts — subscribed by `stapel_core.gdpr.register_gdpr_owner` from `apps.ready()` over `erasure.erase_subject`; see **6a. Erasure** below |
| `gdpr.owner.probe` | Answer `gdpr.owner.alive` from the subscriber that erases (same registration) — see **6a. Erasure** below |
| `user.deleted` | Deprecated upstream (stapel-gdpr removes it in 0.6.0). Subscribed by the same registration (`legacy_user_deleted`): the same `erasure.erase_account` as the erasure path, receipting too when the payload carries a `correlation_id` |
| `user.merged` | Carry the guest's feed rows and push tokens to the survivor; the survivor's `UserNotificationSettings` win on collision; the guest's `UserContact` is dropped, never carried — see **7a. Merge policy** below |
| `user.session_revoked` | Delete the `DevicePushToken` rows that session registered (`session_id`), so a signed-out handset stops receiving the account's pushes; unbound rows are left alone — see **Sessions and installations** below |
| `user.session_expired` | The same handler (`actions.handle_user_session_ended`): a session that ran out unrevoked takes its rows with it (stapel-auth 0.54.0 announces expiry) |
| `user.deletion_initiated` | Soft-deactivate the active `UserContact` + `DevicePushToken` rows and stamp them `closure_paused_at` (reversible) |
| `user.deletion_cancelled` | Reactivate exactly the rows stamped `closure_paused_at` — never a token the push provider rejected |
| `profile.changed` | Upsert `UserNotificationSettings` channel switches (incl. an unsubscribe) — `intake.sync_profile_preferences`, the same function as `consume_profiles` |
| `translations.changed` | Re-resolve changed `notification.*` keys through `translate.resolve` |

#### 7a. Merge policy (`user.merged`)

`user.deleted` and `user.merged` are the two halves of an account's life
cycle, and core 0.52.x makes answering only one of them a system-check ERROR
(`stapel_core.lifecycle.E001`): a deletion erases a person's rows, a merge
**re-parents** them onto the account a guest was folded into on sign-in.
Nothing here is an FK — every user column is a bare `UUIDField` — so a merge
does not cascade anything away; it strands it, addressed to an account that
can no longer sign in.

| Model | Answer | Why |
|---|---|---|
| `NotificationLog` | re-parented | The person's own feed history and unread count; `user_id` carries no uniqueness, so a plain bulk update |
| `DevicePushToken` | re-parented | The same physical device is now the survivor's; `token` is unique table-wide, not per user, so nothing can collide |
| `UserNotificationSettings` | **survivor wins** | `user_id` is the PRIMARY KEY — one row per person, and a merge is the case where both have one. An account's settled choices are not overwritten by a guest session's. Carried over only when the survivor has no row at all |
| `UserContact` | **dropped** | Also PK'd by `user_id`, but a *projection of auth*: the survivor's address arrives on their own contact sync. Filing a guest's address under the survivor's id would then write to it — a person's notifications sent somewhere they do not own |
| `NotificationDelivery` | untouched | Keyed by `(event_id, channel, recipient, template_version)` — the address, which a merge does not change. Nothing to move, and no second send to cause |

Idempotent (a redelivery finds nothing under the guest and reports zeroes) and
with no retry raise: a `UUIDField` needs no user row to exist before it can be
written, so there is no "survivor not projected yet" case here. A malformed id
is logged and dropped — `UUIDField` answers `"not-a-uuid"` with
`ValidationError`, which is **not** a `ValueError`, and an escaping exception
would be a poison pill the bus redelivers forever. Schema:
`schemas/consumes/user.merged.json`.

Bus consumers (Kafka topics, `management/commands/consume_*.py`). On an
in-process bus (MemoryBus, the default) no consumer process can run, so
`apps.ready()` subscribes `notification.requested` in-process with core's
`stapel_core.bus.subscribe_in_process` (`intake.ensure_in_process_consumer`);
the subscription survives `reset_bus()` and `MemoryBus.clear()`, a routing
bus delivers it through the topic's backend, and a broker ignores it. The
handler runs after the publisher's transaction commits
(`on_commit(robust=True)`), synchronously in that process, and both
transports call `intake.handle_notification_requested`:

| Topic / event | Command | Effect |
|---|---|---|
| `notification.requested` | `consume_notifications` | `process_notification(...)` — the module's main input |
| user-contact-changed | `consume_contacts` | Upsert `UserContact` (email/phone/telegram_chat_id from auth) |
| profile-changed | `consume_profiles` | Upsert `UserNotificationSettings` (channel preferences only — the language is asked over comm, not mirrored) |

Functions: this module **calls** `translate.resolve` and `profiles.language`
(the recipient's own language, asked at send time — stapel-profiles >= 0.12.1,
or any provider registered under that name). It registers three Functions of
its own, the code facade: `notifications.deliver_code`,
`notifications.check_code`, `notifications.report_code_outcome`
(`functions.py`, schemas in `schemas/functions/`; see **The code facade**
below). The only events it publishes are the two GDPR answers below —
the notification publish side (`request_notification`) lives in
`stapel_core.notifications.publish` so any module can request a notification
without importing this package. JSON schemas: `schemas/consumes/*.json`,
`schemas/emits/*.json`.

### 6a. Erasure

This module is a stapel-gdpr **data owner**. Declare it in the host's
settings:

```python
STAPEL_GDPR = {"DATA_OWNERS": {"notifications": ["account"]}}
```

The name `notifications` is fixed (`erasure.GDPR_OWNER`) and is the same name
`NotificationsGDPRProvider.section` has always carried, so a host that already
declares this owner changes nothing.

**One subject: `account`.** A notification is addressed to a person and is
never partitioned by workspace or entity. Claiming a subject this module
cannot erase would be worse than claiming none: the orchestrator would wait
on a receipt that means nothing.

`erasure.erase_account(user_id)` is idempotent and returns the `counts` its
receipt carries. Two shapes, deliberately different:

| Rows | What happens | Why |
|---|---|---|
| `UserContact`, `DevicePushToken`, `UserNotificationSettings` | destroyed | nothing may remain that could reach the person again |
| `NotificationDelivery` | destroyed | keyed by the raw address with no `user_id`, so it is reached through the contact **before** that contact is deleted — the one place the order is load-bearing. Blanking is impossible: the address is part of the claim's uniqueness constraint |
| `NotificationLog` | anonymised | a delivery audit trail with a hole in it is not an erasure, it is a missing record. The identifiers go, and so does every column that quotes the person — `title`, `body`, and `error_message`, which routinely carries a transport's reply quoting the address back |
| `NotificationLog` with no `user_id` | anonymised, found by address | one-time codes sent before sign-in (SMS, flash call) and letters to a raw number carry only the address. Rows whose `recipient` is one of the person's addresses **on that address's own channel family** are anonymised like the account's own. Phones match on `sms`/`flash_call` (verbatim and canonical), e-mails on `email` (verbatim and lower-cased), and Telegram chat ids on `telegram`. A chat id that spells somebody's phone number never touches that person's SMS. Rows of another account (`user_id` set) are never matched by address |
| flash-call rows, the account's and the address-matched | `provider_ref` dropped from `data` | the provider's delivery id names the person at the provider; `mode` stays |

`erase_account(user_id, *, contacts=())`: `contacts` is optional and
additive — further phone numbers or e-mail addresses the caller knows the
person used (an auth service passes the numbers it verified, which may never
have reached this module's `UserContact`). Their journal rows are anonymised
and their delivery claims removed, like the contact's. The bus-driven
erasure (`erase_subject`) passes none. Blank and placeholder recipients
(`""`, `"unknown"`) are never treated as an address.

Delivery claims are matched the same way, family by family. Removing a
claim re-opens that delivery: a redelivery of the same event could send
again. That is harmless for the account's own contact, which is destroyed in
the same transaction. It is not harmless for an address passed in `contacts`
or shared with another account. Claims on host-registered channels are
not matched by address (0.32 matched any channel).

**Known scan cost.** The address match reads `NotificationLog` by
`(channel, recipient)` among rows with no `user_id`, and no index covers it.
On a large journal an erasure scans it. A partial index
(`recipient WHERE user_id IS NULL`) would need a concurrently-built,
PostgreSQL-only migration; none ships. Add one in the host if erasures are
frequent.

**The protocol is core's, the erasure is this module's.** `apps.ready()`
calls `stapel_core.gdpr.register_gdpr_owner("notifications", ("account",),
erasure.erase_subject)`, which subscribes `gdpr.erasure.requested`,
`gdpr.owner.probe` and the deprecated `user.deleted` around that one callable
(0.24.0; before it this module carried its own copy of the protocol, and
core's provider bridge had to yield to it — `gdpr.W012`). The probe is still
answered by the subscriber that erases, which is the only reason
`gdpr.owner.alive` is evidence that the path is *consumed* rather than that a
container runs. Split them and `gdpr.W006` / `GET
/gdpr/api/v1/owners/health` would report a running container instead.
Deployment note: a service with this app installed and declared in
`DATA_OWNERS` must run a `consume_actions` process, or nothing answers either
event.

### 8. Swappable models

None. No model here is swappable, and none needs to be: all models key on a
plain `user_id` UUID (no FK to `AUTH_USER_MODEL`), populated via bus sync —
the module works with any user model. If you believe a model must be swappable,
that is an upstream contribution, not an app-layer workaround.

### 9. Serializer seams (`views.py`)

Every APIView mixes in `SerializerSeamMixin`: class attributes
`request_serializer_class` / `response_serializer_class` plus overridable
getters `get_request_serializer_class()` / `get_response_serializer_class()`.
To change a payload shape: subclass the serializer (they are
`StapelDataclassSerializer`s over `dto.py` dataclasses —
`DeviceTokenRequest/Response`, `FeedItemResponse`), subclass the view setting
the class attribute, and route your URL to the subclass — the HTTP method
bodies are reused untouched (see `tests/test_serializer_seams.py`).

The inbox and preference views build their DTOs through presenters resolved
with `get_presenter` (`presenters.py`): swap
`STAPEL_NOTIFICATIONS_INBOX_PRESENTER` (`present`, `present_many`,
`present_unread`, `present_read`) or
`STAPEL_NOTIFICATIONS_PREFERENCES_PRESENTER` (`present(user_id, scope_key)`)
in `STAPEL_SWAP` to change what a row or the settings screen carries.

### 10. Signals

This module defines no custom Django signals. The only signal usage is
`stapel_core.conf.AppSettings` reloading its cache on `setting_changed`
(tests). Cross-module reactions belong on comm events (§6), not signals.

**Error localization** (i18n-shipping.md §5): `docs/errors.json` is the
existing en canon (the language-agnostic error-key registry codegen
artifact — `tests/test_error_keys.py`); ru ships as a flat
`translations/errors.ru.json` catalog with a `translations/.state.json`
provenance sidecar, and human-readable references
[Errors (EN)](docs/errors.en.md) · [Ошибки (RU)](docs/errors.ru.md). Semantics
of the i18n seams (library-standard §3.3 — MODULE.md states the merge
semantics of each key): the **error registry** is `dict.update`/**last-wins**
(a host `errors.py` autodiscovered after ours overrides an en text — and its
raise-time render — without a fork); the **locale catalogs** are discovered
over INSTALLED_APPS and merged **later-wins** (a host app's
`translations/errors.<lang>.json` overrides our texts, and an override MUST
keep the canon's `{param}` slots — gated). ru provenance is honest: 41 keys
seeded from the curated `stapel-translate` builtin fixtures (`origin:
seed:stapel-builtin`, no tokens spent), 2 keys machine-translated (`origin:
llm`, unreviewed — the gate's W-counter, cleared by `translate_catalogs
--approve`). Gate + regenerate: `tests/test_error_i18n.py`
(`check_translation_catalogs` — E on missing/stale/params/byte-instability);
regenerate with `STAPEL_REGEN_ERROR_I18N=1 pytest
tests/test_error_i18n.py::test_regen` and commit `translations/errors.ru.json`,
`translations/.state.json`, `docs/errors.{en,ru}.md`.

### Contract emission — the `schema` + `flows` + `errors` triad

This module emits its **own** machine-readable API contract, per-module, so
the frontend codegen reads a committed, version-pinned artifact instead of
checking out the monolith aggregate at floating `main`
(contract-pipeline.md §2, verdict **A**: contract = a reviewable commit). Copy
of the `stapel-auth` reference implementation (its `MODULE.md`, "Contract
emission" section, has the full rationale). The triad lives in `docs/`:

```
docs/schema.json   drf-spectacular OpenAPI, this module only, canonical /notifications/api/ prefix
docs/flows.json    generate_flow_docs machine artifact — [] (no @flow_step here)
docs/errors.json   generate_error_keys registry (the original per-module etalon)
```

**Harness** (`_codegen_settings.py` / `codegen_urls.py` / `_codegen.py`,
`Makefile` `contract`/`contract-check`, `tests/test_contract.py`) — same
three-file shape as auth's, wired to `stapel_notifications`'s own settings.
`codegen_urls.py` mounts `stapel_notifications.urls` alone at
`notifications/api/` (the monolith's mount, `svc-app/core/urls.py:39` — no
sibling co-mount; the module's schema is fully self-contained: 4 paths,
5-component closure `DeviceTokenRequest`/`DeviceTokenResponse`/
`FeedItemResponse`/`PaginatedFeedItemResponseList`/`StapelError`).

One non-obvious fact beyond auth's two (`SCHEMA_PATH_PREFIX` pinning,
`SPECTACULAR_SETTINGS` being ignored — see auth's `MODULE.md`): **the
`JWTCookieAuth` security scheme needs its drf-spectacular extension registered
explicitly.** In the monolith, `stapel_gdpr.urls` (co-mounted alongside auth)
calls `get_app_swagger_urls`, which registers the extension as a
process-global side effect — by the time notifications' endpoints are
introspected in that shared process, the registration has already leaked in.
This single-module harness has no such sibling to piggyback on, so
`_codegen.py` calls `stapel_core.django.openapi.swagger._register_jwt_auth_extension()`
directly (idempotent per its own docstring) rather than diverge from the
monolith slice — without it every operation is missing `security` and
drf-spectacular warns "could not resolve authenticator".

**Gate:** `make contract` re-emits; `make contract-check` regenerates into a
temp dir and diffs. Regenerate after any serializer/view/url/error change:

    make contract        # or: python -m stapel_notifications._codegen --out docs

then commit `docs/{schema,flows,errors}.json`.

## The device registry — a toggle that can know its own state

Until 0.17.0 the registry was write-only: a client could `POST devices/` and
`DELETE devices/{token}/`, and nothing could ask **what is registered**. Every
push toggle in the fleet therefore lied. It rendered OFF on mount whether or
not this device was receiving push, because there was nothing to ask; and
after a reload it had no token in memory, so switching it OFF sent no request
at all while telling the person push was disabled. That is not a polish item —
the server keeps sending to a device its owner believes they switched off.

`GET devices/` closes it. Four rules, and each one is load-bearing:

- **The raw token is never returned.** It is a bearer credential: whoever
  holds it can address that device's push channel. The register/unregister
  responses echo it only because the caller just sent it.
- **`token_fingerprint` (SHA-256 hex) is how a client finds itself.** The
  browser holds a token, not a row id. It hashes what it has and matches. The
  digest grants nothing and is visible only to the account the device belongs
  to.
- **`is_active` is on every row, and inactive rows are listed.** `push.py`
  deactivates a token the provider rejected. Hiding those rows would make the
  toggle render ON for a device that receives nothing — the same lie in the
  other direction.
- **`last_seen` is the last *registration*, not the last delivery.** Clients
  re-register on launch (FCM rotates tokens), so it reads as "when this device
  last announced itself". This table does not record pushes.

`DELETE devices/by-id/{id}/` is the other half: a row read from the list can be
unregistered by the identifier the list handed out, without the caller ever
holding that device's token — which it cannot for any device but the one it is
running on. Both are scoped to the caller; somebody else's id answers 404,
exactly like an id that never existed (`error.404.device_not_found`, distinct
from the token key so a client is not sent looking for a token it never sent).
The token-keyed `DELETE devices/{token}/` stays for the client that has just
minted a token and wants it gone without a round trip.

A truthful toggle is then three lines of client logic: list, hash your token,
match. Nothing is persisted in the browser, and a reload cannot desynchronize
it, because the server is the one being asked.

### Sessions and installations (0.31.0)

A row is bound to two things besides the account (`device_binding.py`):

- **The session that registered it** (`session_id`). `user.session_revoked`
  or `user.session_expired` for that session deletes the row — sign-out,
  "sign out other devices", an admin revoke, the session running out — so the
  handset stops receiving the account's pushes even when its own unregister
  never arrived. The session comes from the credential (0.31.1): the verified
  `sid` claim of the access token (`stapel_core.django.jwt.claims.
  request_session_id`, stapel-auth 0.54.0+ mints it), which works in any
  process; for a token without the claim, stapel-auth's `current_session(request)`
  when auth runs in this process, and only then the `session_id` the client
  sends (the id auth's `GET sessions/` marks `is_current`). With a claim
  present a sent `session_id` is ignored, never an error — a client that sends
  someone else's id is bound to its own token's session. A declared id is not
  verified and need not be: lying can only unbind the caller's own device or
  tie it to another of its own sessions. Rows registered without a session
  (and every row from before 0.31.0) are unbound and behave as before until the
  next registration binds them.
- **The installation** (`device_id`, opaque, 16–255 characters, generated once
  per install). One installation holds one row per account: a new token from
  the same installation replaces the old one in the same row; registering
  removes the installation's rows under other accounts (an account switch);
  and a token still live for another account is handed over instead of 409
  when that row carries the same `device_id`. A different (or absent)
  `device_id` still gets 409.

`POST devices/unregister/` takes `{"token": ...}` or `{"device_id": ...}` in the
body — a bearer value does not belong in a URL path, which ends up in access
logs and traces. `DELETE devices/{token}/` stays as a deprecated alias.

### The device report — the reporting contract (0.35.0)

The installation tells the server, every time it comes up, what its token is,
whether the OS lets it show notifications and where it is. `POST devices/`
takes four optional fields next to `token, platform, device_id`:

| Field | Values | Server use |
|---|---|---|
| `permission` | `granted` / `denied` / `unknown` (iOS provisional is `granted`; anything else is a 400) | `denied`: nothing is sent to the row, the journal records `denied` for it |
| `timezone` | IANA name (`error.400.invalid_timezone` otherwise) | quiet-hours zone fallback: the most recently seen device's zone |
| `locale` | BCP 47 tag, `_` accepted and stored as `-` (`error.400.invalid_locale` otherwise) | language fallback: the most recently seen device's language when profiles has neither a choice nor an observation (`language_source="recipient_device"`) |
| `app_version` | free text, at most 64 characters | stored and listed |

A field left out keeps the value stored before; a client that sends none of
them (every client before 0.35.0) is answered and stored exactly as before,
and a row that never reported a permission is delivered to as before.
`token` may be left out only with `permission: "denied"` and a `device_id`.
Any other request without a token gets the same
`{"token": ["This field is required."]}` as always, and a token longer than
500 characters is a 400.

**Which rows a registration may rewrite.** `GET devices/` lists the
installation ids of an account to every session of that account, so an
installation id alone proves nothing. A registration takes over (rotates
into, re-platforms, re-binds, marks denied) only the caller's rows of that
installation that are **unbound** (registered by a client that never named a
session) or **bound to the caller's own session**. Rows of another session
are left as they are; they go with that session (`user.session_revoked` /
`user.session_expired`), the provider rejecting the token, or the prune. A
registration presenting the very token a row holds still re-binds that row
(holding the token is the proof).

A report without a token:

- when the caller may take a token row of the installation (above), records
  `permission` and the other fields on it and changes nothing else — token,
  platform, session and activity stay, so a later grant needs no new token —
  and drops the installation's tokenless row;
- otherwise writes the installation's one tokenless row for the caller
  (`is_active=False`; a 0.34.x process, which sends to active rows only,
  never meets it), leaving other rows untouched;
- drops another account's tokenless row of the installation, never its token
  rows.

The response never carries a stored token: `token` is what the request sent,
`""` for a report without one. A later report with a token lands on the
caller's takeable row (tokenless included) and activates it, unless the row
was paused by the account-closure grace period (`closure_paused_at`), which
only `user.deletion_cancelled` lifts.
`GET devices/` lists `permission`, `timezone`, `locale`, `app_version` and
`last_seen`; `token_fingerprint` is `""` on a tokenless row (match it by
`device_id`). Both stay non-nullable strings, so no v1 client meets a null.

The payload is sent even when nothing changed — that is what moves
`last_seen`, which `prune_push_devices` reads. Re-sending the same report
changes nothing else; two reports of one installation racing each other end
in one row (the loser of the unique constraint runs again). The one race no
constraint can stop — a first report with a token against a first report
without one — can leave a token row and a tokenless row; the next report of
either kind drops the extra row.

What a client calls (the library clients — `stapel-push` in KMP,
`@stapel/pwa` on the web — do this, not app code):

| Moment | Call |
|---|---|
| sign-in, every app start while signed in, every return to the foreground, every permission change | `POST devices/ {token, platform, device_id, permission, timezone, locale, app_version}` (`session_id` only for tokens from an auth older than 0.54.0); with permission denied and no token, the same call without `token` |
| a failed attempt | retry with backoff (10 s, 30 s, 2 min, then at the next trigger) until a 2xx |
| token refresh (FCM rotation) | the same call with the new token and the same `device_id` |
| sign-out, while the bearer is still valid | `POST devices/unregister/ {device_id}`, then delete the token at the provider |
| sign-out that never reached the server, session revoked elsewhere, session expired | nothing: `user.session_revoked` / `user.session_expired` removes the session's rows |
| account switch | sign-out as above, then sign-in registers with the same `device_id`; leftovers of the previous account on this installation are removed |

### The push payload contract (`docs/push.json`)

Every push has one shape whichever provider carries it (`push_payload.py`,
committed as `docs/push.json`, drift-gated by `make contract-check`; the mock
sender's captured message is validated against it in
`tests/test_push_payload.py`). `data` values are strings (FCM's data map):

| Field | Meaning |
|---|---|
| `title`, `body` | the visible notification |
| `data.v` | payload contract version, `"1"` |
| `data.notification_id` | the feed row this push is — mark it read with `POST feed/read/ {ids: [id]}` |
| `data.notification_type` | the type, e.g. `new_message` |
| `data.group` | routing group (`auth`/`billing`/`messages`/`system`) |
| `data.url` | canonical deep link: the `push_url` variable, else the variable the type's routing names under `link`, else the first legacy link key; absent when the notification links nowhere |
| `data.badge` | unread feed rows, this one included (decimal string); `"0"` while `NOTIFICATIONS_FEED` and `NOTIFICATIONS_INBOX` are both off |
| `data.chat_url` / `listing_url` / `notifications_chat_url` | legacy link keys, still sent; read `url` |
| `android.channel_id` | equal to `group` |
| `apns.badge` / `sound` / `thread_id` | the badge as a number, `default`, and `group` |
| `webpush` | only for a `web` device: `headers.Urgency` (`high` for important/critical, else `normal`), `headers.TTL` (`PUSH_WEB_TTL`, when set), `notification.icon` / `badge` (`PUSH_WEB_ICON` / `PUSH_WEB_BADGE`, when set), `fcm_options.link` (a path `data.url` joined to `PUSH_WEB_BASE_URL`, or an absolute https `data.url` whose origin is that base's or one in `PUSH_WEB_LINK_ORIGINS`; absent otherwise — the service worker routes `data.url`) |

One FCM transport serves Android, iOS and the web (FCM web tokens): the
message for a `web` device carries the `webpush` block, the others do not.

**Who is sent to, and what the journal says.** Built-in providers send to
`DevicePushToken.objects.filter(user_id=…).deliverable()` — the `DELIVERABLE`
Q object in `models.py`: active, holding a token, last report not `denied`.
A host's own provider filters on the same seam.
`NotificationLog.device_count` counts the devices actually reached;
`NotificationLog.device_outcomes` lists each device (at most 50 entries, then
`{"truncated": n}`): `sent`, `denied`, `no_token` (a row without a token
that did not report denied — only hand-made rows), `deactivated` (the
provider rejected the token for good) or `failed` (with the error class; the
row stays active).

When every device of the person reported `denied`, the feed row is written
with `reason="devices_denied"` and `device_count=0`: that is the person's own
setting, so it is neither a delivery nor a reachability gap — no
`NOTIFICATION UNDELIVERABLE` line. Quiet hours do not hold such a push (it
would wake nobody); it is journalled at once.

FCM errors that deactivate: `UnregisteredError`, and an `InvalidArgumentError`
that names the registration token — read from the response's
`error.details[]` BadRequest `fieldViolations[].field == "message.token"`,
else from FCM's message text (both per the FCM v1 error documentation, not
verified against live traffic). `SenderIdMismatchError` deactivates at once only
when another device of the same send succeeded. When every device fails that
way the deployment's credential most likely belongs to another Firebase
project, so one `PUSH SENDER ID MISMATCH` ERROR is logged per send and each
device is counted (`sender_mismatch_count`, reset by any delivery). A device
is deactivated once it has been refused in `PUSH_SENDER_MISMATCH_LIMIT` (5)
sends in a row, the first at least `PUSH_SENDER_MISMATCH_MIN_HOURS` (24) ago,
and some push reached a device in that window: a lone token of another
Firebase project (a single-device user) stops being retried and logged
forever, while a wrong fleet-wide credential, which delivers nothing, never
deactivates anyone. A generic `InvalidArgumentError` (it also covers a message built
wrong), quota, unavailable, internal, timeout and third-party-auth errors
never deactivate. The classes are looked up by name without a fallback:
`stapel_notifications.E013` refuses a boot whose firebase-admin lacks one.
Transient HTTP failures (500/503, connect/read errors) are retried inside
`firebase_admin` itself, up to four times with backoff; a 429 is not retried.

**Stale rows.** `manage.py prune_push_devices` (dry run; `--commit` deletes;
`--older-than-days N` overrides) removes rows not registered for
`DEVICE_STALE_DAYS` (60), 1000 at a time, over an index on `updated_at`.
Schedule it with the shipped beat entry
(`**get_push_devices_beat_schedule()` from `stapel_notifications.beat` in
`CELERY_BEAT_SCHEDULE`, daily); `stapel_notifications.W014` names a process
that runs a beat schedule without it. Without Celery, run the command daily
from cron or a CronJob (and silence W014, or set `DEVICE_STALE_DAYS=0` where
another process prunes).
`stapel_notifications.W013` warns on a `DEVICE_STALE_DAYS` or `PUSH_WEB_TTL`
that is not a non-negative integer and on a `PUSH_WEB_BASE_URL` or
`PUSH_WEB_LINK_ORIGINS` entry that is not https.

A host type points `url` at its link with `"link": "<variable>"` in its
`TYPES` entry. A custom `PUSH_PROVIDER` receives the same `data` map and can
build the same message with `push_payload.compose`.

## Call delivery — deadline, tag, cancel (`delivery_profile.py`, `cancellation.py`)

Per-type keys in the routing entry; a type that declares none is delivered as
before. `checks.E014` refuses a malformed declaration at startup.

| Key | Value | Effect |
|---|---|---|
| `expires` | variable name, or seconds | Past the deadline: `skipped`/`expired`, asked at intake, at a quiet-hours release (before any digest or summary is counted) and right before the provider. Seconds count from the original bus event, whatever redelivery or release this is. A request with no readable deadline (missing, no offset, milliseconds) is `skipped`/`expires_invalid`, with a warning and the counter `notifications_expires_invalid_total{type}`. The inbox item is written either way |
| `collapse` | `"call:{call_id}"` | `data.tag`: a later push with the tag replaces this one. It names one occurrence. A placeholder is `{name}` in ASCII, without a conversion or format spec (`E014`). A request that leaves one unfilled is not pushed (`skipped`/`collapse_invalid`, with a warning; other channels are sent, and the inbox row and feed item are written); a cancel that does is ignored. The person's own switch or a quiet-hours `drop` is reported instead of the tag. With two or more variables each value is written with its length first (`3.abc`) |
| `push_data` | list of variables | Added to the push `data` as strings. None is added without it. Contract keys (`docs/push.json`) and FCM/APNs names are refused. Over 2048 bytes the push is refused: `skipped`/`push_data_too_large` |
| `cancels` | a type | Remove that type's notification without a replacement |
| `supersedes` | a type | Replace that type's notification under the same tag |

Everything in `push_data` goes to the device **and to the push provider**: put
no personal data there by default. An id is fine; a caller's name or phone is
the host's decision. A `thread_key` built from account ids carries those ids to
the push provider.

What each path carries: Android `ttl`, `collapse_key` (a message still queued)
and notification `tag` (the banner shown); APNs `apns-expiration` and
`apns-collapse-id`; web `TTL`, `Topic` and notification `tag`. A custom
provider gets `data.tag` and `data.deadline`; `push_payload.compose` turns them
into the above.

**`cancels` removes a notification and puts nothing in its place; `supersedes`
replaces it with this one under the same tag.**

**The end of a ring.** Both `cancels` and `supersedes` delete a held delivery
of the target, mark its feed and inbox items read and stop one that arrives
later. The target must be another registered type, declare `collapse` and
`expires`, and form no cycle.

- A cancel goes to exactly the devices the target was sent to
  (`NotificationLog.device_outcomes`), each at most once. A target that was
  held, muted, expired or never sent gets none (`not_shown`); one whose devices
  are gone or belong to someone else by now, `no_address`. It has no journal
  row, feed or inbox item, and passes mutes, quiet hours and budgets.
- A cancel is sent before and after the ring's deadline, under the ring's
  collapse key and `Topic`, so it replaces a ring still queued. On Android and
  iOS it is data only and shows nothing: it waits up to 3600 s for an offline
  phone (`delivery_profile.CANCEL_LIFETIME`, a constant), whatever the deadline.
  On web it may carry text, so its `TTL` ends when the ring could last be
  delivered (its deadline, or its own `PUSH_WEB_TTL` if sooner), and is `0` past
  that: a browser online at that moment gets it, an offline one never does.
- A cancel type cannot carry visible content past a mute: natively the push is
  data only. Only platform `web`, and only a device that was sent the ring,
  gets `data.cancel_title`, the type's `push_title` (`TEXT` overrides it). It
  exists for push engines that require a visible notification. A text with a
  `{placeholder}` is not used, so no caller value travels in it.
- `supersedes`: a device the replacement does not reach (held, muted) gets the
  bare cancel. Where it did arrive, a later cancel is not sent.
- A late target is stopped by a tombstone for 86400 s. The rule: longer than
  any target lives, so a target's deadline is capped at 82800 s after its
  original event. One that arrives after the tombstone is gone is past its own
  deadline. Old cancel records are deleted only where
  `release_deferred_notifications` (or `deferred.release_due`) runs, up to 1000 a
  run.
- A custom push provider takes part by adding
  `cancel(user_id, data, devices) -> PushReport` and reporting per-device
  outcomes from `deliver`. Without `cancel` nothing is sent
  (`cancel_unsupported`).

**Client contract** (not verified on devices here). `data.cancel == "1"`:
remove the notification shown under `data.tag` and display nothing. On web the
service worker shows `cancel_title` under the same tag, silent, and closes it
at once. A cancel may arrive for a ring the person never saw: close by tag, and
show nothing new unless the push engine requires it. Carry a cancel out after
`data.deadline` too; a ring the client draws itself it drops at that moment.

### Call types — `call_types.CALL_TYPES`

`"TYPES": {**CALL_TYPES}` declares `call.incoming`, `call.missed` and
`call.cancelled` with channels, copy (nine languages) and the keys above. Not
built in: without it these types stay unregistered. Their group is `calls`, so
its switch (`push_calls`, synced from `profile.changed`) is separate from
`push_messages`; a `CATEGORIES` entry is the other way to offer one. The
Android app must create the `calls` and `calls_silent` notification channels.
In quiet hours a ring is `silent` by default and the person may choose `notify`,
`silent` or `off`; `call.missed` is held, and is in the inbox (or the feed, with
`FEED_INCLUDE_UNDELIVERED`) at once whatever they chose. `caller_name` is in
the visible text and not in `push_data`; add it there if a client draws its
own ring screen.

A ring request must carry `expires_at` (ISO 8601 with an offset, or Unix
seconds): without it the ring is `skipped`/`expires_invalid`, not sent.

stapel-video requests `call.incoming` and `call.missed` only. The host (or a
later stapel-video) must request `call.cancelled` to end a ring that was answered
elsewhere, declined or given up; until it does, the ring is replaced by
`call.missed` or expires:

```python
request_notification(
    "call.cancelled",
    # The ring's recipient. Also the bus partition key, as for the ring, so
    # the cancel follows it in order.
    user_id=str(call.callee_id),
    variables={"call_id": str(call.id)},
    dedup_key=str(call.id),
)
```

`call.missed` needs no cancel of its own.

### Known limits of call delivery

- Nothing here was verified on a real device or through a real FCM/APNs send;
  replacing and removing a shown notification follows the providers' documentation.
- The web cancel text exists only for push engines that require a visible
  notification, and goes only where the ring was sent. Whether a device
  displayed the ring is not known here.
- A web cancel sent after the ring's deadline has `TTL: 0`. Not tested in a real
  browser. One that is offline then keeps the ring's banner until the client
  drops it by `data.deadline`.
- An SMS cannot be silent: it is held, and one that expires while held is not sent.
- With the inbox and `FEED_INCLUDE_UNDELIVERED` both off, a missed call in quiet
  hours is listed only once it is released. `CALL_TYPES` declares `inbox: True`,
  so with `NOTIFICATIONS_INBOX` on it is listed at once.
- A push suppressed because its reader was online is not asked about again later:
  releases run about once a minute, too coarse for a chat, and a replay skips the
  person's preferences.

## Live feed — the stream, and what to do without it

**A notification feed is the one surface where a stale read is the whole
failure.** The feed is served by `GET feed/`, and until 0.17.0 nothing told a
page that something had arrived: the notification went out over FCM, the row
was journalled, and the open tab learned about it on the next manual reload.

Since 0.17.0 this module emits on the fleet's realtime substrate:

| | |
|---|---|
| Stream | `notifications:user:<user_id>` — the recipient's own, ephemeral |
| Signals | `notification.new` and `notification.read`, both on the v1 envelope (`{v, type, stream, payload}`; no `seq` — this is not a journal) |
| `notification.new` payload | field-for-field `FeedItemResponse`: `id`, `notification_type`, `title`, `body`, `data`, `created_at`, `read_at` — so a client parses one type whether the item came off the socket or off a page of `GET feed/` |
| Socket | `ws/notifications/inbox`, no user segment (the stream key is derived from the authenticated scope), read-only |
| `notification.new` emitted when | a `push` channel delivery is journalled `sent` — i.e. exactly when a new row would appear at the top of `GET feed/` — from `transaction.on_commit`, so the row is durable before anybody is told |
| `notification.read` payload | `{ids: [...], all: bool, unread_count: int}` — the rows that just moved to read (empty when `all` is true: a frame is not the place for somebody's whole history) and the badge value that is now true |
| `notification.read` emitted when | `POST feed/read/` actually changed something. A repeat that marks nothing emits nothing — a no-op frame is how two open tabs start correcting each other in a loop |

The deep link a client needs lives in `data`, under the declared telemetry keys
(`listing_url`, `chat_url`, `notifications_chat_url`); everything else is
stripped by `telemetry.scrub_data` before the row is stored, so what arrives on
the socket is what the feed shows.

**Realtime is an extra here, and that is a decision, not an omission.**
`stapel-chat` makes `stapel-realtime` a base dependency because a chat that
polls is not a chat. This module's product is a delivered notification plus a
REST feed, and both are complete with no socket at all — so:

- **Emitting is free and unconditional.** `stapel_core.comm.signal()` is
  stdlib, already a dependency, and a silent no-op with no
  `STAPEL_COMM["SIGNAL_TRANSPORT"]`. A host that has never heard of WebSockets
  pays nothing and behaves exactly as before.
- **Serving costs the extra.** `pip install 'stapel-notifications[realtime]'`
  plus `stapel_realtime` in `INSTALLED_APPS`; the route is then discovered by
  `stapel_realtime.build_websocket_application()` from
  `stapel_notifications.routing.websocket_urlpatterns` (resolved lazily, so a
  host without the extra never loads an ASGI stack).
- **The half-configured middle is a boot warning.** App installed, no signal
  transport → the socket is up and permanently silent. `checks.W006`.

**Without the extra, poll — deliberately, and say so.** A client that has no
socket should refetch the newest page of `GET feed/` on an interval and on
window focus. **Recommended interval: 60s while the tab is visible, and not at
all while it is hidden** (`document.visibilityState`), with a refetch on focus
so the wait after a return is zero. The feed is anchor-paginated, so polling
costs one page, not a scan. 60s is chosen against the delivery this feed
mirrors: the push notification has already reached the device by another road,
so the socket-less feed is a catch-up view rather than the alerting path, and a
tighter loop buys latency nobody is waiting on while multiplying an
authenticated read by every open tab. Do not poll faster than 30s, and do not
poll a hidden tab — that is how a notification bell becomes the largest
consumer of a service's request budget.

## Read state — `read_at`, `unread_count`, `POST feed/read/`

Until 0.18.0 the feed could not be rendered honestly. `NotificationLog`
recorded what was *sent*, and nothing else: no client could tell an arrived
notification from one the person had already looked at, so every bell either
invented a local "seen" set (wrong the moment the account is open on a second
device) or showed a badge that never cleared.

Three pieces, and a client needs all three:

| | |
|---|---|
| `read_at` on the row | `datetime \| null`, null while unread — the state every row is born in. Only feed rows (`status="sent"`, `channel="push"`) are ever read; a failed delivery was never shown to anybody |
| `device_count` on the row | `int \| null`. Push only; NULL on every other channel and on rows written before 0.22.0. **`0` means the row is in the in-app feed and no handset was reached.** Push is the one channel whose `deliver` returns True with nothing sent — the feed IS this journal, so returning False would delete a web-only user's feed item to make a number honest. The number is honest here instead: `status` answers "is it in the feed", `device_count` answers "did it leave the building", and `device_count == 0` counts as a reachability gap for the `NOTIFICATION UNDELIVERABLE` escalation. Split delivery dashboards on it |
| `unread_count` on the page envelope | Unread rows in the WHOLE feed, not just the page — the badge value, answered by the same request that fills the list, so the number and the rows under it can never disagree |
| `POST feed/read/` | `{"ids": [...]}` (at most 500) **or** `{"all": true}` — exactly one. Answers `{"marked": n, "unread_count": n}` |

**`marked` is what changed, not what was asked for.** The write is
`filter(read_at__isnull=True).update(read_at=now)`, so re-sending the same ids
marks nothing and reports `marked: 0`, and an already-read row keeps its
original timestamp. That makes the endpoint safe to retry on a flaky
connection, which is the state a phone is usually in when somebody opens a
notification.

**Scoped to the caller, and not an oracle.** Only the caller's own rows are
matched; an id belonging to somebody else is indistinguishable from an id that
never existed — both are simply not matched, and the answer is `200` with
`marked: 0` rather than a `404` that would let a caller count up which
notification ids exist. The recovery for a stale id is the same either way:
re-read the feed.

**A request has to say which it means.** Neither target (`{}`, `{"ids": []}`,
`{"all": false}`) and both targets are the same 400,
`error.400.read_target_required`: a "mark all read" button that lost its flag
must not look like a feed that was already read. More than 500 ids is
core's `error.400.too_many_ids` with `requested` and `limit` — a bound on the
`IN (...)` this endpoint can be made to build; a client with more than that to clear means `all: true`, which is one
`UPDATE` whatever the size.

**Guests may call it.** Same stance as the feed itself: an anonymous session's
feed is empty, so the write matches nothing and answers
`{"marked": 0, "unread_count": 0}` — a bell rendered for every session marks
read without a special case.

## Undelivered pushes in the feed — `FEED_INCLUDE_UNDELIVERED` (0.36.0)

Off by default: the feed is the sent push rows, and every response is the
0.35 one key for key (`tests/test_feed_default_off_golden.py`, recorded on
0.35.2). On, the feed is every push a person was sent a notification for,
whatever the switches, quiet hours or devices said — muting a category
mutes the push, not the record. One definition (`feed.py`) feeds the page,
`unread_count`, `POST feed/read/` and the push badge. Each item gains
`delivery_state`:

| `delivery_state` | journal row | in `unread_count` |
|---|---|---|
| `delivered` | `sent`, a device was reached | yes |
| `no_device` | `sent` with `device_count=0` or `devices_denied`; `skipped` / `collapse_invalid` | yes |
| `muted` | `skipped` / `category_muted`, `preference_off` or `quiet_hours` | **no** |
| `held` | `deferred` / `quiet_hours` | yes |
| `summarized` | `skipped` / `digested` (a `summary` digest stood for it) | yes |

The table is `feed.UNDELIVERED_STATES`: a reason not in it is not in the
feed and has no state. Not in the feed: technical failures (`failed`, a held
push dropped 24 h past due), `rate_limited`, a held push whose release was a
duplicate, the digest push itself, and a type declaring
`"feed_when_undelivered": False` while it is muted or held (security-class
types and the digest never are).

**One item per notification per person, whatever the redelivery order.** Per
event AND type, as the delivery claim is (one event may notify several
types). No muted or held item for an event the push delivery claim shows
delivered, or that already has an item (a muted event redelivered at night
becomes the same item, held). A send of an event with a muted, held or
summarized item turns that item into the sent row in place — same `id`,
`created_at`, `read_at` (only the delivery's columns are written) — the
push's `data.notification_id` names it, and no second `notification.new`
frame is sent. The feed is ordered by when the notification happened, so an
item settled in place keeps its place; the send budget
(`destination_limits`) counts it at its send time (`sent_at_epoch`). A
redelivery of an event already summarized turns its item back to held, or
sends it, as 0.35's digest mode re-sends. Every release outcome settles a held item (sent: in place; duplicate,
spent budget, nothing routed: out of the feed; switched off since: `muted`;
failed: held until it succeeds or expires). Rows written while the switch
was off carry no feed copy and stay journal-only after it is turned on.

**Badge.** The push badge is the feed's `unread_count` once the push is
written. A held item already read in the app is still delivered at release
and not counted again.

**Socket.** The frame carries `delivery_state` exactly when the page does.
Muted and held items send no frame: they are not alerts; clients should not
alert on those states either. `GET capabilities/` reports `feed_undelivered`.

## Route axes — which blocks are mounted (0.34.0)

`include("stapel_notifications.urls")` mounts what the configuration
enables. A block whose axis is off does not exist: its routes answer 404 and
its operations are absent from the OpenAPI schema. Existing surfaces stay on,
new surfaces are off by default. The mechanism is core's
`stapel_core.django.surface.gated_urls`; `urls_v1.GATE_REGISTRY` (re-exported
by `urls`) describes the full surface whatever is mounted.

| Route | Block (factory) | Axis | Default |
|---|---|---|---|
| `devices/` (GET, POST), `devices/by-id/<int>/`, `devices/unregister/`, `devices/<str:token>/` | `push_devices` (`get_push_devices_urls`) | `NOTIFICATIONS_PUSH_DEVICES` | on |
| `feed/`, `feed/read/` | `feed` (`get_feed_urls`) | `NOTIFICATIONS_FEED` | on |
| `inbox/`, `inbox/unread-count/`, `inbox/read/` | `inbox` (`get_inbox_urls`) | `NOTIFICATIONS_INBOX` | off |
| `preferences/` (GET, PATCH) | `preferences` (`get_preferences_urls`) | `NOTIFICATIONS_PREFERENCES` | off |
| `notification-keys/` | `notification_keys` (`get_notification_keys_urls`) | — always on: staff/service registry read by the translation collector | on |
| `capabilities/` | `capabilities` (`get_capabilities_urls`) | — always on: the frontend asks which screens exist before it renders any | on |

A host assembling its own URLconf calls the factories; `enabled=True/False`
overrides the axis for the ROUTES only. A forced mount
(`get_inbox_urls(enabled=True)` with `NOTIFICATIONS_INBOX` off) serves the
routes but does **not** switch on inbox writes, the socket's inbox events or
the `capabilities/` key, and core warns `stapel_core.surface.W001` at boot.
To turn a block on, set its axis.

**Feed off.** With `NOTIFICATIONS_FEED` off the feed routes are gone and no
`notification.new` / `notification.read` event is emitted. Push journal rows
(`NotificationLog`) are still written: they are the delivery record
(idempotency, admin, GDPR export), and no remaining route reads them. With
the inbox on, the badge is still counted. The badge is 0 when nothing can be
marked read: with the feed AND the inbox off, `data.badge` is `"0"` and
`apns.badge` is 0 (both always present). The default surface (feed on) sends
the 0.31.1 payload unchanged.

**The socket.** `ws/notifications/inbox` (`routing.websocket_urlpatterns`)
carries both the feed's and the inbox's events. It is routed while
`NOTIFICATIONS_FEED` or `NOTIFICATIONS_INBOX` is on, and each event type is
emitted only while its own axis is on (`notification.*` with the feed,
`inbox.*` with the inbox). `W006` is silent while the socket is not routed.

**Off means off for the inbox.** With `NOTIFICATIONS_INBOX` off no
`InboxItem` row is written at intake (`categories.inbox_enabled` answers
False), a push carries no `data.inbox_id` (also on the replay of a push held
while the axis was on), the badge is the feed's count, and the quiet-hours
release forms no digest. Rows written earlier stay: GDPR export/erasure, the
`user.merged` carry-over and `prune_notification_inbox` still handle them.

**Preferences off removes the screen only.** Category switches and quiet
hours stored while the screen existed keep deciding delivery; the axis does
not change what is sent.

Boot checks: `stapel_notifications.W011` — `INBOX_URL` set, or a type is
inbox-enabled (a category, or `"inbox": True`), while `NOTIFICATIONS_INBOX` is
off. `stapel_notifications.W012` — `CATEGORIES` declares a non-mandatory
category while `NOTIFICATIONS_PREFERENCES` is off (recipients cannot switch
it).

### `GET capabilities/`

Public (`AllowAny`, no authentication classes), always mounted, at
`/notifications/api/v1/capabilities/`. The body is exactly

```json
{"push_devices": true, "feed": true, "inbox": false, "preferences": false,
 "feed_undelivered": false, "quiet_hours_release": "digest",
 "quiet_hours_choice": [], "push_cancel": true}
```

Every key is always present; `false` means the axis is off. The last four
are behaviour a client renders by, not routes:
`feed_undelivered` is `FEED_INCLUDE_UNDELIVERED` while the feed is mounted,
`quiet_hours_release` the effective `QUIET_HOURS_RELEASE`,
`quiet_hours_choice` the types whose quiet-hours mode the person may choose
(empty while preferences are not mounted), `push_cancel` whether the push
provider can take a sent notification back. Built by
`capabilities.NotificationCapabilitiesService`, which reads the same flag
tuples the URLconf mounts with (`urls_v1.PUSH_DEVICES_FLAGS`, `FEED_FLAGS`,
`INBOX_FLAGS`, `PREFERENCES_FLAGS`). The routes are fixed when the URLconf is
imported; the answer is read per request, so a settings change after import
(or a forced mount, above) is where the two can differ. Serializer seam: `NotificationCapabilitiesView.response_serializer_class`.

The published `docs/schema.json` is emitted with every axis on
(`_codegen_settings.FULL_SURFACE`): it names every operation a deployment may
turn on. The suite runs with the same surface (`SUITE_OPEN_DEFAULTS` overlays
the two closed axes in `conftest.py`); `tests/test_surface_by_config.py` reads
the shipped defaults.

## Categories, inbox and quiet hours (0.32.0)

Everything here is opt-in: with no `CATEGORIES` and no `category` on a type,
no inbox row is written, no switch is consulted and the push payload is
byte-identical to 0.31.

**Declaring.** `CATEGORIES = {"news": {"title_key": "...", "default_channels":
["push"]}, "account": {"title_key": "...", "mandatory": True}}` and
`TYPES = {"news.published": {"channels": ["push", "email"], "group": "system",
"category": "news", "priority": "normal", "max_priority": "important"}}`.
Type keys: `category`, `priority` (default `normal`), `max_priority` (the
ceiling a request may raise to; default = `priority`), `inbox` (default: true
when the type has a category), `quiet_hours` and `quiet_hours_choice` (below),
`destination_limits: [[count, seconds], ...]` (budget per recipient address).
The category is resolved from the type at request time, so moving a type
between categories needs no data migration.

**Request metadata** rides in reserved `variables` keys, because core's
`notification.requested` payload is closed: `priority`, `scope_key`,
`object_type`, `object_id`; the deep link is `push_url` or the type's `link`;
the type and the bus `event_id` are the inbox idempotency key — the same identity as the
delivery claim, so a redelivered event lands on its row and a request the
intake's `dedup_key` window lets through is a new row (`dedup_key` is the key
only for a call without an event id). Security-class types (`auth` group or
`"security": True`) never write an inbox row, whatever their category.

**The decision, per channel:**

| Step | Outcome when it stops the channel | Inbox |
|---|---|---|
| inbox row (inbox-enabled type, known user) | — (written first, once per key) | written |
| group preference (`UserNotificationSettings`; not asked for a mandatory category) | `skipped` / `preference_off` | kept |
| category switch: scope row → general row → `default_channels`; mandatory always on; `critical` overrides a mute only with `critical_overrides_mute` | `skipped` / `category_muted` | kept |
| quiet hours (`QUIET_HOURS_CHANNELS`; never auth/security types; `critical` bypasses unless `CRITICAL_BYPASSES_QUIET_HOURS=False`) | `deferred` / `quiet_hours`, or `skipped` / `quiet_hours` for mode `drop` | kept |
| `destination_limits` | `skipped` / `rate_limited` | kept |
| delivery claim | `skipped` / `duplicate` | kept |
| no address | `skipped` / `no_address` | kept |
| provider raises `ImproperlyConfigured` / anything else | `failed` / `provider_unconfigured` / `provider_failed` | kept |

`process_notification` returns a `DispatchResult` (`outcomes.py`): per-channel
`ChannelOutcome(status, reason)`, `inbox_item_id`, `inbox_created`,
`priority`, `category`. The reason is also stored on `NotificationLog.reason`.

**Quiet hours.** `QuietHours` holds one window per person (`start`, `end`,
`timezone`); `start > end` crosses midnight, `start == end` is empty. The zone
is `TIMEZONE_RESOLVER(user_id)` first, then the saved zone, the zone of the
person's most recently seen device that reported one (`POST devices/`
`timezone`), `QUIET_HOURS_DEFAULT_TIMEZONE`, `settings.TIME_ZONE`, UTC; window ends are
computed in local wall time and normalised through UTC, so DST nights are an
hour shorter or longer, not wrong. A held delivery is a `DeferredDelivery`
(unique per person, channel and request key), released by
`manage.py release_deferred_notifications` (run it every minute):
compare-and-set claim, still-in-window rows rescheduled, the recipient's
switches asked again (switched off while held → dropped, `muted`), several
pushes of inbox items → one digest (a held push of a type without an inbox
row is released as itself), a failure kept claimed and retried once the claim
is `DELIVERY_CLAIM_TTL` old, until 24 h past due and then dropped (the inbox
already has it).

**`QUIET_HOURS_RELEASE = "summary"` (0.36.0).** When a window ends with more
than one push held for a person, ONE `notifications.digest` goes out for all
of them, inbox or not ("New notifications: N", `data.url` = `INBOX_URL` when
set; the copy is the type's `push_title`/`push_body`, overridable in `TEXT`,
shipped in English and Russian); each held push is journalled `skipped` /
`digested`, feed switch on or off. A lone held push goes out as itself, and
so does a type declaring `"summarize": False` (not counted; never summarised:
security-class types and the digest). With `FEED_INCLUDE_UNDELIVERED` on the
summary's badge is the feed count and its `data.notification_id` (its own
journal row, no feed item) read with `POST feed/read/` marks read the
unread `summarized` items it covered (`digest_event_id`), not an earlier
window's. `sent_at_epoch` and `digest_event_id` are internal journal keys
(`telemetry.INTERNAL_KEYS`): only the library writes them, a caller variable
of either name is dropped, and the feed item's `data` and the socket frame
leave them out. The digest type not routed to push releases the held
pushes one by one, as `"each"` (`W016`); any other missing push outcome is
retried. Exactly once: the digest's
event id is `quiet-digest:<user>:<release_at>`, claimed in the
delivery-claim table, so a re-run, a releaser that died after sending, or two
releasers holding different rows of one window send it once; a releaser
that finds the window's digest delivered marks its rows covered, one that
finds it in flight hands its rows back for the next run. Critical pushes are
never held, so never summarised. Other channels are released one by one.

**Quiet hours per type — `"quiet_hours"`.** What the window does to a type's
delivery on a `QUIET_HOURS_CHANNELS` channel. Security-class types are never
affected; a `critical` request is not while `CRITICAL_BYPASSES_QUIET_HOURS`
holds.

| Value | In the window |
|---|---|
| `"hold"`, `True`, no key | Held, sent when the window ends |
| `"deliver"`, `False` | Sent as if there were no window |
| `"silent"` | Sent now, without sound or vibration |
| `"drop"` | Not sent: `skipped`/`quiet_hours`; the inbox or the feed (`delivery_state: muted`) keeps it |

Any other non-empty string refuses startup (`checks.E015`). The code that treats
one as `hold` is only a defence, for a process that did not run the checks; it is
not a supported spelling. `None` is the same as no key. A value that is no word at
all (`0`, `""`) is held, as it always was, and named by `checks.W018`.

- A held push whose `expires` deadline falls before its release would never be
  sent, so it goes out `silent` instead.
- `drop` on a type that neither the inbox nor the feed would list is delivered
  `silent` (`checks.W017`): nothing disappears without a trace.
- Only push can be silent. On SMS `silent` holds, and an SMS that expires while
  held is not sent.
- `"quiet_hours_choice": True` lets the person choose: `notify` (deliver),
  `silent` or `off` (drop), stored in `QuietHours.modes` and set through `PATCH
  preferences/` `quiet_hours_modes`. It wins over the declared mode, inside the
  window only. `off` is honoured even where nothing keeps a record: the person
  asked for it. A stored value that is none of the three is no choice. `GET
  preferences/` lists `quiet_hours_modes` only when a type offers the choice.

`data.silent = "1"` is the fact on the wire, and what a custom push provider
reads. The built-in ones send: APNs without `sound`, `interruption-level:
passive`; web `silent: true`, no `renotify`; Android channel `<group>_silent`.
**The app must create that channel** (importance LOW, no sound, no vibration):
for an unknown channel FCM falls back to the app's default one, which may sound.
A silent push sends no `notification.new` frame, like a held one.

`quiet_hours.mode_of` reads the key and `quiet_hours.decide` is the one decision
(type, person, window, deadline); the release asks it again when the window was
moved over a held push. `"summary"` only ever reads rows that were held.
An unknown `QUIET_HOURS_RELEASE` is
released one by one, as in 0.35 (`W008`); `W015` names a `"summary"` with
no centre to list its items.

**Inbox.** `InboxItem` (title/body scrubbed like the journal) with unread
counts per category, `mark_read` by ids or all (narrowed by category/scope),
`prune_notification_inbox` for retention (deletes in batches of 1000). Signals on
`notifications:user:<id>`: `inbox.new` (the item) and `inbox.read`
(`{ids|all, unread_count}`). Push messages of inbox types carry `inbox_id`,
`category` and `priority` in `data`, and the badge is the inbox unread count.
Priority reaches the platforms: `important`/`critical` → Android
`priority: high`; `critical` → APNs `interruption-level: time-sensitive`.

**Merge, export, erasure.** `user.merged` re-parents inbox and held rows
(survivor wins on a duplicate key) and keeps the survivor's switches and
window, filling in quiet-hours modes the survivor never chose; GDPR export carries `inbox`, `category_preferences`, `quiet_hours`,
`deferred`; erasure deletes all four.

## The code facade — SMS and flash call (0.33.0)

`code_delivery.py`, exposed as comm Functions by `functions.py`. A caller
(usually auth) that needs to know whether a one-time code left, which code,
and who will check it calls:

| Function | Payload | Answer |
|---|---|---|
| `notifications.deliver_code` | `channel` (`sms` \| `flash_call`), `phone` (E.164), `code` (null in the provider modes), `code_length`, `ttl_seconds`, `language`, `idempotency_key` | `{status, mode, code, code_length, provider_ref, reason}` |
| `notifications.check_code` | `channel`, `provider_ref`, `code` | `{result: ok \| mismatch \| expired \| unavailable}` |
| `notifications.report_code_outcome` | `channel`, `provider_ref`, `verified` | `null`, best effort |

`status`: `accepted`, `rejected` (confirmed refusal), `unavailable` (this
deployment cannot deliver on the channel), `unknown` (it may have left: a
timeout, or the first call under the key still running). `reason`:
`invalid_number`, `insufficient_funds`, `provider_error`, `timeout`,
`unconfigured`, `rate_limited`, `code_length_mismatch`, `in_progress`,
`idempotency_conflict`, `checkpoint_unreadable`; a provider's own reason outside this list arrives as
`provider_error`, and `code_length` is the length of the returned code
whenever one is returned. A payload that breaks the schema (non-E.164 number,
non-digit code, …) is refused with `CodePayloadError` even when comm schema
validation is off.
`check_code` answers `unavailable` for any infrastructure failure: it is never
a verdict on the code, and a caller must not count it as a wrong guess.

**Three modes**, declared by the provider:

| Mode | Code chosen by | Checked by | `deliver_code` returns |
|---|---|---|---|
| `caller` | the caller (`code` in the payload) | the caller | no code |
| `provider_code` | the provider | the caller | `code` — a string, leading zeros kept |
| `provider_verify` | the provider | the provider, via `check_code` | `provider_ref` only |

Attempt counting, blocks and single use stay with the caller in every mode.

**SMS is the existing pipeline, unchanged.** `channel=sms` runs
`process_notification("otp_code", …, only_channels=["sms"],
event_id=idempotency_key)`: the same text, the same `SMS_PROVIDER` class, the
same `send(phone, body)`, the same journal row and delivery claim. The only
difference is that the outcome is read back. An `SMS_PROVIDER` class that
knows why it failed may raise `code_delivery.CodeDeliveryError(status,
reason)`; anything else it raises is `rejected/provider_error`, a timeout is
`unknown/timeout`. An `otp_code` sent over the bus never touches the facade.
The text's `expiry_minutes` is `ttl_seconds` rounded up to whole minutes and
never zero — `ttl // 60` for whole minutes, which is what the bus path sends.

**Flash call** resolves `FLASH_CALL_PROVIDER`: `mock` (caller mode, logs a
masked number), `unconfigured` (the default: `unavailable/unconfigured`) or a
dotted path to a `CodeProvider`. Real adapters ship as their own packages.
Each call writes one `NotificationLog` row (`channel="flash_call"`,
`data={notification_type, event_id, mode, provider_ref}`, never the code).
`mode` and `provider_ref` are library facts, passed as
`NotificationLog(library_facts=...)` and merged after the journal's filter;
the same keys arriving in `data` (a caller's variables, a host-written row)
are filtered like any other key — dropped unless declared in `TELEMETRY`, and
sieved for credential shapes when declared. Library facts are kept only on
`flash_call` rows. A row read back keeps them from the row as stored: the
loaded `channel` and `data`, or one query when `data` (or `channel`) was
deferred, a cost paid only on flash-call rows. A loop that re-saves many
such rows should load `channel` and `data` with them. `refresh_from_db()`
forgets the snapshot, so a re-save after an erasure cannot bring back what
the erasure removed.
`flash_call` joins the channel registry, and with it the preference
vocabulary, only once a provider is set; until then a deployment has exactly
the four channels it had. `checks.E003` refuses a provider that does not
resolve, `checks.E012` one the facade cannot drive (no known `mode`, no
`deliver`, `provider_verify` without `check`).

**Idempotency.** The answer is checkpointed in the Django cache under
`(channel, idempotency_key)` for the code's own lifetime (`ttl_seconds`),
bound to the channel, number, code and length it was first used with (an
HMAC under `SECRET_KEY`, so the binding does not reveal the code):

- the same request again — a retry after a lost reply — gets the first answer
  and calls nobody;
- the same key with another number or code is `rejected/idempotency_conflict`
  and calls nobody;
- a retry while the first call is still running is `unknown/in_progress`;
- an exception between taking the key and storing the answer releases the
  key, so the retry is heard;
- a worker killed outright (no `finally` runs: SIGKILL, OOM) leaves the key
  `unknown/in_progress` until `ttl_seconds` runs out. That is the honest
  answer — the provider may have acted — and the caller's way on is a new
  attempt with a new key once the user asks again.

**Secret rotation.** The checkpoint records which secret wrote it. It is
read with `SECRET_KEY` or any `SECRET_KEY_FALLBACKS` entry, so a rotation
that keeps the old key as a fallback changes nothing. Written under a secret
that is neither, it cannot be compared or opened: the retry is
`unknown/checkpoint_unreadable` — never a refusal that claims nothing was
sent, and nobody is called.

For SMS the delivery claim also holds when the cache loses the checkpoint: a
claim confirmed as delivered answers `accepted`, a claim still in flight
`unknown/in_progress`, and the key already claimed for another number
`rejected/idempotency_conflict`. One gap remains after a cache loss: the claim
does not record the code, so a retry with the same key and number but a
different code is answered `accepted` for the code that was sent first.
Callers must reuse a key only with the code they stored for it.

**Flash call has no durable fallback.** Its idempotency lives only in the
cache checkpoint. If the cache loses the key (eviction, flush, restart of a
non-persistent cache) before the code expires, a retry under that key calls
the provider again — a second call, and in the provider modes a second code.
Run the facade on a shared, persistent cache, sized so these entries are not
evicted before their TTL.

**Exposure of a provider's code.** In `provider_code` mode the checkpoint
keeps the code for its lifetime so a retrying caller can be given it again.
It is stored sealed — AES-GCM with a fresh nonce, key derived from the secret
and the checkpoint key, the checkpoint key as associated data (a blob copied
to another key does not open) — and opened only to answer that retry. Reading
the cache alone does not reveal it; anyone holding both the cache contents and
the secret can open it while it lives. The caller's own store, by contrast,
keeps only a hash. A seal that cannot be opened answers
`unknown/checkpoint_unreadable`, never a code.

**Timeouts.** `CODE_DELIVERY_TIMEOUT` (10 s) bounds a flash-call provider: it
is handed to the provider with every `deliver`/`check`. The SMS channel keeps
its classes' own timeouts unchanged (`gatewayapi` 15 s; `twilio` sets none
and is bounded only by the caller), because changing them would change the
0.32 request. A caller over a wire therefore needs a function timeout of at
least `max(CODE_DELIVERY_TIMEOUT, 15) + 5` — the comm default of 5 s is not
enough:

```python
STAPEL_COMM = {"FUNCTION_TIMEOUTS": {"notifications.": 20}}  # code_delivery.recommended_function_timeouts()
```

> **Requirement for integrators (auth and any other caller).** The process
> that CALLS `notifications.deliver_code` / `check_code` over a wire must set
> `STAPEL_COMM["FUNCTION_TIMEOUTS"]` to at least
> `recommended_function_timeouts()` — `{"notifications.": 20}` with the
> defaults, more if this service raises `CODE_DELIVERY_TIMEOUT`. The setting
> belongs to the caller, not to this service: notifications cannot set it,
> and in a split deployment the caller does not run this package's checks.
> A caller that still times out must treat the attempt as `unknown` (the code
> may have left), never resend under a new key as if nothing was sent.

`checks.W009` covers the cases it can see: a process with this package
installed that routes `deliver_code`, `check_code` or `report_code_outcome`
to a remote URL over HTTP with a shorter timeout. The serving side is never warned; over `nats` or a custom
transport caller and callee look alike and nothing is checked.
`CODE_DELIVERY_TIMEOUT` that is not a positive number falls back to 10 s
(`checks.W010`).

**Secrets** come from the environment only: an adapter reads its credential
with `code_delivery.secret_from_env(NAME)`, which raises
`ImproperlyConfigured` (`unavailable/unconfigured`) when it is missing. Logs
carry a masked number and never a code.

**Testing.** `code_delivery_testing` ships one scripted provider per mode
(`CallerTestProvider`, `ProviderCodeTestProvider`,
`ProviderVerifyTestProvider`) and `FailingTestProvider`; point
`FLASH_CALL_PROVIDER` at one and call `reset_test_providers()` between tests.

## Admin categories (`stapel_core.access`, admin-suite AS-5)

Six models, reviewed against the doc's business/ops/secret cut:

- `UserNotificationSettings`, `UserContact` — business (undecorated, implicit
  `@access.standard`). Per-user preference/contact projections a support
  operator legitimately looks up, same shape as the doc's own `Profile`
  example — even though both are event-synced (§7), the sync mechanism is not
  what the category tracks, staff-facing relevance is.
- `TranslationCache` — `@access.ops`. Every row is written only by
  `translations.resolve_and_cache` (initial `sync_translations` command, the
  `translations.changed` subscriber, or the lazy resolve-on-miss path in
  `services._resolve_translations`); no code path or staff workflow ever
  hand-authors or edits a cache row through the admin — a pure sync cache,
  the same "dedup/TTL-shaped machinery" family as the doc's own examples even
  without a literal TTL field.
- `NotificationLog` — `@access.ops`. A passive delivery/audit journal:
  `services.process_notification` is the only writer (`sent`/`failed`/
  `skipped` rows per channel attempt), plus a GDPR-erasure `update()` in
  `gdpr.py`. Matches the doc's own worked example verbatim. Its payload
  columns filter themselves in `save()` (§2b) — the admin renders this table.
- `NotificationDelivery` — `@access.ops`. The delivery-claim ledger (§2c);
  answers "why was this redelivery suppressed", written only by
  `delivery.claim`/`confirm`/`release`.
- `DevicePushToken` — `@access.secret`. Carries a bearer FCM push-token
  string (`token`, unique) that authorizes sending to a device; deactivated
  automatically on delivery failure (`channels/push.py`), never staff-edited.
  Matches the doc's own worked example verbatim. The `token` field name
  already matches `StapelModelAdmin`'s auto-detect substring list — no
  `secret_fields` pin needed.

`admin.py`'s `TranslationCacheAdmin`, `NotificationLogAdmin`, and
`DevicePushTokenAdmin` now subclass
`stapel_core.django.admin.base.StapelModelAdmin` (was plain
`admin.ModelAdmin`) so the category is enforced/rendered (read-only fields,
masked `token`, HIGH/superuser view gating). `UserNotificationSettingsAdmin`
and `UserContactAdmin` are unchanged.

Attribute-only change: no migrations (`makemigrations notifications --check
--dry-run` reports no changes).

0.32.0 adds: `CategoryPreference`, `QuietHours` — business (per-user choices,
plain admin); `InboxItem` — `@access.ops` (written only on dispatch,
read-only, `title`/`body`/`url`/`data` hidden on the detail page);
`DeferredDelivery` — `@access.secret` and not registered (raw request
variables, like `ParkedDispatch`).

## Anti-patterns (never fork for these)

| Don't | Do instead |
|---|---|
| Fork to add or re-route a notification type | `STAPEL_NOTIFICATIONS["TYPES"]` entry (§2); verify with `manage.py check_notifications` |
| Fork or edit site-packages to rebrand emails | `LOGO_URL` + `BRAND_*` + `COMPANY_*` settings; per-type `EMAIL_TEMPLATES`; `eject_notification_templates` for structural edits (§4) |
| Fork to add an email/SMS/push/Telegram provider (SendGrid, Postmark, a Bot API client, …) | Provider class in your project + dotted path in `*_PROVIDER` (§3) |
| One-off email for an unregistered type by hacking templates | `request_notification(..., content_html=/content_text=)` after opening `RAW_CONTENT` (§2a) — off by default |
| Read your own variables back out of `NotificationLog.data` | Declare them: `"telemetry"` in the routing entry or `TELEMETRY` in settings (§2b) |
| Import `stapel_translate` (or any stapel module) from here, or vice versa | Comm surface only: `translate.resolve` Function + `translations.changed` event (§5) |
| Mirror another module's fact into a local table and read the copy | Ask the owner by name over comm at the moment you need it (`profiles.language` is the worked example: the mirror it replaced was empty for every user, silently) |
| Write to `UserContact` / `UserNotificationSettings` directly from app code | They are event-synced projections — emit the auth/profile events; direct writes are overwritten by the next sync |
| Call `process_notification` from another service/module | `request_notification` (re-exported here, defined in `stapel_core`) → bus → this module's consumer |
| Hardcode user-facing strings in an overridden template | Keep `notification.<type>.*` translation keys so i18n keeps working (§5) |
| Rewrite a view to change its response shape | Serializer seam: subclass + `response_serializer_class` (§8) |

## App-layer override vs upstream contribution — rule of thumb

**App-layer** (host project, zero fork): anything expressible as a
`STAPEL_NOTIFICATIONS` key — new/overridden types, template remaps, branding,
provider dotted paths, languages; project-level template files; view/serializer
subclasses on your own URLs; new event subscribers in your own app.

**Upstream contribution** (PR to this package): a new **channel** (the
`email|sms|push|telegram` set and `_dispatch` are closed — a provider is
app-layer, a channel is not); new preference groups or `UserNotificationSettings` fields;
new built-in types/templates useful to every host; changes to
`process_notification` orchestration (idempotency, language resolution,
`_should_send`); new consumed/emitted events or comm Functions; model/schema
changes.

Heuristic: if the change needs an edit to any file in this package, it is
upstream; if it fits in your `settings.py`, your templates directory, or your
own app's modules, it is app-layer. When an override feels impossible without
copying package code, that gap is itself an upstream contribution (a missing
extension point), not a reason to fork.
