# Changelog

## [0.37.0] — 2026-12-23

### Added

- Per-type delivery keys, none declared by any built-in type (`MODULE.md`,
  "Call delivery"): `expires` (a notification past its deadline is not sent),
  `collapse` (a later push replaces the earlier banner), `push_data` (variables
  added to the push `data`), `cancels` and `supersedes` (take a notification
  back from the devices it was sent to).
- `call_types.CALL_TYPES`: a ready declaration of `call.incoming`,
  `call.missed` and `call.cancelled`, with copy in nine languages. Not built in.
- Group `calls`, with its own switch per channel (`push_calls`).
- Skip reasons `expired`, `expires_invalid`, `collapse_invalid`, `cancelled`,
  `push_data_too_large`, `not_shown`, `cancel_unsupported`; counter
  `notifications_expires_invalid_total`.
- `checks.E014`: a delivery key that cannot mean what it says.
- A push provider may have `cancel(user_id, data, devices)`.
- Quiet hours per type: `"quiet_hours"` also takes `"hold"`, `"deliver"`,
  `"silent"` (sent at once without sound) and `"drop"` (the inbox or feed only).
  `True`, `False` and no key mean what they meant.
- `"quiet_hours_choice": True` lets each person choose `notify`, `silent` or
  `off` for a type: `quiet_hours_modes` in `GET`/`PATCH preferences/`, stored in
  the new column `QuietHours.modes`. `call.incoming` is `silent` and offers it.
- `GET capabilities/`: `quiet_hours_choice` (the types offering the choice) and
  `push_cancel` (the push provider can take a notification back).
- `checks.E015`: a `quiet_hours` word or `quiet_hours_choice` value that means
  nothing. `checks.W017`: a `drop` nothing would list. `checks.W012` also names
  a choice while the preferences screen is off.
- `checks.E016`: a type whose `channels` is missing or no list.
- `checks.W018`: a `quiet_hours` value that is no word (`0`, `""`); still held.
- Error `error.400.invalid_quiet_hours_mode`.
- `{sender_label}` and `{message_label}` in a type's text: a name or "Someone";
  the preview, "Photo", "Photos: 3" or "New message". Used by the call copy.

### Changed

- A held push whose `expires` deadline falls before the end of the window is
  delivered silently at once, not held until it is worthless.
- One that expires while held, because the release ran late, is settled as
  `expired` first: no digest or summary counts it.

### Fixed

- `"quiet_hours"` in a type was compared with the literal `False` only, so every
  string read as "hold", `"deliver"` and `"False"` included. The four mode words
  now mean what they say, and any other non-empty string refuses startup
  (`checks.E015`).
- A type with no `channels`, or `None`, raised at send time, and the bus event
  was retried into the dead-letter queue; a string was read letter by letter.
  Such a type is now sent nowhere and logged, and startup refuses it
  (`checks.E016`).
- With `FEED_INCLUDE_UNDELIVERED` on, a push stopped as `collapse_invalid` is a
  feed item (`delivery_state` `no_device`, counted in the badge). The person's
  own switch or a quiet-hours `drop` is now reported ahead of the tag, and
  ahead of `push_data_too_large`.
- Repeats of a tag-stopped request under one `dedup_key` add one feed item.
- A redelivered superseding push (`call.missed`) no longer cancels the banner
  it put up.

### Upgrade

A type that declares none of the new keys is delivered as before.

- A `TYPES` entry without a `channels` list. Before: passed startup; now:
  `checks.E016` refuses it. Declare `"channels": []` for one sent nowhere.
- `channels` as a dict. Before: its keys were used; now: `checks.E016` refuses
  it. A list, tuple or set is accepted.
- One migration, `0018`: adds the column `QuietHours.modes` with a database
  default. Migrate before the new code starts. No row is rewritten; 0.36
  processes keep running beside it.
- Replace every worker and releaser before any type declares `expires`. A
  0.36.1 releaser fails on a held row of such a type (`TypeError`,
  `requested_at`) and keeps it claimed for `DELIVERY_CLAIM_TTL` (900 s).
- A request stopped as `collapse_invalid` now keeps its `dedup_key` claim: a
  corrected request with the same key inside the dedup window is not sent.
- `GET capabilities/`. Before: six keys; now: eight, on every host.
- `"quiet_hours"` set to a string that is no mode. Before: held; now: startup
  refuses it. `None` is the same as no key; `0`, `""` and other non-strings are
  held as before, now with a warning (`W018`).
- A custom push provider. Before: never asked to take a push back; now: it needs
  `cancel(user_id, data, devices)` and per-device outcomes, or no cancel is sent
  (`cancel_unsupported`). `cancel()` returns a `PushReport`; `None` reads as
  "not supported". It reads `data.silent` to deliver without sound.
- An Android app must create a channel `<group>_silent` for every group with a
  silent type, and `calls` for `CALL_TYPES`.
- `CALL_TYPES` sends `thread_key` to the device and the push provider. Built from
  account ids, it carries them there.
- A ring that is expired, or has no readable `expires_at` or no `call_id`, is
  not pushed and still writes its inbox item.
- `call.cancelled` has to be requested by the host: stapel-video sends only
  `call.incoming` and `call.missed`. Until then a ring answered elsewhere stays
  on the other devices until `call.missed` replaces it or it expires.
- `docs/push.json`: `group` gains `calls`; `apns.sound` is no longer required;
  `channel_id`, `interruption_level`, `PushData` and the platform blocks gain
  values and optional keys. A cancel is a new message shape, `CancelMessage`,
  sent only for a type that something `cancels` or `supersedes`.
- `profile.changed` fields `<channel>_calls`. Before: ignored; now: stored as
  switches.
- A host that declares its own `call.incoming` / `call.missed` without copy.
  Before: empty slots; now: the shipped text. `TEXT` overrides it.
- `{sender_label}` / `{message_label}` in a host's own text without a variable of
  that name. Before: shown as written; now: replaced.

### Known limits

- Not verified on a real device or through a real FCM or APNs send.
- The web cancel text exists only for push engines that require a visible
  notification, and goes only where the ring was sent. Whether a device
  displayed the ring is not known, so a cancel may arrive for one nobody saw.
- A web cancel sent after its ring's deadline has `TTL: 0`: a browser that is
  offline then keeps the ring's banner until the client drops it. Not tested in a
  real browser.
- Old cancel records are deleted only where `release_deferred_notifications` (or
  `deferred.release_due`) runs.
- An SMS cannot be silent, so it is held; one that expires while held is not sent.
- A `call.missed` that overtakes its ring while the ring is inside the provider
  call: the late cancel takes the missed-call banner down.
- With the inbox and `FEED_INCLUDE_UNDELIVERED` both off, a missed call in quiet
  hours is listed only when released in the morning. `CALL_TYPES` declares
  `inbox: True`, which avoids this while `NOTIFICATIONS_INBOX` is on.
- No delayed re-check of a direct-message push suppressed while its reader was
  online: releases run about once a minute, and a replay skips preferences.

## [0.36.1] — 2026-12-23

### Fixed

One event id can notify one person with several types. Three keys did not name
the type, so the second type was lost. This closes the quiet-hours hold limit
listed under 0.36.0.

- Quiet hours held only the first type; the second was never sent.
- The inbox wrote one item; the second type got none.
- Two types sharing an e-mail template (or both raw content) sent one mail
  to the same address.

Quiet-hours holds and inbox items are now keyed
`event+<type length>:<type>:<event_id>`, and a delivery claim names the type.
Rows written by 0.36.0 are still recognised: held deliveries are released as
before, a redelivery writes no second held row or inbox item, and an account
merge handles both formats. An e-mail or raw-content claim written by 0.36.0
suppresses a redelivery when the journal shows that type sent to that address.

### Upgrade

- No migration.
- Unread counts can rise: a second type on one event now has its own inbox
  item.
- Rolling deploy: for an event redelivered to the other version, the inbox
  item, a templated e-mail and raw content on any channel can repeat once.
  Ordinary push and SMS do not.
- An e-mail or raw-content message sent by 0.36.0 whose journal rows were
  deleted (`scrub_notification_logs --delete-older-than-days`) is sent again
  on redelivery.
- A 0.36.0 claim still in flight during the rollout does not block a send.

## [0.36.0] - 2026-12-23

Two additive behaviours for a host app with categories and quiet hours, both
off by default: a host that sets neither sees the 0.35.2 feed, badge, push
payloads, journal and quiet-hours release byte for byte
(`tests/test_feed_default_off_golden.py`: the shipped default, the inbox
with "digest", "each" and an unknown mode, each transcript recorded on
0.35.2).
**No migration.**

### Added — undelivered pushes in the feed (`FEED_INCLUDE_UNDELIVERED`)

- `FEED_INCLUDE_UNDELIVERED` (bool, default `False`, env-overridable). On,
  `GET feed/` also lists the pushes the person switched off
  (`category_muted`, `preference_off`), the pushes held by quiet hours and
  the pushes a `summary` digest stood for. Each item carries
  `delivery_state`: `delivered`, `no_device` (`device_count=0` or every
  device denied), `muted`, `held`, `summarized`. The key is absent while the
  switch is off; the socket frame `notification.new` carries it exactly when
  the page does. Muted and held items send no frame: they are not alerts.
- Muted items are listed and do not count: `unread_count` (page envelope,
  `POST feed/read/`) and the push `data.badge` exclude them. `POST feed/read/`
  with `all: true` marks them read too.
- One item per notification per person, whatever the redelivery order —
  per event and type, as the delivery claim is (one event may notify
  several types). No muted or held item is written for an event the push delivery claim shows
  delivered, or that already has an item (a muted event redelivered at
  night is the same item, now held). A send of an event with a muted, held
  or summarized item turns that item into the sent row in place (same `id`,
  `created_at`, `read_at`; only the delivery's columns are written, so a
  concurrent mark-read is kept); its push names that id in
  `data.notification_id`, and no second `notification.new` frame is sent.
  The feed is ordered by when the notification happened: an item settled in
  place keeps its place. Its send moment is the journal's `sent_at_epoch`, and
  `destination_limits` counts it then, so a budget holds with the switch on
  as off. A redelivery of an event already summarized turns its item back
  to held, or sends it, as 0.35's digest mode re-sends.
- Every release outcome settles a held item: sent → in place; a duplicate
  of a delivery made elsewhere, a spent budget, nothing routed → the journal
  outcome, out of the feed; a switch moved while held → `muted`; a failure
  stays held until it succeeds or is dropped 24 h past due (journal
  `failed` / `provider_failed`, out of the feed).
- The push badge is the feed's `unread_count` once the push is written. A
  held item the person already read in the app is still delivered at
  release, and is not counted again.
- Per type: `"feed_when_undelivered": False` keeps a type out of the feed
  while it is muted or held (it still appears once delivered). Never a feed
  item while undelivered: security-class types and `notifications.digest`.
- Not in the feed: technical failures, `rate_limited`, the digest push
  itself. Rows written while the switch was off carry no feed copy and stay
  journal-only after it is turned on.

### Added — one summary after quiet hours (`QUIET_HOURS_RELEASE = "summary"`)

- A third value for the existing `QUIET_HOURS_RELEASE` enum (default stays
  `"digest"`; no new boolean). When a window ends with more than one push
  held for a person, ONE `notifications.digest` push goes out for all of
  them, inbox or not — the count, and `data.url` = `INBOX_URL` when set
  (no link otherwise). Its copy is the existing digest type's (English and
  Russian shipped; `TEXT` overrides it). A lone held push goes out as
  itself. Critical pushes are never held, so never summarised.
- Each held push is journalled `skipped` / `digested` (new reason
  `outcomes.DIGESTED`), with the feed switch on or off; with
  `FEED_INCLUDE_UNDELIVERED` its feed item reads `summarized`.
- Per type: `"summarize": False` releases a held push of the type as itself
  and leaves it out of the count. Never summarised: security-class types and
  `notifications.digest`.
- The summary's badge is the feed's `unread_count` while
  `FEED_INCLUDE_UNDELIVERED` is on, inbox or not. Its `data.notification_id`
  is its own journal row, which is no feed item then; `POST feed/read/` with
  that id marks read the caller's unread `summarized` items it covered (each
  records the digest's event id, `digest_event_id`), not an earlier
  window's.
- `sent_at_epoch` and `digest_event_id` are internal journal keys
  (`telemetry.INTERNAL_KEYS`): written only by the library, dropped from a
  caller's variables whatever was declared (as 0.35.2 dropped them
  undeclared), and left out of the feed item's `data` and the socket frame.
- With `notifications.digest` not routed to push (a host `TYPES` entry), no
  summary can be pushed: the held pushes go out one by one, as `"each"`
  (`checks.W016` warns). Any other summary with no push outcome is no
  delivery: the held rows are retried, not marked covered.
- Exactly once per person and window end: the digest's event id is
  `quiet-digest:<user>:<release_at>` in the delivery-claim table. A re-run,
  a releaser that died after sending, and two releasers holding different
  rows of one window send one digest and no single pushes; a releaser that
  finds the window's digest delivered counts its rows `raced` and deletes
  them, one that finds it in flight hands its rows back for the next run.
  `release_due()` returns the same count keys as before.

### Added — contact notices

- `auth_change_rejected`: a pending phone/e-mail change was not applied (`auth` group, email/SMS/push; variable `kind`, never the value).
- `auth_contact_released`: an unconfirmed phone/e-mail was removed because someone else confirmed it (same class and channels; the producer chooses the recipient, `MODULE.md` §2).

### Changed

- `GET capabilities/` gains two always-present keys: `feed_undelivered`
  (`FEED_INCLUDE_UNDELIVERED` while the feed is mounted) and
  `quiet_hours_release` (the effective mode). This is the one response whose
  default body changes (two added keys).
- `FeedItemResponse` documents the optional `delivery_state`;
  `NotificationCapabilities` the two keys (`docs/schema*.json`).
- `checks.W008` also accepts `"summary"`, and now says what an unknown mode
  does: released one by one, as 0.35 did (an empty value: as `"digest"`).
  The 0.35 message claimed `"digest"` for every unknown value; the
  behaviour is unchanged.
- New `checks.W015`: `"summary"` with neither `FEED_INCLUDE_UNDELIVERED` nor
  the inbox on (the summary would link to a centre that lists nothing it
  stands for). `checks.W011` no longer flags `INBOX_URL` with the inbox off
  when `"summary"` uses it.
- New `checks.W016`: `"summary"` with `notifications.digest` not routed to
  push.
- `docs/push.json`: the `badge` and `notification_id` descriptions say what
  they are for the digest.
- The send budget (`destination_limits`) counts a push by the time it was
  sent, not the time its row was written (they differ only for a feed item
  settled in place).
- `sent_at_epoch` and `digest_event_id` are now internal journal keys: a
  producer's variable of either name is dropped, so a host that declared
  such a name as telemetry stops seeing it.

**Adopting.** Set `FEED_INCLUDE_UNDELIVERED = True` and render
`delivery_state` (the feed is the notification centre); set
`QUIET_HOURS_RELEASE = "summary"` and `INBOX_URL` to the centre's deep link.
Nothing to migrate; rows held or muted before the switch keep the 0.35
behaviour. Clients: do not alert on an item whose `delivery_state` is
`muted` or `held` (the library sends no frame for them).

**Known limits.** A summary's count can include a held push found muted by
a later partial run; a held push that keeps failing for 24 h leaves the
feed; no socket frame announces an item's state change, a held or muted
item sent in place included (`notification.new` means a row at the top of
the feed; the next page read shows it). `delivery_state` and
`quiet_hours_release` are strings in the schema, not enums. The quiet-hours
hold key is the event id without the type: when two holdable types with one
event id reach the same person on the same channel during quiet hours, only
the first is held and the second is not sent (a fix follows in a patch;
security-class types are never held).

## 0.35.2 - 2026-12-22

Docs: schema descriptions for the inline enums and objects client code
generators have to name. Descriptions only; the query values and response
bodies are unchanged.

- The `direction` query parameter of the feed and the inbox is one named,
  documented enum component, `PageDirectionEnum` (`next`, `prev`, `center`,
  default `next`), instead of an inline enum under each parameter. The
  component is added by the post-processing hook of `stapel_notifications.openapi`.
- The `get_notification_keys` response object carries a description.
- `test_schema_elements_are_documented` now descends into parameter schemas,
  request and response bodies, array `items`, `oneOf`/`anyOf`/`allOf` members and
  `additionalProperties`: any inline enum or object without a description
  fails it. The allowlist is still empty.

## 0.35.1 - 2026-12-22

Docs: schema descriptions for the elements client code generators refused as
undocumented. Descriptions only; no behaviour or wire change.

- `PermissionEnum` carries a real description (what `granted`, `denied` and
  `unknown` mean) on the component itself, and `NullEnum` one too, written by
  the post-processing hook `stapel_notifications.openapi`, which the app
  registers on start.
- The `items` property of every paginated list (feed, inbox) and the list
  components themselves are described.
- The `direction` query parameter of the feed and the inbox says which way
  each value pages.
- The path parameters of the two device-unregister operations (`token`,
  `device_id`) are described.
- `tests/test_contract.py` fails when a component, property or operation
  parameter of `schema.json` / `schema.v2.json` has no description or only
  the generated choice list; the allowlist is empty.

## 0.35.0 - 2026-12-22

The device-state report: an installation tells the server its notification
permission, time zone, locale and app version every time it comes up, and
the server stops sending to devices that cannot show anything. One FCM
transport now also carries web pushes properly. Migration `0017` (additive:
nullable columns, two mismatch counters, an index on the device row's
`updated_at`).

### Review follow-ups

- **Language from a device** is taken only when its primary subtag is one of
  the host's `settings.LANGUAGES`; otherwise the next source decides (a
  device locale `zz-ZZ` no longer lands in the journal as `language="zz"`).
- **`stapel_notifications.tasks`** registers the Celery task
  `stapel_notifications.prune_push_devices` under `autodiscover_tasks()`;
  a host that writes the beat entry by hand no longer gets "unregistered
  task" while `W014` passes. Without Celery the module imports as a no-op.
- **A lone token of another Firebase project is bounded.** A device refused
  with a sender-id mismatch in a send where nothing succeeded is counted
  (`DevicePushToken.sender_mismatch_count`, `sender_mismatch_since`; reset by
  a delivery) and deactivated after `PUSH_SENDER_MISMATCH_LIMIT` (5) such
  sends spanning `PUSH_SENDER_MISMATCH_MIN_HOURS` (24), provided some push
  reached a device within that window. A wrong fleet-wide credential delivers
  nothing, so it still deactivates no one. `0` for the limit keeps the old
  never-deactivate behaviour. Both columns are part of migration `0017`.
- `prune_push_devices --batch-size N` (default 1000).
- Tests for the branches the review found unpinned: the most recent device
  wins, a session-less registration takes no row bound to a session, a web
  link compares the port (`:443` equals none), `deliverable()` drops an
  empty token, the prune total spans batches.

**Operator note.** Migration `0017` builds two indexes (on `updated_at` and
the partial unique `(user_id, device_id)` for tokenless rows) with a plain
`CREATE INDEX`, not `CONCURRENTLY`: the device table takes a brief write lock
while they build, which is short at typical table sizes. On a very large
device table, create the indexes `CONCURRENTLY` by hand first.

### Added — the device report on `POST devices/`

- Optional request fields `permission` (`granted` | `denied` | `unknown`;
  iOS provisional is `granted`), `timezone` (IANA), `locale` (BCP 47, `_`
  stored as `-`), `app_version` (≤ 64 chars). A field left out keeps the value
  stored before. Refused: an unknown `permission` (DRF `invalid_choice` on the
  field), an unknown zone (`error.400.invalid_timezone`), a malformed tag (new
  key `error.400.invalid_locale`, en/ru/es), an over-long value (`max_length`;
  `token` is now bounded at 500 too, a 400 instead of a database error).
- `token` may be left out with `permission: "denied"` and a `device_id`. Such
  a report marks the caller's own token row of the installation denied when
  it may take it, else writes one tokenless row per account and installation
  (partial unique index), kept `is_active=False`. The response's `token` is
  always what the request sent (`""` here), never a stored token. Any other
  request without a token gets the same `{"token": ["This field is
  required."]}` as before.
