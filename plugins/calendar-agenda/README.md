# Calendar Agenda

An Eva plugin that shows today's primary Google Calendar agenda and records,
per event, what actually happened to it — finished, cut short, dropped, or
skipped — instead of leaving the day's plan as the only record.

Everything is stored on the events themselves. The plugin keeps no local
database, never rewrites an event's title, and never repurposes the Calendar
event status (`confirmed`/`cancelled`) as a diary.

| Surface | Purpose |
| --- | --- |
| Tool `calendar_agenda_list_today` | Today's events with their recorded state |
| Tool `calendar_agenda_set_state` | Record one event's outcome and slot choice |
| `GET /plugins/calendar-agenda/today` | The same agenda, as JSON for API callers |
| `PATCH /plugins/calendar-agenda/events/{event_id}/state` | The same update, as JSON |
| `eva calendar-agenda login\|status\|logout` | Google sign-in for this plugin |

## Install

```bash
eva plugins install calendar-agenda --enable
```

Plugins install per profile (`eva -p <profile> plugins install …` for another
profile). Once enabled, the `calendar_agenda` toolset is on by default; use
`eva tools disable calendar_agenda` to turn it off.

## How the record works

Each event carries two independent facts in its *private* extended
properties, under the keys `evaAgendaOutcome`, `evaAgendaKeepSlot`,
`evaAgendaUpdatedAt` and `evaAgendaOriginalEnd`:

- **Outcome** — `done`, `interrupted`, `cancelled` or `skipped`: what became
  of the planned activity.
- **Keep slot** — whether the scheduled block stands (`true`) or may be
  released (`false`). This is deliberately separate from the outcome: an
  event can be finished early and still keep its block, or be skipped while
  the block stays reserved.

Events recorded by the previous storage format (`hermesAgenda*` keys) are
still read correctly, and their values are migrated to the `evaAgenda*`
keys the next time that event's state is written — including a saved
original end, so a shortened event can still be restored after upgrading.

### When releasing a slot moves the end time

Shortening an event is the only mutation beyond the private record, and it
is fenced in:

- Only a timed event that is clearly the signed-in user's own, with no other
  guests on it, may be retimed. Guest events, shared events, events the
  organizer flag does not clearly attribute to the user, and all-day events
  keep their times; only their private record changes.
- The end is shortened only when the stated finish moment falls strictly
  inside what remains of the event. Before the first shortening, the exact
  original end is saved in a private property; releasing again never extends
  the event, and marking the slot kept later restores the original end
  byte-for-byte.
- The write is conditional on the event's etag (`If-Match`), sends no
  attendee notifications (`sendUpdates=none`), and is verified by re-reading
  the event afterwards. If verification fails, the call reports an error
  instead of claiming success.

## Tools

### `calendar_agenda_list_today`

No arguments. Returns `{"date", "timeZone", "events"}` for the current
Asia/Tokyo day. Each event row has `id`, `summary`, `start`, `end`,
`allDay`, `state` (`result` / `keepSlot` / `updatedAt`), `hasAttendees`
and `timeChangeAllowed`. Descriptions and locations are never returned.
Cancelled events are omitted.

### `calendar_agenda_set_state`

| Argument | Type | Meaning |
| --- | --- | --- |
| `event_id` | string | Required. An ID from `calendar_agenda_list_today`. |
| `outcome` | enum | Required: `done` / `interrupted` / `cancelled` / `skipped`. |
| `keep_slot` | boolean | Required: keep the block (`true`) or release it (`false`). |
| `actual_end` | string | Optional ISO 8601 timestamp with offset; defaults to now. |

Returns the verified outcome, including `calendarEndChanged` (did the end
actually move?), `timeChangeReason` (why not, when it didn't:
`shared_or_not_owned`, `all_day_event`, `event_has_no_timed_interval`,
`actual_end_outside_remaining_event_time`, or `slot_retained`),
`originalEndSaved`, `calendarEnd`, and `verified: true`. Bad inputs —
unknown outcome, offset-less timestamp, cancelled event — come back as tool
errors.

## HTTP routes

Mounted by Eva's API server under `/plugins/calendar-agenda` (API-server key
required, like all plugin routes):

