# Home Security

**A professional home alarm and safety control plane for Eva — local state, explicit clock, honest escalation.**

Home Security turns a plain JSON/YAML site description into a working alarm panel inside Eva:
sensors and zones, away/home/night/vacation arming, exit and entry delays, 24h/life-safety
priority, hashed keypad codes with duress and lockout, response rules, device control, incident
evidence, Markdown reports and an emergency escalation plan a human can actually read aloud.
Everything runs locally through one SQLite database and Eva's own HTTP service.

The plugin never pretends to be a monitoring company. It never dials emergency services itself.
It never claims a call happened when a human has not confirmed one.

- **Toolset:** `homesec` — 16 tools (`home_import`, `home_status`, `home_sensors`, `home_arm`,
  `home_disarm`, `home_panic`, `home_evaluate`, `home_events`, `home_rules`,
  `home_device_command`, `home_escalate_plan`, `home_confirm_authority_call`, `home_incident`,
  `home_report`, `home_users`, `home_schedule_check`)
- **CLI:** `eva homesec import|status|sensors|ingest|arm|disarm|panic|evaluate|events|rules|device|escalate-plan|confirm-call|incident|report|users|schedule-check`
- **Requires:** Eva `>=1.1.0`; Python 3.11+; SQLite (stdlib); optional PyYAML/ruamel.yaml only for
  YAML site files. No Python package dependencies.
- **Platforms:** Linux, macOS, Windows, FreeBSD, NetBSD and Akita Labs Adamantium.

## Disclosure

One local SQLite database (site configuration, PBKDF2-hashed codes, rules, runtime alarm state,
incidents/evidence and an append-only event log) lives under the plugin's data directory
(`services.data_dir/home_security.db`). HTTP requests go only through `services.http.request` to
device, notifier or voice-gateway webhook URLs configured in the site file; optional Bearer tokens
come from three declared optional secrets (`EVA_HOMESEC_DEVICE_TOKEN`, `EVA_HOMESEC_NOTIFY_TOKEN`,
`EVA_HOMESEC_VOICE_TOKEN`). Simulated devices are local-only and the default: they move rows in
SQLite and never touch real hardware without a configured webhook. The plugin **never dials
emergency services itself** — `home_confirm_authority_call` requires a one-time confirmation token
from `home_escalate_plan`, records the human confirmation, and either marks the incident
`ready_to_dial` or POSTs a call request to a configured voice gateway that owns the call. There
are no subprocesses, no model calls, no telemetry, no cloud service and no background polling.
Not legal advice; verify local emergency numbers, camera/recording consent and privacy law.

## Install and quick start

```sh
eva plugins install home-security --enable
```

