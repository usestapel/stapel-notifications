# CONFIG.MD — stapel-notifications

Config registry for **stapel-notifications** (`static-scaffold-and-config.md`
§2). One row per configuration key the module reads, its **source** (`env` =
the process environment / the `STAPEL_NOTIFICATIONS` settings dict; `vault` = a
secret that belongs in the `stapel_core.secrets` provider seam), what it is
for, whether it is required, and its default. The **Type** column is this
module's addition to the canonical five: half these keys are registries and
merge-maps rather than scalars, and "what shape does it take" is the first
question anyone setting one asks.

Every key is read through `notifications_settings`
(`stapel_notifications.conf.NotificationsAppSettings`, namespace
`STAPEL_NOTIFICATIONS`). Resolution order per key:
`settings.STAPEL_NOTIFICATIONS` dict → a flat Django setting of the same name →
environment variable → the default below.

**Exception — the four `*_PROVIDER` keys are never read from the
environment.** They are declared `import_strings`, which stapel-core (≥0.24.0)
treats as implicitly `no_env`: such a key names the class this process imports
and runs to put a passcode, a magic link or an account-closure notice on the
wire, so anything able to set an env var in the pod (a leaked value, a sibling
container's config, a stray `export` in an entrypoint) must not be able to
choose it. For those four, resolution stops at `settings.STAPEL_NOTIFICATIONS`
→ flat Django setting → default; a same-named environment variable is ignored
and reported by `manage.py check` as `stapel_core.conf.W001`. A deployment that
genuinely must select a provider per environment adds that key to
`env_overridable=` in `conf.py` — deliberately not preconfigured, because
forgetting a flag must leave the process closed, never open. They keep source
`env` in the table below because that is the column's registry-wide meaning
(the settings dict); the closure is stated per row.

**Closed by default.** `EMAIL_PROVIDER`, `SMS_PROVIDER` and `TELEGRAM_PROVIDER`
ship as `unconfigured` — a provider that *raises* on every send — rather than
as `mock`, which returns and is therefore counted as a delivery: a zero-config
deployment used to journal `status="sent"` for every OTP it had only logged.
`RAW_CONTENT` ships `off`, `TELEMETRY` is deny-by-default, and nothing in the
built-in catalog routes to `telegram`. Log-only delivery is still one explicit
setting away (`"mock"`), and `checks.W005` warns when a non-delivering provider
is in force with `DEBUG=False` on a channel the effective registry routes to.

## stapel-notifications

### Channel providers — the implementation seam (never env-selected)

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| EMAIL_PROVIDER | str | env | axis: which class sends email — `resend` \| `smtp` \| `mailgun` \| `mock` \| `unconfigured`, or a dotted path to a class with `.send(recipient, subject, html_body, headers)`. Env-closed (see above). | no | unconfigured |
| SMS_PROVIDER | str | env | axis: `gatewayapi` \| `twilio` \| `mock` \| `unconfigured`, or a dotted path to a class with `.send(phone, body)`. Env-closed. | no | unconfigured |
| PUSH_PROVIDER | str | env | axis: `fcm` \| `mock` \| `unconfigured`, or a dotted path to a class with `.send(user_id, title, body, data) -> int`. Env-closed. Keeps `fcm`: it already refuses loudly without credentials. | no | fcm |
| TELEGRAM_PROVIDER | str | env | axis: `mock` \| `unconfigured`, or a dotted path to a class with `.send(chat_id, text)`. No delivering built-in ships — a bot token is the deployment's own sending identity, so the client is app-layer. Env-closed. | no | unconfigured |
| FLASH_CALL_PROVIDER | str | env | axis: `mock` \| `unconfigured`, or a dotted path to a `code_delivery.CodeProvider` (mode `caller` \| `provider_code` \| `provider_verify`). Drives `channel=flash_call` of `notifications.deliver_code`; the `flash_call` channel exists only once this is set. Env-closed. | no | unconfigured |
| CODE_DELIVERY_TIMEOUT | int | settings | seconds a flash-call provider may spend on the wire per `deliver_code` / `check_code`, handed to the provider with each request. Does not apply to `channel=sms`, which keeps the SMS classes' own timeouts (`gatewayapi` 15 s). Callers over a wire need `STAPEL_COMM["FUNCTION_TIMEOUTS"]["notifications."]` at least (>=) `max(this, 15) + 5` (20 by default) — set on the CALLER; `checks.W009` warns only where this package runs as an HTTP caller. Not a positive number → 10 (`checks.W010`). | no | 10 |

### Provider credentials

Read lazily at send time, never frozen at import. Telegram has no credential
key here on purpose: the token lives in the host's own provider class, which is
the only thing that ever touches it.

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| RESEND_API_KEY | str | vault | Resend API key; the send raises without it when `EMAIL_PROVIDER=resend`. | no | (empty) |
| MAILGUN_API_KEY | str | vault | Mailgun API key; required when `EMAIL_PROVIDER=mailgun`. | no | (empty) |
| MAILGUN_DOMAIN | str | env | Mailgun sending domain; required alongside the key when `EMAIL_PROVIDER=mailgun`. | no | (empty) |
| GATEWAYAPI_TOKEN | str | vault | GatewayAPI token; required when `SMS_PROVIDER=gatewayapi`. | no | (empty) |
| GATEWAYAPI_SENDER | str | env | sender name shown on GatewayAPI messages. | no | Stapel |
| TWILIO_ACCOUNT_SID | str | vault | Twilio account SID — the username half of the Twilio credential pair; rotate it with the token, not separately. | no | (empty) |
| TWILIO_AUTH_TOKEN | str | vault | Twilio auth token; with the SID, required when `SMS_PROVIDER=twilio`. | no | (empty) |
| TWILIO_PHONE_NUMBER | str | env | the `from` number Twilio sends with. | no | (empty) |
| GOOGLE_APPLICATION_CREDENTIALS | str | env | filesystem path to the FCM service-account JSON — the path is config, the file it names is the secret. Unset disables push with a logged warning. | no | (empty) |

### Push devices and web push (0.35.0)

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| DEVICE_STALE_DAYS | int | env | `manage.py prune_push_devices --commit` deletes device rows not registered for this many days (every app start re-registers). 0 keeps them; not a non-negative int → `checks.W013`. Schedule it with `stapel_notifications.beat.get_push_devices_beat_schedule()` (`checks.W014` in a beat process without it) or from cron. | no | 60 |
| PUSH_SENDER_MISMATCH_LIMIT | int | env | a device whose token the provider refuses with a sender-id mismatch in a send where nothing succeeded is deactivated after this many such sends in a row (a delivery resets the count), provided the first was at least `PUSH_SENDER_MISMATCH_MIN_HOURS` ago and some push reached a device within that window. 0: never deactivate on a mismatch-only send. | no | 5 |
| PUSH_SENDER_MISMATCH_MIN_HOURS | int | env | hours the run of mismatches must span before a device is deactivated; with the delivery condition it keeps a wrong fleet-wide credential from deactivating anyone. | no | 24 |
| PUSH_WEB_BASE_URL | str | env | https origin of the web app: a relative `data.url` is joined to it for the click target of a web push (`webpush.fcm_options.link`), and an absolute `data.url` becomes the link only with this origin (or one in `PUSH_WEB_LINK_ORIGINS`). Empty: no link is sent and the service worker routes `data.url` (the choice when several web apps share one Firebase project). Not https → `checks.W013`. | no | "" |
| PUSH_WEB_LINK_ORIGINS | list[str] | settings | further https origins an absolute `data.url` may open from a web push. Non-https entries never match (`checks.W013`). | no | [] |
| PUSH_WEB_ICON | str | env | web push notification icon URL (`webpush.notification.icon`); empty: not sent. | no | "" |
| PUSH_WEB_BADGE | str | env | web push monochrome badge URL (`webpush.notification.badge`); empty: not sent. | no | "" |
| PUSH_WEB_TTL | int | env | seconds the push service keeps an undelivered web push (`TTL` header); 0: not sent, the provider default applies. Not a non-negative int → `checks.W013`. | no | 0 |

### Notification registry and policy

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| TYPES | dict | env | notification-type registry merged **over** `routing.NOTIFICATION_ROUTING`: `{"<type>": {"channels": [...], "group": "auth\|messages\|system", "template": ...}}`. An entry REPLACES a built-in wholesale — it does not merge, which is what `checks.E002` guards. `channels` is a list in every entry, `[]` for a type sent nowhere (`checks.E016`). | no | {} |
| CHANNELS | dict | env | delivery-channel registry merged **over** the four built-ins (email/push/sms/telegram), last-wins per name: `{"<channel>": Channel \| "dotted.path" \| deliver_callable \| None}`. This is WHICH CHANNELS EXIST, as distinct from `*_PROVIDER` (which backend a channel sends through). A registered channel keeps the preference gate, the delivery claim and the journal, and gains a recipient switch in `UserNotificationSettings.channel_preferences`. An entry that does not resolve is `checks.E005`. | no | {} |
| EMAIL_TEMPLATES | dict | env | per-type email-template overrides merged over `routing.DEFAULT_EMAIL_TEMPLATES`; loses to a `"template"` key on the routing entry. | no | {} |
| TEXT | dict | env | per-key copy registry merged **over** `translation_keys.NOTIFICATION_KEYS`. A bare string replaces the English default and becomes the gettext msgid; a `{lang: str}` dict pins languages outright. The only copy source for a host-registered type. | no | {} |
| RAW_CONTENT | str | env | axis: may a caller supply the body of a branded letter — `off` \| `text` (body yes, markup reduced to text) \| `html` (trusted producers only; boot-warns `W004`, because caller markup inside this brand's layout is first-party phishing with valid SPF/DKIM). | no | off |
| TELEMETRY | dict | env | per-type allowlist of caller variables the delivery journal may store: `{"<type>": [...], "*": [...]}`. Deny-by-default, and a declared key is still dropped when its value is credential-shaped. | no | {} |
| DELIVERY_CLAIM_TTL | int | env | seconds after which a delivery claim whose process died may be taken over by a redelivery, so a crash between claim and send cannot silence a notification forever. | no | 900 |
| DEDUP_DEFAULT_TTL | int | env | seconds a `dedup_key` claim lasts when the request names no `dedup_ttl`: one delivery per (notification_type, dedup_key) per window, claimed in the default cache. | no | 86400 |

### Branding and template variables

Threaded into every email render by `services.process_notification` as the
`company_*` / `brand_*` / `logo_url` context variables, so a host rebrands
without touching a template.

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| COMPANY_NAME | str | env | template variable `company_name`; also the text wordmark when no logo is set. | no | Stapel |
| COMPANY_URL | str | env | template variable `company_url`; its host becomes `company_host` in the footer. | no | (empty) |
| COMPANY_ADDRESS | str | env | postal address for the legal footer (`company_address`). | no | (empty) |
| COMPANY_YEAR | str | env | copyright year (`company_year`); empty resolves to the current year at send time. | no | (empty) |
| FRONTEND_URL | str | env | base URL for the generated `unsubscribe_url` / `manage_notifications_url`. | no | (empty) |
| LOGO_URL | str | env | set → emails embed `<img src="LOGO_URL">`; empty → no image at all and the header renders the company name as text. This package ships no logo of its own. A `data:` URI does not work — mail clients block it. | no | (empty) |
| BRAND_PRIMARY | str | env | logo/accent colour (`brand_primary`). | no | #00AEEF |
| BRAND_PRIMARY_DARK | str | env | buttons and links (`brand_primary_dark`). | no | #2A90D9 |
| BRAND_BG | str | env | page background (`brand_bg`). | no | #F5F5F6 |
| BRAND_TEXT | str | env | headings and body copy (`brand_text`). | no | #1C1D20 |

### Delivery and i18n tuning

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| SMTP_TIMEOUT | int | env | connect/read timeout in seconds used by the SMTP provider when the host has not set Django's `EMAIL_TIMEOUT`; without one a slow mail server hangs the request until the proxy gives up. | no | 15 |
| LANGUAGES | list[str] | env | languages `manage.py sync_translations` prefetches; the lazy resolve-on-miss path covers anything not listed. | no | [en] |
| RETRY_ON_CONTACT | list[str] | env | notification types (prefix match) whose dispatch is PARKED when it finds no address for the recipient, so `manage.py notifications_reconcile_contacts --resend-skipped` can send it once the contact mirror catches up. A parked row holds the caller's raw template variables — the only thing a letter can be rendered from later — so the set is narrow, and `checks.E008` refuses a boot whose list matches a security-class type (a passcode has expired long before an address arrives). `[]` switches the mechanism off and "skipped" goes back to being final. | no | [recordings.ready, billing.payment_] |
| RETRY_ON_CONTACT_WINDOW_HOURS | int | env | how long a parked dispatch stays worth sending. Older rows are deleted unsent and counted. A receipt that arrives three days late is a receipt; three weeks late it is an artefact of an outage the recipient cannot place. | no | 72 |

### Categories, priorities, quiet hours, inbox (0.32.0)

All off until set: a host that sets none of these behaves as 0.31 did.

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| CATEGORIES | dict | settings | user-facing categories: `{key: {title_key, description_key?, default_channels?, mandatory?, critical_overrides_mute?}}`. A type joins one with `"category"` in `TYPES`; `checks.E009`–`E011` refuse an undeclared category, an unknown key or a bad priority. | no | {} |
| QUIET_HOURS_CHANNELS | list[str] | settings | channels quiet hours apply to; e-mail and telegram are not affected unless listed. What happens on them is the type's `"quiet_hours"`: `hold` (default), `deliver`, `silent`, `drop` (`checks.E015`, `W017`, `W018`; `MODULE.md`, "Quiet hours per type"). | no | [push, sms] |
| QUIET_HOURS_DEFAULT_TIMEZONE | str | env | zone for a window saved without one when no device of the person reported a zone (then `settings.TIME_ZONE`, then UTC). | no | "" |
| QUIET_HOURS_RELEASE | str | env | `digest` — several held pushes of inbox items to one person go out as one `notifications.digest` (the rest one by one); `summary` (0.36.0) — when a window ends with more than one push held, ONE `notifications.digest` for all of them, inbox or not, exactly once per person and window end, the held items marked `digested`; a lone held push goes out as itself; `each` — every held push replays. Any other value releases one by one (as 0.35 did); `checks.W008` names it, `checks.W015` names `summary` with neither `FEED_INCLUDE_UNDELIVERED` nor the inbox on. A type opts out of the summary with `"summarize": False`. | no | digest |
| QUIET_HOURS_RELEASE_SPREAD | int | env | seconds over which releases are spread, deterministically per person, so a window's end is not one burst. | no | 900 |
| CRITICAL_BYPASSES_QUIET_HOURS | bool | env | a `critical` delivery ignores quiet hours. | no | true |
| TIMEZONE_RESOLVER | callable \| dotted path | settings | `(user_id) -> IANA zone \| None`, asked before the zone saved with the window — for a host whose profile owns the zone. Never env. | no | None |
| INBOX_RETENTION_DAYS | int | env | `manage.py prune_notification_inbox` default; 0 keeps everything. | no | 0 |
| INBOX_URL | str | env | deep link a quiet-hours digest push opens: the app's notification centre (inbox or feed screen). Empty: the digest links nowhere. | no | "" |
| FEED_INCLUDE_UNDELIVERED | bool | env | (0.36.0) `GET feed/` also lists the pushes the person muted (category or group switch), held by quiet hours or that a `summary` digest stood for, each item with `delivery_state` (`delivered` \| `no_device` \| `muted` \| `held` \| `summarized`); muted items do not count in `unread_count` or the push badge; muted and held items send no socket frame. A type opts out with `"feed_when_undelivered": False`. Off: the 0.35 feed, key for key. | no | false |

### Route axes (0.34.0)

Which blocks of the HTTP surface are mounted; reported by `GET capabilities/`.
Booleans, never read from the environment (`"false"` would be truthy): set
them in `STAPEL_NOTIFICATIONS` or as flat Django settings.

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| NOTIFICATIONS_PUSH_DEVICES | bool | settings | mounts `devices/`, `devices/by-id/<id>/`, `devices/unregister/`, `devices/<token>/`. | no | true |
| NOTIFICATIONS_FEED | bool | settings | mounts `feed/`, `feed/read/`; off also emits no `notification.*` socket event (journal rows are still written). The socket is routed while this or `NOTIFICATIONS_INBOX` is on. | no | true |
| NOTIFICATIONS_INBOX | bool | settings | mounts `inbox/`, `inbox/unread-count/`, `inbox/read/`; off also writes no inbox row and puts no `inbox_id` in a push. `checks.W011` names an `INBOX_URL` or an inbox-enabled type while off. | no | false |
| NOTIFICATIONS_PREFERENCES | bool | settings | mounts `preferences/`; stored switches and quiet hours apply either way. `checks.W012` names a switchable category while off. | no | false |

### Bus consumer groups

Read with `os.getenv` inside the consumer commands rather than through the
namespace (each carries a deliberate `# noqa: CFG001`): a consumer group is a
property of the *process* — the same image runs three of them — and must be
settable before Django settings exist. Listed here because they are real
operational knobs, and a registry that omits them hides them from ops.

| Key | Type | Source | Purpose | Required | Default |
|-----|------|--------|---------|----------|---------|
| NOTIFICATIONS_CONSUMER_GROUP | str | env | consumer group for `consume_notifications` (the `notification.requested` dispatcher). | no | stapel.notifications.processor |
| NOTIFICATIONS_CONSUMER_GROUP_CONTACTS | str | env | consumer group for `consume_contacts` (the `UserContact` email/phone/telegram_chat_id projection). | no | stapel.notifications.contacts |
| NOTIFICATIONS_CONSUMER_GROUP_PROFILES | str | env | consumer group for `consume_profiles` (the `UserNotificationSettings` preference projection). | no | stapel.notifications.profiles |

## Not configuration — the per-recipient preference plane

`UserNotificationSettings` carries eight booleans, one per channel×group pair —
`{email,push,sms,telegram}_{messages,system}` — enforced by
`services._should_send`. They are **user data**, projected from profiles over
the bus (`consume_profiles`), not deployment settings: nothing in
`STAPEL_NOTIFICATIONS` sets or overrides them, and the `auth` group ignores
them entirely because security mail is mandatory.

The pair a channel×group needs must exist, or the type is undeliverable on that
channel: `checks.E004` refuses at boot a non-`auth` type routed to a channel
with no matching field. The channels that have one are `email`, `sms`, `push`,
`telegram`.

## Not configuration — the live feed's two host-level switches

The feed socket (`ws/notifications/inbox`) is not switched on from
`STAPEL_NOTIFICATIONS`. It has no key here because it is not this module's
setting to own: what turns it on is the host installing the optional extra and
configuring the core's delivery seam.

| What | Where | Effect when absent |
|-----|-------|--------------------|
| `pip install 'stapel-notifications[realtime]'` + `stapel_realtime` in `INSTALLED_APPS` | the host's dependencies | no socket route is contributed at all; the REST feed is unchanged |
| `STAPEL_COMM["SIGNAL_TRANSPORT"] = "channels"` (+ `CHANNEL_LAYERS`) | `stapel_core`'s namespace | `signal()` is a silent no-op — frames are built and dropped |

Half of that is the trap, so it is a boot verdict: with the app installed and
no transport configured, clients connect to a socket that is up and never
speaks, and `checks.W006` says so. Neither half installed is a supported
deployment, not a degraded one — see MODULE.md § "Live feed" for the polling
guidance that applies there.