- `GET /today` — today's agenda with state. On any upstream failure:
  `503 {"detail": "Google Calendar is temporarily unavailable"}` — internal
  error text is not leaked to callers.
- `PATCH /events/{event_id}/state` — JSON body
  `{"outcome": …, "keep_slot": …, "actual_end": …}`. `422` for a malformed
  body, `400` for a refused change (e.g. a cancelled event), `503` for an
  upstream failure.

## Signing in

The plugin declares its own Google OAuth client (`google`, scope
`https://www.googleapis.com/auth/calendar.events`, `access_type=offline`,
`prompt=consent`) in `plugin.yaml`. Eva owns the sign-in flow, token storage
and refresh; calls go out through `services.oauth.request`, so this code
never sees, stores or refreshes a token and never calls Google's token
endpoint. The two client credentials live in the profile `.env` as
`CALENDAR_AGENDA_GOOGLE_CLIENT_ID` / `CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET`
(declared `optional_env`, so the plugin loads before sign-in and the tools
answer with a sign-in hint instead).

One-time setup per profile:

1. Google Cloud Console: enable the **Google Calendar API** for a project.
2. Configure the OAuth consent screen (External) and add your own account
   as a test user.
3. Create an **OAuth client ID** of type *Desktop app*; note the client ID
   and secret.
4. Save them and sign in:

   ```bash
   eva calendar-agenda login --client-id <id> --client-secret <secret>
   ```

   (Exporting the two variables yourself works too.)

5. Approve access in the browser. Afterwards:

   ```bash
   eva calendar-agenda login     # sign in again (values already stored)
   eva calendar-agenda status
   eva calendar-agenda logout
   ```

`eva auth add calendar-agenda:google`, `eva auth status
calendar-agenda:google` and `eva auth logout calendar-agenda:google` are
equivalent. The grant is per profile, so different Eva profiles can point at
different Google accounts. Uninstalling the plugin removes the grant.

## Configuration

- **Calendar:** the account's `primary` calendar.
- **Day boundary:** Asia/Tokyo midnight-to-midnight (`TZ_NAME` in
  `agenda.py` is the one place to change).
- **Requirements:** Eva >= 1.1.0 (Python plugin SDK with `services.oauth`)
  and your own Google OAuth client. No third-party Python dependencies
  beyond `tzdata` on Windows.

## Disclosure

- **Network:** `https://www.googleapis.com` (Calendar v3) only, using the
  `calendar-agenda:google` grant Eva holds. No telemetry, no background
  work, no self-updating, no subprocesses.
- **Reads:** today's events on the primary calendar. The tool surface gets
  IDs, titles and times — not descriptions or locations.
- **Writes:** private extended properties on events, plus the guarded
  end-time shorten/restore described above. Titles and Calendar status are
  never modified, and attendees are never notified.
- **Credentials:** the OAuth client id/secret sit in the profile `.env`;
  the grant sits in Eva's per-profile auth store. The plugin reads/writes
  neither file directly.

## Tests

Offline suite (fake Calendar gateway, SDK `TestHost`/`FakeServices`/
`FakeOAuth`; no network, no real account):

```bash
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" python -m pytest /srv/eva-market/plugins/calendar-agenda/tests -q
```

Coverage: Tokyo-day windowing and pagination, the no-description projection,
shorten/save-original/restore, guest and all-day events never being retimed,
legacy-key migration, input validation, the OAuth gateway (URL/query
building, etag guard, suppressed notifications, error and sign-in mapping,
one transient retry), tool declarations and `TestHost` calls, both HTTP
routes, the sign-in CLI, and error isolation (helper failures — including
`SystemExit` — become tool errors or 503s, never a dead agent).

## Changelog

- **0.2.1** — original Eva-first rewrite: fresh core (`agenda.py` gateway +
  domain logic, `handlers.py` tool adapters), an Eva-owned storage format
  (`evaAgenda*` private keys) with read-and-migrate support for records
  written under the previous `hermesAgenda*` keys, and rewritten docs/tests.
  The public contract is unchanged: tool names and parameters, return
  shapes, routes, CLI, OAuth client and day window.

## License

MIT — see [LICENSE](LICENSE). Copyright © 2026 Akita Labs.