1. Write a site file (see [Site configuration](#site-configuration)). Start from the examples in
   `tests/fixtures/site.json` or `tests/fixtures/site.yaml`.
2. Import it through the policy-checked reader:

   ```sh
   eva homesec import ~/maple-house.json
   ```

3. Check the panel:

   ```sh
   eva homesec status --detail site
   eva homesec sensors
   ```

4. Arm and watch the explicit clock in tests, or use the real clock in everyday use:

   ```sh
   eva homesec arm away
   eva homesec evaluate
   ```

5. Simulate a sensor report and inspect the panel:

   ```sh
   eva homesec ingest front_door --status open
   eva homesec evaluate
   eva homesec status
   ```

6. Build the emergency plan, have a **human** confirm the call, then record that confirmation:

   ```sh
   eva homesec escalate-plan
   # Read the script yourself. Dial the number yourself unless a voice gateway is configured.
   eva homesec confirm-call CONFIRM-1A2B3C4D --by "Alex (owner)"
   ```

7. Generate evidence:

   ```sh
   eva homesec report
   eva homesec report INCIDENT_ID --json > incident.json
   ```

Through the agent, use the `homesec` toolset. Every tool is callable without the CLI; the CLI and
tools share the same operations, validation, state machine and SQLite store.

## Site configuration

`home_import` accepts a JSON or YAML object. The file is read only after
`services.policy.check_read` allows its **absolute path**; reads are capped at 2 MB. The import is
validated as a whole: a bad zone reference, unknown country, duplicate id, bad webhook scheme,
duplicate plaintext code or missing required field rejects the whole file with a stable reason
and leaves any previous configuration untouched.

Minimal structure:

```yaml
site:
  name: Maple House
  address: 123 Example Lane, Testville
  country: CA                  # ISO alpha-2 or a recognised country name
  timezone: America/Toronto    # IANA name; default UTC
  exit_delay: 60               # seconds; per-zone/sensor exit_delay can raise it
  entry_delay: 30              # default for entry_exit zones
  escalation_delay: 30         # alarm -> escalating for intrusion
  life_safety_escalation_delay: 0
  supervision_seconds: 3600    # staleness flag; 0 disables staleness
  siren_pulse_seconds: 30
  schedule_window_seconds: 300
zones:
  - {id: front, name: Front Entry, kind: entry_exit, entry_delay: 30, exit_delay: 60}
  - {id: interior, name: Interior, kind: interior}          # away/vacation only by default
  - {id: kitchen, name: Kitchen, kind: life_safety}         # 24h, never bypassed
sensors:
  - {id: front_door, name: Front Door, zone: front, type: door, pets: false}
  - {id: hall_motion, name: Hall Motion, zone: interior, type: motion, pets: true}
  - {id: smoke_kitchen, name: Kitchen Smoke, zone: kitchen, type: smoke, battery: 92}
devices:
  - {id: siren_main, name: Main Siren, kind: siren, driver: simulated}
  - id: siren_web
    name: Webhook Siren
    kind: siren
    driver: webhook
    webhook_url: https://device.example.test/siren
    token_env: EVA_HOMESEC_DEVICE_TOKEN
contacts:
  - {id: alice, name: Alice, phone: "+15555550100", role: owner, priority: 1, keyholder: true,
     channels: [voice, sms], notify_url: https://contact.example.test/alice}
call_tree:
  - {contact: alice, delay_seconds: 0}
users:
  - id: alice
    name: Alice
    role: owner
    codes:
      - {code: "1234", label: primary}
      - {code: "9999", label: duress, duress: true}
schedules:
  - {id: night_arm, action: arm, mode: night, days: daily, at: "23:00",
     timezone: America/Toronto, window_seconds: 300}
notifiers:
  - {id: ntfy_owner, kind: ntfy, url: https://ntfy.sh/my-topic,
     token_env: EVA_HOMESEC_NOTIFY_TOKEN}
  - {id: json_ops, kind: json, url: https://hooks.example.test/security,
     token_env: EVA_HOMESEC_NOTIFY_TOKEN}
authority_gateway:
  webhook_url: https://voice.example.test/call
  token_env: EVA_HOMESEC_VOICE_TOKEN
  timeout_seconds: 15
rules:
  - id: water_leak_urgent
    trigger: {kind: alarm, alarm_type: life_safety, sensor: water_utility}
    actions: [{type: notify, target: json_ops, priority: high}]
    cooldown_seconds: 0
```

### Fields

| Area | Details |
| --- | --- |
| `site` | `name` (required), `address`, `country` (required; ISO alpha-2 or recognised name), `timezone` (default `UTC`), default delays and supervision window. Country decides the dial plan. An unknown country is rejected rather than guessing an emergency number. |
| `zones` | Non-empty list. `kind`: `entry_exit`, `perimeter`, `interior`, `life_safety`, `outdoor`, `custom`. `life_safety` zones (and explicit `life_safety: true`) are 24h. Default modes: interior = `[away, vacation]`, everything else = all four armed modes. `entry_delay`/`exit_delay` may be set per zone. |
| `sensors` | Non-empty list. `zone` must exist (single-zone sites may omit it). `type`: `contact`, `door`, `window`, `motion`, `glass`, `smoke`, `co`, `water`, `panic`, `freeze`, `heat`, `vibration`, `other`. `smoke`/`co`/`water`/`panic`/`freeze`/`heat` are life-safety, as are sensors in a life-safety zone. `entry_delay` inherits zone then site. `pets: true` records pet immunity for operators (the engine does not filter pet-immune motion; it only matches configured modes). `modes` overrides which arming modes include the sensor. Initial `state`/`online`/`tamper`/`battery` are accepted for testing or seed state. |
| `devices` | `kind`: `siren`, `light`, `lock`, `camera`, `switch`, `other`. `driver`: `simulated` (default, local state only) or `webhook` (requires `webhook_url`, optional `token_env`). Simulated devices reject a webhook URL so intent stays explicit. |
| `contacts` | Non-empty list. `phone` required; `role`, `priority`, `keyholder`, `channels`, optional `notify_url`/`email`. These are call-tree and notification recipients, not user codes. |
| `call_tree` | Ordered list of contact ids or `{contact, delay_seconds}`. Omitted: derived from contacts by priority with 0s, 60s, 120s... A missing list uses contacts; an empty explicit list is rejected. Call-after seconds are cumulative in the plan. |
| `users` (or `keyholders`) | `role`: `owner`, `member`, `guest`. Codes: `code`, `duress_code`, or `codes: [{code, label, duress}]`. 4–12 letters/digits with no spaces. Codes must be unique across all users; hashed during import. |
| `schedules` | `action`: `arm` (requires `mode`) or `disarm`. `days`: day names, 0–6, `daily`, `weekdays`, `weekends`, or a list. `at`: 24h `HH:MM`; `timezone` inherits site; `window_seconds` is a grace window (default from site). One trigger per local scheduled date. |
| `notifiers` | `kind`: `ntfy` or `json` (`webhook` accepted as an alias for `json`). `url` required, http(s). Optional `token_env` must be one of the three declared secrets. `enabled`, `priority`, `title`. |
| `authority_gateway` | Optional voice-gateway webhook. `webhook_url`/`url`, optional `token_env`, `timeout_seconds` 1–60. Absent means confirmations end at `ready_to_dial`. |
| `rules` | Extra rules merged with built-ins. Same id as a built-in replaces it (it can then be disabled, not removed). Unknown fields/actions/triggers are rejected with a field-specific message. |

### What import does

- Validates and hashes all codes with PBKDF2-HMAC-SHA256, a random 16-byte salt and 210,000
  iterations. Plaintext codes are dropped before storage; the copy in `config_json` contains only
  user metadata and credential counts, never hashes, salts, plaintext or token environment names.
- Replaces configuration tables, resets the alarm to `idle/disarmed`, and clears keypad lockout.
- Preserves the append-only event log and incident history. Open incidents are closed with
  resolution `site configuration replaced` and an `incident_closed` event.
- Refuses with `invalid_state` while the panel is not idle (armed, exit/entry pending, alarm,
  escalating, acknowledged, resolved). Pass `force=true` to replace during an active state; this
  closes open incidents and resets the runtime state.
- Emits `site_imported` and returns counts plus warnings when user codes, notifiers or a voice
  gateway are absent.

A re-import does **not** delete old events or incidents. It also resets custom rules added through
`home_rules`; the site file is the configuration source of truth.

## Arming modes, delays and the state machine

States: `idle -> exit_pending -> armed -> entry_pending -> alarm -> escalating -> acknowledged ->
resolved -> idle`. Life-safety and panic alarms may jump straight to `alarm` from any state because
24h/life-safety zones are never bypassed by arming.

| Mode | What is armed | Typical use |
| --- | --- | --- |
| `away` | All non-life sensors (perimeter, entry/exit, interior). | Nobody home. |
| `vacation` | Same sensor selection as away; a distinct mode label for logs/schedules. | Extended absence. |
| `home` | Perimeter and entry/exit; interior zones are bypassed unless their `modes` includes `home`. | Someone home and moving inside. |
| `night` | Same default selection as home; set `modes` on a motion zone/sensor to include `night` if you want interior motion armed overnight. | Sleeping. |
| `disarmed` | The `mode` value while `idle`; not an arm target. | Ready to arm. |

- `home_arm(mode)` requires `idle`. Any open enabled non-life sensor whose modes include the target
  mode blocks arming with `zone_open` and details `sensor_id`, `zone_id`, `open_count`. The blocked
  attempt is logged as `arm_blocked`. Life-safety sensors never block arming.
- Exit delay: the greater of the site `exit_delay` and any explicit per-zone/per-sensor exit delays
  for active devices. Above zero, `home_arm` enters `exit_pending` with `exit_deadline`; a later
  tick arms at/after the deadline. If any protected sensor is still open at expiry, the panel fails
  safe to `idle` and logs `arm_failed` instead of pretending to arm.
- Entry delay: when an armed intrusion sensor opens, `entry_delay_started` is logged and the state
  becomes `entry_pending` with `entry_deadline`; at/after the deadline a tick raises the alarm.
  Disarming with a valid code before the deadline cancels it. Zero-delay perimeter sensors alarm
  immediately, and zero-delay interior motion tripping during an entry delay alarms immediately.
- Closing a door does not cancel a started entry delay; a valid code does. At the exact deadline,
  the alarm fires before a same-timestamp disarm resolves it.
- Every stateful call auto-evaluates due timers at its `now` before doing its own work. Use
  `home_evaluate(now=...)` to advance deliberately. All timestamps are UTC epoch internally and
  ISO-8601 `...Z` in output; `now` accepts ISO-8601 (naive is UTC), an integer epoch, or a numeric
  epoch string.
- Life-safety zones are always active. A smoke/CO/water/panic/freeze/heat sensor tripping while
  disarmed, armed, exit-pending, entry-pending or acknowledged raises a critical `life_safety`
  alarm immediately. `life_safety_escalation_delay` defaults to `0`.
- `home_panic` raises a critical `panic` alarm immediately from any state and opens a `panic`
  incident; repeated panic presses stay on the same incident and add evidence. Panic is
  life-safety priority (zero default escalation delay).
- `home_evaluate` also auto-turns off a pulsing siren when its `pulse_until` passes and returns
  `resolved` to `idle`.

`home_status` returns the current state, mode, alarm type, trigger sensor/zone, incident id,
deadlines, `remaining_seconds` and `version`.

## Codes, roles, lockout and duress

- Codes are hashed with **PBKDF2-HMAC-SHA256**, random 16-byte salt, 210,000 iterations and
  constant-time verification. Plaintext is never stored, logged, returned or written to
  `config_json`. Even auth-failure events contain only attempt counts.
- Five bad codes inside five minutes lock the keypad for five minutes from the fifth failure
  (`locked_out` with `retry_after`). A valid code cannot bypass an active lockout. A valid code
  clears the failure counter. Failures older than the five-minute window reset the counter.
  `home_users(action="unlock")` clears lockout immediately (logged as `auth_unlocked`).
- Roles: `owner` and `member` can arm with a code and disarm. `guest` codes are refused for arm and
  disarm (`forbidden_role`); arming without a code (keypad/system path) has no user identity. A
  duress code can disarm regardless of role but cannot arm.
- A **duress code** disarms silently: state goes to `idle`, no siren is requested, a critical
  `duress` incident opens, a `duress_disarm` event is logged, and the built-in `builtin_duress`
  rule notifies configured webhooks *without* siren/lights. If another alarm was active, its
  incident is resolved and replaced by the duress incident. Local siren is not sounded; a custom
  rule can change that for your site.
- Wrong codes return `bad_code` with `attempts_remaining`; lockout returns `locked_out`. Messages
  never echo the attempted code.
- `home_users` actions: `list` (roles, active flags, credential labels and duress flags — no hashes,
  salts or codes), `add`, `set_code` (replaces all credentials for a user, preserves active when
  omitted), `remove` (deactivates; warns when no active owner remains) and `unlock`. Codes must be
  unique across users, and duplicate attempts return `duplicate_code` without echoing the code.

## Sensor ingestion and supervision

`home_sensors(action="ingest", sensor_id=...)` accepts any combination of:

| Field | Meaning |
| --- | --- |
| `status` | `open`/`tripped` = active; `closed`/`clear` = inactive. Repeating the same state logs nothing and does not re-trigger. |
| `online` | `false` logs `sensor_offline` (warning); `true` logs `sensor_online`. Offline does not create an intrusion alarm, but adds evidence if an incident is active. |
| `tamper` | `true` logs `sensor_tamper` (warning); `false` logs `sensor_tamper_cleared`. Tamper alerts fire matching rules (built-in `builtin_tamper`). |
| `battery` | Integer 0–100. Lowering to 20 or below logs `battery_low` (warning, triggers `builtin_battery`); other changes log `sensor_battery`. |
| `note` | Stored in event data; never used as a secret store. |

`home_sensors(action="list")` returns each sensor's state, active flag, online/tamper/battery,
life-safety, pet immunity, entry/exit delay, modes, `bypassed_for_current_mode`, and `stale`
(`now - last_seen > supervision_seconds` when supervision is above zero). Filters: `zone`,
`active_only`, `life_safety`, `online`, `sensor_id`.

Aliases such as `sensor_trip` and `sensor_clear` work as rule trigger kinds and match
open/tripped and closed/clear events respectively.

## Rules engine

Rules map an event to ordered actions. Built-ins:

| Rule id | Trigger | Actions |
| --- | --- | --- |
| `builtin_life_safety` | `alarm` with `life_safety: true` | siren pulse, all lights on at 100, notify all (priority critical) |
| `builtin_intrusion` | `alarm` with `life_safety: false` | siren pulse, all lights on at 100, notify all (priority high) |
| `builtin_duress` | `duress_disarm` | notify all "Silent duress alarm" (priority urgent), no siren/lights |
| `builtin_escalating` | `escalating` | notify all (priority urgent) unless `notify_on_escalation` is false |
| `builtin_tamper` | `sensor_tamper` | notify all (priority high), 300s cooldown |
| `builtin_offline` | `sensor_offline` | notify all, 600s cooldown |
| `builtin_battery` | `battery_low` | notify all, 3600s cooldown |

Triggers: `alarm`, `panic`, `sensor_open`, `sensor_tripped`, `sensor_closed`, `sensor_clear`,
`sensor_tamper`, `sensor_offline`, `battery_low`, `duress_disarm`, `escalating`,
`entry_delay_started`, `armed`, `disarm`, `device_command`, `arm_failed`, plus aliases
`sensor_trip`/`sensor_clear`. Optional filters: `zone`, `sensor`, `life_safety` (for `alarm`) and
`alarm_type`.

Actions:

- `notify`: `target` = `all`/`notifiers`/`contacts`/`owner`, a configured notifier id, a
  `notifier` field, or an ad-hoc `url`. `title`, `message` (templates support `{site_name}`,
  `{event}`, `{zone}`, `{sensor}`, `{severity}`, `{alarm_type}`, `{incident_id}`, `{address}`),
  `priority` (`min`/`low`/`default`/`high`/`urgent`; critical maps to urgent).
- `siren`: `pattern` `on`/`off`/`pulse` (default pulse), optional `device`/`devices`,
  `duration_seconds` 1–600 (defaults to site `siren_pulse_seconds`). Omitted device targets all
  sirens.
- `lights`: `state` `on`/`off` (default on), optional `devices`, `brightness` 0–100. Omitted
  devices targets all lights.
- `escalate`: moves `alarm` to `escalating` immediately (useful on a custom `alarm` rule; it is a
  no-op in other states). The built-in rules do not include it; escalation follows the timer.

**Cooldown and dedupe:** each rule's dedupe key is `trigger:zone:sensor:alarm_type`. The same event
is never handled twice, and the same key is skipped while inside `cooldown_seconds`. Fire counts
are visible via `home_rules(action="list")`. Rules run in `priority` order (lower first).
Built-ins can be disabled and re-enabled, not removed (`builtin_rule`); custom rules can be
removed. A failed webhook becomes a `notify_failed` event and never stops the alarm state machine.

Example custom rule via `home_rules`:

```json
{
  "action": "add",
  "rule_id": "garage_tamper_ping",
  "name": "Garage tamper ping",
  "trigger_kind": "sensor_tamper",
  "zone": "garage",
  "actions": [
    {"type": "notify", "target": "json_ops", "title": "Garage tamper", "message": "{sensor} tampered at {site_name}"}
  ],
  "cooldown_seconds": 300,
  "priority": 40
}
```

## Devices and notifiers

Device commands: `siren_on`, `siren_off`, `siren_pulse`, `light_on`, `light_off`, `lock_unlock`,
`lock_lock`, `snapshot`, `on`, `off`. The command must match the device kind, otherwise
`unsupported_command`.

- **simulated** (default): updates SQLite only. `snapshot` generates a snapshot id and metadata
  with `simulated: true` and `image_available: false`; no image is captured, generated or written.
- **webhook**: POSTs JSON through `services.http.request` to `webhook_url`:

  ```json
  {"source":"eva-home-security","version":1,"device_id":"siren_web","device_kind":"siren",
   "device_name":"Webhook Siren","command":"siren_pulse","issued_at":1798804920,
   "issued_at_iso":"2027-01-01T12:02:00Z","params":{"duration_seconds":30}}
  ```

  A non-2xx response or transport error leaves the local state unchanged, logs a failed
  `device_command` event, and returns a ToolError (`device_webhook_failed` for remote failures,
  `unsupported_command` for kind mismatches, `unknown_device` for missing ids). A pulsing siren
  auto-clears its local `pulsing` marker when the pulse window elapses; no off webhook is sent
  automatically in that case.

Notifiers:

- **ntfy**: POST plain text to the configured URL with headers `Title`, `Priority` (1–5 from
  `min`/`low`/`default`/`high`/`urgent`), `Tags`, and optional `Authorization: Bearer …`.
  `priority` on the notifier wins over payload priority when present.
- **json**: POST a JSON alert with `source`, `version`, `site`, `event_kind`, `event_id`,
  `incident_id`, `severity`, `alarm_type`, `zone`, `sensor`, `title`, `message`, `priority`, `ts`
  and `tags`, plus optional Bearer auth.

Bearer tokens are read from the declared optional secret named by `token_env`; they are not
stored in SQLite, returned in tool output, included in reports or written to events. Contact
`notify_url` targets receive the same JSON payload with `contact_id`. A contact with no
`notify_url` is skipped for webhook notifications (phone numbers are never dialled).

## Escalation, dial plans and human confirmation

The plugin never dials emergency services. The workflow is deliberately two-person safe:

1. `home_escalate_plan(incident_id?)` returns the active incident's call tree (ordered contacts,
   phones, channels, per-step delay and cumulative `call_after_seconds`), the country dial plan
   (`dial_number`, `recommended_service`, `service_number`, `police`/`fire`/`medical` numbers), a
   read-aloud script, and the incident's one-time `confirm_token`. Generating a plan is logged;
   the token is shown there and nowhere else (incident tools hide it).
2. A **human** reads the script, dials the number themselves, and confirms the call happened.
3. `home_confirm_authority_call(confirm_token=..., confirmed_by="...")` validates the token with a
   constant-time comparison. Only then does it log `authority_call_confirmed`:
   - With **no authority voice gateway** configured: marks the incident `ready_to_dial`, logs
     `authority_call_ready_to_dial`, and returns `status: "ready_to_dial"`, `request_sent: false`,
     `dialled: false`. A human must dial manually.
   - With a voice gateway configured: POSTs a call-request document (incident id, dial/service
     numbers, read-aloud script, call tree, confirmation time/by) with optional Bearer auth. On
     2xx it marks `call_requested`, logs `authority_call_requested`, and returns
     `status: "call_requested"`, `request_sent: true`, **`dialled: false`** — the gateway owns the
     call. A gateway failure records the confirmation, marks `dispatch_failed`, logs
     `authority_call_failed`, and returns `call_request_failed`; the same token may be retried.
4. A wrong token is rejected (`invalid_token`), logged as `authority_call_token_rejected` without
   the supplied token, and no HTTP request is made. Empty token → `confirm_token_required`. An
   already confirmed plan → `already_confirmed`. Closed/resolved incidents → `invalid_state`.

Dial plans are static, bundled mappings for 60+ countries. Examples: Canada/US `911`; UK/Ireland
`999`; Australia `000`; New Zealand `111`; most of Europe `112`; Japan police `110`, fire/medical
`119`. `recommended_service` is police for intrusion/panic/duress, fire for smoke/heat, medical
for CO, primary for water/freeze; `service_number` uses that service's number (for example Japan
fire `119`). The primary number is always included. An unknown country fails import with
`unsupported_country`: verify your local number and extend the plan rather than trusting a guess.
The plan's notes are guidance only, not a substitute for local emergency knowledge.

