# Calendar Agenda for Eva

First-party [Eva](https://github.com/AkitaLabsInc/eva) plugin for today's Google Calendar agenda
and per-event outcome tracking.

A calendar shows what was *planned*. It never records what actually *happened*. Calendar Agenda
closes that gap: it gives Eva a read-only view of today's agenda and a safe, explicit way to record
each event's outcome — without ever repurposing the event's title or its Google Calendar status.

Adapted from [sanpeita/hermes-calendar-agenda](https://github.com/sanpeita/hermes-calendar-agenda)
(MIT). Converted to Eva's plugin SDK: the tools are `@plugin.tool` declarations (same names and
`calendar_agenda` toolset), the dashboard router became SDK `@plugin.http_route` handlers, and every
Calendar call goes through `services.oauth` — the plugin never sees a token.

| Surface | What it does |
|---|---|
| `calendar_agenda_list_today` | Read today's agenda (IDs, titles, times, recorded state) |
| `calendar_agenda_set_state` | Record an event's outcome and whether its slot is kept |
| `GET /plugins/calendar-agenda/today` | Same agenda as JSON, for API callers |
| `PATCH /plugins/calendar-agenda/events/{event_id}/state` | Same state update as JSON |
| `eva calendar-agenda login\|status\|logout` | Sign-in helper for the plugin's Google OAuth client |

## Install

From the Eva Market catalog (once listed):

```bash
eva plugins install calendar-agenda --enable
```

Plugins are installed per profile: use `eva -p <profile> plugins install calendar-agenda --enable`
for another profile. The `calendar_agenda` toolset is on by default once the plugin is enabled;
turn it off with `eva tools disable calendar_agenda` (or from the Desktop toolset panel).

## What it does

- **Two agent tools** (toolset `calendar_agenda`):
  - `calendar_agenda_list_today` — read today's agenda (IDs, titles, times, state). It deliberately
    does **not** return event descriptions or locations.
  - `calendar_agenda_set_state` — record an event's outcome and slot retention as two independent
    axes (see below).
- **Two API routes**, mounted by Eva's API server under `/plugins/calendar-agenda` (they require the
  API server's key, like every plugin route):
  - `GET /today` — today's agenda with state.
  - `PATCH /events/{event_id}/state` — same state update as the tool, body
    `{outcome, keep_slot, actual_end?}`.
- **Two-axis state, stored in the event itself.** State lives in Google Calendar *private extended
  properties* (`hermesAgendaOutcome`, `hermesAgendaKeepSlot`, `hermesAgendaUpdatedAt`,
  `hermesAgendaOriginalEnd` — the key names are kept from the original plugin so existing state
  keeps working) — no side database, and the visible title and the Google event status are never
  touched.
  - *Outcome*: `done` · `interrupted` · `cancelled` · `skipped`
  - *Keep slot*: `true` = the scheduled time block stays as-is ("frozen"); `false` = the slot may be
    released (see safety rules).

## Safety rules for time changes

Releasing a slot can shorten an event's end to when the work actually finished. This is guarded, in
code, by all of the following:

- Only **timed, personal events clearly owned by the user, with no guests**, may have their end
  time changed. Events with guests, shared events, all-day events, and events not clearly owned are
  **never** retimed — only their private Eva state is updated.
- Before shortening, the **exact original end is saved** in a private property. Marking the slot as
  kept later **restores the original end** exactly. Releasing a slot twice can never extend it.
- Writes are conditional (`If-Match` on the event etag), send no update notifications
  (`sendUpdates=none`), and are **verified by re-reading the event** — a state update that cannot be
  verified returns an error instead of claiming success.
- Failures (including a helper that tries to exit the process) become ordinary tool errors or API
  error responses; the agent and the routes keep running.

## Authentication

This plugin has **no token file** and does not depend on another skill. It declares its own Google
OAuth client under `oauth:` in `plugin.yaml` (client id `google`, scope
`https://www.googleapis.com/auth/calendar.events`, requests to `www.googleapis.com` only). Eva runs
the sign-in, stores and refreshes the grant per profile, and attaches the bearer to every Calendar
call through `services.oauth.request`. Plugin code never sees, refreshes or rewrites a token and
never calls Google's token endpoint.

One-time setup, per Eva profile:

1. In the Google Cloud console, create (or pick) a project and enable the **Google Calendar API**.
2. Configure the OAuth consent screen (External) and add your own account as a test user.
3. Credentials → Create credentials → **OAuth client ID** → *Desktop app* → copy the client ID and
   client secret.
4. Save them for the profile Eva runs as — either through the CLI (they are written to the
   profile's `.env`):

   ```bash
   eva calendar-agenda login --client-id <id> --client-secret <secret>
   ```

   or export them yourself:

   ```bash
   CALENDAR_AGENDA_GOOGLE_CLIENT_ID=...
   CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET=...
   ```

5. Approve access in the browser when prompted. Later sign-ins can skip the flags:

   ```bash
   eva calendar-agenda login
   eva calendar-agenda status
   eva calendar-agenda logout
   ```

`eva auth add calendar-agenda:google`, `eva auth status calendar-agenda:google` and
`eva auth logout calendar-agenda:google` work too. The grant key (`calendar-agenda:google`) and the
declared oauth entry are unchanged from the original plugin, so a sign-in made before the upgrade
keeps working without signing in again.

The requested scope is `https://www.googleapis.com/auth/calendar.events` with
`access_type=offline` and `prompt=consent` (so Google issues a refresh token). Requests go to
`www.googleapis.com` only. The grant is stored and refreshed by Eva per profile — two profiles can
therefore point at two different Google accounts — and is removed by `eva calendar-agenda logout`,
`eva auth logout calendar-agenda:google` or by uninstalling the plugin.

The two variables are declared under `optional_env`, so the plugin still loads before you sign in;
the tools then answer with a "not signed in" error naming the command above instead of failing to
load.

## Requirements

- Eva **>= 1.1.0** — the release that ships the Python plugin SDK (`hermes_sdk`) and
  `services.oauth`
- A Google Cloud OAuth client of your own (free)
- No third-party Python dependencies of its own (`tzdata` is pulled in on Windows only, for the
  `Asia/Tokyo` time zone)

## Configuration

- Calendar: the profile's `primary` Google Calendar.
- Timezone: fixed to **Asia/Tokyo** (`TIME_ZONE_NAME` in `calendar_agenda_service.py`). Change that
  one constant to use another timezone.

## Tools reference

### `calendar_agenda_list_today`

No parameters. Returns today's date, timezone, and events with `id`, `summary`, `start`, `end`,
`allDay`, the recorded `state` (`result` / `keepSlot` / `updatedAt`), `hasAttendees`, and
`timeChangeAllowed`.

### `calendar_agenda_set_state`

| Parameter | Type | Notes |
| --- | --- | --- |
| `event_id` | string | Exact event ID from `calendar_agenda_list_today` (required) |
| `outcome` | enum | `done` / `interrupted` / `cancelled` / `skipped` (required) |
| `keep_slot` | boolean | `true` keeps the scheduled block; `false` releases it where safe (required) |
| `actual_end` | string | Optional ISO 8601 timestamp with timezone offset; defaults to now |

Returns the verified result, including whether the calendar end actually changed
(`calendarEndChanged`), the reason when it did not (`timeChangeReason`), and whether an original end
is saved (`originalEndSaved`). Invalid inputs (unknown outcome, missing timezone, cancelled event)
return a tool error.

## API routes

Served by Eva's API server under `/plugins/calendar-agenda` (replacing the old dashboard FastAPI
router that was mounted under `/api/plugins/calendar-agenda/`):

- `GET /plugins/calendar-agenda/today` — today's agenda with state; `503`
  `{"detail": "Google Calendar is temporarily unavailable"}` if Google Calendar cannot be reached
  (internals are not leaked).
- `PATCH /plugins/calendar-agenda/events/{event_id}/state` — same state update as the tool, with
  JSON body `{outcome, keep_slot, actual_end?}`; `422` for an invalid body, `400` for a refused
  state change (for example a cancelled event), `503` for an upstream failure.

## Disclosure

- **Network**: `https://www.googleapis.com` (Calendar v3) only, with the grant Eva holds for
  `calendar-agenda:google`. No telemetry, no self-updating, no background processes.
- **Reads**: today's events on the primary calendar. The agent-facing list tool exposes IDs, titles
  and times only — not descriptions or locations.
- **Writes**: private extended properties on events, plus guarded end-time shorten/restore on
  personal events as described above. Titles and Google event status are never modified; no
  notifications are sent to attendees.
- **Credentials**: `CALENDAR_AGENDA_GOOGLE_CLIENT_ID` and `CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET`
  live in the profile's `.env`; the OAuth grant lives in Eva's profile auth store. The plugin never
  reads or writes either file directly.

## Tests

44 offline tests (fake Calendar API and Eva SDK `TestHost` / `FakeServices` / `FakeOAuth`; no
network, no real account). Run them from an Eva checkout:

```bash
cd /path/to/eva
uv run --with pytest --no-project python -m pytest /path/to/calendar-agenda/tests -q
```

They cover: Tokyo-midnight windowing and pagination, shortening with exact original-end save and
restore, guest events never being retimed, cancelled-event validation, the OAuth adapter (URL and
query building, `If-Match`, `sendUpdates=none`, HTTP error and sign-in mapping, one transient retry),
the SDK tool declarations and `TestHost` invocation, both API routes, a guard that the service never
imports Eva internals or reads another component's credentials, and error isolation (a failing
helper becomes a tool error or a 503, never a dead agent).

## Credits and license

MIT — see [LICENSE](LICENSE) for the full text. Copyright (c) 2026 sanpeita.

Adapted from [sanpeita/hermes-calendar-agenda](https://github.com/sanpeita/hermes-calendar-agenda)
(MIT) by Akita Labs for Eva.
