# Office Security

Physical office security for Eva: a local, auditable access-control and incident layer for a real
office — badge-swipe decisions, door alarms, visitors, muster roll-call, site modes, escalation
plans, incidents with evidence chain of custody, and Markdown reports.

Everything is offline-first: configuration and state live in one SQLite file under the plugin's
data directory, decisions are deterministic and logged to an append-only event journal, and the
only network traffic is optional webhook calls to a door controller or voice gateway you
configure. The plugin **never dials emergency services itself** — a human places every call and
the plugin records who confirmed it.

- **Toolset:** `officesec` (16 tools, all prefixed `office_`)
- **CLI:** `eva officesec …`
- **Version:** 0.1.0 · MIT · Akita Labs

## Install

From the Eva Market catalog:

```bash
eva plugins install office-security --enable
```

Or, developing from a checkout:

```bash
eva plugins validate /path/to/office-security --require-sdk
eva plugins doctor /path/to/office-security
```

The plugin needs `PyYAML` (declared in `pyproject.toml`) only to read YAML configuration files;
JSON configuration works without it. `zoneinfo` (stdlib) supplies IANA time zones — on a host
without a system tz database, install the `tzdata` package or keep the site timezone `UTC`.

## Quick start

1. Write a site configuration (JSON or YAML; see [Configuration](#configuration)), e.g. `site.yaml`.
2. Import it: `eva officesec import site.yaml` (or the `office_import` tool).
3. Look at the dashboard: `eva officesec status`.
4. Evaluate a swipe: `eva officesec swipe B-1001 main`.
5. Open the door listing, presence, events: `eva officesec doors`, `presence`, `events`.

## Configuration

`office_import` reads **one** JSON or YAML file at the path you pass, after Eva's read policy
(`services.policy.check_read`) allows it. Re-importing replaces config-sourced badges (runtime
status changes such as lost/suspended are preserved), keeps runtime and visitor badges, and leaves
events, incidents, visitors, presence and mode untouched.

```yaml
site:
  name: Harbour House
  address: 12 Quay Street, Testville
  country: CA                 # chooses the default emergency number (911/999/000/111/112)
  timezone: America/Toronto   # schedules evaluate in this zone; default UTC
  dial_plan:                  # optional; a string sets every service to that number
    emergency: "911"
    police: "911"
    fire: "911"
    medical: "911"
    security: "+1-555-0100"

schedules:
  work_hours:
    windows:
      - {days: [mon, tue, wed, thu, fri], start: "08:00", end: "18:00"}
    holidays: ["2027-01-01"]     # closed all day (local date)
  sat:
    windows:
      - {days: [sat], start: "09:00", end: "13:00"}

doors:
  - id: main
    name: Main Entrance
    zone: lobby
    exterior: true               # shelter mode locks exterior doors by default
    controller: ctrl-1           # passed to the device driver
    reader: r-main
    unlock_seconds: 5            # how long an allowed swipe holds the door unlocked
    held_open_seconds: 30        # held_open alarms at/after this duration
    access:
      groups: [employees, staff] # allowed badge groups; empty = any group
      schedules: [work_hours]    # any listed schedule open; empty = any time
      clearance: 1               # minimum badge clearance
      anti_passback: true        # in/out must alternate per badge at this door
      escort_required: false     # badge must have an escort on file
      after_hours_groups: [employees, staff]  # defaults to `groups` when omitted
      scheduled_unlock: true     # schedule_check may unlock/lock this door
  - id: server
    name: Server Room
    exterior: false
    access: {groups: [admins], clearance: 3, escort_required: true}
  - id: dock
    name: Loading Dock
    exterior: true
    access: {groups: [employees, contractors], schedules: [work_hours, sat]}
  - id: lobby
    name: Lobby Inner Door
    exterior: false
    access: {groups: []}          # any badge, any time

# Optional: rules keyed by door id instead of (or alongside) door.access
# access_rules:
#   main: {groups: [employees, staff], schedules: [work_hours]}

holders:                          # optional; badges reference a holder id to inherit fields
  - id: H-ALICE
    name: Alice Example
    role: employee
    groups: [employees]
    clearance: 2
    expires: "2027-12-31"
  - id: H-BOB
    name: Bob Example
    role: contractor
    groups: [contractors]
    clearance: 1

badges:
  - {id: B-1001, holder: H-ALICE, status: active}      # inherits name, role, groups, clearance, expiry
  - {id: B-1002, holder: H-BOB, expires: "2027-01-10"} # badge fields override holder fields
  - {id: B-1003, holder: Carol Cleaner, role: staff, groups: [staff, employees], clearance: 2}
  - {id: B-1004, holder: Dan Server, role: admin, groups: [admins], clearance: 3}
  - {id: B-1005, holder: Eve Expired, groups: [employees], clearance: 2, expires: "2026-12-31"}
  - {id: B-1006, holder: Frank Lost, role: employee, status: lost}
  - {id: B-1011, holder: Mona Manager, role: admin, groups: [admins], clearance: 3, escort: Henry Escort}

keyholders:                       # ordered by priority (ascending); phone is required
  - {name: Kathy Keyholder, role: facilities, phone: "+1-555-0101", alt_phone: "+1-555-0191", priority: 1}
  - {name: Karl Keyholder, role: owner, phone: "+1-555-0102", priority: 2}
# `call_tree:` is accepted as an alias for `keyholders:`

muster_points:
  - {id: MP-1, name: Front car park, location: North side}
  - {id: MP-2, name: Side lawn}

modes:                            # optional overrides of the built-in mode definitions
  lockdown:
    allow_groups: [security]      # badges in these groups may still use locked doors
    doors: {"*": lock}            # door id (or "*") -> normal | lock | unlock | after_hours
  after_hours:
    doors: {"*": after_hours}
    allow_groups: []

rules:                            # alarm rules; omitted = built-in defaults below
  - {id: forced-door, on: door.forced, severity: critical, cooldown_seconds: 60}
  - {id: held-open, on: held_open, severity: warning, cooldown_seconds: 300}
  - {id: tamper, on: tamper, severity: critical, cooldown_seconds: 600}

escalation:
  keyholder_ack_seconds: 30       # wait for keyholder #1 before calling keyholder #2
  next_keyholder_seconds: 45      # spacing between later keyholders
  authority_call_seconds: 60      # delay after the call tree before the emergency service step

visitor_clearance: 0              # clearance on temporary visitor badges
visitor_default_hours: 8          # default visitor pass expiry when add omits expires_at
```

### Fields and rules

- **Schedules** — windows are evaluated in the schedule's `timezone`, else the site's, else UTC.
  `start` is inclusive, `end` exclusive; `24:00` is allowed as an end. A window whose `end` is
  earlier than its `start` crosses midnight into the next day. `holidays` (YYYY-MM-DD, local dates)
  close the schedule for that whole day. Days accept `mon…sun`, full names, `0-6` (Mon=0) and
  `mon-fri` ranges.
- **Badges** — `status` is `active`, `suspended`, `lost` or `revoked`. `expires` may be a date
  (valid through 23:59:59 UTC that day) or an ISO date-time. When `groups` is omitted a badge
  belongs to its role and the role's plural (`employee` → `["employee", "employees"]`).
- **Access rules** — checked in this order: groups, clearance, schedules, escort, anti-passback.
  An empty `groups` list means "any badge"; an empty `schedules` list means "any time".
- **Modes** — built-in definitions: `normal` (each door follows its rule), `lockdown` (all doors
  locked), `shelter` (exterior doors locked, interior doors follow their rules), `secure` (all
  doors locked), `after_hours` (each door uses its `after_hours_groups` and ignores schedules).
  A mode's `doors` map overrides any door (`"*"` is the default); `lock` and `after_hours` make
  `office_mode set` send a lock command, `unlock` sends an unlock held until the mode changes.
  In `lock` mode only badges in the mode's `allow_groups` get past the lock, and they still have
  to satisfy the door's normal rule.
- **Dial plan** — default from `site.country`: US/CA 911, GB/IE/HK/SG/MY/AE 999, AU 000, NZ 111,
  JP/KR 119, CN 110, BR 190, most of Europe 112, anything unlisted 112. A `dial_plan` string sets
  every service; a mapping overrides individual services (`emergency`, `police`, `fire`, `medical`,
  `security`) and inherits `emergency` for any it omits.
- **Escalation timers** — keyholder *i* is scheduled at `0` (i = 0) or
  `keyholder_ack_seconds + (i - 1) * next_keyholder_seconds`; the emergency-service step follows
  `keyholder_ack_seconds + max(0, n - 1) * next_keyholder_seconds + authority_call_seconds`.

Validation errors come back as a `ToolError` with `reason: "invalid_config"` whose message names
the first problem (and an `errors` count); nothing is imported when any check fails.

## Tools (toolset `officesec`)

All tools accept an optional `now` ISO-8601 date-time (`"2027-01-04T14:00:00Z"`; naive values are
UTC) for reproducible runs, and return `ToolError` with a stable `reason` code on failure.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `office_import` | `path` | `{imported, site, timezone, country, doors, schedules, badges, keyholders, muster_points, modes, rules, dial_plan, revision, source, imported_at}` |
| `office_site` | — | `{configured, site, mode, doors:{total,unlocked,alarmed,sensors_offline}, badges, presence, visitors, open_incidents, active_alarms, keyholders, muster_points, escalation_timers, alarm_rules, device_driver, config, last_closing_check}` |
| `office_badge_swipe` | `badge`, `door`, `direction` (`in`/`out`/`auto`) | `{allowed, reason, detail, badge, door, direction, at, mode, override, event_seq, unlock:{issued,driver,status,detail}, door_state?}` |
| `office_door_event` | `door`, `event` (`forced`/`held_open`/`closed`/`tamper`/`sensor_offline`/`sensor_online`), `seconds_open?`, `note?` | `{door, event, at, alarm_raised, alarms, suppressed_rules, normal_opening, below_threshold, alarms_cleared, door_state}` |
| `office_doors` | `door?`, `schedule_check?`, `apply?` | `{mode, count, doors:[{id,name,zone,exterior,controller,lock_state,locked,unlocked,held_open,alarmed,sensor_online,unlock_until,last_event_at,override,held_open_seconds,alarm_count,active_alarms}], schedule?}` |
| `office_presence` | `action` (`status`/`badges`/`badge_get`/`badge_status`/`badge_add`), `badge?`, `status?`, `group?`, `q?`, `holder?`, `role?`, `clearance?`, `expires?`, `escort?`, `note?` | status → `{total, counts, employees, contractors, visitors, others}`; badges → `{count, badges}`; badge_get → badge + `doors` eligibility; badge_status → `{badge, previous, status, changed, note}`; badge_add → badge |
| `office_visitors` | `action` (`list`/`add`/`check_in`/`check_out`/`nda`/`overdue`/`get`), `visitor_id?`, `name?`, `host?`, `escort?`, `company?`, `purpose?`, `nda?`, `expires_at?`, `status?`, `by?`, `note?` | `{count, visitors, overdue}` for list/overdue; visitor record for add/get/nda; `{visitor, badge, warnings}` for check_in; `{visitor, badge_status}` for check_out |
| `office_muster` | `action` (`start`/`mark`/`status`/`close`), `person?`, `point?`, `by?`, `muster_id?` | `{id, status, started_at, closed_at, point, expected_total, accounted_expected, accounted_total, missing_total, complete, by_category, missing, accounted, extras, expected}` |
| `office_mode` | `action` (`get`/`set`/`closing_check`), `mode?`, `by?`, `note?`, `lights_off?` | get → `{mode, since, by, note, description, allow_groups, overrides, available}`; set → same + `{previous, changed, commands}`; closing_check → `{passed, at, mode, checks:[{id,label,ok,detail}], failed}` |
| `office_panic` | `kind` (`duress`/`intrusion`/`medical`/`fire`/`other`), `location?`, `note?`, `lockdown?` | `{panic:{at,kind,location,note,alarm_id,severity,message}, lockdown?, plan}` |
| `office_device_command` | `door`, `command` (`lock`/`unlock`/`ping`), `hold_seconds?`, `note?` | `{ok, door, command, driver, status, detail, at, door_state}` |
| `office_events` | `since?`, `until?`, `kind?`, `door?`, `badge?`, `limit?` | `{count, events:[{seq,ts,kind,door_id,badge_id,actor,detail}], since, until}` |
| `office_escalate_plan` | `kind?`, `incident_id?`, `location?`, `note?` | `{kind, service, number, at, panic, incident_id, site, location, keyholders, timers, steps, script, confirm_token, confirm_token_expires_at, token_ttl_seconds, human_confirmation_required, plugin_dials, instructions}` |
| `office_confirm_authority_call` | `token`, `confirmed_by`, `note?` | `{confirmed, token, confirmed_by, at, number, service, incident_id, purpose, dialed_by_human, plugin_dialed, logged, voice_gateway:{configured,requested,ok,status,detail}, note}` |
| `office_incident` | `action` (`open`/`update`/`close`/`get`/`timeline`/`evidence`/`custody`/`list`), `incident_id?`, `kind?`, `title?`, `severity?`, `location?`, `description?`, `reported_by?`, `status?`, `note?`, `actor?`, `resolution?`, `closed_by?`, `evidence_id?`, `path?`, `evidence_kind?`, `collected_by?`, `custodian?`, `limit?` | incident dict (`id, kind, title, severity, status, location, description, reported_by, opened_at, updated_at, closed_at, resolution, closed_by, timeline, evidence`); timeline/list/evidence/custody shapes |
| `office_report` | `incident_id?`, `since?`, `until?` | `{kind:'incident'|'audit', markdown, generated_at, site, ...counts}` |

### Swipe decisions

`office_badge_swipe` evaluates in a fixed order so the denial reason is stable:

1. unknown door → `ToolError unknown_door`; unknown badge → denied `unknown_badge`.
2. badge status: `lost`, `suspended`, `revoked`.
3. expiry: `expired`.
4. the active mode's door override:
   - `unlock` → allowed (status and expiry still checked);
   - `lock` → `mode_restricted` unless the badge's groups intersect the mode's `allow_groups`,
     in which case the normal door rule still applies;
   - `after_hours` → `after_hours_groups` (defaults to the door's `groups`), no schedule check —
     clearance, escort and anti-passback still apply;
   - `normal` → the door's rule: groups and clearance → `no_clearance`; schedules →
     `not_in_schedule`; escort → `escort_required`; anti-passback → `anti_passback_violation`.
5. on allow: the swipe is logged (`access_allowed`), presence is updated (in adds, out removes),
   the anti-passback direction is stored, and the device driver is asked to unlock for
   `unlock_seconds` (`unlock_issued` / `unlock_failed`).

`direction: auto` reads the badge's last direction at that door: a badge that is "in" swipes "out"
next. Anti-passback refuses `in` twice and an `out` with no entry on record.

### Door events and alarms

`office_door_event` records the event and runs the configured rules with a per-rule, per-door
cooldown (`rule_fires`). `forced` on a locked (or timed-out) door raises the forced rule and moves
the door to `alarmed`; if the door is legitimately unlocked it is a normal opening
(`normal_opening: true`, no alarm). `held_open` alarms when `seconds_open` is missing or at least
the door's `held_open_seconds`. `tamper` alarms. `closed` clears the door's active alarms and
marks it locked. `sensor_offline` / `sensor_online` only flip the sensor state. Repeated alarms
within `cooldown_seconds` return `alarm_raised: false` with `suppressed_rules`.

### Visitors

- `add`: name required; `host`, `escort`, `company`, `purpose`, `note` optional; `nda: true`
  records the NDA as signed; `expires_at` defaults to now + `visitor_default_hours`. IDs are
  `VIS-0001…` and `overdue` is computed on every read (expected/on-site past expiry).
- `nda`: records the signed NDA and time.
- `check_in`: requires the NDA (`nda_missing`), an unexpired pass (`visitor_expired`), and no
  previous check-in (`already_checked_in`). Issues a temporary badge whose id equals the visitor id
  (role `visitor`, group `visitors`, clearance `visitor_clearance`, escort on file, expiry equal to
  the pass), adds the visitor to presence, and warns `no_escort_assigned` when no escort is named.
- `check_out`: removes presence and revokes the temporary badge (`visitor_checked_out`,
  `not_checked_in` when not on site).
- `list` (status filter, including `overdue`), `overdue`, `get`.

### Muster

`start` snapshots everyone in presence (employees, contractors, visitors) and opens
`MUS-0001…`; a point must match a configured muster point id or name. `mark` accepts a badge id,
visitor id or exact name (an unknown person is recorded as an extra, not as missing); an ambiguous
name returns `ambiguous_person`. `status` returns expected vs accounted and the missing list by
category; `close` finalises the roll. Errors: `muster_active`, `no_active_muster`, `muster_closed`,
`unknown_muster`.

### Closing checklist

`office_mode` with `action: "closing_check"` returns pass/fail for: all doors locked, after-hours
armed (mode `after_hours`, `secure` or `lockdown`), visitors checked out, sensors online, lights
off (must be attested with `lights_off: true` — anything else fails). The result is logged and
cached for `office_site`.

### Escalation and the panic button — never dials

`office_escalate_plan` (or `office_panic`) returns the dial-plan number for the kind
(police/fire/medical/emergency), the ordered keyholder call tree with phone numbers, timers and a
timed step list, a dispatcher script built from the site address and incident details, and a
single-use confirmation token valid for `confirm_token_ttl_seconds` (default 600 s, 30–3600).

`office_confirm_authority_call(token, confirmed_by)` validates the token (`invalid_token`,
`token_used`, `token_expired`), consumes it, and logs an `authority_call_confirmed` event stating
the human-confirmed dial. Only if `voice_gateway_webhook_url` is configured does it POST a call
request to that webhook (optional bearer `EVA_OFFICE_VOICE_TOKEN`); a gateway failure is reported
in `voice_gateway` and never undoes the logged confirmation. The plugin itself never places a
phone call.

### Incidents, evidence and reports

`office_incident`: `open` (kind, title, severity low/medium/high/critical, location, description,
reported_by) → `INC-0001…`; `update` changes status (`open`/`investigating`/`contained`),
severity and/or appends a note; `close` records the resolution and `closed_by`; closed incidents
refuse further updates (`incident_closed`) but can still receive evidence. `evidence` hashes a
file with SHA-256 (after Eva's read policy allows reading it), stores its size and starts a
custody chain with a `collected` step; `custody` appends a `transferred` step to a custodian.
`office_report` renders either an incident report (metadata, summary, UTC timeline, evidence with
SHA-256 and the full custody table) or an audit report over `since` → `until` (default last 24 h):
access decisions, denials by reason, door events, alarms, mode changes, visitor activity,
incidents, panics, confirmed calls, closing checks and the custody chain of evidence collected in
the period.

## CLI

| Command | What it does |
| --- | --- |
| `eva officesec` | Usage overview |
| `eva officesec status` | Site dashboard |
| `eva officesec import PATH` | Import a JSON/YAML configuration |
| `eva officesec swipe BADGE DOOR [--direction in\|out\|auto]` | Evaluate a swipe |
| `eva officesec doors [--door ID] [--schedule-check] [--apply]` | Door states; scheduled sweep |
| `eva officesec presence` | Who is on site |
| `eva officesec badges [--status S] [--group G] [--q TEXT]` | Badge roster |
| `eva officesec badge-status BADGE STATUS [--note N]` | Suspend / lost / revoke / reactivate |
| `eva officesec badge-add HOLDER [--role R] [--clearance N] [--expires D] [--escort E]` | Enrol a badge |
| `eva officesec visitors [ACTION] [VISITOR] [--name … --host … --escort … --company … --purpose … --expires … --nda --status … --by … --note …]` | `list`, `add`, `check-in`, `check-out`, `nda`, `overdue`, `get` |
| `eva officesec muster [ACTION] [PERSON] [--point P] [--by WHO] [--muster ID]` | `start`, `mark`, `status`, `close` |
| `eva officesec mode [MODE] [--by WHO] [--note N]` | Show or set the site mode |
| `eva officesec checklist [--lights-off\|--lights-on]` | Closing checklist |
| `eva officesec events [--since T] [--until T] [--kind K] [--door D] [--badge B] [--limit N]` | Query events |
| `eva officesec report [--incident ID] [--since T] [--until T]` | Markdown incident or audit report |
| `eva officesec panic [--kind K] [--location L] [--note N] [--lockdown]` | Panic alarm + plan + token |
| `eva officesec escalate [--kind K] [--incident ID] [--location L] [--note N]` | Escalation plan + token |
| `eva officesec confirm-call TOKEN --confirmed-by NAME [--note N]` | Log a human-confirmed dial |
| `eva officesec incident ACTION [INCIDENT] [--kind … --title … --severity … --location … --description … --reported-by … --status … --note … --actor … --resolution … --closed-by …]` | `list`, `open`, `get`, `timeline`, `update`, `close` |
| `eva officesec evidence-add INCIDENT DESCRIPTION [--kind K] [--path P] [--collected-by WHO] [--location L] [--note N]` | Add evidence (hashes a file) |
| `eva officesec custody EVIDENCE CUSTODIAN [--by WHO] [--note N]` | Custody transfer |

All mutually exclusive flags are declared; a command that fails prints the error and exits with
status 1.

## Settings

Set with `eva config set --force plugins.entries.office-security.settings.<key> <value>`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `device_driver` | `simulated` | `simulated` (local, commands succeed and update state) or `webhook` (POST to `device_webhook_url`). |
| `device_webhook_url` | `""` | Controller webhook URL; receives `{door, controller, reader, command, at, site, hold_seconds, note}`. |
| `voice_gateway_webhook_url` | `""` | Optional URL POSTed after a human-confirmed authority call; the gateway (not this plugin) places the call. Empty = log only. |
| `confirm_token_ttl_seconds` | `600` | Confirmation token lifetime, clamped to 30–3600. |
| `visitor_default_hours` | `8` | Default visitor pass duration when `add` omits `expires_at`. |

Optional secrets (Eva secret store, declared `optional_env`):

| Secret | Used for |
| --- | --- |
| `EVA_OFFICE_DEVICE_TOKEN` | Bearer token sent only to `device_webhook_url`. |
| `EVA_OFFICE_VOICE_TOKEN` | Bearer token sent only to `voice_gateway_webhook_url`. |

Device webhook responses: any 2xx with JSON `{"ok": true}` counts as success; `{"ok": false}` or a
non-2xx status is a failure. `ping` may return `{"sensor_online": false}` to record an offline
sensor. A swipe still counts as allowed if the door unlock command fails — the failure is logged
as `unlock_failed` and shown in the swipe result.

## Data, privacy and disclosure

- **One SQLite file:** `office-security.sqlite3` under the plugin data directory
  (`services.data_dir`). Tables: `meta`, `badges`, `badge_overrides`, `visitors`, `presence`,
  `last_direction`, `door_state`, `events`, `alarms`, `rule_fires`, `device_commands`,
  `incidents`, `incident_timeline`, `evidence`, `pending_calls`, `musters`, `muster_marks`.
- **Append-only journal:** SQLite triggers refuse every `UPDATE` and `DELETE` on `events`, so the
  audit trail cannot be rewritten through the plugin. Incidents, evidence and events record UTC
  timestamps.
- **Files read:** the configuration path passed to `office_import` and evidence file paths passed
  to `office_incident` — both only after `services.policy.check_read` allows them. Evidence files
  are opened read-only and hashed; they are not copied or modified.
- **HTTP:** only through Eva's `services.http.request` to `device_webhook_url` and
  `voice_gateway_webhook_url` (if set). No telemetry, no other network calls, no subprocesses, no
  background polling, no self-updating.
- **The plugin never dials emergency services.** Escalation plans and the panic button only
  prepare a script, a call tree, a dial-plan number and a confirmation token; a human places the
  call and `office_confirm_authority_call` records the human-confirmed dial (plus an optional
  voice-gateway request).
- **Personal data:** badge holders, visitor names, phone numbers and presence records are personal
  information. The database stays local — protect the host, restrict who can call the plugin, and
  apply your retention rules before keeping years of logs. Incident reports and audit reports are
  records of logged activity, not legal advice; follow local privacy, employment and
  video-surveillance law, and preserve evidence originals separately.

## Platform notes

- Pure Python + stdlib (`sqlite3`, `zoneinfo`, `hashlib`, `json`, `datetime`); `PyYAML` optional for
  YAML config. No compiled dependencies.
- Works on Linux, macOS, Windows, FreeBSD, NetBSD and Adamantium. IANA time zones come from
  `zoneinfo`/system tzdata (use `UTC` where none exists). Paths use `pathlib`.
- Times are UTC in events, reports and stored expiries; schedules evaluate in the site/schedule
  timezone.

## Tests

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/*/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/office-security/tests -q
```

The suite is fully offline (fake HTTP driver, fixed `now=` clock values, America/Toronto site).

## License

MIT © 2026 Akita Labs Inc. — see [LICENSE](LICENSE).