- `GET devices/` items gain `permission`, `timezone`, `locale`, `app_version`
  (null until reported). `token_fingerprint` is `""` on a tokenless row.
- Two registrations of one installation racing each other end in one row
  (the loser of the unique constraint runs again; PostgreSQL test). A token
  report racing a tokenless one can leave two rows; the next report of either
  kind drops the extra one. Re-sending the same report only moves `last_seen`.

### Added — delivery

- Built-in push providers send to `DevicePushToken.objects.deliverable()`
  (`models.DELIVERABLE`: active, token, not `denied`) and record every other
  device. `NotificationLog.device_count` counts devices actually reached; new
  `NotificationLog.device_outcomes` lists each device as `sent`, `denied`,
  `no_token`, `deactivated` or `failed` (with the error class), at most 50
  entries then `{"truncated": n}`.
- When every device reported `denied`: the feed row gets
  `reason="devices_denied"`, it is not a reachability gap (no `NOTIFICATION
  UNDELIVERABLE`), and quiet hours do not hold it.
- Push providers may implement `deliver(user_id, title, body, data) ->
  channels.push.PushReport`; `send(...) -> int` keeps working (the row then
  has `device_outcomes = NULL`). `channels.push.deliver_push`.
- `webpush` block for a `platform="web"` device (`docs/push.json`):
  `headers.Urgency` (`high` for important/critical, else `normal`),
  `headers.TTL` from `PUSH_WEB_TTL`, `notification.icon`/`badge` from
  `PUSH_WEB_ICON`/`PUSH_WEB_BADGE`, `fcm_options.link` from a path `data.url`
  joined to `PUSH_WEB_BASE_URL`, or an absolute https `data.url` whose origin
  is that base's or listed in `PUSH_WEB_LINK_ORIGINS` (else no link; the
  service worker routes `data.url`). Android/iOS messages are unchanged.
  `push_payload.compose(..., platform=...)`, `push_payload.web_link`.
- Quiet hours: the zone order is resolver → saved zone → **the zone of the
  person's most recently seen device** → `QUIET_HOURS_DEFAULT_TIMEZONE` →
  `TIME_ZONE` (`quiet_hours.device_zone`).
- Language: after profiles' choice, the caller's language and profiles'
  observation, the most recently seen device's `locale` (primary subtag,
  `language_source="recipient_device"`) comes before the sender's language.
- `manage.py prune_push_devices` (dry run; `--commit`; `--older-than-days`;
  1000 rows per delete) and `DEVICE_STALE_DAYS` (default 60, 0 keeps rows).
  `stapel_notifications.beat.get_push_devices_beat_schedule()` (daily) and a
  Celery task `stapel_notifications.prune_push_devices` when Celery is
  installed.
- Checks: `W013` (`DEVICE_STALE_DAYS` / `PUSH_WEB_TTL` not a non-negative int,
  `PUSH_WEB_BASE_URL` / `PUSH_WEB_LINK_ORIGINS` not https), `W014` (a beat
  schedule without the prune), `E013` (the installed firebase-admin lacks an
  error class the token hygiene relies on).
- GDPR export lists the four report fields and `updated_at` per device.
- `user.merged`: where both accounts hold the same installation, its most
  recently registered row is kept.

### Behaviour changes for an existing host

- **Rows of another session are no longer taken over by installation id.** A
  registration rotates into, re-binds or marks denied only the caller's rows
  of that installation that are unbound or bound to the caller's session.
  Before, any session of the account could rotate a fake token into another
  session's row by naming its `device_id` (which `GET devices/` lists). A
  client that re-registers with a new token under a new session while its old
  session is still alive now gets a second row until that session ends or the
  old token is rejected; clients that never name a session are unaffected.
- **A paused row stays paused.** Registering a token whose row the
  account-closure grace period paused no longer re-activates it;
  `user.deletion_cancelled` does.
- **FCM token hygiene.** An `InvalidArgumentError` naming the registration
  token now deactivates the row, as `UnregisteredError` did.
  `SenderIdMismatchError` deactivates only beside a success in the same send.
  A generic `InvalidArgumentError`, quota, unavailable, internal, timeout and
  third-party-auth errors never deactivate.
- **Web devices** now get the `webpush` block (`Urgency: normal` at least).
- **Language** may now come from a device's `locale` where it used to be the
  sender's.
- A host that sends nothing new sees no other change: no row reports
  `denied`, no row has a zone or locale, the register response is
  byte-identical.

### Consumer edits

- Clients (KMP `stapel-push`, `@stapel/pwa`): send the four fields on every
  sign-in, start, foreground return, permission change and token rotation,
  retry until 2xx, send `permission: "denied"` without a token when there is
  none, and send the session (`sid` in the access token, or `session_id`) so
  the report can mark the device's own row. Regenerate from
  `docs/schema.json` / `docs/push.json`.
- Hosts: add `**get_push_devices_beat_schedule()` to `CELERY_BEAT_SCHEDULE`
  (or run `prune_push_devices --commit` daily); set `PUSH_WEB_BASE_URL` (and
  `PUSH_WEB_LINK_ORIGINS`) for web push click links, `PUSH_WEB_ICON` /
  `PUSH_WEB_BADGE` for the icons.
- A host's own `PUSH_PROVIDER` reads tokens itself: send to
  `DevicePushToken.objects.filter(user_id=...).deliverable()` (or
  `models.DELIVERABLE`) to honour the report, and implement `deliver()` to
  fill `device_outcomes`.
- Rolling deploy: tokenless rows are inactive, so a 0.34.x process never
  sends to them. Two 0.34.x paths still read every row of an account and
  fail on one without a token: `GET devices/` (500, it hashes the token) and
  the admin list (`__str__`). Such rows appear only once a new client sends a
  tokenless report; roll the server before shipping those clients.

### Unchanged

- llms.txt budget 7800 → 8000 (the invalid-locale error, measured 7805).

## 0.34.3 - 2026-12-17

### Fixed — a request that reached nobody no longer holds its `dedup_key`

The consumer claims a request's `dedup_key` before it dispatches, so two
identical requests in flight produce one delivery. The claim was released
only when dispatch raised. A request that ended with nothing delivered and
no exception kept the key for its whole window (24 h by default), and the
same request repeated inside it was dropped as a duplicate of a letter that
was never sent. The common case: a type requested before an upgrade
registered it.

The claim now follows the dispatch result:

| How the request ended | Claim |
|---|---|
| an inbox row was written (whatever the channels did, incl. an inbox-only type) | kept |
| a channel sent | kept |
| held for quiet hours | kept |
| no address, but parked for the contact reconcile (`RETRY_ON_CONTACT`) | kept |
| the recipient switched the group or category off | kept |
| another delivery of the same event holds the delivery claim | kept |
| the provider timed out (the message may have been accepted) | kept |
| no channel ran (unregistered type, nothing routed) | released |
| no address, not parked | released |
| the destination's send budget is spent | released |
| the provider refused or is unconfigured (incl. a missing template) | released |
| dispatch raised | released (as before) |

An inbox row is keyed on the request's event, and a repeat is a new event,
so releasing after it would write a second row. A timeout is recognised the
way code delivery recognises it (`classify_failure` → unknown).

A result the consumer cannot read (a host that replaced the dispatcher)
keeps the claim, as before. The key format and the window are unchanged.

The claim now stores an owner token, and a release deletes the key only
while it still holds that token. Before, a request whose processing
outlived its window (a `dedup_ttl` of a few seconds) could delete the claim
of a later request that had delivered, letting a third one through. The
check and the delete are two cache calls, so this narrows that race rather
than closing it.

**Behaviour change for senders that use `dedup_key` as a throttle.** After
a miss the key is now free, so the next request in the window is dispatched
again instead of being dropped. Example: a reaction debounce keyed on the
reacted-to object and routed to push only (`feed:notify:reaction:<target>`
in the feed library 0.1.0). With push unconfigured or failing, each
reaction is now a full dispatch and logs one error line, where before one
line was logged per window. Nothing is delivered twice: the key is still
held as soon as one delivery succeeds, an inbox row is written, or the
provider times out.

## 0.34.2 - 2026-12-17

### Added — `billing.duplicate_subscription`

The letter stapel-billing requests when it finds an extra paid subscription
on one account and turns off its renewal. Until now the type was not
registered, so the request was logged as `Unknown notification type` and
dropped.

- Billing group (mandatory, no unsubscribe), email only, transactional, like
  the other three billing letters. `manage_url` is declared telemetry.
- Its own letter, `billing_duplicate_subscription.html`, with every slot in
  all eight shipped languages. It says that an extra paid subscription was
  found and will not renew, names the subscription that continues, and tells
  a customer who was charged for the extra one to contact support about a
  refund. It does not say the subscription was cancelled (the letter leaves
  before the renewal is turned off at the provider, and the subscription
  runs to its period end) and claims nothing about credits. It promises no
  automatic refund, amount or date.