The read-aloud script states the site name and address, the alarm type and sensor/zone, the
service and number to dispatch, the incident reference, and the primary account contact. It is
written for the operator to read after a human places the call; it never says the plugin placed
one.

## Incidents, evidence and reports

A security alarm automatically opens an incident (`type`: `intrusion`, `life_safety`, `panic` or
`duress`; severity critical for life-safety/panic/duress, error for intrusion) and stores a sensor
snapshot plus the triggering event reference as evidence. `duress` incidents are critical even
though the panel is disarmed.

- `home_incident(action="open")` opens a manual incident (`incident_type` sanitised, e.g. `manual`,
  `suspicious_activity`, severity low/medium/high/critical). Manual incidents do not alter the
  alarm state.
- `update` changes summary/severity and appends a note/evidence row; `acknowledge` moves an active
  alarm from `alarm`/`escalating` to `acknowledged` (or acknowledges a manual incident);
  `resolve`/`close` closes the incident and moves a linked active alarm to `resolved`. A closed
  incident cannot be updated (`invalid_state`).
- `get` returns the incident, a deduplicated chronological timeline (tagged events plus trigger
  events referenced by evidence), evidence notes, and authority status without the token.
  `list` filters by status.
- While an incident is active, additional active sensors, offline/tamper changes and notes add
  evidence. Events are append-only: SQLite triggers reject `UPDATE` and `DELETE` on `events`.
- `home_report` renders Markdown from the log. With an incident (given, active, or latest) it
  includes: incident metadata, chronology, actions taken, sensor evidence table and notes,
  escalation/authority status and call tree, read-aloud script when available, and the full audit
  trail. With no incident it renders a site activity report for `since`..`until` (default last 7
  days) with current state, counts, chronology and a sensor snapshot. Reports never contain codes,
  hashes, tokens or bearer secrets, and state plainly that the plugin never dials and the document
  is operational evidence, not legal advice.

## Schedules

`home_schedule_check(now=...)` applies due auto arm/disarm entries. Each schedule has days
(Mon=0..Sun=6), local `HH:MM`, an IANA timezone (site default or UTC), an enabled flag and a grace
window (default 300s). It is due once per local scheduled date when
`scheduled <= now < scheduled + window` (with a zero window, only at the exact second). DST is
handled by `zoneinfo`; use explicit `now` in tests.

- Arm schedules only act from `idle`. A blocked arm (for example `zone_open`) is reported in the
  entry as `applied: false`, `reason: "zone_open"` and logged as `schedule_skipped`; it is never
  forced. The scheduled date is marked handled before acting so a failure does not retry every
  minute.
- Disarm schedules disarm `exit_pending`, `armed` or `entry_pending` states but **never clear an
  active alarm** (`alarm`, `escalating`, `acknowledged`) — those return `reason: "alarm_active"`.