- Reads `kept_item_name`, `loser_item_name` and `manage_url`, each optional.
  A missing or empty name drops its own line ("Your subscription that
  continues: …", "Will not renew: …"); the rest of the letter does not
  depend on it. The button renders only with `manage_url`.
- The de, es, fr, it, nl, pl and pt translations of this letter are
  machine-made and await a read by a native speaker; en and ru are final.

## 0.34.1 - 2026-12-12

Patch, compatible. Fixes a write failure during rolling deploys.

- Migration `0016_notificationlog_reason_db_default` adds a database default
  (`''`) to `NotificationLog.reason`. `0015` (0.32.0) added the column as NOT
  NULL with only a Python default. After that migration, a process still on
  0.31.x (a web, consumer or worker process that has not restarted yet) could
  read and update log rows but every INSERT failed with `NotNullViolation`.
  With `0016` those INSERTs succeed and the column stores `''`. The Python
  default stays, so new code still writes the value itself.
- On PostgreSQL the migration is one `ALTER COLUMN "reason" SET DEFAULT ''`:
  it changes only the catalogue, with no table rewrite and no scan
  (`relfilenode` stays the same). A host still on 0.31.1 runs `0015` and
  `0016` in one `migrate` and ends with the safe schema. A host already on
  0.32–0.34 only needs to apply `0016`, ideally before the next rollout that
  still has old processes running.
- Audit from 0.31.1 (`0014`) to HEAD: `reason` was the only NOT NULL column
  added to a table that already existed. The other NOT NULL columns in `0015`
  belong to tables `0015` itself created (`QuietHours`, `CategoryPreference`,
  `DeferredDelivery`, `InboxItem`), and 0.31.x never writes to those.
- New guard `tests/test_n1_write_safety.py` covers three things. First, the
  0.31.1 INSERT (the historical model's ORM statement and the same statement
  as raw SQL) succeeds on the current schema, on SQLite and on PostgreSQL.
  Second, `0016` is `SET DEFAULT` only. Third, any NOT NULL column that a
  migration after `0014` adds, or turns NOT NULL, must have a `db_default`
  equal to its Python default.

## 0.34.0 - 2026-12-12

Route axes: the HTTP surface follows the configuration. Existing surfaces
stay on, new surfaces are off by default.

| Axis | Default | Routes |
|---|---|---|
| `NOTIFICATIONS_PUSH_DEVICES` | `True` | `devices/`, `devices/by-id/<int>/`, `devices/unregister/`, `devices/<str:token>/` |
| `NOTIFICATIONS_FEED` | `True` | `feed/`, `feed/read/` |
| `NOTIFICATIONS_INBOX` | `False` | `inbox/`, `inbox/unread-count/`, `inbox/read/` |
| `NOTIFICATIONS_PREFERENCES` | `False` | `preferences/` (GET, PATCH) |
| — (always on) | — | `notification-keys/`, `capabilities/` |

After upgrading from 0.32/0.33 a host that uses the inbox or the preferences
screen must set `NOTIFICATIONS_INBOX` / `NOTIFICATIONS_PREFERENCES` to True.
A host that uses `preferences/` only for quiet hours (no `CATEGORIES`) gets no
warning from the checks (`W012` looks at categories) and must set
`NOTIFICATIONS_PREFERENCES` itself.

The feed socket `ws/notifications/inbox` is routed while `NOTIFICATIONS_FEED`
or `NOTIFICATIONS_INBOX` is on; `notification.*` events are emitted only with
the feed on, `inbox.*` only with the inbox on. Feed off still writes push
journal rows (the delivery record); no remaining route reads them.

Behaviour change for a host that turns the feed off: the badge is 0 when
nothing can be marked read. While `NOTIFICATIONS_FEED` and
`NOTIFICATIONS_INBOX` are both off, `data.badge` is `"0"` and `apns.badge` is
0. The default surface sends the 0.31.1 payload unchanged.

Behaviour change: with `NOTIFICATIONS_INBOX` off, inbox rows are not written —
history is not kept while off. No push carries `data.inbox_id`, the badge
counts the feed, and no quiet-hours digest is formed. Rows written earlier
stay (GDPR export/erasure, merge carry-over and pruning still handle them).

### Added

- `GET v1/capabilities/` — public, always on, exactly
  `{"push_devices", "feed", "inbox", "preferences"}` booleans. It reads the
  same flag tuples the URLconf mounts with (`urls_v1.*_FLAGS`); the routes
  are fixed at URLconf import, the answer is read per request. A forced
  mount (`enabled=True`) does not switch the key, inbox writes or events on.
- Per-block URL factories `get_push_devices_urls`, `get_feed_urls`,
  `get_inbox_urls`, `get_preferences_urls`, `get_notification_keys_urls`,
  `get_capabilities_urls` (`enabled=None` reads the axis), re-exported from
  `stapel_notifications.urls`; blocks register in core's `SURFACE_REGISTRY`.
- The four axes are booleans in the `STAPEL_NOTIFICATIONS` namespace and are
  env-closed (`no_env`): a host reads its own env and passes a bool.
- `checks.W011` — `INBOX_URL` set or an inbox-enabled type while the inbox is
  off. `checks.W012` — a non-mandatory category while preferences are off.
- `capabilities.json`: the four route axes (bool), each gating its block's
  operations; `docs/schema.json` is still emitted with every axis on.

### Changed

- Floor `stapel-core>=0.101.0` (`stapel_core.django.surface`); ceiling `<1.0`
  unchanged.

### Unchanged

- Preferences off removes the routes only: stored category switches and
  quiet hours keep deciding delivery.
- Provider axes (`*_PROVIDER`) as before.
- llms.txt budget 7500 → 7800 (the four axes and the capabilities operation,
  measured 7717).

## [0.33.0] — 2026-12-09

Minor, additive. No migration. A host that sets nothing new behaves as 0.32.1
did: the same four channels and preference switches, the same SMS bytes on
the wire (held by the 0.32.1 golden transcript in
`tests/test_compat_golden_0_32.py`).

Runs on stapel-core >= 0.100.0 (the floor is unchanged; the suite passes on
0.100.0 and 0.103.0). The contracts in `docs/` are emitted and checked
against stapel-core 0.103.0, where regeneration changes nothing.

### Added — the code facade

- Comm Functions `notifications.deliver_code`, `notifications.check_code`,
  `notifications.report_code_outcome` (`code_delivery.py`, `functions.py`,
  `schemas/functions/`). One answer for SMS and flash call:
  `{status, mode, code, code_length, provider_ref, reason}`.
- Three provider modes: `caller`, `provider_code`, `provider_verify`;
  scripted test providers for each in `code_delivery_testing`.
- `channel=sms` runs the existing `otp_code` SMS pipeline restricted to SMS,
  with the idempotency key as the event id; `SMS_PROVIDER` classes are
  unchanged and may raise `CodeDeliveryError(status, reason)` to be heard.
- `FLASH_CALL_PROVIDER` (`mock` | `unconfigured`, default `unconfigured`, or a
  dotted path) and `CODE_DELIVERY_TIMEOUT` (10). The `flash_call` channel
  joins the registry only once a provider is set. `checks.E012`.
- Answers are checkpointed per `(channel, idempotency_key)` for the code's
  lifetime and bound to channel, number and code: a retry calls nobody twice,
  a reused key for another number or code is `idempotency_conflict`, a call
  still running is `unknown/in_progress`, a failure releases the key. A
  provider's code is kept sealed (AES-GCM under a `SECRET_KEY`-derived key),
  never in the clear. An SMS claim still in flight is `unknown`, only a
  delivered one `accepted`.
- Flash calls are journalled (`mode`, `provider_ref`, never the code) through
  `NotificationLog(library_facts=...)`, merged after the journal's filter; the
  same keys in `data` are filtered as before. Logs carry masked numbers only;
  `secret_from_env` for adapters.
- Payloads are validated in the facade too (E.164 number, digit code), with
  comm schema validation off. `expiry_minutes` rounds up, never zero.
- `code_delivery.recommended_function_timeouts()` (`{"notifications.": 20}`
  by default): the caller's `STAPEL_COMM["FUNCTION_TIMEOUTS"]` must be at
  least this. `checks.W009` warns a process that routes `deliver_code`,
  `check_code` or `report_code_outcome` to a remote URL over HTTP with less;
  the serving side is never warned.
  `checks.W010`: `CODE_DELIVERY_TIMEOUT` not a positive number (10 s used).
  `checks.E012` judges a provider that sets `mode` in `__init__` by an
  instance.
- The checkpoint records which secret wrote it and is read with `SECRET_KEY`
  or any `SECRET_KEY_FALLBACKS` entry; under an unknown secret the retry is
  `unknown/checkpoint_unreadable`, never a refusal.
- `NotificationLog.filtered_data()`: the one filter for `data`, used by
  `save()` and by `scrub_notification_logs`, which no longer drops a flash
  call's `mode`/`provider_ref`.
- `ChannelOutcome.error` (not compared): the exception a failed provider
  raised, so a caller can tell a timeout from a refusal.

### Added — erasure by address

- `erase_account(user_id, *, contacts=())` also anonymises the journal rows
  with no `user_id` addressed to the account's contacts — one-time codes sent
  before sign-in, flash calls, letters to a raw number — including the
  provider's delivery id. `contacts` (optional, additive) names further
  phone numbers or e-mail addresses the caller knows the person used; their
  delivery claims are removed too. Counted in `log_rows_anonymized`.
- Addresses match only on their own channel family (phone: sms/flash_call,
  e-mail: email, chat id: telegram), for rows and claims alike; blank and
  `unknown` recipients are never matched. Claims on host-registered channels
  are no longer removed by address.
- The account's own flash-call rows lose `provider_ref` on erasure too.
- Library facts are kept only on flash-call rows; `refresh_from_db()` drops
  the stored-row snapshot.

### Tests

- The 0.32.1 golden records the dotted-path provider's module as a
  placeholder, so it passes whichever way pytest imports the tests.

## [0.32.1] — 2026-12-02

Contract artifacts regenerated under stapel-core 0.100.0; floor raised.

## [0.32.0] — 2026-12-02

Minor. Migration `0015` (four new tables, one nullable-default column; safe
on a populated 0.31 database). Runs on stapel-core >= 0.99.4 (the declared
floor; the suite passes on 0.99.4 and 0.99.8); the contracts in `docs/` are
emitted against 0.99.8. A host that sets nothing new behaves as 0.31 did.

### Added — categories and priorities

- `CATEGORIES` setting and `category` / `priority` / `max_priority` on a type.
  Per-user, per-scope category × channel switches (`CategoryPreference`),
  read and changed through `GET/PATCH preferences/`. Mandatory categories
  cannot be switched off; `critical` overrides a mute only where the category
  sets `critical_overrides_mute`. `checks.E009`–`E011`, `W008`.
- Priority reaches the push: `data.priority`, Android `priority: high`,
  APNs `interruption-level: time-sensitive` (declared in `docs/push.json`).

### Added — the inbox, independent of push

- `InboxItem`: one per request of an inbox-enabled type and idempotency key,
  whatever the channels did. `GET inbox/` (anchor pages, `category`,
  `scope_key`, `unread` filters, `unread_count`), `GET inbox/unread-count/`,
  `POST inbox/read/`. Signals `inbox.new`, `inbox.read`. Push `data` gains
  `inbox_id` and `category`; the badge counts the inbox.
- `manage.py prune_notification_inbox`, `INBOX_RETENTION_DAYS`.

### Added — quiet hours

- `QuietHours` (window + zone, `TIMEZONE_RESOLVER` seam), `DeferredDelivery`,
  `manage.py release_deferred_notifications`: held, released exactly once,
  digested, spread. `QUIET_HOURS_*`, `CRITICAL_BYPASSES_QUIET_HOURS`.

### Added — SMS to a raw number

- Built-in type `workspace.invitation.phone` (SMS, transactional,
  `destination_limits` 3/hour and 10/day per number) and
  `notifications.digest`.
- `destination_limits` on any type; `NotificationLog.reason`;
  `process_notification` returns a `DispatchResult` with typed per-channel
  outcomes (`provider_unconfigured` when no SMS backend is chosen).

### Fixed

- Before release, from an adversarial review of the above: the inbox row's
  identity is the bus event (as the delivery claim's is) — a `dedup_key` the
  intake's window let through again had landed on the first, possibly read,
  row forever; a parked dispatch replayed wrote a second inbox row; an
  `auth`/security type given a category or `inbox: True` stored its passcode
  in the inbox; a mandatory category was silenced by the legacy group switch;
  a held delivery ignored a mute set while it was held; a digest swallowed
  pushes of types without an inbox row (and badged `0` on a host with no
  inbox types); a failing held delivery was retried and journalled every
  minute for a day (now after the claim TTL); one raising digest stopped the
  whole run; the per-number budget was evaded by writing the number with
  spaces, brackets or `00` (the SMS journal recipient and claim key are now
  the canonical spelling); `prune_notification_inbox` deletes in batches.
- The mock SMS provider logged the message body verbatim — an invitation
  link's token included. It now logs the length and the redacted body.

### Contract

- `docs/UPGRADE.json` carries the anchor narrowing that landed with
  stapel-core 0.99.8 (`next_anchor`/`prev_anchor` on `GET feed/`: from
  `string | integer` to `string`). The wire always carried a string for this
  datetime-ordered feed; only the declared type narrowed, so there is no
  `/api/v2/`. stapel-api-lint still reports it as API002 (in place on v1).
- Inbox and preference DTOs are built by swappable presenters
  (`STAPEL_NOTIFICATIONS_INBOX_PRESENTER`,
  `STAPEL_NOTIFICATIONS_PREFERENCES_PRESENTER`, `presenters.py`).
- Admin: `CategoryPreference`, `QuietHours`, `InboxItem` (read-only,
  copy hidden); `DeferredDelivery` is secret and not registered.

### Tests

- PostgreSQL harness: `STAPEL_NOTIFICATIONS_TEST_DATABASE=postgres` with the
  libpq `PG*` variables; marker `postgres` (deselected on SQLite); CI job
  `postgres` runs the whole suite on PostgreSQL 16, migrations included.
  Races covered: three releasers on the same held deliveries, duplicate
  requests for one inbox item, read-all / read-ids / new item at once.
- llms.txt budget 7200 → 7500.

## [0.31.1] — 2026-11-20

Patch. No migration. Requires stapel-core 0.99.4; pairs with stapel-auth
0.54.0 (older auths keep working through the fallbacks below).

### Changed — the session comes from the token

- `POST devices/` binds the row to the session the verified access token
  names (`sid`, `stapel_core.django.jwt.claims.request_session_id`), in any
  process — stapel-auth need not be installed. A `session_id` in the body is
  read only when the token carries no claim (tokens from before auth 0.54.0):
  then auth's own resolver when it runs in this process, then the declared
  id. With a claim present a sent `session_id` is ignored, not refused, so a
  client that sends someone else's id is bound to its own token's session.
  Mobile clients on auth 0.54.0+ can stop sending `session_id`.

### Added — `user.session_expired`

- Consumed (`schemas/consumes/user.session_expired.json`) by the same handler
  as `user.session_revoked`, now `actions.handle_user_session_ended`: a
  session that runs out takes its device rows with it, scoped to the account
  the event names.

### Contract

- Every device operation (list, register, both unregisters, delete by id)
  declares the guest refusal: `403`, `error.403.forbidden`, in profile 1 and
  profile 2.

## [0.31.0] — 2026-11-20

Minor: the device registry and the push payload grow. Migration
`0014_device_session_binding` (two nullable columns; existing rows stay valid
and unbound). Requires stapel-core 0.99.2.

- **Device rows follow the session.** `DevicePushToken.session_id` is set from
  the registering session (stapel-auth's `current_session` in-process,
  otherwise the `session_id` the client sends) and `user.session_revoked` for
  that session deletes the rows (new consumer, `schemas/consumes/
  user.session_revoked.json`). A signed-out handset stops receiving the
  account's pushes even when its unregister never arrived.
- **Installation id.** `POST devices/` accepts `device_id`: a new token from
  the same installation refreshes the same row, the installation's rows under
  other accounts are removed (account switch), and a token still live for
  another account is handed over instead of 409 when its row has the same
  `device_id`. A malformed id answers `error.400.invalid_device_id`. Responses
  and list items carry `device_id` and `session_bound`.
- **Unregister in the body.** `POST devices/unregister/` with `token` or
  `device_id` (`error.400.device_target_required` unless exactly one).
  `DELETE devices/{token}/` is kept and marked deprecated.
- **Push payload contract.** Every push carries `notification_id` (the feed
  row), `group`, `url` (canonical deep link), `badge` and `v` in `data`, the
  Android channel and the APNs badge/thread from the group; documented as
  `docs/push.json` (new contract artifact, drift-gated). The legacy link keys
  are still sent. Routing entries may name their link variable with `link`.
- The mock push provider records each message in
  `channels.push.mock_outbox`.

## [0.30.2] — 2026-11-20

Patch. No migration, no consumer edit. Requires stapel-core 0.99.2.

- **`error.400.too_many_ids` is core's key.** This package registered it with
  its own text, stapel-profiles with another, so an instance installing both
  failed core's stale-translation gate. Mark-read over 500 ids now answers
  core's key with `params` `{"requested", "limit"}`; the key is no longer
  registered or translated here.
- **Contract profile 2:** `docs/schema.v2.json` (stapel_tools.codegen
  `contract_profile=2`) beside the unchanged-profile `docs/schema.json`, for a
  native client generator.
- **Examples:** the feed's 200 example documented one item as the page; it is
  now the page envelope (core 0.99.2, plus an `unread_count` example) and the
  item carries a `data` example. Falsy examples (`all: false`,
  `unread_count: 0`) are kept by core 0.99.
- `errors.json` regenerated under core 0.99 (`error.429.rate_limit` text,
  `param_types`); the shape test accepts `param_types`.
- Gates: `tests/test_contract_profile2.py` on stapel-tools 0.84.0's
  `contract_gates` (the `test` extra and CI floor move to 0.84.0).

## [0.30.1] — 2026-11-13

### Added — types for the brick-wave companions (registry-only)

Eight built-in types (system group, push + email, each with its own letter,
every slot in all eight shipped languages). To the buyer / learner / rewarded
user: `delivery.shipment_status_changed` (`shipment_number`, `status`,
`tracking_number`; links `shipment_url`, `tracking_url`),
`courses.enrollment_activated` and `courses.completed` (`course_title`;
`course_url`), `courses.certificate_issued` (`certificate_number`;
`certificate_url`), `referrals.reward_granted` (`value` + `unit`, credits line
when `unit` is `credits`; `grant_ref` code line). To staff, sent by a host
subscriber on the producer's fact: `promotions.promotion_exhausted`
(`promotion_key`, `used`, `usage_limit_total`; `promotion_url`),
`inventory.stock_low` / `inventory.stock_out` (`purchasable_key`, `location`,
`available`, `threshold`; `stock_url`). Every link renders only when passed
and is declared telemetry. No producer lives in this package. The `llms.txt`
ceiling moves 6700 -> 7100 (measured 7089 with one-line intents).

### Added — `orders.refunded` (registry-only)

To the buyer when staff refund a paid order in full (stapel-orders emits
`orders.order.refunded` and requests this type): system group, push +
email, its own letter (`orders_refunded.html`), every slot in all eight
shipped languages. Reads `order_number`, `total`, `currency`; the CTA renders
only with `order_url`, which is declared telemetry. The `llms.txt` ceiling
moves 7100 -> 7200 (measured 7136).

## [0.30.0] — 2026-11-05

### Added — every letter in eight languages

The packaged gettext catalogues now cover every slot of every built-in type —
email subject, body and footer, SMS and push — in German, Spanish, French,
Italian, Dutch, Polish, Portuguese and Russian (204 strings each; de, fr, it,
nl, pl and pt are new, es grew from the three billing letters to all of
them, ru gained the moderation, feed, order and reservation types). Before,
account-security, privacy, workspace and billing mail fell back to English
for most of these readers. Host copy keeps precedence: a language pinned in
`TEXT`, a cached translation and the host's own `LOCALE_PATHS` all still
win over the packaged words.

New gate `tests/test_letter_catalogues.py`: full coverage per language, the
English `{placeholders}`, line breaks and markup in every translation, the
compiled `.mo` equal to its `.po`, and a letter of every type sent in every
shipped language with no slot left in English (spy on the resolved copy plus
the captured email, SMS and push).

### Fixed — an English echo no longer outranks the catalogue

- `translate.resolve` answers a key it lacks in the asked language with the
  default language's text, and that answer was cached under the asked
  language, where it beat the gettext step. A non-English cache value equal
  to the English source is now skipped.
- Django's merged catalogue lets an app listed earlier answer a shared msgid
  with itself (a REST framework catalogue maps "Username" to "Username" in
  Italian). When the merged answer is an echo, this package's own catalogue
  is read directly.

## [0.29.0] — 2026-11-05

### Added — dedup keys on notification requests

A `notification.requested` payload carrying `dedup_key` (stapel-core 0.95.3:
`request_notification(..., dedup_key=, dedup_ttl=)`) is delivered at most
once per `(notification_type, dedup_key)` within its window. The claim is a
`cache.add` in the default cache, made in `handle_notification_requested`,
the one function the in-process subscriber and `consume_notifications` both
call. A request without `dedup_ttl` gets `DEDUP_DEFAULT_TTL` (new setting,
86400 s); a delivery that raises releases its claim so a retry can send.
Requests without a key are untouched. New boot check `W007`: the default
cache is `DummyCache`, which remembers no claim. The stapel-core floor moves
to 0.95.3.

## [0.28.4] — 2026-11-05

### Added — reservation notices (registry-only)

Four built-in types for a reservations module (system group, push + email):
`reservations.booked`, `reservations.status_changed` and
`reservations.reminder` to the customer, `reservations.new_for_provider` to
the provider. Variables: `reservation_number`, `title`, `start_local`,
`timezone`, `status`, `reservation_url`. The CTA renders only when
`reservation_url` is passed, and it is declared telemetry. No producer lives
in this package.

### Added — community activity types (registry-only)

Three built-in types for a feed module, all in the `messages` group (the
recipient may switch them off): `feed.comment_received` (push + email),
`feed.reaction_received` (push; the producer debounces per target) and
`feed.new_post_from_followed` (push; off on the producer side by default).
Variables: `post_id`, `actor_id`, `post_url`. The email CTA renders only when
`post_url` is passed, and `post_url` is declared telemetry. No producer lives
in this package.

### Changed

Shorter `intent` lines for the dispatch, group and unsubscribe readers and the
base/footer templates, so the seven new types fit the existing 6700-token
`llms.txt` budget instead of raising it.

## [0.28.3] — 2026-11-05

### Added — order receipts (registry-only)

Two built-in types for a cart/checkout module, `orders.placed` and
`orders.status_changed` (system group, push + email). Variables:
`order_number`, `total`, `currency`, `status`, `order_url`. The CTA renders
only when `order_url` is passed, and `order_url` is declared telemetry. No
producer lives in this package.

## [0.28.2] — 2026-11-04

### Changed — a recipient without an address on a channel is INFO

"Skipped <type>/<channel>: no <channel> address for this recipient" logged a
WARNING for every OTP sent to an e-mail-only recipient of a type routed to
SMS as well. It is ordinary and now logs at INFO; the journal row is
unchanged, and a known account the contact mirror lost is still raised to
ERROR under `notification_skipped_no_contact`.

## [0.28.1] — 2026-10-22

### Fixed — the in-process subscription survives a bus reset

0.28.0 subscribed `notification.requested` on the bus instance through private
attributes (`MemoryBus._subscribers`, `RoutingBus._target_for`), so a bus
re-created by `reset_bus()` or emptied by `MemoryBus.clear()` stopped sending
until `ensure_in_process_consumer()` was called again. It now uses core's
public `subscribe_in_process` / `carries_in_process` (stapel-core 0.94.0, the
new floor), which outlive both; stapel-cdn's ref sync uses the same mechanism.

## [0.28.0] — 2026-10-22

### Fixed — a notification requested in a monolith is sent

`request_notification()` (stapel-core) publishes `notification.requested` on
the bus, and only the `consume_notifications` command read it. On the default
in-process bus no consumer process can run, so every OTP, receipt and
invitation returned True and nothing went out. `apps.ready()` now subscribes
the same handler to an in-process bus (`intake.ensure_in_process_consumer`,
idempotent, also resolves a routing bus's backend for the topic). It sends
after the publisher's transaction commits (`on_commit(robust=True)`): a
rolled-back request mails nobody and a failed send does not break the
caller's commit. The send runs synchronously in that process, in the
request; a broker deployment is unchanged.

### Fixed — an unsubscribe reaches the notification settings

stapel-profiles emits `profile.changed` as a comm action; only the legacy
`consume_profiles` topic command applied it, so a recipient who switched a
channel off or clicked unsubscribe kept getting mail. A
`@on_action("profile.changed")` handler now applies it through
`intake.sync_profile_preferences`, the function the command uses too.

### Fixed — cancelling an account closure turns notifications back on

`user.deletion_initiated` deactivated the contact and push tokens and nothing
reactivated them when the closure was cancelled. The initiation now stamps
the rows it pauses (`closure_paused_at`, additive migration 0013) and a new
`user.deletion_cancelled` handler reactivates exactly those, never a token the
push provider rejected. Both handlers log and drop a non-UUID `user_id`
instead of raising into redelivery. A contact sync clears the stamp.

### Added — the DSAR letters stapel-gdpr requests

`gdpr.dsar.received` (the subject's acknowledgement: answer-by date and
reference) and `gdpr.dsar.opened` (the privacy-queue owner's alert), auth
group, email only, en + ru copy. Before, both were dropped as unknown types
while stapel-gdpr recorded the acknowledgement as sent. The copy reads
`resolve_due_date`, which stapel-gdpr passes from 0.9.0. The llms.txt budget
goes 6400 -> 6600 for the two template entries.

## [0.27.1] — 2026-10-22

### Added — the declined-payment notice has a last-attempt variant

`billing.payment_failed` gains the copy slot `final_note` (en, ru, es). When
the caller passes `final_attempt: true` (stapel-billing 0.24.1 does, once the
provider has stopped retrying an invoice), the letter says this was the last
automatic attempt instead of "we will try again automatically", which by then
is false. Without the variable the letter is unchanged.

## [0.27.0] — 2026-10-15

### Fixed — a live push token is never moved to another account

`POST /devices/` with a token that is active for a DIFFERENT account now
answers `409 error.409.conflict` and leaves the binding where it is. A device
token is a bearer value: moving it on request let anybody who learned one take
that account's push routing (and aim their own notifications at its device).
The hand-over path is the previous account's own unregister (logout, or
`DELETE /devices/by-id/<id>/` from its device list). A binding the push
provider already rejected (`is_active=False`) still moves, with the audit line.

## [0.26.1] — 2026-10-14

### Fixed — a cached translation that lost its placeholders is not used

Measured on a client fleet: ten library keys were cached in every language
as design-mock fillers with their `{placeholders}` gone — every footer read
"(c) 2026 Service company", the code letter's subject carried no code. The
cache writer stores whatever the translate service returns, so the rows came
back after deletion. `_resolve_translations` now refuses a cached (or
gettext) value that carries a placeholder the source lacks, or none of the
source's placeholders, falls back to the source text and logs a WARNING
naming the keys. Dropping some placeholders (a translation that leaves out
`{company_name}`) stays allowed.

## [0.26.0] — 2026-09-20

Minor: the contacts-missing gauge declares how several workers combine. Floor
`stapel-core>=0.88.0`.

### Fixed — a count over this service's own rows, multiplied by the workers

`stapel_notifications_contacts_missing` is a count of rows in this service's
own table, so every worker that publishes it computes the same number. Under
multiprocess metrics without a declared mode `prometheus_client` emits one
series per pid, and summing across workers would report a contact gap N times
larger than it is — an alert for an outage that is not happening.

`livemostrecent`. Inert in a single-process deployment.

## [0.25.0] — 2026-09-19

Minor: a new model and its migration (`0012_parkeddispatch`), a new consumed
action, a new management command, a new system check.

### Fixed — the contact mirror had no way to be told, and no way to complain

`UserContact` is a projection of auth and was fed by exactly one event on the
pre-comm Kafka topic `stapel.auth.user-contact-changed`. Upstream, only the
change-my-address flow ever produced that event (closed in stapel-auth
0.44.0), so on a deployment where people sign in with Google the topic
carried nothing at all. Measured on a live fleet: 192 accounts with a
verified e-mail upstream, a mirror holding 41 rows — all of them relics of a
one-off import, none of them belonging to an account that still existed —
and twenty transactional letters, payment receipts among them, journalled as
`skipped: no email address for this recipient` over thirty days. No alert, no
metric, no repair path. Every individual component was working as written.

Three things now stand where nothing did (`contact_gap.py`):

- **`@on_action("user.contact.changed")`** — the apply half of the
  projection, on the transactional outbox like every other fact this fleet
  moves. Idempotent upsert; an empty address CLEARS the mirror rather than
  being read as "no information", because an account that gave up an address
  must stop being written to there. `manage.py consume_contacts` still reads
  the legacy topic for a deployment that has not caught up; both land in the
  same upsert.
- **It shouts.** A skip for an account that exists upstream (i.e. one
  carrying a `user_id` — the unauthenticated passcode case stays quiet) logs
  ERROR under the stable fingerprint `notification_skipped_no_contact`,
  rate-limited per (type, recipient) with the suppressed count on the next
  line that gets through. Never an address, a name or a body.
- **It is measurable.** `notifications_contacts_missing` — address-less skips
  in the last 24 hours — is published as a gauge and printed by the reconcile
  command, so the condition has a number to threshold instead of a log line
  somebody has to think to grep for.

### Added — `manage.py notifications_reconcile_contacts`

`[--dry-run] [--since …] [--resend-skipped] [--page-size N]`. Walks the
`auth.contacts_page` comm Function (stapel-auth 0.44.0, keyset-paginated) and
upserts the mirror idempotently. Prints counts only — created / updated /
unchanged / missing-upstream — because an operator running this during an
incident is usually pasting the output somewhere, and a repair tool that
prints its subjects' addresses makes that paste a disclosure.

It never deletes a row the source did not mention. A contact missing upstream
is either an erasure (which has its own event and its own receipt) or a
`--since` window that did not include it, and a reconciler that deletes on
the strength of "I did not see it" is how a repair tool becomes an outage.
The count is reported instead.

### Added — parked dispatches, and the honest limit on re-sending

Should a transactional mail skipped for a missing address be re-sent when the
address arrives? Yes — but it cannot be re-sent *from the journal*.
`NotificationLog` records that a letter was skipped and never the letter, and
`telemetry.py` exists to keep it that way: for this library's own built-in
types the caller's variables are a passcode, a sign-in link with its token,
and an initial password. Re-sending from the journal would mean storing those.

So the **request** is parked, not the letter. `ParkedDispatch` keeps the
`process_notification` arguments of a skipped dispatch for the narrow
allowlist `STAPEL_NOTIFICATIONS["RETRY_ON_CONTACT"]` (default: a
"your thing is ready" and the payment family) and
`--resend-skipped` replays each **once**, inside
`RETRY_ON_CONTACT_WINDOW_HOURS` (default 72); older rows are deleted unsent
and counted. A replay flips the original journal row to `sent` with
`data.resent_from_skipped` rather than appending a second row, so "did this
customer get their receipt?" keeps a single answer, and the parked row's
deletion in the same transaction is the idempotency. A provider that is
reached and refuses leaves the row parked to try again; a dispatch that
reaches no channel for a reason an address cannot fix drops it.

`checks.E008` refuses a boot whose allowlist matches a security-class type,
and `is_retry_eligible` refuses it again at runtime, because a check can be
silenced. There is nothing to gain either way: a passcode that could not be
delivered when it was minted has expired long before an address arrives.

`ParkedDispatch` is wired into the rest of the account life cycle like every
other user-keyed table here — erased with its subject (`parked_dispatches` on
the receipt), re-parented on `user.merged` (it is this module's own row and
the same person is still owed the letter), and exported as metadata only,
never its `request`.

## [0.24.0] — 2026-09-18

Minor: the erasure protocol is core's, not this module's copy of it.

`apps.ready()` now calls
`stapel_core.gdpr.register_gdpr_owner("notifications", ("account",),
erasure.erase_subject)`. That one call subscribes `gdpr.erasure.requested`,
`gdpr.owner.probe` and the deprecated `user.deleted`, builds the receipt
inside the erasure's transaction with a deterministic `receipt_id`, stays
silent for a subject type this module does not claim, logs and drops a
malformed payload, and answers the probe from the subscriber that erases.

`actions.handle_erasure_requested`, `actions.handle_owner_probe`,
`actions.handle_user_deleted`, `actions._receipt` and the two local payload
schemas are deleted. Nothing about the erasure itself changed: the same
`erase_account` destroys the contacts, push tokens, settings and delivery
claims and anonymises the log rows, in the same order and with the same
counts, under the same owner name `notifications` — receipts and
`ErasurePart` rows are keyed by that name, and renaming it would orphan every
row an orchestrator already holds.

**Why it matters in a service.** Core's provider bridge answers
`gdpr.erasure.requested` for a registered `GDPRProvider` that nothing else
answers for. A library that ALSO hand-wrote the protocol made the bridge's
decision an app-level guess (`gdpr.W012` at core 0.85.1): it yields for every
section that app registers, whether or not the hand-written handler speaks for
that one. One registration makes the question exact, and `manage.py check` on
this module's settings now reports neither `gdpr.W012` nor `gdpr.E011` —
pinned by a test, alongside one fan-out writing exactly one receipt per part.

`erasure.erase_subject` takes the protocol's third argument (`workspace_id`,
accepted and ignored — these rows are not partitioned by workspace) and
answers `None` for an unclaimed subject type instead of raising `KeyError`:
`None` is what receipts nothing.

Floor: `stapel-core>=0.85.1`.

## [0.23.1] — 2026-09-17

Patch: delete this module's copies of `gdpr.section.erased` and
`gdpr.owner.alive`. They were refusing other owners' receipts.

`stapel-core` owns both facts and has shipped schemas for them since 0.81.0.
This module's copies pinned `owner` to `{"const": "notifications"}` and
required `owner`, `subject_type`, `subject_key` and `counts`, which core leaves
optional.

`stapel_core.comm` registers one schema per action name for the whole process,
so in any service that loaded this copy it became the contract for *every*
emitter — and a receipt from `identity_mirror:<service>`, or from any owner but
`notifications`, was rejected. The receipt is emitted inside the erasure's own
transaction, so the rejection rolled the erasure back while the orchestrator
counted a success. Confirmed by `stapel_core.comm.E010` at core 0.82.2.

Tests validate against the owner's schema now, which is the one a service
actually loads. Floor moves to `stapel-core>=0.81.0`.

## 0.22.0 — 2026-09-16

Minor: four defaults that worked, looked fine and lied. One migration
(0011, expand-only, nullable). Two new boot checks. Two settings lose their
default and are now required when a channel that renders them can deliver.

### Fixed

**A deployment no longer inherits this framework's identity.** `COMPANY_NAME`
defaulted to `"Stapel"` and nothing reported it — so a deployment that never
set it sent passcodes whose subject line, header wordmark (text, whenever
`LOGO_URL` is empty, which is also the default), copyright, consent sentence
and SMS body all named a vendor the recipient has never heard of. That is the
shape of a phishing mail and it teaches recipients to distrust the real one.
`GATEWAYAPI_SENDER` was worse: it is the alphanumeric sender id an SMS
arrives from, which on most handsets becomes the permanent thread title, and
the same provider raises loudly for a missing `GATEWAYAPI_TOKEN` — so its
silence read as "this one is fine". Both now default to `""` and
`notifications.E007` refuses the boot when a channel that renders them can
actually deliver. Error rather than warning, and not gated on `DEBUG`: a
warning is exactly what a default like this survives.

`COMPANY_ADDRESS` keeps its empty default but now OMITS the footer paragraph
instead of rendering an empty block. The unsubscribe footer's company link is
guarded the same way — it used to emit `href=""`.

**An unsubscribe that cannot be clicked is no longer offered.** With
`FRONTEND_URL` empty the URL was built as a bare path and became the
`List-Unsubscribe` header — not a valid RFC 2369 URL without a scheme, and a
dead relative href in the visible footer. The letter advertised one-click
unsubscribe, `List-Unsubscribe-Post` included, and honoured none of it. Both
the header and the footer link are now omitted unless the base is absolute,
and `notifications.E006` names the condition at boot for a deployment that
routes unsubscribable mail to email without one.

**The translation cache missed per key instead of per key AND language, so
running this package's own documented command was what broke translation.**
`manage.py sync_translations` populates every key in `LANGUAGES` (default
`["en"]`). After it, a Russian render found the key present, skipped the lazy
`translate.resolve` entirely, fell through to the built-in English — and
mailed English to every Russian recipient while the journal recorded
`language="ru"`, because that column records what was ASKED for, not what was
rendered. A deployment that skipped the recommended step worked; one that
followed the docs did not. The miss check is now per `(key, language)`, and
the resolve result MERGES into the cached row rather than replacing it (which
would have dropped the English the final fallback reads). Covered by a
two-language regression test with a journal assertion.

**A push row says how many handsets it reached.** Push is the one channel
whose `deliver` returns True having sent nothing — a recipient with no
registered device — and that is deliberate and stays: the in-app feed IS this
journal (`status="sent", channel="push"`), so returning False would delete a
web-only user's feed item to make a number honest. The number is made honest
the other way. `NotificationLog.device_count` records it; `0` means "in the
feed, on no handset"; the `NOTIFICATION UNDELIVERABLE` escalation now reads
it, so a push-only type to a web-only user stops suppressing the alarm; and a
dashboard can split "is it in the feed" (`status`) from "did it leave the
building" (`device_count > 0`). NULL on every other channel and on rows
written before this release — never back-filled to `0`, which would claim
knowledge we do not have. The exception is now documented next to the rule it
breaks, in `channels/registry.py`'s `Deliver` contract and in MODULE.md.

### Not changed

The `BRAND_*` palette keeps its defaults. A vendor palette that looks
unstyled is a cosmetic default, not a claim about who sent the message.


## 0.21.0 — 2026-09-16

Minor: the provider env vars this package documents now actually work, and
only for the names it ships. Requires stapel-core >= 0.70.0 (floor raised
from 0.26.0). No migration, no schema change, no template change.

### Fixed

**`EMAIL_PROVIDER` and its three siblings stop being documented variables
that do nothing.** They are `import_strings`, so stapel-core treated them as
implicitly env-closed. That is right about the threat — anything able to set
a variable in the pod would otherwise name an arbitrary dotted path and
choose the class that receives every passcode — and wrong about the need,
because picking a mail backend per environment is what an environment
variable is for. Closing the door did not make deployments stop wanting it:
a fleet was found on 2026-09-16 with `os.getenv('EMAIL_PROVIDER', 'mock')`
hand-written into its own settings module, so the variable worked there and
nowhere else while `stapel_core.conf.W001` truthfully reported it ignored —
and reading that warning as "so mail is going nowhere" was backwards, since
mail was going out to real customers. A documented surface that lies is
worse than either honest answer.

`PROVIDER_ENV_ENUM` declares each key's vocabulary as its own channel
registry, so the environment may name `resend`, `smtp`, `mailgun`, `mock`,
`unconfigured`, `twilio`, `gatewayapi`, `fcm` — and may NOT name a dotted
path, which stays in the settings module where only the project can write
it. The vocabulary is derived from `channels/*.py::_PROVIDERS` rather than
copied, so a provider added there is selectable the same day and a retired
one stops being accepted without anyone editing `conf.py`.

Note which way the security property moved: `EMAIL_PROVIDER=
myattacker.providers.Exfiltrate` used to be silently ignored, and now
RAISES. The attacker still cannot choose the class; the operator now finds
out. `stapel_core.conf.E003` reports a rejected value at `manage.py check`,
and W001 correctly falls silent for these keys, so the two checks never
contradict each other.


## 0.20.0 — 2026-09-16

Minor: three new notification types, a second mandatory group, and the
`_should_send` literal that made the group necessary. No migration, no schema
change, no API change.

### Added

**Three billing letters — upstream for stapel-billing 0.14.0.**
`billing.payment_succeeded` (the receipt: amount, what was bought, the period a
subscription covers, the provider's invoice link), `billing.payment_failed` (a
declined card, with the bank's reason in words and a link to the billing page)
and `billing.subscription_ending` (the letter a `cancel_at_period_end`
subscriber is owed, naming the date access actually stops). Email only and
transactional: a receipt is a document somebody keeps and forwards to an
accountant, which is what mail is and a push is not.

Copy for all three is in `translation_keys.NOTIFICATION_KEYS` (en) and in this
package's own `locale/ru` and `locale/es` catalogues — new for `es`, which this
package did not ship before. A deployment with no translate service now sends
these three in Russian and Spanish out of the box.

The producer is stapel-billing, which subscribes to its own `payment.completed`
/ `payment.failed` / `subscription.changed` facts. It was found (a client fleet,
2026-09-16) that nothing anywhere had ever done so: six real charges, every one
dispatched correctly through the outbox, no notification of any kind, and
`notifications_notificationlog` holding no payment type at all.

**A second mandatory group, `billing`.** Mandatory like `auth` — a receipt for
money the platform took is a record the payer is owed, and somebody who turned
`email_system` off asked not to hear about features, not to stop being told when
their card is charged. Not `auth` either: borrowing that group's mandatory-ness
would put payment mail under a security classification that decides other things
(`is_security`, the E002 demotion check) which a receipt has no business
inheriting. Mandatory groups mint no preference field (`valid_pref_fields`
iterates `UNSUBSCRIBABLE_GROUPS` only), so this needed no column and no
migration.

### Fixed

**`_should_send` asks `MANDATORY_GROUPS`, not the string `"auth"`.** The
literal was correct while `auth` was the only mandatory group and silently
wrong the moment a second one existed: `billing` would have been suppressed for
every recipient who had ever switched off system mail — receipts withheld from
exactly the people who once unticked a box about product news. Behaviour for
every existing type is unchanged; `auth` is still in the set.


## 0.19.2 — 2026-09-14

Patch: docs only, no code change.

### Fixed

**`docs/schema.json` regenerated against stapel-core 0.68.1.** The committed contract was
still emitted against core 0.30.1 (this module's venv was that stale); core changed the
`StapelError.error_language` field description between those versions (`error_language`
now reads "The language `error` is written in (e.g. 'en', 'ru')," in place of the older,
truncated "Active Django locale `error` was rendered in (e.g"). That left
`tests/test_contract.py::test_matches_monolith_notifications_slice` red against a freshly
regenerated example-monolith aggregate, which emits from the current fleet core. Refreshed
the venv to stapel-core 0.68.1 (already inside this package's declared
`>=0.26.0,<1.0` range — no floor change needed), ran `make contract`; only that one
description string moved in `docs/schema.json`. No route, error key, capability, template
or migration changed — `make check` is green.

## 0.19.1 — 2026-09-02

Patch: one state-only migration, no schema change, no API change.

### Fixed

**Migration 0010 catches the model state up to 0009's field.** 0.18.0 added
`NotificationLog.read_at` with a `help_text` on the model but not in migration
0009, so the migration state and the model disagreed about a DB-inert
attribute. Harmless at runtime — `help_text` never reaches the database — but
every HOST that gates its tree with `makemigrations --check` failed with a
phantom `AlterField` it could not write anywhere sane (the missing migration
belongs to this package's tree, not to the host's). Found by a client fleet's
current-version bump wave; the fix is the migration this release carries and
nothing else.

## 0.19.0 — 2026-08-30

Minor: `user.merged` is answered. No migration, no API change — one new subscriber in `actions.py` and one new consumes
contract.

### Added

**`user.merged` — the bell, the device and the preferences follow the person.** stapel-auth folds an anonymous guest
into an existing account on sign-in and then DELETES the guest row. Nothing in this module is an FK — every user column
is a bare `UUIDField` — so those rows were never cascaded away. They were *stranded*: addressed to an account that can
no longer sign in, invisible to the person who owns them, and never erased, because no erasure was ever requested for
them. The person signed in and their bell was empty, their handset stopped receiving pushes, and the preferences they
had set moments earlier were gone. Nothing raised, nothing retried, nothing was logged.

stapel-core 0.52.1 turns that silence into a system-check ERROR (`stapel_core.lifecycle.E001`): `user.deleted` and
`user.merged` are the two halves of an account's life cycle, they reach the same tables through the same registry, and
an app that subscribes to one and not the other is not neutral about the other — it has a wrong answer for it.

Four models carry a user here, and they deliberately do **not** all move the same way:

- **`NotificationLog` — re-parented.** The feed is the person's own history and their unread count. `user_id` carries
  no uniqueness, so this is a plain bulk update; a read marker is not touched, because a merge is not a read.
- **`DevicePushToken` — re-parented.** The same physical handset is now the survivor's. `token` is unique across the
  whole table rather than per user, so two rows for one device cannot exist and nothing can collide. A token
  soft-deactivated by a closure grace period moves in that state — `is_active` is not about who owns it.
- **`UserNotificationSettings` — the survivor wins.** `user_id` is the PRIMARY KEY: one row per person, and a merge is
  exactly the case where both accounts have one. An account's settled choices are not overwritten by a guest session's,
  so the guest's row is dropped. It is carried over only when the survivor has no row at all — there it is the person's
  most recent explicit choice, and the alternative is silently reverting them to defaults.
- **`UserContact` — dropped, never carried.** Also PK'd by `user_id`, and the tempting symmetry is wrong: this table is
  a *projection of auth*, not this module's data. The survivor's address arrives on their own contact sync and is
  authoritative. Re-parenting a guest's row onto an account with no synced contact yet would file a stale address under
  the survivor's id and then WRITE to it — a person's notifications sent somewhere they do not own. A projection is
  repaired by its source, not by a consumer's guess.

`NotificationDelivery` and `TranslationCache` name no user. Claims are keyed by `(event_id, channel, recipient,
template_version)` — the address, which a merge does not change — so there is nothing there to move and no double-send
to cause. `tests/test_user_merged.py` pins that too, because "untouched" is a decision, not an omission.

- **Idempotent.** A redelivery finds nothing left under the guest and reports zeroes.
- **No retry raise**, unlike the modules holding a real FK to the user table: a `UUIDField` needs no user row to exist
  before it can be written, so there is no "survivor not projected here yet" case to redeliver for.
- **A malformed id never raises.** `UUIDField` answers `"not-a-uuid"` with `ValidationError`, which is **not** a
  `ValueError` — the live defect class this fleet keeps rediscovering. The whole transfer is one `transaction.atomic`,
  so a payload that only fails on the second table leaves the first one untouched rather than half-moved.

Schema: `schemas/consumes/user.merged.json`. Merge policy table: MODULE.md §7a.

## 0.18.0 — 2026-08-26

Minor: read state for the feed. One nullable column, one endpoint, one number on the page envelope, one more signal
type on the stream that already existed. Migration `0009_notificationlog_read_at` (expand-only: a nullable column plus
a partial index over the unread rows).

### Added

**`read_at` on the feed row (`datetime | null`).** The feed could not be rendered honestly: `NotificationLog` recorded
what was *sent* and nothing else, so no client could tell an arrived notification from one the person had already
looked at. Every bell in the fleet therefore either invented a local "seen" set — wrong the moment the account is open
on a second device — or showed a badge that never cleared. Null is unread, and unread is the state every row is born
in. Only feed rows (`status="sent"`, `channel="push"`) are ever read; a failed delivery was never shown to anybody.

**`unread_count` on the feed page envelope.** The badge value, counted over the WHOLE feed rather than the page, and
answered by the same request that fills the list — a badge fed by a second endpoint disagrees with the rows under it
for one round trip, including the round trip right after marking something read. A partial index on the unread rows
keeps it off a scan of the recipient's whole journal.

**`POST notifications/api/v1/feed/read/`** — `{"ids": [...]}` (at most 500) **or** `{"all": true}`, exactly one, and
answers `{"marked": n, "unread_count": n}`.

- **Idempotent by construction.** The write is `filter(read_at__isnull=True).update(read_at=now)`, so a repeat marks
  nothing, reports `marked: 0`, and leaves the original timestamp alone. `marked` is what CHANGED, not what was asked
  for — which is the number a client on a flaky connection can retry against.
- **The caller's own rows, and no oracle.** An id belonging to somebody else is indistinguishable from an id that
  never existed: not matched, `200`, `marked: 0`. A per-id `404` would let a caller count up which notification ids
  exist, and the recovery is the same either way — re-read the feed.
- **A request has to say which it means.** Neither target and both targets are the same 400,
  **`error.400.read_target_required`** (remediation `fix_input`): a "mark all read" button that lost its flag must not
  look like a feed that was already read. More than 500 ids is **`error.400.too_many_ids`** — a bound on the `IN (...)`
  this endpoint can be made to build; a client with more than that to clear means `all: true`, one `UPDATE` whatever
  the size. Both keys ship en/ru/es.
- **Guests may call it**, same stance as the feed itself: an empty feed, a write that matches nothing,
  `{"marked": 0, "unread_count": 0}` — no special case in a bell that renders for every session.

**`notification.read` on `notifications:user:<id>`**, v1 envelope, beside the `notification.new` this stream already
carried. Payload `{ids: [...], all: bool, unread_count: int}`: the rows that just moved, and the badge value that is
now true. `all: true` travels instead of the ids when the whole feed was cleared — a frame is not the place for
somebody's entire history, and a client reading `all` knows more than a long list would tell it (rows it never loaded
are read too). Emitted only when something actually changed; a no-op frame is how two open tabs start correcting each
other in a loop. Best-effort like its sibling: the columns are the truth and `GET feed/` still reports them, so a
dropped frame costs a stale badge until the next page read, never a wrong write.

**Read state is in the GDPR export.** `read_at` is a record of what the person DID — opened their feed and cleared
these rows — not of what we sent them; the journal slice would be incomplete without it.

## 0.17.3 — 2026-08-26

- The contract no longer describes the machine that emitted it. `_codegen_settings` joins `stapel_translate` to
  INSTALLED_APPS whenever it is importable (so the cross-library i18n loop stays testable), and the error registry is
  process-global — so `docs/errors.json` and `docs/errors.<lang>.md` carried six `stapel_translate` keys emitted from
  the workspace venv and absent from a `pip install stapel-notifications` CI run. That is what actually failed the
  0.17.0, 0.17.1 and 0.17.2 publish jobs. Emission and both drift gates now run inside `scoped_error_registry()`
  (owners: this module and stapel-core), a new gate rejects a foreign owner in the committed artifact, and the emitted
  triad is byte-identical with and without the sibling installed. Those keys are documented in stapel-translate's own
  errors.json.

## 0.17.2 — 2026-08-26

- Contract docs regenerated for the 0.17.1 release: `docs/{capabilities,templates,llms.txt}` still carried 0.17.0's
  version and surface, so the publish job's drift gate rejected the tag. `make contract-check` is now part of `make check`
  and of the pre-commit hook whenever `pyproject.toml` is staged, so a version bump without `make contract` cannot land.

## 0.17.1 — 2026-08-24

- The test suite declares what it needs: a `test` extra (`.[realtime]` + `channels[daphne]` + pytest stack); CI and
  the publish job install it instead of a hand-kept list. 0.17.0 never reached PyPI because `channels.testing`
  imported daphne, which nothing had declared.


## [0.23.0] — 2026-09-17

### Changed — `view_` on a delivery log no longer means every address and every letter

Every admin here declared `list_display` and `search_fields` and neither
`fields` nor `exclude`, so the detail page rendered every column — and in this
app the columns ARE the personal data: who was written to, and what was said
to them.

A fleet audited on 2026-09-16 wanted to give its operators a read of the
delivery log — "did the receipt go out, did it bounce" — without handing them
every customer's address and the text of every letter. It could not: the
permission is called `view_notificationlog` and there was no way for a fixture
to mean less than all of it. So it granted nothing, and the operators got
nothing.

`PERSONAL_FIELDS` per admin, excluded from the detail view by default:

* **NotificationLog** — `recipient`, `title`, `body`, `data`
* **NotificationDelivery** — `recipient` (the table answers "why was a
  redelivery suppressed" from the event and the state; the address is not
  needed to read it)
* **UserContact** — `email`, `phone`, `telegram_chat_id` (what is left is
  "does this account have a contact route, is it active")
* **DevicePushToken** — `token`, which is a credential for reaching a
  person's device

They leave `list_display` and `search_fields` too. Printing an address in a
results table is the same disclosure as printing it on a page, and searching
BY one is worse — it confirms a guess. `user_id` reaches the same rows.

Delivery STATE stays: channel, state, template version, status, timestamps.

A host that has decided its staff may see addresses subclasses and narrows the
tuple — a reviewable line in that deployment rather than a silent consequence
of a permission name.

## [Unreleased]

## [0.17.0] — 2026-08-24

Minor: two new endpoints and one new stream. No schema change, no migration.

### Added

**`GET devices/` — the read that lets a push toggle tell the truth.** The
device registry was write-only, so no client could answer "is push on for this
device?". Every toggle in the fleet therefore rendered OFF on mount whether or
not the device was registered, and — having no token in memory after a reload —
switching it OFF sent no request at all while telling the person push was
disabled. The server kept sending. That is a trust defect, not a polish item,
and half of its fix had to be here.

The list returns the caller's own devices, most recently registered first:
`id`, `platform`, `is_active`, `created_at`, `last_seen`, and
`token_fingerprint`. **The raw token is never echoed** — it is a bearer
credential for that device's push channel. A client identifies its own device
by hashing the token it already holds (SHA-256, hex) and matching the
fingerprint: the digest is stable, not reversible, and visible only to the
account the device belongs to. Inactive rows (a token the provider rejected)
are listed and flagged rather than hidden — hiding them renders the toggle ON
for a device that receives nothing. `last_seen` is the last *registration*, not
the last delivery; clients re-register on launch, so it reads as "when this
device last announced itself".

**`DELETE devices/by-id/{id}/`** — unregister a row read from the list, by the
identifier the list handed out, without ever holding that device's token
(which a client cannot, for any device but the one it is running on). Scoped to
the caller: somebody else's id answers 404, like an id that never existed. New
error key **`error.404.device_not_found`** (remediation `verify` — re-read the
list; the id is stale), deliberately distinct from
`error.404.token_not_found` so a client is not sent looking for a token it
never sent. The token-keyed `DELETE devices/{token}/` stays as it was.

**The feed is live — `notifications:user:<user_id>`.** A `sent` push delivery
now emits the `notification.new` Signal on the recipient's own ephemeral
stream, from `transaction.on_commit`, carrying the feed row field-for-field as
`GET feed/` returns it (`id`, `notification_type`, `title`, `body`, `data`,
`created_at`) — so a client parses one type whichever way the item arrived.
Socket: `ws/notifications/inbox`, read-only, no user segment in the route (the
stream key comes from the authenticated scope). Consumer built on
`stapel_realtime.EphemeralStreamConsumer`; nothing here implements a socket.

**Realtime is an optional extra (`[realtime]`), and that is the decision.**
Unlike stapel-chat — whose product *is* the socket, and which depends on the
substrate outright — this module's product is a delivered notification plus a
REST feed, both complete without one. So emitting stays free and unconditional
(`stapel_core.comm.signal()` is stdlib and a silent no-op with no transport
configured: an HTTP-only host pays nothing and behaves exactly as before),
while *serving* the socket costs the extra. The route is resolved lazily from
`routing.websocket_urlpatterns`, so a host without it never loads an ASGI
stack. Hosts that do not install it should poll `GET feed/` — MODULE.md
§ "Live feed" gives the interval and the reasoning rather than leaving it to
each client to guess.

New boot check **`notifications.W006`**: `stapel_realtime` installed with no
`STAPEL_COMM["SIGNAL_TRANSPORT"]` — the socket accepts clients and is
permanently silent. The half-configured middle is the only state worth
warning about; no substrate at all is a supported deployment.

### Changed

- `llms.txt` budget 6000 → 6400 for the two device operations and the
  substrate's entry in `requires`.
- The test harness resolves `channels` to the installed Django Channels rather
  than to this repo's own `channels/` package, which shadows it whenever the
  repo root is on `sys.path` (`conftest._unshadow_channels`). Without that,
  `import channels.db` fails here in a way that reads exactly like a missing
  dependency and is not one.

## [0.16.0] — 2026-08-24

Minor: a schema change (one additive column) and a new extension point.

### Added

**The channel set is a registry — `STAPEL_NOTIFICATIONS["CHANNELS"]`.**
`routing.py` was always open: a host registers a notification TYPE and no fork
is needed. The channel that type was delivered ON was the opposite — an
`if/elif` over four hardcoded names in `services._dispatch`, mirrored by two
more chains for "who is the recipient" (`_get_recipient`) and "which rendering
is being claimed" (`_template_version`). An in-app feed, a webhook, a chat
gateway: upstream patch, or a reimplementation of `process_notification` that
loses the preference gate, the delivery claim and the journal with it.

`CHANNELS` merges **over** the four built-ins, last-wins per name — the same
canon as `TYPES`. A value is a `Channel`, a dotted path to one, a bare
`deliver(msg) -> bool` callable, or `None` to switch a built-in off. Readers:
`get_channel()`, `channels()`, `registered_channels()` in
`stapel_notifications.channels.registry`. Each built-in's dispatch half now
lives with its provider (`channels/email.py` renders the letter,
`channels/sms.py` picks the SMS copy, …) instead of in a chain that had to
know all four.

**A registered channel opts out of nothing** — the point of doing it this way
rather than handing hosts a `send()` hook. The recipient's preference, the
per-`(event, channel, recipient, template_version)` delivery claim, the
`NotificationLog` row and the telemetry allowlist wrap a host channel exactly
as they wrap email; the tests pin each one.

**And the recipient gets a real switch for it.** The `<channel>_<group>`
preference pairs are now derived from the registry
(`services.valid_pref_fields()`) rather than a literal, and
`UserNotificationSettings` grows a `channel_preferences` JSON map for channels
with no concrete column — a host cannot add a column to a library model, and
`_should_send` deliberately refuses to send on a preference it cannot read, so
without this every host channel would have been undeliverable by construction.
`consume_profiles` syncs those switches alongside the built-in ones.

New boot check **`notifications.E005`**: a `CHANNELS` entry that does not
resolve is every notification routed to it silently undelivered.

### Changed

- **`notifications.E004` now means "routed to a channel registered nowhere"**
  (it meant "no `<channel>_<group>` field on the model"). Same defect, stated
  in terms of the thing a host can now fix: register the channel and it gains
  both a dispatcher and a switch. A built-in the host explicitly disabled with
  `None` is reported too — deliberately undeliverable is still undeliverable.
- CI runs the Django floor (5.1, 5.2) the dependency graph declares, instead
  of latest only.
- `llms.txt` budget 5800 → 6000 for the new extension point and its reader.

### Migration

`0008_usernotificationsettings_channel_preferences` — one additive JSON
column, defaulted, expand-only. A deployment that registers no channel of its
own sees no behaviour change at all: the built-ins are the same four, with the
same preferences, the same providers and the same journal.

## [0.15.0] — 2026-08-23

Minor, not patch: two new consumed actions, two new emitted ones (this module
published none before), and an erasure that now reaches rows it used to miss.
No setting moved.

### Added — the owner stops being silent

This module has erased on `user.deleted` since the beginning and has never
said so. stapel-gdpr's orchestrator does not self-certify: an `ErasurePart`
with no receipt keeps the request in `erasing` until it times out thirty days
later, which is exactly what an owner whose consumer was never deployed looks
like. That is the "silent owner" a client inventory found.

`actions.handle_erasure_requested` consumes stapel-gdpr 0.5.0's
`gdpr.erasure.requested` and answers `gdpr.section.erased` with the
`correlation_id` it was asked with and the **counts** of what it removed,
emitted in the same transaction as the erasure. `user.deleted` receipts too
for as long as gdpr keeps emitting it (through 0.5.x); the orchestrator flips
the part once and ignores the second, so the two paths cannot disagree.

`actions.handle_owner_probe` answers `gdpr.owner.probe` with
`gdpr.owner.alive {owner, subject_types}` **from the same module** — that
co-location is the point of the probe: it makes "alive" evidence that the
erasure path is consumed rather than that a container is running. It is what
`gdpr.W006` and `GET /gdpr/api/v1/owners/health` read.

### Fixed — the delivery ledger kept the address an erasure had removed

`NotificationDelivery` rows are keyed by the raw `recipient` address and carry
no `user_id`, so the account erasure never touched them: after a person was
erased, their email address and phone number were still sitting in the claim
ledger. They cannot be anonymised — the address is part of the claim's
uniqueness constraint — so `erasure.erase_account` looks them up through the
contact row **before** destroying it, and deletes them. A resurrected claim
cannot cause a re-send: the contact it addressed is gone in the same
transaction.

`NotificationLog.error_message` is now cleared with the rest of the journal's
person-quoting columns. A transport's failure reply routinely quotes the
address back ("550 no such user &lt;...&gt;"), so leaving it was leaving the
recipient in a row the code claimed was anonymised.

### Added — `erasure.py`, one implementation for every caller

The in-process provider, the deprecated `user.deleted` subscriber and the new
erasure subscriber all land in `erasure.erase_account`, so a deployment cannot
get a different erasure depending on which participation mode it happens to
use. The journal stays anonymised rather than deleted, for the reason it
always was: a delivery audit trail with a hole in it is not an erasure, it is
a missing record.

New contracts: `schemas/consumes/gdpr.erasure.requested.json`,
`schemas/consumes/gdpr.owner.probe.json`,
`schemas/emits/gdpr.section.erased.json`, `schemas/emits/gdpr.owner.alive.json`.

## [0.14.0] — 2026-08-21

### Added — moderation notification types (stapel-moderation upstream)

`stapel-moderation` (tasks/stapel-moderation-design.md) is a target-generic
moderation queue built on top of this library's `request_notification` seam,
not on its own templates/SMTP. Its "mandatory upstreams" section (§16.3)
named three notification types this registry did not have and one existing
type that could not carry a DSA-compliant decision letter; this release adds
all four, registry-only — no producer lives in this package, the same shape
as `report_reviewed`/`listing_blocked` before their first caller landed.

- **Three new types**, `"system"` group / `push`+`email` channels, same as
  their `report_reviewed`/`listing_blocked` siblings:
  - `moderation.report_received` — receipt to the person who filed a report
    (DSA Art. 16(4)). Caller variables: `target_label`, `case_ref`,
    `notifications_chat_url`.
  - `moderation.sanction_issued` — the decision that acted on an account,
    with its statement of reasons and appeal path (DSA Art. 17). Caller
    variables: `sanction_kind`, `reason_label`, `expires_label` (additive —
    an indefinite sanction omits it), `appeal_url`.
  - `moderation.appeal_resolved` — the outcome of an appeal to the appellant
    (DSA Art. 20). Caller variables: `outcome_label`, `appeal_note`. No
    link: unlike its siblings this letter carries no
    `notifications_chat_url`, so its template has no CTA button.
- **`listing_blocked` gains `reason_label` and `appeal_url`** — until now
  neither existed on this type (`translation_keys.py`), so a blocked
  listing's owner got no statement of reasons and no appeal path, which
  Art. 17 requires. Both are additive, same rule as `workspace.invitation`'s
  `role_name`: omitting them renders byte-identical to before this release.
  The routing entry also gains `"telemetry": ["appeal_url"]` (and the same
  on `moderation.sanction_issued`) — without it the link would be dropped
  before it ever reaches `NotificationLog.data`
  (`telemetry.telemetry_keys()` is deny-by-default; declaring it does not
  exempt a token-bearing URL from the credential-shape sieve, it only lets
  a plain link through).
- None of the four route to `telegram`: the built-in catalog still routes
  nothing there (0.13.0's posture stands), and nothing in the moderation
  design calls for it.

No model or migration change; `docs/{templates,capabilities}.json` and
`docs/llms.txt` regenerated (`make contract`) for the four new/changed
routes.

## [0.13.1] — 2026-08-21

### Added — the CONFIG.MD that `pyproject.toml` has been shipping all along

`[tool.setuptools.package-data]` has listed `CONFIG.MD` since this package
started declaring package data, and the file has never existed. Every wheel was
therefore missing a file it declared, `stapel-config-lint` reported `CFG000`
("no CONFIG.MD at the root — the config registry does not exist, so CFG002 and
CFG003 cannot run at all"), and `config_manifest.locate_lib_config_md` returned
`None` for this module — so a generated project's aggregated root registry knew
nothing about the settings that decide who sends its passcodes. Every sibling
already ships one.

It is written from the actual `conf.py` surface, not from prose: all 31 keys of
`DEFAULTS`, one row each, with type, source, purpose, required and default,
under the `## stapel-notifications` owner heading `stapel-config-manifest`
aggregates on. Grouped as channel providers / provider credentials /
notification registry and policy / branding / delivery and i18n tuning, plus
the three `NOTIFICATIONS_CONSUMER_GROUP*` variables the bus consumers read
directly with a deliberate `# noqa: CFG001` — real operational knobs, and a
registry that omits them hides them from ops.

Two things the format could not say on its own, so they are said in prose above
the tables: the four `*_PROVIDER` keys are **env-closed** (`import_strings` ⇒
implicitly `no_env`; a same-named environment variable is ignored and reported
as `stapel_core.conf.W001`), and the closed-by-default posture —
`unconfigured` providers that raise rather than `mock` providers that return
and get journalled as `sent`, `RAW_CONTENT: off`, deny-by-default `TELEMETRY`,
and nothing built-in routed to `telegram`. The eight
`{email,push,sms,telegram}_{messages,system}` preference booleans get a closing
section stating what they are *not*: user data projected over the bus, not
deployment configuration.

`stapel-config-lint .` and `--strict` are clean; the manifest parser reads all
34 rows with a purpose on every one (no `CFG004`), and `MODULE.md` §1 now points
at the registry the way stapel-cdn's does.

No code change — `stapel_notifications` is byte-identical to 0.13.0.

## [0.13.0] — 2026-08-21

### Added — `telegram`, a first-class channel

The channel set was `email | sms | push` and `_dispatch` is closed by design
(MODULE.md: a provider is app-layer, a channel is not), so every product that
wanted to reach a person on Telegram had to compose the message itself —
outside the preference plane, outside the delivery journal, outside
idempotency. `telegram` now sits beside the other three, with the same seams
and no new ones:

- **Dispatch** — a `telegram` branch in `services._dispatch`. Its text is the
  type's `telegram` translation key, falling back to `body` (then
  `content_text`): the same two-step SMS uses. It deliberately does **not**
  fall through the `sms` string — a host shortened that one for a carrier, not
  for a chat window.
- **Address** — `UserContact.telegram_chat_id`, the numeric chat id, synced by
  `consume_contacts` from the auth contact projection exactly like
  `email`/`phone`, and overridable per send with
  `process_notification(..., telegram_chat_id=...)`. A recipient with no chat
  id is journalled `skipped` ("no telegram address"), never `sent`.
- **Preferences** — `telegram_messages` / `telegram_system` on
  `UserNotificationSettings`, synced by `consume_profiles`, exported by the
  GDPR provider. Opt-out semantics identical to SMS; `auth` stays mandatory.
  `notifications.E004` accordingly accepts `telegram` as a channel a type may
  be routed to.
- **Provider** — `TELEGRAM_PROVIDER`, a `PROVIDER_SETTINGS` member (so the
  environment cannot choose it, `stapel_core.conf.W001` names it if it tries),
  resolved by the shared `channels.sms._resolve_provider`. `notifications.E003`
  refuses an unresolvable name at boot; `W005` warns about a non-delivering one
  under `DEBUG=False` **when the registry routes to that channel**.

**Closed by default, twice over.** Nothing built-in routes to `telegram`, and
`TELEGRAM_PROVIDER` defaults to `unconfigured` — a deployment that says nothing
about Telegram never writes to it, and one that routes a type there without
naming a client gets `status="failed"` plus a boot warning rather than silence.

**No built-in delivering backend, on purpose.** A bot token is not a
subscription like a Resend key — it *is* the deployment's sending identity, and
whoever holds it can write to every chat the bot was ever added to. Shipping a
token-reading class would ask every host to hand that identity to code it did
not write, for a channel most hosts do not run. The registry is `mock` +
`unconfigured`; the client is a host-project class named by dotted path, or a
package of its own pointed at the same way `stapel-mailtrap` is pointed at
`EMAIL_PROVIDER`:

```python
class BotProvider:
    def send(self, chat_id: str, text: str) -> None:
        ...  # your Bot API call, your token

STAPEL_NOTIFICATIONS = {
    "TELEGRAM_PROVIDER": "myproject.telegram.BotProvider",
    "TYPES": {"shift_reminder": {"channels": ["telegram"], "group": "system"}},
}
```

Migration `0007_telegram_channel` is expand-only: three additive columns, each
with a default. The two preference booleans default to `True` like their SMS
twins — the preference records "the recipient has not switched this off", and
with nothing routed and no provider it cannot make an existing deployment start
writing to anyone.

Known gap, upstream of here: `stapel_core.notifications.request_notification`
has no `telegram_chat_id` argument and its `notification.requested` schema is
`additionalProperties: false`, so the **direct-address** path over the bus needs
a stapel-core release. The per-user path (`UserContact`) is complete, and the
consumer already reads the key when a producer publishes it.

`docs/llms.txt` ceiling raised 5400 → 5600 (a fourth provider axis), the same
deliberate exception this module already takes rather than shortening intents to
fit.

## [0.12.0] — 2026-08-18

### Added — the two sides of a declined invitation

Declining an invitation sent nothing at all. The person who refused got no
receipt for a decision they cannot undo, and the person who invited them kept
waiting for an answer that had already been given. Two new types, both `system`
group, both `transactional` (no `List-Unsubscribe`, like every other invitation
letter here):

- **`workspace.invitation.decline_confirmed`** →
  `notifications/email/workspace_invitation_decline_confirmed.html`, to the
  invited address. Since stapel-workspaces 0.27.0 a refusal rests on the invite
  token and creates no account, so the letter says exactly that — the invitation
  is closed, and nothing was created in order to close it. It carries no link:
  there is nothing left to act on, and the type has no `cta` key.
  Variables: `workspace_name`.
- **`workspace.invitation.declined`** →
  `notifications/email/workspace_invitation_declined.html`, to the inviter.
  Names the address THEY typed, the workspace and the outcome, and nothing else
  about whoever declined. Variables: `workspace_name`, `invitee_email`.

Both follow the established letter canon: built-in routing entry, packaged
template, English defaults in `translation_keys.py`, ru catalogue. Both are
overridable by a host through the existing seams and no new one — a
`STAPEL_NOTIFICATIONS["TYPES"]`/`["EMAIL_TEMPLATES"]` entry, `["TEXT"]` for the
copy, or a project template of the same name earlier on the template path.

`docs/llms.txt` ceiling raised 5200 → 5400 (two more letters on the usage
surface), the same deliberate exception this module already takes rather than
shortening intents to fit.

## [0.11.1] — 2026-08-15

### Changed — `stapel-core` floor raised to 0.26.0

`docs/errors.json` carries an `owner` per entry, and only stapel-core 0.26.0
emits it. The floor stayed at `>=0.24.0`, so a consumer resolving an older
core regenerated an artifact without `owner` and the drift gate went red —
the field was declared but never required. The floor now matches the
artifact that is committed.

## [0.11.0] — 2026-08-14

### Security — an environment variable could choose who sends your one-time passcodes (BREAKING for a deployment that set `EMAIL_PROVIDER`/`SMS_PROVIDER`/`PUSH_PROVIDER` as a bare env var)

`STAPEL_NOTIFICATIONS` declared no `import_strings`, so `AppSettings` resolved
every key — including the three provider keys — from `os.environ` when the
settings dict did not carry it. Those keys are not data: each names the **class
this process imports and runs** to put an OTP, a magic link, a password reset
and an account-closure notice on the wire. Anything able to set an env var in
the pod (a leaked value, a sibling container's config, a stray `export` in an
entrypoint) could therefore redirect every passcode this service sends to a
class of its choosing, with no trace in the project's settings module.

stapel-core 0.24.0 closed this class fleet-wide by making `import_strings` keys
implicitly `no_env` — but only for keys a module actually declares. This module
declared none, so the mechanism did not reach it.

Now `EMAIL_PROVIDER`, `SMS_PROVIDER` and `PUSH_PROVIDER` are declared
`import_strings` (`conf.PROVIDER_SETTINGS`), so the shared rule covers them:
the `STAPEL_NOTIFICATIONS` dict and a flat Django setting still choose the
provider, and the environment does not. Values stay strings resolved by the
registry-aware `channels` resolver, so built-in short names (`resend`, `twilio`,
`fcm`, `mock`, `unconfigured`) keep working and an unresolvable value keeps
raising `ImproperlyConfigured` / `notifications.E003` rather than a bare
`ImportError`.

**Upgrade note — this change is silent by nature, so read this one.** A
deployment that selected a provider with a bare `EMAIL_PROVIDER=…`,
`SMS_PROVIDER=…` or `PUSH_PROVIDER=…` environment variable **silently stops
doing so**: no error, no log line, the service simply runs the value from your
settings module or the shipped default (`unconfigured` for email/SMS, which
raises on send and journals `status="failed"`). Nothing about the running
process announces that your variable is being ignored — which is why the rule
carries its own alarm:

```
$ python manage.py check
WARNINGS:
?: (stapel_core.conf.W001) Environment variable EMAIL_PROVIDER is set but
   ignored: STAPEL_NOTIFICATIONS['EMAIL_PROVIDER'] is an import_strings key …
```

`manage.py check` names every such variable (names only — never its value).
Run it against your deployment's environment before rolling this out.

Two remedies, in order of preference:

1. **Move the value into your settings module** (recommended — the project's
   own settings are trusted, the environment is not):

   ```python
   STAPEL_NOTIFICATIONS = {
       "EMAIL_PROVIDER": "myproject.email.SendgridProvider",
       "SMS_PROVIDER": "twilio",
   }
   ```

   Reading the env var yourself in `settings.py` (`os.environ["…"]`) is the
   same thing said explicitly, and is fine: the decision is then in code you
   own and can review.

2. **If this deployment genuinely must select the implementation from the
   environment**, say so once, by name, with core's `env_overridable` allowlist
   in `conf.py`'s `AppSettings` declaration. It is deliberately **empty** in
   this release and is not added preemptively for any key — forgetting a flag
   must leave the process closed, never open.

Unsetting the stale variable also clears the warning.


### Fixed — a zero-config deployment could believe it had delivered an OTP (BREAKING: `EMAIL_PROVIDER`/`SMS_PROVIDER` no longer default to `mock`, and an unresolvable provider raises)

Security audit 2026-08-11, NOTIFY-02 (P1). Two halves of the same defect.

**The shipped default sent nothing and said it had.** `EMAIL_PROVIDER` and
`SMS_PROVIDER` defaulted to `"mock"`, whose `send` logs a line and returns —
and `services._dispatch` counts a provider that returned as a delivery. So a
production service that had never been pointed at a mailer wrote
`NotificationLog(status="sent")` for every passcode, magic link, password
reset and account-closure notice it had only logged. Nothing in the system
disagreed: the deliberate `skipped` path exists for "no address on this
channel", and this was not that.

**Any unresolvable provider name silently became that mock.** The shared
resolver answered an unknown short name (`"resedn"`) — or a dotted path whose
import raised — with the channel's mock class and a `WARNING`. That is a typo
downgrading a live mailer to a log line, and, worse, a provider module that
lost a dependency in a deploy doing the same to a mailer that worked
yesterday.

Now:

* `EMAIL_PROVIDER` and `SMS_PROVIDER` default to **`"unconfigured"`**, a
  provider that raises `ImproperlyConfigured` on every send. The same
  zero-config deployment now journals `status="failed"` and escalates through
  the existing `NOTIFICATION UNDELIVERABLE` error. `PUSH_PROVIDER` keeps
  `"fcm"`, which already refused loudly without credentials.
* An unknown short name or an unimportable dotted path **raises** instead of
  falling back. There is deliberately no fallback left: the fallback was a
  mock that reported success.
* New system check **`notifications.E003`** — a provider setting that names
  nothing this process can load, asked at boot instead of at the first
  passcode.
* New system check **`notifications.W005`** — a routed channel whose provider
  delivers nothing (`mock` or `unconfigured`) while `DEBUG=False`. Silent
  under `DEBUG`; silence it in production with `SILENCED_SYSTEM_CHECKS` if the
  channel is deliberately dark.

**Upgrade note.** A deployment that relied on the implicit `mock` default —
CI, a local checkout, a staging box that must not mail real people — now
raises on send. The opt-out restoring the old behaviour is one explicit
setting, and it is explicit on purpose:

```python
STAPEL_NOTIFICATIONS = {
    "EMAIL_PROVIDER": "mock",   # log only, no delivery — was the silent default
    "SMS_PROVIDER": "mock",
}
```

A deployment that already names its providers is unaffected, except that a
name which never resolved — and had therefore been sending nothing for as long
as it had been wrong — now fails the boot check rather than the recipient.

### Fixed — `_should_send` treated an unreadable preference as consent (BREAKING: an unrecognised channel+group pair is now refused, not sent)

Security audit 2026-08-11, NOTIFY-03 (P2). `services._should_send` failed open
on a preference it could not read: an unrecognised `f"{channel}_{group}"` field
logged "defaulting to send" and returned `True`, and the trailing
`getattr(settings_obj, pref_field, True)` did the same on a settings object
that no longer carried the field. Either way the result was mail the recipient
had no switch for anywhere in the API — the harm `notifications.E001` refuses
at boot for the group half of the pair.

The channel half had no check at all. `{"channels": ["webhook"], "group":
"system"}` names a real group, so E001 stayed silent, while
`UserNotificationSettings` has no `webhook_system` field.

Now:

* An unrecognised preference field is **refused**, at `ERROR` level. Sending is
  the half of this decision that cannot be taken back once it is wrong.
* New system check **`notifications.E004`** — a type routed to a channel with
  no preference field for its group. The `auth` group stays exempt: it is
  mandatory by design and deliberately has no preference field.

Unchanged on purpose: a recipient with **no** `UserNotificationSettings` row
still receives non-`auth` mail. Every preference field on that model defaults
to `True`, so an absent row and a default row mean the same thing; refusing
there would silence all mail for every user who never opened their settings,
which is a product decision this library does not get to make unilaterally.

**Upgrade note.** A host that registered a type on a channel this library
carries no preference for was sending mail nobody could switch off; that type
now sends nothing on that channel and `manage.py check` refuses the boot with
`E004`. There is no runtime opt-out, because the honest fix is bounded and
mechanical: route the type to `email`, `sms` or `push`, or drop the channel
from the entry.

### Fixed — the delivery journal kept the credentials it delivered (BREAKING: `NotificationLog.data` is now deny-by-default)

Security audit 2026-08-11, NOTIFY-01 (P1). Every scalar the caller passed in
`variables` was copied into `NotificationLog.data`. For this library's own
built-in types that is, literally: the one-time passcode (`otp_code.code`),
the sign-in link with its token in the query string (`magic_link_login`), the
invitation URL that both creates an account and joins it to a workspace, and
the initial password of an org-provisioned account — persisted for the life of
the deployment in a table the Django admin renders.

The replacement is deny-by-default in two independent layers (`telemetry.py`):

* **Keys.** A caller variable is journalled only where somebody DECLARED it —
  the routing entry's `"telemetry": [...]`, `STAPEL_NOTIFICATIONS["TELEMETRY"]`
  (`{"<type>": [...], "*": [...]}`), or the deep links the push feed reads back
  out of `data` to open the thing a notification is about. A denylist of
  known-bad names would have to be right about a name nobody has invented yet;
  an allowlist has to be right about names somebody wrote down.
* **Shapes.** A declared key is still dropped — replaced by `[redacted]` —
  when its VALUE is credential-shaped: a link carrying a query/fragment token
  or an opaque last segment, a JWT, a long high-entropy run, a 4–10 digit run.
  So declaring `reset_url` as telemetry does not get the reset token into the
  table. UUIDs, numbers and prose are identifiers and stay.

Both layers run inside `NotificationLog.save()`, so the guarantee belongs to
the **table**, not to one call site: host code, a future channel and a data
migration are covered by the same mechanism. `title`/`body` are copy a human
reads back in the feed, so they are stripped of credential carriers (links
with parameters, JWTs, long opaque runs) rather than filtered by key.

The GDPR erasure path clears `title`/`body` along with `recipient`/`user_id`:
an anonymised row that still quotes what was written to that person was not
anonymised, only harder to query.

**Historical rows are not rewritten by the migration** — a migration that
silently edits an audit table is the wrong place for it. `manage.py
scrub_notification_logs` does it on the operator's word (dry run by default,
`--commit` to write, `--delete-older-than-days N` to shred). Database backups
holding the same values are outside anything this library can reach and belong
in the incident plan.

*Upgrade note.* A host that reads `NotificationLog.data[...]` for its own
analytics gets `{}` where it used to get the caller's variables. Declare the
keys — `"telemetry"` in the routing entry, or `TELEMETRY` in settings — and
they come back, minus anything credential-shaped.

### Fixed — anything on the bus could send branded mail of its own composition (BREAKING: `RAW_CONTENT` defaults to "off")

Security audit 2026-08-11, NOTIFY-02 (P1). `process_notification(...,
content_html=...)` accepted an **unregistered** notification type with a
caller-supplied body and an explicit recipient, and `_raw_content.html`
rendered that body with `|safe` inside the brand layout. A compromised
producer, a leaked broker credential or an internal service with more reach
than it needs could therefore send mail that is, byte for byte, this platform
writing to its own users — with any link it liked, and valid SPF/DKIM. No
sanitiser fixes that: `<a href="https://not-us.example/login">` is
harmless-looking markup and is the whole attack.

The hatch is now a declaration a deployment makes,
`STAPEL_NOTIFICATIONS["RAW_CONTENT"]`:

| value | meaning |
|---|---|
| `"off"` (default) | no hatch: `content_html`/`content_text` are ignored and an unregistered type is refused, with an ERROR naming the setting |
| `"text"` | ad-hoc bodies allowed, no caller markup — HTML is reduced to its text, which the layout escapes |
| `"html"` | the pre-Unreleased behaviour, for a deployment whose producers are all first-party and authenticated; boot warns (`stapel_notifications.W004`) |

An unrecognised value falls back to `"off"`: a typo in a security switch must
not be the thing that opens it. `manage.py check_notifications` follows the
setting — with the hatch shut, a `content_html=` call site on an unregistered
type is an ERROR, because a gate that certifies the one call site guaranteed
to be silent is worse than no gate.

*Upgrade note.* A deployment that legitimately sends ad-hoc mail sets
`RAW_CONTENT` to `"text"` (recommended) or `"html"` before upgrading;
otherwise those sends stop and say so in the log.

### Fixed — delivery idempotency was check-then-act, and answered for the wrong thing

Same audit finding. `process_notification` opened with
`NotificationLog.objects.filter(data__event_id=..., status="sent").exists()`,
which is wrong twice. **Not atomic**: two consumers handed the same event by
an at-least-once broker both read "no row yet" and both send, and the window
is the whole render + SMTP round trip — exactly when a redelivery arrives.
**Too coarse**: one `sent` row suppressed the WHOLE event, so a passcode that
reached the recipient's email but had no phone number to reach on SMS could
never be retried on SMS; the email row answered for both.

New table `NotificationDelivery` (migration `0006_delivery_claim`) with a
unique constraint on `(event_id, channel, recipient, template_version)`. The
claim is taken in the database before the dispatch, confirmed when the
provider takes the message, and released when nothing was delivered so a retry
can take it again. A claim whose process died is taken over after
`DELIVERY_CLAIM_TTL` seconds (default 900) — a crash between claim and send
must not silence a notification forever. `template_version` is this library's
version of a letter, the effective template path (or `"raw"`), so re-pointing
a type at a new template is a new delivery rather than a suppressed duplicate.

*Upgrade note.* Nothing is backfilled from the old `data->>'event_id'` rows,
so the first redelivery of an event already delivered before the migration can
send once more. The window is the broker's retention; paying it once is the
price of moving idempotency off a check-then-act on a journal.

### Not fixed here — the producer side

The audit also asks to authenticate and scope producers and to allowlist
recipients. A library that is handed an event cannot do either: whether the
bus requires per-producer credentials, and which recipients a producer may
name, are deployment facts. `RAW_CONTENT="off"` removes the value of reaching
the bus without them; it does not replace them.

## [0.10.0] — 2026-08-10

### Fixed — this module translates only the keys it owns

`translations/errors.{ru,es}.json` each carried 41 verbatim copies of the
cross-cutting keys stapel-core owns. None was an intentional reword: before
stapel-core 0.22.0 the coverage gate took its canon from the whole in-process
registry, so going green *required* copying them. Core ships those catalogs
itself now and the loader merges them, so the copies were a second, drifting
shadow of texts this module does not answer for — and the gate
(`test_catalog_gate_green`) went red on them, which is what held this release
untagged.

ru and es go 43 → 2 keys: `error.400.notification_type_unknown` and
`error.404.unsubscribe_token_invalid`, the two this module actually owns.

The reference does not move. `docs/errors.{en,ru,es}.md` regenerated after the
deletion are **byte-identical** to the ones regenerated before it, because
stapel-core 0.23.1 resolves a key this module does not own from its owner's
catalog (`module_catalog`). Pruning without that fix would have silently
downgraded 41 Russian rows to `_(en)_` English fallbacks — a documentation
regression traded for a duplication one. Verified as bytes, and
`test_error_reference_matches_a_fresh_regeneration` keeps it verified, so a
committed reference can no longer be green while being unreproducible.

The `stapel-core` pin moves to `>=0.23.1`: with an older core these pruned
catalogs resolve to English at runtime.

### Fixed — a passcode could carry a one-click opt-out from all security mail (BREAKING: two new boot-time errors)

Reported from real Gmail (2026-08-09): an "Unsubscribe" banner on every
message, one-time passcodes and sign-in alerts included. Gmail renders that
button prominently, and `List-Unsubscribe-Post: One-Click` is
machine-actionable — a mail client, an anti-abuse scanner or a security
appliance may POST the URL with no human involved. This library's token is
minted per (user, GROUP, channel), so one automated click on a security
letter stops the mail that tells the recipient their account is under attack.

Version 0.8.0 answered a narrower version of this per letter (the personal
workspace invitation). This closes the class. The predicate was

    group != "auth" and "unsubscribe_url" in all_vars and not is_transactional(type)

— a denylist, under which every way of *failing to say* `"auth"` produced a
one-click opt-out. All of these did, and none of them look wrong at a glance:

* a routing entry with no `group` key at all;
* a misspelled or unknown group (`"Auth"`, `"sistem"`);
* a settings override of a built-in security type, because
  `STAPEL_NOTIFICATIONS["TYPES"]` **replaces** an entry rather than merging
  into it — `{"otp_code": {"channels": ["email"]}}`, a host dropping the SMS
  channel, silently dropped `"group": "auth"` with it;
* an ad-hoc `content_html` send, whose synthesised entry answered the
  registry lookup with `None`;
* a caller passing `unsubscribe_url` as a plain template variable.

The decision is now one function, `routing.unsubscribe_allowed(routing)`, and
it is an **allowlist**: the group must be in `routing.UNSUBSCRIBABLE_GROUPS`
(`messages`, `system`) and the type must be neither `"transactional": True`
nor the new `"security": True`. It takes the effective routing *entry*, not a
type name, so the raw-content escape hatch is judged by the same rule; it is
asked once where `unsubscribe_url` is minted and again where the headers are
set, both times from that entry rather than from the presence of a variable.
`may_carry_unsubscribe(type)` is the reader for host code and UIs.

`"security": True` is the second orthogonal flag, alongside `transactional`.
It says "account-security mail that must nevertheless stay switch-off-able"
— the letter that cannot live in `auth` because the recipient keeps the
right to turn it off, but must never be handed a one-click opt-out. Like
`transactional`, it governs the affordance only: the group still decides the
preference.

**Boot gates** (`manage.py check`), because a registration defect that only
shows up in somebody's inbox is not a runtime symptom:

* `notifications.E001` — a type registered under a group outside the now
  closed `routing.VALID_GROUPS`. The group also names the recipient's
  preference field, so mail under a misspelled group is mail nobody can
  switch off.
* `notifications.E002` — a settings override that drops a built-in security
  type's classification. There is no reading of that edit under which a
  passcode should become unsubscribable.
* `notifications.W003` — a type *named* like security mail (`otp`,
  `password`, `login`, `session`, `mfa`, `device`, `recovery`, …) sitting in
  a bulk-mail group. Heuristic, so warn-level; answered by the declaration it
  asks for.

**Behaviour change**: a host whose type has a missing or unknown group no
longer gets `List-Unsubscribe` on that type — and `manage.py check` now fails
rather than sending it. Genuine list mail is unaffected: an allowlisted group
still carries both headers, RFC 8058 compliance intact.

`tests/test_unsubscribe_policy.py` asserts on the headers of actually
rendered messages — every packaged security letter individually, plus each
hole above. Restoring the old predicate turns four of them red.

### Fixed — a host template rendered in the sender's language, not the recipient's

`services._dispatch` called `render_to_string` outside any language override,
so `{% trans %}`, `{% blocktranslate %}`, `|date` and every other
locale-sensitive tag in a **host** template resolved against whatever
language the process had active: the sender's in a web process, a leftover in
a consumer. The render now runs inside `translation.override(lang)` with the
language resolved for the recipient.

This does **not** change the packaged letters, and the distinction matters
for anyone diagnosing this. Every string this library owns is resolved per
recipient into the template context *before* the render, and the packaged
templates carry no prose of their own (gated by
`tests/test_no_hardcoded_copy_in_templates.py`) — so they already followed
the recipient, which is why a live measurement of a packaged letter (Russian
active in the process, an English-speaking recipient) came out English in
both subject and body. Both facts are now tests, and removing the override
leaves those two green while turning the host-template ones red.

**And the limit, stated rather than implied**: `get_email_template(type)`
takes no language argument. There is one template per type. Prose typed
literally into a template is frozen in the language it was typed in, and
neither mechanism moves it — the words have to live in `{% trans %}`,
`STAPEL_NOTIFICATIONS["TEXT"]` or the key registry.

Closed as a mechanism rather than a call site:
`tests/test_render_language.py` parses every module in the package and fails
on any `render_to_string` that is not lexically inside
`translation.override(...)`. The point fix is one `with` that the next call
site forgets — this module already had an override around its gettext lookup
three hundred lines above the render that lacked one.

## [0.9.0] — 2026-08-10

### Changed — the recipient's language is asked, not mirrored (BREAKING: two columns dropped)

There was no path by which a recipient's language reached their mail. Measured
on a client sandbox, 2026-08:

    stapel_notifications.UserNotificationSettings   0 rows,  0 with a language
    stapel_profiles.Profile.app_language            None for all 66 profiles
    stapel_profiles.Profile.auto_detected_language  ru for 57, en for 6

The third line is the one that convicts the design. Profiles *had* a language
signal for 63 of 66 people; notifications had none for anybody, because it read
its own mirror of that field. The mirror was fed by `consume_profiles`, which
in this deployment cannot run at all (a standalone bus consumer on an
in-process bus — core 0.14.2 refuses instead of restart-looping) and which, in
a deployment where it could, listens on `stapel.profiles.profile-changed` while
the comm plane publishes under the action name `profile.changed`. Two
independent breaks, one silent outcome: `saved` was `None` for 100% of users,
so the chain fell through to `_active_language()` — **the language of whoever
pressed the button**. Invite from a Russian UI and the invitee got Russian mail
whoever they were; a colleague's finished English bodies could never be
selected.

The mirror is gone. `UserNotificationSettings.language` and
`.auto_detected_language` are dropped (migration `0005_drop_language_mirror`);
`consume_profiles` no longer syncs them. The language is now asked of the
module that owns it, at send time, through the `profiles.language` comm
Function (stapel-profiles >= 0.12.1) — which works identically in a monolith
and in a split deployment, because the transport is deployment configuration.

**The resolution order is now ordered by whose statement each step is**
(`language.py`), and the last step is a decision rather than a fallthrough:

1. `recipient_choice` — the language the recipient CHOSE (profiles). Nobody
   outranks a person's own statement about how they are written to; in
   particular a *local mirror* that is empty for every user has no business
   sitting above an explicit argument, which is where it used to sit.
2. `caller` — the `language` argument. The caller knows something about THIS
   message: an anonymous OTP answers a request the recipient just made. It
   ranks below (1) because what a caller passes is the *request's* language,
   which for one person notifying another is the sender's.
3. `recipient_detected` — the recipient's last OBSERVED language (profiles).
   About the right person, never stated by them.
4. `sender` — the active language of the process doing the send. **Stated
   decision for the unregistered invitee**, who has no profile and will not
   have one until they accept: the only fact in the system about how to
   address them is that someone who presumably knows them wrote from a UI in
   this language. It is a guess, and it is labelled one.
5. `default` — the project's default language (no request in scope at all).

So: a registered user who chose a language gets that language; one who chose
nothing gets the language they were last seen in; an unregistered invitee gets
the sender's, deliberately.

### Added — "no preference" and "never delivered" stop being the same answer

That ambiguity was the defect underneath the defect: both produced `None` and
nobody could tell which. A call cannot hide it — it answers or it raises — and
the difference is now recorded on both sides:

* every delivery row carries `NotificationLog.data["language_source"]` (one of
  the five names above), plus `recipient_language_unaskable: true` when
  profiles could not be reached at all. `SELECT data->>'language_source'`
  answers "how many letters did we address on a guess" without waiting for a
  complaint;
* a failed/absent provider logs `RECIPIENT LANGUAGE UNASKABLE` (greppable, like
  `NOTIFICATION UNDELIVERABLE`) instead of silently degrading;
* `manage.py check` refuses to stay quiet about a deployment that cannot ask at
  all: `notifications.W001` (in-process transport, no provider registered) and
  `notifications.W002` (http transport, no `FUNCTION_ROUTES` prefix matching
  `profiles.`). Silence with `SILENCED_SYSTEM_CHECKS` if the deployment really
  is single-language.

`UserNotificationSettings` keeps only its channel×group booleans, and those are
the same mirror shape with the same exposure — the next thing to move onto the
comm plane.


## [0.8.0] — 2026-08-10

### Added — `docs/templates.json`: templates stop being an undeclared surface

Templates are the largest extension seam this library has — a host drops a file
of the same name into a directory that resolves first and the letter is theirs.
Until now nothing declared that seam. `capabilities.json`, `errors.json`,
`flows.json`, `schema.json` and `llms.txt` between them name not one template
path and not one context variable, so a host obtained the contract by reading
`services.py`, and this library could break that host twice over with every
test on both sides staying green:

* rename a context variable and Django's `string_if_invalid = ''` renders the
  hole as an empty string — an OTP mail with a blank code, 200 OK, nobody can
  log in;
* rename a template file and the host's override shadows nothing, so the
  LIBRARY's letter goes out under the host's brand — while the host's own
  "resolves from our folder, not site-packages" guard stays GREEN, because it
  asserts the name the host chose and that file still exists.

The sixth artifact declares, per notification type: the template it resolves
to, the whole `{% extends %}`/`{% include %}` chain, and the context variables
this library passes, each with its provenance — `translation` (short names off
`NOTIFICATION_KEYS`), `branding` (always set), `conditional` (set under a
guard, and the guard's source text travels with it) and `caller` (what the
sender must supply). Emitted by `stapel_tools.template_contract` from
`routing.py`, `translation_keys.py` and the Python AST of the render call site
in `services.py`; nothing is retyped, and `make contract-check` gates the
drift. It states its own edges in `limits` rather than claiming completeness:
a caller variable that no translation string interpolates and no shipped
template renders is invisible to static derivation.

Unlike the triad it needs neither Django settings nor drf-spectacular, so a
host can regenerate and diff it on any interpreter.

### Added — the library's own suite renders every letter with a marker for what is missing

The test harness (`_codegen_settings.py`) now switches on stapel-core 0.21's
missing-variable marker, and `tests/test_template_render.py` renders every one
of the 24 routes against **exactly** the context `docs/templates.json` declares
and asserts nothing came up missing. Rename a variable on either side without
the other and the suite says which one, by name. The emitter already refused to
publish a contract that under-declares; this is the runtime confirmation that
the declaration is not merely self-consistent but sufficient to render the
letter. Production rendering is untouched — the host's own `TEMPLATES` decide
that.

### Added — `STAPEL_NOTIFICATIONS["TEXT"]`: the copy seam that matched the template seam

A host could always replace a letter's LAYOUT and never its WORDS. The subject
above all: it lives in no template, and `process_notification` refuses caller
`variables` that collide with a translation key, so `subject` could not be
passed either. The gettext route could not fix English at all — `_gettext_default`
treats "translation == msgid" as "no translation".

`TEXT` is a per-key registry merged over `NOTIFICATION_KEYS`, the string
counterpart of `EMAIL_TEMPLATES`. A bare string replaces the English default
**and becomes the gettext msgid**, so an override stays translatable through
the host's own catalogue — an override can never freeze a letter into one
language, which is the bug the key registry exists to prevent. A
`{lang: str}` dict pins specific languages and wins over the cache and the
translate service, which only ever saw the old copy. `TEXT` keys also give a
host-registered type its first copy source: such a type has no entry in
`NOTIFICATION_KEYS` at all.

### Fixed — a personal invitation carried a one-click unsubscribe

`workspace.invitation`, `.new_user` and `.reminder` are `group: "system"`, so a
known `user_id` minted an `unsubscribe_url` and with it
`List-Unsubscribe` + `List-Unsubscribe-Post: One-Click`. RFC 8058 one-click is
machine-actionable — a mail client or an anti-abuse scanner may POST that URL
with no human involved — and the token is minted per (user, GROUP, channel).
One automated click on an invitation from a named colleague therefore opted the
recipient out of every `system` email the platform will ever send, silently.

The three invitation types now carry `"transactional": True` (`routing.is_transactional`),
an orthogonal flag rather than a fourth group: no `List-Unsubscribe` headers and
no unsubscribe footer, whatever the group. The "you agreed to receive messages
from us" consent line goes with them; it was never true of an invitation.

**Behaviour change**: those three letters no longer offer an unsubscribe.
Deliberately narrow — the flag governs the AFFORDANCE only and does not exempt
a type from the recipient's own group preference.

### Fixed — a prefix collision handed invitations six unusable variables

`notification.workspace.invitation.` is a prefix of
`notification.workspace.invitation.new_user.`, so a plain prefix match gave the
plain invitation context variables literally named `new_user.subject` — names
with a dot, which Django resolves as attribute lookups and can therefore never
render. No output changed; every invitation simply paid for six extra
translation lookups and reported them as untranslated. The naming rule now
lives in `translation_keys.keys_for_type`, shared by the runtime and the
`templates.json` emitter, so the contract is derived from the function that
actually runs.

## [0.7.1] — 2026-08-09

### Added — Spanish ships as a language of the library, not as a host override

`translations/errors.es.json` (43 keys) + `docs/errors.es.md`, generated by the
same contour that produces Russian — no hand-written JSON, no product-side
override file. 41 values are lifted verbatim from the curated
`stapel-translate` builtin corpus (`origin: seed:stapel-builtin`), which is what
"clients don't spend tokens" means in practice: the corpus was paid for once.
The remaining 2 are machine translations of this module's own keys, recorded
`origin: llm` — **unreviewed**, and counted as such by the gate now that
stapel-core 0.20.1 stopped treating a curated corpus as human sign-off. Nobody
has read these; `translate_catalogs --approve` is the state transition that
changes that, and it has not been run.

Register and terminology follow the corpus rather than being invented per
module: informal *tú* address, *espacio de trabajo*, *llave de acceso*, *nombre
para mostrar*.

The harness in `tests/test_error_i18n.py` is now language-generic — a language
is a tag in `LANGUAGES` plus whatever the corpus does not carry, and the
catalog, the provenance sidecar, the reference page and the gate all follow.
Adding the next language is not a second copy of this work.

### Fixed — the translation catalogs were built into the wheel and then left out of it

`translations/errors.ru.json` has been in this repository since the i18n wave,
and it has never reached anyone who installed the package. `[tool.setuptools.package-data]`
listed `schemas/`, `migrations/`, `docs/` — and not `translations/`, so setuptools
dropped the directory on the way into the wheel. Verified by installing the built
wheel into an empty virtualenv: no `translations/` under the installed package,
and `load_app_catalogs()` therefore found nothing to merge. Every host running
this module in Russian was silently reading the English canon.

`translations/*.json` is now declared, and the check is the install, not the
manifest: the wheel is built, installed into a clean virtualenv, and the
catalogs are listed on disk.

## [0.6.3] — 2026-08-05

### Fixed — a total delivery failure could stay silent forever

`process_notification` already recorded a per-channel `NotificationLog` row
as `skipped` (0.6.1's own fix) when a channel had no address to deliver
to, and logged it at WARNING. Nobody ever read that row or that log line:
`request_notification` is a fire-and-forget bus publish, so the calling
service has no synchronous signal at all — a workspace invitation got its
201, the row was created, and the letter simply never left the building
(found live: a client sandbox, 2026-08).

`process_notification` now tracks, across the whole channel loop, whether
ANY routed channel actually delivered and whether ANY of them failed for a
reachability reason (no address, or the provider raised) — as opposed to
the recipient's own preference switching a channel off, which is the
system working as designed and stays quiet. When every routed channel
failed to reach the recipient, it logs a single `NOTIFICATION
UNDELIVERABLE` line at ERROR with the notification type, the channels
tried, and the identifying fields — a distinct, greppable signal that
log-based alerting (Sentry issue capture, a CloudWatch/Loki alarm on the
string) can catch. A notification that reaches at least one channel, or
that the recipient opted out of entirely, is unaffected.

## [0.6.2] — 2026-08-02

### Changed — packaging/CI only, no runtime change

- Badge canon + Python 3.14 trove classifier.
- `docs/llms.txt` — the fifth contract artifact (badge-canon §3): the
  module's own context slice for an agent, rendered from
  `capabilities.json` + the contract triad, regenerated by `make contract`
  and checked by the drift gate alongside the existing triad.
- `docs/llms.txt` now ships inside the wheel (`package-data`), matching the
  other four contract artifacts.

## [0.6.1] — 2026-08-01

### Added — the two workspace letters whose emitters already existed (#193)

Both call sites were live in `stapel-workspaces` and best-effort, so nothing
failed — the letters simply never went out (`process_notification` drops an
unregistered type with a logged error the caller never sees). The types now
exist where every other library-emitted type lives: built-in routing entry,
packaged default template, English defaults in `translation_keys.py`, ru
catalogue entries — with the usual host-override seams (`TYPES` /
`EMAIL_TEMPLATES` / `eject_notification_templates`) untouched.

- **`workspace.member_password_reset`** (`workspace_name`, `actor_name`,
  `login_url`) — an org admin reset the member's password (workspaces #110).
  Auth-class: mandatory, no unsubscribe — a reset performed by somebody
  other than the account's owner is indistinguishable from a takeover until
  the owner is told. The letter names the workspace and the admin, states
  that live sessions were signed out, and explicitly does **not** carry the
  new password (the admin hands it over out of band).
- **`workspace.invitation.reminder`** (`workspace_name`, `inviter_name`,
  `accept_url`, optional `role_name`) — re-delivery of a pending invitation
  (workspaces #109 resend). Previously the resend path reused
  `workspace.invitation`, presenting a reminder as a first invitation; its
  own type by the same rule as `.new_user` — a different message a host may
  route or template independently. The body honestly says the earlier link
  no longer works, because the workspaces side rotates the token on resend.

`stapel-workspaces` >= 0.14.1 emits the reminder type from its resend path.

## [0.6.0] — 2026-07-30

### Fixed (BREAKING for anonymous callers) — a guest session could take a device's push routing away from a real account (#168)

`stapel-core` 0.16 turns the `AUTH_ANONYMOUS` axis into a question this
module never answered — and answering it surfaced a live defect rather than
just a missing declaration.

`DeviceTokenView` deliberately **removes another account's binding** when the
same token arrives under a different user; that is the correct behaviour for
a handed-over device, and it is logged as a rebinding. But a guest session is
`is_authenticated`, so the bare `IsAuthenticated` gate admitted it, and the
following sequence needed no attacker at all:

1. a real user's device is registered for push;
2. the user logs out and the app mints an anonymous session (`AUTH_ANONYMOUS`);
3. the app re-registers the same device token;
4. the rebinding branch deletes the real account's row and binds the device to
   a throwaway identity nobody will ever log into again.

The real account silently stops receiving push, and nothing in the source said
this was possible.

`POST /devices/` and `DELETE /devices/{token}/` now carry `IsNotAnonymousUser`
— **403** where an anonymous session previously got 201/204. Nothing is lost:
an anonymous account has no durable identity worth notifying, so a guest
could only ever have registered a device it should not hold.

### Changed — the feed stays open, deliberately

`GET /feed/` declares `stapel_anonymous_access = ANONYMOUS_ALLOWED`. It reads
`NotificationLog` filtered by `request.user.id`, so a guest's answer is an
empty page — the truth, and cheaper for a bell icon that renders for every
session than a 403 it would have to special-case.

Minor, not patch: for a deployment with `AUTH_ANONYMOUS` on this is a
behaviour change on a live surface, visible in the published contract
(`docs/schema.json` now documents `IsNotAnonymousUser` on the two device
operations). Deployments without guest sessions are unaffected — an ordinary
authenticated user passes `IsNotAnonymousUser` exactly as before.

New `tests/test_guest_surface.py` writes the shared-device scenario out as a
regression test.

### Changed

- Minimum `stapel-core` raised to `>=0.16` (the release that added
  `ANONYMOUS_ALLOWED` / `ANONYMOUS_DENIED`).

## [0.5.4] — 2026-07-30

### Fixed
- **A channel with no address is logged `skipped`, not `sent`.** `_dispatch`
  returned silently (at DEBUG level) when a recipient had no email address /
  no phone number, and `process_notification` then wrote a `NotificationLog`
  row reading `sent → unknown`. The commonest shape in the whole library hit
  it: an OTP requested for an email only — an unauthenticated or anonymous
  guest signing in, no account and no phone — routes to email+sms and always
  produced a phantom "sent" SMS. Two consequences beyond the wrong audit
  trail: nobody grepping for failures could see it, and the idempotency guard
  keys on `status="sent"`, so a retry that could have delivered was suppressed
  by a delivery that never happened. `_dispatch` now returns whether it
  reached a provider; the caller logs `skipped` with a reason
  (`"no <channel> address for this recipient"`) at WARNING level. A provider
  that IS reached and then fails still raises and is logged `failed`, as
  before.

## [0.5.3] — 2026-07-29

### Added
- **A Russian catalogue ships with the package** — `locale/ru/LC_MESSAGES`,
  109 msgids covering all 123 notification strings. The library owns these
  strings, so it owns their translations: a host should not have to re-type
  this package's own English defaults into its `.po` just to get Russian mail.
  Tests assert the rendered email is Russian and that `{placeholders}` survived
  the translation — a translated subject that lost `{code}` would be worse than
  an English one.

### Fixed
- The "fell back to English" warning no longer fires on strings that have
  nothing to translate. `"© {company_year} {company_name}"` and
  `"{company_address}"` are the same in every language; gettext echoes such a
  msgid back unchanged, which is indistinguishable from "not in the catalogue",
  so every single email reported two false misses. A warning that fires when
  nothing is wrong stops being read.
- `locale/**` added to the wheel's package data — without it the catalogue
  exists in the repository and is absent from the installed package, which is
  the same silent-failure shape this release is trying to remove.


## [0.5.2] — 2026-07-29

### Fixed
- **A correctly-internationalised host still got English email.** Resolving the
  language was only half the job: this package ships English defaults and its
  only route to another language was a `translate` service. A project that had
  done the standard Django thing — `locale/ru/LC_MESSAGES/django.po` — got
  nothing from it. `_resolve_translations` now consults the host's **gettext
  catalogue** (the English default doubles as the msgid, which is how gettext
  is meant to be used) before falling back to the built-in string. Hosts with
  `.po` files get translated notifications with no extra infrastructure.
- **Falling back to English is now reported.** It was `logger.debug`, i.e.
  invisible: the mail sends, so it looks like success — it is just in the wrong
  language. A request for a non-English language that ends up on the built-in
  defaults now logs a **warning** naming the language, the count and the first
  few keys. Found live by a client (2026-07-29): OTP arrived in English after
  the language-resolution fix, and nothing in the logs said why.

### Changed
- **The footer link shows the host, not the brand name a third time.** One
  brand can run many instances (`3571.brand.example`, `brand.example`, a
  customer's own deployment); a footer reading the same word again tells the
  reader nothing about which one wrote to them. `company_host` is derived from
  `COMPANY_URL` and used as the link text.


## [0.5.1] — 2026-07-29

### Fixed
- **Anonymous notifications are no longer silently anglicised.** The language
  chain ended in a hardcoded `"en"`: an anonymous request has no `user_id`, so
  there is no saved preference and nothing auto-detected, and every OTP email,
  workspace invitation and GDPR notice went out in English regardless of the
  caller's locale — while Django had already resolved the request's language.
  The chain now falls through to the process's active language and then to the
  **project's** fallback (`stapel_core.language.default_language()`:
  `STAPEL_LANGUAGE["DEFAULT"]` → `settings.LANGUAGE_CODE`), because "en" as the
  final answer is a product assumption a library has no business making — a
  service for a Russian-speaking market wants `ru` there.

  Callers that pass `language` explicitly are unaffected. `stapel-auth` 0.14.4
  started passing it for OTP; this fixes every caller that does not, without
  each of them having to be found first.


## [0.5.0] — 2026-07-28

### Removed
- **The bundled default logo.** This package shipped a 233 KB 512×512 PNG and
  attached it inline to every email whose host had not set `LOGO_URL`. It was
  one product's brand mark living inside a general-purpose OSS library — every
  host that never configured branding sent mail carrying somebody else's logo.
  It was also the single largest thing in a one-line OTP email, and slow enough
  over SMTP to look like a hang.

  **Breaking:** with `LOGO_URL` unset there is now no image at all; the header
  renders `COMPANY_NAME` as a text wordmark. Hosts that want a picture set
  `LOGO_URL` to one they own, served over https. A `data:` URI does not work —
  Gmail and others block `data:` as an image source in mail (measured).

### Fixed
- **SMTP could hang forever.** `_SMTPEmailProvider` used Django's default
  connection, which has no timeout unless the host sets `EMAIL_TIMEOUT` — while
  the Resend and Mailgun providers next to it already passed `timeout=15`. A
  slow mail server held the request until the reverse proxy returned 504. The
  provider now opens its own connection with a timeout, configurable via
  `SMTP_TIMEOUT` (default 15). A host that set `EMAIL_TIMEOUT` keeps it: we
  supply a default where there was none, we do not overrule a decision.
- **Header fallback no longer renders broken.** The logo `<img>` carried a
  fixed `width="96"` intended to frame a square icon; when the image could not
  load, that width also clipped the `alt` text, so a nine-character brand name
  came out truncated inside a broken-image box. The fallback is now text, not
  an image with hopeful styling.
- **Footer company link is a link only when there is a URL.** `COMPANY_URL`
  has no default, so the footer rendered `<a href="">` — underlined, coloured,
  and inert. With no URL it is now plain text.

All three email defects were found on a live mail server by a client
(2026-07-28); none of them reproduced with an invalid password, because the
server rejected the login before any of this ran.


## [0.4.0] — org-program email notifications (workspaces-org-program.md §F)

### Added
- `workspace.invitation.new_user` notification type + email template
  (`workspace_invitation_new_user.html`) — the invite variant for a
  not-yet-registered recipient, where the acceptance link both creates the
  account and joins the workspace. Kept as a separate type rather than an
  override of `workspace.invitation`, a clean routing-override seam (group
  `system`, channel `email`; vars: `workspace_name`, `inviter_name`,
  `accept_url`, optional `role_name`).
- `workspace.provisioned_account` notification type + email template — first
  credentials for an org-provisioned (org-created) user. Auth-class routing
  (group `auth`, mandatory, no unsubscribe — same treatment as
  `new_device_login`/`suspicious_login`). Vars: `workspace_name`, `username`,
  `login_url`, optional `initial_password`.
- `workspace.mfa_suspension` / `workspace.mfa_restored` notification types +
  email templates — org `require_mfa` policy suspending/restoring a member's
  workspace access. Auth-class routing (group `auth`, no unsubscribe). Vars:
  `workspace_name`, optional `security_url` / `workspace_url`.
- `workspace.invitation`: additive `{role_name}` param — an optional role
  line ("You're invited to join as {role_name}.") rendered only when the
  caller passes `role_name`; omitting it keeps subject/heading/body/cta
  byte-identical to before this change (new `role_line` translation key,
  gated in the template by `{% if role_name %}`, not by reformatting the
  existing keys).

### Decision — password in the provisioned-account email
`workspace.provisioned_account` embeds the org-issued `initial_password`
directly in the template (credentials box, `{% if initial_password %}`)
rather than only linking to a "set your password" flow. Precedent: this
module already embeds a comparable one-time secret directly in an email —
`otp_code.html` renders `{{ code }}` (the OTP) straight into the body. Since
that canon exists, `provisioned_account` follows it instead of inventing a
new exception. The variable stays optional (`{% if initial_password %}`) so
a host that instead issues a "set password" link can omit it and just pass
`login_url`.

### Tests
- `tests/test_org_program_notifications.py` (new): additive-`role_name`
  rendering (with/without), the `new_user` variant's distinct copy +
  routing (system group still carries `List-Unsubscribe` once a user_id is
  known), the password-in-email precedent, and the auth-class (no
  unsubscribe) behavior for `provisioned_account` / `mfa_suspension` /
  `mfa_restored`, plus translation-key registry coverage for every new type.
- `tests/test_extensibility.py` / `tests/test_features.py`: routing
  registration + render-and-send coverage extended to the four new types,
  alongside the existing `workspace.invitation` cases.
- No `docs/{schema,flows,errors,capabilities}.json` drift — this wave adds
  notification types/templates/keys only, no serializer/view/url surface
  changed (`make contract-check` verified clean).

## [0.3.13] — 2026-07-17

Fix-up #2: 0.3.12's regen still baked the old version into
`docs/capabilities.json` (`make contract` ran before the version bump
landed). Re-ran with 0.3.13 already in `pyproject.toml`; verified match,
suite green.

## [0.3.12] — 2026-07-17

Fix-up: 0.3.11's CI/publish failed on contract drift — `docs/capabilities.json`
embeds the package version and wasn't regenerated for the 0.3.11 bump.
Regenerated via `make contract`; no other diff.

## [0.3.11] — 2026-07-17

Fleet follow-up to stapel-core 0.12.0 (legacy shim sweep). No source
changes needed — the `consume_*` management commands already import
`stapel_core.bus.BaseBusConsumerCommand` (aliased locally as
`BaseKafkaConsumerCommand`), not the removed kafka transport module. Full
suite green against core 0.12.0.

### Changed
- `stapel-core` dependency ceiling `<0.12` → `<0.13`.

### Removed — legacy flat-setting compat scrub (0.3.10)

- `tests/test_extensibility.py::test_legacy_flat_setting_still_works` deleted —
  the module no longer pins or advertises the legacy flat Django setting
  fallback (`EMAIL_PROVIDER`, `PUSH_PROVIDER`, `TWILIO_*` as top-level
  settings). Configure via the `STAPEL_NOTIFICATIONS` namespace dict or
  environment variables.
- Docs scrubbed of the legacy flat-setting resolution step (`conf.py`
  docstring, `channels/push.py` docstring, `MODULE.md` §1): documented
  resolution is now `settings.STAPEL_NOTIFICATIONS[key]` → env → default.
  The flat fallback mechanism itself lives in `stapel_core.conf.AppSettings`
  (out of this repo's scope); this package no longer documents or tests it —
  removing the mechanism is a stapel-core change.

### Changed — core ceiling raised for the 0.11 fleet re-pin (0.3.9)

- `stapel-core` ceiling raised `>=0.10,<0.11` → `>=0.10,<0.12` (core 0.11 is
  additive for modules: default bus, nav, config-checks, error
  params/language).
- `docs/schema.json` regenerated against core 0.11.2 — error object gained
  `error_language` field and a reworded `error` description; no drift
  otherwise.

### Added — per-module contract emission (contract-pipeline.md §2-3, Wave 1)

This module now emits its **own** API contract triad — `docs/schema.json`
(drf-spectacular OpenAPI), `docs/flows.json` (generate_flow_docs machine
artifact) and `docs/errors.json` (generate_error_keys, already the etalon) —
from a single-module `{notifications + core}` Django instance mounted at the
canonical `/notifications/api/` prefix, copied byte-for-byte from
stapel-auth's reference implementation.

- `_codegen_settings.py` — extracted `settings.configure(...)` block, single
  source of truth shared by `conftest.py` (bare test mount) and the new
  `_codegen.py` harness (canonical-prefix mount, production `REST_FRAMEWORK`).
  Adds `drf_spectacular` to `INSTALLED_APPS`. No test-behavior change.
- `codegen_urls.py` — mounts `stapel_notifications.urls` at `notifications/api/`
  (the monolith's mount, `svc-app/core/urls.py:39` — no sibling co-mount, unlike
  auth+gdpr).
- `_codegen.py` — entrypoint; pins `spectacular_settings.SCHEMA_PATH_PREFIX = "/"`
  and explicitly registers the `JWTCookieAuth` drf-spectacular authentication
  extension (`stapel_core.django.openapi.swagger._register_jwt_auth_extension`)
  — in the monolith this registration happens as a process-global side effect
  of importing `stapel_gdpr.urls` (which calls `get_app_swagger_urls`) before
  notifications' endpoints are introspected; this single-module harness has no
  such sibling to piggyback on, so it reproduces the registration directly
  (idempotent) rather than diverge from the monolith slice (missing `security`
  on every operation, and a spectacular "could not resolve authenticator"
  warning).
- `Makefile` (`contract` / `contract-check`) + `tests/test_contract.py`
  (triad-committed, no-drift, deterministic, canonical-prefix, and — in the
  workspace only — byte-identity vs the monolith aggregate's notifications
  slice).
- `docs/schema.json` + `docs/flows.json` (new): **byte-identical** to the
  monolith aggregate's `/notifications/api/` slice (4 paths, 5-component
  closure: `DeviceTokenRequest`, `DeviceTokenResponse`, `FeedItemResponse`,
  `PaginatedFeedItemResponseList`, `StapelError` — fully self-contained, no
  sibling-only `$ref`s, so no additional module needed installed in the
  harness). This module has no `@flow_step` annotations (confirmed against the
  monolith aggregate, which also carries zero notifications flows), so
  `flows.json = []`. `docs/errors.json` unchanged (already committed, emission
  is a no-op).

Regenerate with `make contract`; gated by `tests/test_contract.py`.

### Added — admin-suite AS-5: `@access` category rollout + `StapelModelAdmin`

Applies the `stapel_core.access` category decorators (admin-suite §0/AS-5
sweep, docs/admin-suite.md) to this module's models and switches the
affected `ModelAdmin`s to `stapel_core.django.admin.base.StapelModelAdmin`.

- `@access.ops` (read-only journal, forbids add/change/delete for everyone
  including superuser; view requires HIGH clearance): `NotificationLog` (a
  passive delivery/audit journal — matches the doc's own worked example) and
  `TranslationCache` (a pure sync cache populated only by
  `translations.resolve_and_cache`/`sync_translations`/the
  `translations.changed` subscriber, never hand-authored through the admin).
- `@access.secret` (every operation superuser-only, sensitive fields masked):
  `DevicePushToken` — carries a bearer FCM push-token string (`token`),
  matches the doc's own worked example verbatim; the field name already
  matches `StapelModelAdmin`'s auto-detect pattern, no `secret_fields` pin
  needed.
- `UserNotificationSettings`, `UserContact` stay undecorated (implicit
  `@access.standard`) — per-user preference/contact business projections a
  support operator legitimately looks up, the doc's own `Profile` shape.
- Attribute-only change: no migrations (`makemigrations notifications
  --check --dry-run` reports no changes).

## 0.3.6 — 2026-07-06

### Added — ru error catalog + bilingual error reference (i18n-shipping волна 2)

Reference-pattern application of the `stapel_core.i18n` catalog contour to the
`errors` domain (i18n-shipping.md §5), copied 1:1 from the stapel-auth pilot.

- `translations/errors.ru.json` — flat `{code: text}` ru catalog covering all
  43 keys, with `translations/.state.json` provenance sidecar. 41 keys seeded
  from the curated `stapel-translate` builtin fixtures (`origin:
  seed:stapel-builtin`, no tokens spent), 2 machine-translated (`origin:
  llm`, unreviewed). `translations/.errors.ru.llm-cache.json` is the
  committed, content-hash translation cache.
- `docs/errors.en.md` · `docs/errors.ru.md` — generated human-readable
  references; README + MODULE.md link both languages.
- `tests/test_error_i18n.py` — `check_translation_catalogs` gate + env-gated
  regen (`STAPEL_REGEN_ERROR_I18N=1`).


## 0.3.5 — 2026-07-06

### Added
- **Declarative error registry + `docs/errors.json` codegen artifact.** The two
  service error keys (`error.400.invalid_platform`, `error.404.token_not_found`)
  now declare a machine-readable `remediation` hint (`fix_input` for both —
  backend is canon, overriding the heuristic that would resolve a 404
  `not_found` to `retry`) via `register_service_errors(..., remediation=...)`.
- `docs/errors.json` — the language-agnostic error-key registry (43 entries:
  core `COMMON_ERRORS` + cross-cutting verification/captcha keys + the two
  service keys), emitted by `generate_error_keys` and consumed by the frontend
  (`stapel-react` notifications pair) as the errors-bundle source.
- `tests/test_error_keys.py` — byte-stable drift gate (regenerate-and-diff, same
  discipline as schema.json/flow docs) plus artifact-shape and
  declared-remediation assertions. Regenerate with
  `STAPEL_REGEN_ERROR_KEYS=1 pytest tests/test_error_keys.py`.

### Changed
- Test settings (`conftest.py`) install `stapel_core.django.apps.CommonDjangoConfig`
  so the `generate_error_keys` management command is discoverable for the drift
  gate. No `@flow_step` flows exist in this module (0 flows is valid).


## 0.3.4 — 2026-07-06

### Changed
- Pinned `stapel-core` to the `>=0.8,<0.9` window (library-standard §7.1: one
  minor window; floor `0.8.0` is published on PyPI — no pin into the void).
- CI: added the release-track job (library-standard §7.4) — installs the package
  the way an end user does (`pip install .`, dependencies resolved from PyPI
  strictly by the declared pins, no git-main core, no editable siblings), asserts
  `stapel-core` resolves inside the `0.8` window, and runs an import smoke.
  Advisory (continue-on-error) until the whole stapel graph is on PyPI; becomes
  the blocking precondition for a `vX.Y.Z` tag once it is.


## 0.3.3 — 2026-07-06

### Packaging
- Tests excluded from the built wheel/sdist (the `stapel_notifications.tests`
  subpackage is no longer listed in `[tool.setuptools] packages`). Added
  `[project.urls]`, completed the trove classifiers (MIT/OSI, Python 3.13,
  `Typing :: Typed`, OS Independent, `3 :: Only`, Development Status) and a
  `[tool.ruff]` lint section (single source shared with the git hooks/CI).


## 0.3.2 — 2026-07-05

### Fixed
- `user_id` in comm schemas typed uuid, was integer — rejected valid
  `user.deleted` events. `schemas/consumes/user.deleted.json` now types
  `user_id` as `{"type": "string", "format": "uuid"}`, matching the
  UUID-pk canonical user and the auth/gdpr producers.


## 0.3.1 — 2026-07-04
### Added
- **translate→notifications loop fixed (comm seam).** New
  `@on_action("translations.changed")` subscriber: the event is a thin
  invalidation (`{language, keys_changed}`); values are pulled through the
  `translate.resolve` comm Function and merged into `TranslationCache`
  (declared in `schemas/consumes/translations.changed.json`).
- `manage.py sync_translations [--languages de,fr]` — initial population of
  the TranslationCache for all `NOTIFICATION_KEYS` across
  `STAPEL_NOTIFICATIONS['LANGUAGES']`.
- Lazy resolve-on-miss in the render path: a translation-cache miss calls
  `translate.resolve`, stores the value and proceeds; translate being down
  degrades to the built-in `en` fallback as before.
- Branding settings: `LOGO_URL` (set → `<img src=URL>` and no inline CID
  attachment; unset → packaged logo attached as `cid:logo` as before),
  `BRAND_PRIMARY`, `BRAND_PRIMARY_DARK`, `BRAND_BG`, `BRAND_TEXT`.
  All email templates now extend a single base layout
  (`templates/notifications/email/_base.html`) that renders header/logo/
  footer/colors from these settings — changing env vars restyles every
  email type without editing templates.
- `manage.py eject_notification_templates --out templates/ [--only a,b]
  [--dry-run] [--force]` — copies the packaged email templates (incl. the
  base layout) into the host project for on-site customization;
  skip-if-exists unless `--force`; prints loader-order next steps.
- `manage.py check_notifications [paths...]` — static AST lint over
  `request_notification(...)` call sites: literal types must be registered
  (built-ins + `STAPEL_NOTIFICATIONS['TYPES']`) unless the call passes
  `content_html`/`content_text`; exit 1 on error; dynamic types are
  warnings (cross-service literal call sites only — documented limitation).
- Raw-content escape hatch: `notification.requested` payloads may carry
  `content_html`/`content_text`; the body is rendered inside the base brand
  layout instead of a registered per-type template, and an unregistered
  type is then allowed (group defaults to `system`).
- `@on_action("user.deletion_initiated")` — account-closure grace period
  soft-deactivates the user's contact (`UserContact.is_active`, migration
  `0004`) and push tokens; full erasure stays on `user.deleted`. A contact
  sync or device re-registration reactivates them. **Known gap:** the gdpr
  module emits no "closure cancelled" event, so an explicit cancellation
  cannot proactively re-enable notifications — reactivation waits for the
  next sync.

### Removed
- Legacy Kafka consumer `manage.py consume_translations`
  (`TOPIC_TRANSLATIONS_CHANGED` / `EventType.TRANSLATIONS_CHANGED`,
  fat `{key, values}` payload). The topic never matched what translate now
  emits — replaced by the comm Action + Function pull above. The constants
  remain in stapel-core (deprecated) for deployments pinning the old
  contract.


## 0.3.0 — 2026-07-03

No functional changes — version alignment with the Stapel 0.3
release train; stapel-core dependency now `>=0.3.0,<0.4`.


## 0.2.0 — 2026-07-02

### Added
- `STAPEL_NOTIFICATIONS` settings namespace (`stapel_notifications.conf`):
  every previously hardcoded knob — providers, credentials, company
  branding, FRONTEND_URL — is overridable without forking. Legacy flat
  settings (`EMAIL_PROVIDER`, `TWILIO_*`, …) keep working.
- Open notification-type registry: `STAPEL_NOTIFICATIONS["TYPES"]` adds or
  overrides types (channels, group, email template) on top of the built-in
  catalog. `STAPEL_NOTIFICATIONS["EMAIL_TEMPLATES"]` maps/overrides email
  templates per type, merged over the built-in defaults.
- Channel providers accept dotted paths (`"myapp.email.SendgridProvider"`)
  besides built-in short names — same escape hatch as captcha backends.
  This now covers all three channels: `EMAIL_PROVIDER`, `SMS_PROVIDER`
  and the new `PUSH_PROVIDER` (built-ins: `fcm` — default, `mock`;
  FCM logic extracted into a provider class).
- GDPR / account-lifecycle notification types + email templates:
  `gdpr.export_ready` (vars: `download_url`), `gdpr.inactivity_warning`
  (vars: `days_remaining`), `gdpr.inactivity_closed` — all in the
  mandatory `auth` group (no unsubscribe).
- `workspace.invitation` notification type + email template (vars:
  `workspace_name`, `inviter_name`, `accept_url`; used by
  stapel-workspaces invitations).
- SMS opt-out preferences: `sms_messages` / `sms_system` fields on
  `UserNotificationSettings` (migration `0003_add_sms_preferences`),
  honored by `_should_send`, synced by the profiles consumer and included
  in the GDPR export — mirroring the email/push preferences.
- `user.deleted` comm Action subscriber erases contact data.
- `py.typed` marker (PEP 561) shipped in package data.

### Changed
- `routing.get_email_template()` replaces the module-level EMAIL_TEMPLATES
  lookup; precedence: per-type `"template"` key →
  `STAPEL_NOTIFICATIONS["EMAIL_TEMPLATES"]` → built-in default.
- Email templates namespaced from `templates/email/*` to
  `templates/notifications/email/*` so host projects' own `email/*`
  templates cannot collide with the app's (all render paths and includes
  updated). Hosts that referenced the old `email/...` paths directly must
  update to `notifications/email/...`.
- Legacy branding leftovers removed: `COMPANY_NAME` default is `Stapel`,
  GatewayAPI SMS sender default is now `Stapel`, bus consumer groups
  renamed to `stapel.notifications.*` (overridable via the
  `NOTIFICATIONS_CONSUMER_GROUP[_CONTACTS|_PROFILES|_TRANSLATIONS]` env
  vars). Marketplace-specific types (`new_message`, `report_reviewed`,
  `listing_expiring`, `listing_blocked`) are kept in the defaults: other
  modules and translation keys still reference them, so removal is not
  trivially safe.

### Fixed
- `POST /devices/` no longer silently re-binds a push token that belongs
  to another user: the previous binding is removed explicitly inside a
  transaction with an audit warning log line before the token is
  registered for the requesting user.

### Packaging
- Email templates, static and event schemas ship in the wheel.
- Django floor raised to 5.1.