- Disabled schedules are skipped. Each result entry includes `schedule_id`, `action`, `mode`,
  `scheduled_for`, `applied`, `reason` and `state_after`.

## CLI cheat sheet

```text
eva homesec import PATH [--force] [--now TIME]
eva homesec status [--detail summary|site|full] [--json] [--now TIME]
eva homesec sensors [--zone ID] [--active] [--json] [--now TIME]
eva homesec ingest SENSOR [--status open|closed|tripped|clear] [--online|--offline]
                        [--tamper|--clear-tamper] [--battery PCT] [--note TEXT] [--now TIME]
eva homesec arm away|home|night|vacation [--code CODE] [--now TIME]
eva homesec disarm [--code CODE] [--now TIME]
eva homesec panic [--code CODE] [--zone Z] [--sensor S] [--note TEXT] [--now TIME]
eva homesec evaluate [--json] [--now TIME]
eva homesec events [--since T] [--until T] [--kind K ...] [--zone Z] [--sensor S]
                   [--incident ID] [--severity S] [--limit N] [--order asc|desc]
                   [--json] [--now TIME]
eva homesec rules [--json] [--now TIME]
eva homesec rule-add PAYLOAD_JSON [--now TIME]
eva homesec rule enable|disable|remove RULE_ID [--now TIME]
eva homesec device DEVICE_ID siren_on|siren_off|siren_pulse|light_on|light_off|lock_unlock|lock_lock|snapshot|on|off
                       [--brightness N] [--duration N] [--now TIME]
eva homesec escalate-plan [INCIDENT] [--json] [--now TIME]
eva homesec confirm-call TOKEN [--incident ID] [--by NAME] [--json] [--now TIME]
eva homesec incident list|get|open|update|acknowledge|resolve|close [INCIDENT]
                        [--summary TEXT] [--note TEXT] [--evidence TEXT] [--type T]
                        [--severity low|medium|high|critical] [--resolution TEXT]
                        [--status S] [--limit N] [--json] [--now TIME]
eva homesec report [INCIDENT] [--since T] [--until T] [--json] [--now TIME]
eva homesec users list|add|set_code|remove|unlock [USER] [--name N] [--role owner|member|guest]
                       [--code CODE] [--duress-code CODE] [--json] [--now TIME]
eva homesec schedule-check [--json] [--now TIME]
```

On a real terminal `disarm` and user-code entry prompt with hidden input when `--code` is omitted.
`--code` remains available for scripts and tests, with the usual shell-history/process-list
caveat; prefer the prompt for live PINs. The CLI never echoes codes.

## Error reasons

`ToolError.details.reason` is stable and model-readable. Common values:

| Reason | When |
| --- | --- |
| `not_configured` | No site config has been imported. |
| `invalid_state` | Action not allowed in the current alarm/incident state (e.g. arm while armed, confirm a closed incident). |
| `bad_code` | Wrong access code (with `attempts_remaining`). |
| `locked_out` | Keypad locked after five bad codes (with `retry_after`). |
| `forbidden_role` | Guest code tried to arm/disarm, or a duress code tried to arm. |
| `invalid_code` | Code shape rejected (not 4–12 letters/digits, or blank for config/user tools). |
| `duplicate_code` / `duplicate_user` | New credential/user collides; the code is not echoed. |
| `zone_open` | Arming blocked by open protected sensor(s); details include first sensor/zone and count. |
| `unknown_sensor` / `unknown_device` / `unknown_rule` / `unknown_incident` | Unknown id. |
| `unsupported_command` | Device command not valid for that device kind, or unknown command. |
| `device_webhook_failed` / `call_request_failed` | Remote webhook failed; details include HTTP status when available. |
| `confirm_token_required` / `invalid_token` / `already_confirmed` | Authority-call confirmation guards. |
| `no_incident` | Escalation plan, confirmation or close requested when no incident exists (or none is active). |
| `invalid_input` / `invalid_config` | Shape/validation failures (field details included). |
| `read_denied` / `file_not_found` / `config_too_large` | Site config read failures. |
| `invalid_time` / `invalid_timezone` | Unparseable clock or unknown IANA zone. |
| `unsupported_country` | Country not in the bundled dial plan. |
| `builtin_rule` | Tried to remove a built-in rule (disable it instead). |

## Storage and backup

`<plugin data dir>/home_security.db` (SQLite) holds: `site` (normalised config + redacted snapshot),
`zones`, `sensors`, `devices`, `contacts`, `call_tree`, `users`, `credentials` (hashes/salts only),
`schedules`, `rules`, `rule_fires`, `alarm_state`, `incidents`, `incident_evidence`, `events`
(append-only triggers) and `auth_guard`. Delete the file to reset the plugin instance; export
reports first. Back up by copying the database while idle, or use SQLite's backup API. The database
contains private site data, phone numbers, incident notes and password hashes — protect it
accordingly. There is no remote backup or telemetry.

## Testing

The suite is fully offline: `TestHost`/`FakeServices`, scripted `FakeHttp`, fixed clocks, temporary
SQLite files. From `/srv/eva-agent`:

```sh
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python /srv/eva-home/installs/c4b83665aad36203/environments/7cf24ac2c5d542d28be7ef98afa74ead/venv/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/home-security/tests -q
```

It covers config import/policy/hash-at-rest, every state transition and timer, sensor rules,
duress/lockout/roles, device drivers, notifier payloads and bearer auth, escalation and retry,
incidents/reports, schedules/timezones, CLI and the manifest contract (106 tests).

## Limits and cautions

- This is a local control plane, not a certified fire/medical/life-safety system, a monitored
  alarm service or a substitute for working smoke/CO detectors with their own alarms. Do not rely
  on it as the sole protection for life or property.
- No background scheduler runs by itself: call `home_schedule_check` from an Eva cron/timer if
  you want scheduled arm/disarm; call `home_evaluate` periodically if a sensor stream is not
  driving it. Entry/exit deadlines and escalation timers advance only when a tool/CLI call runs.
- Webhook notifications and device control depend on the configured services, network and Eva's
  HTTP policy. Failures are logged honestly, never hidden as success.
- Camera `snapshot` with the simulated driver returns metadata only; with the webhook driver it
  only sends the command and lets the device deliver any image. Check recording consent and
  privacy law before using cameras or keeping incident evidence.
- Duress is a silent alarm path by default. Decide deliberately whether local sirens should also
  sound for your household's safety plan; the built-in rule does not.
- Verify your country's emergency numbers and dispatch expectations. The bundled dial plan is
  guidance, not legal or emergency-services advice.
- Event log rows are append-only at the SQLite trigger level; anyone with write access to the
  database file could drop the triggers, so protect filesystem permissions.
- Re-importing configuration resets runtime state and closes open incidents. Export a report first
  if you need the active state preserved outside the log.