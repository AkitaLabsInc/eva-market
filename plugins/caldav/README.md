# CalDAV Connector

One Eva connector for **calendars** (CalDAV `VEVENT`), **tasks** (CalDAV `VTODO`) and
**address books** (CardDAV). Each module can be switched on or off in the plugin settings —
run calendar only, calendar and tasks, or all three.

The client is pure standard library (`urllib`, `xml.etree.ElementTree`, `zoneinfo`), so it
behaves the same on **NetBSD**, **Linux** and **FreeBSD** with no extra packages.

## Install & configure

From the catalog (once listed):

```bash
eva plugins install caldav --enable
```

Then point it at a server. Only two things are required: the account **username** and the
**password** in the profile `.env` as `CALDAV_PASSWORD`. Leave `url` blank to let it find the
server from DNS SRV records (`_caldavs._tcp.<domain>`, `_caldav._tcp.<domain>`) with
`https://<domain>/.well-known/caldav` as fallback.

```bash
eva config set plugins.entries.caldav.settings.username you@example.com
eva config set --force plugins.entries.caldav.settings.timezone Europe/Berlin
eva config set --force plugins.entries.caldav.settings.default_calendar "Family Calendar"
# then add to the profile .env:
#   CALDAV_PASSWORD=your-app-password
eva caldav discover      # show which candidate URLs answer (and what they offer)
eva caldav status
```

Settings (`config_schema`):

| Setting | Default | What it does |
|---|---|---|
| `url` | `""` | Server base URL; blank = discover from the username's domain |
| `username` | `""` | Account username (usually the email address) |
| `calendar` | `true` | Enable the calendar module (events) |
| `tasks` | `true` | Enable the tasks module (to-dos) |
| `contacts` | `false` | Enable the contacts module (address books) |
| `timezone` | `""` | IANA zone used to read/write times; blank = system local time |
| `lookahead_days` | `14` | Default look-ahead for listings and the sync snapshot |
| `default_calendar` | `""` | Calendar used when adding events/tasks; blank = first writable |

Secret: `CALDAV_PASSWORD` (declared in `plugin.yaml`; stored in the profile `.env`).

## CLI

```bash
eva caldav status                          # connection, calendars, modules, last sync
eva caldav calendars --counts               # collections and item counts
eva caldav events --days 14                 # upcoming events (all enabled calendars)
eva caldav events --calendar Family --days 7
eva caldav add-event "Dentist" --start "2027-01-07 09:00" --end "2027-01-07 09:30" \
    --calendar Family --location "Clinic"
eva caldav add-event "Holiday" --start 2027-07-01 --all-day
eva caldav tasks                            # open tasks
eva caldav tasks --all                      # include completed
eva caldav add-task "Renew passport" --due 2027-02-01 --priority 2
eva caldav complete-task --match "renew passport"
eva caldav contacts ada                     # CardDAV search
eva caldav sync                             # snapshot enabled modules to local JSON
eva caldav discover                         # SRV / well-known candidates and results
eva caldav delete <uid>                     # delete an event or task by UID
```

`--json` works on every listing/sync command for scripting.

## Tools (agent)

Toolset `caldav` — only the tools of enabled modules are offered to the model:

| Tool | Module | Purpose |
|---|---|---|
| `caldav_status` | any | Connection state, calendars, modules, last sync |
| `caldav_list_events` | calendar | Upcoming events (`days` or `start`/`end`, `calendar`, `limit`) |
| `caldav_add_event` | calendar | Create an event (ISO start, optional end/location/description/all_day) |
| `caldav_list_tasks` | tasks | Open VTODOs (`include_completed`, `calendar`, `limit`) |
| `caldav_add_task` | tasks | Create a VTODO (`due`, `priority` 1–9, notes) |
| `caldav_complete_task` | tasks | Complete by `uid` or a substring of the summary |
| `caldav_search_contacts` | contacts | Search CardDAV cards by name, email, phone or org |
| `caldav_sync` | any | Refresh the local snapshot cache |

## What "sync" means

`eva caldav sync` (or the `caldav_sync` tool) pulls the **enabled** modules into a local JSON
snapshot under the plugin's data directory (`cache.json`) and records `last_sync` in plugin
state. Listings fall back to that snapshot when the server cannot be reached (rows are marked
`cached`), so recent events/tasks/contacts stay readable offline. The snapshot refreshes only
when you run `sync` — schedule it with `eva cron` if you want it automatic.

## Good to know

- **Discovery**: DNS SRV records are resolved with a small built-in UDP stub resolver (reads
  `/etc/resolv.conf`; works the same on NetBSD, Linux and FreeBSD), then the well-known URL is
  tried. An explicit `url` skips discovery.
- **Shared calendars**: collections marked `shared-owner` are listed with the owner; whether
  you can write depends on the server's granted privileges (shown by `caldav calendars` as
  `read-only` or `writable`).
- **Time handling**: `TZID`, UTC (`Z`), floating times and all-day dates are parsed; common
  Windows/Outlook TZID spellings (e.g. "Eastern Standard Time") are mapped to IANA zones.
  Events are written with the configured timezone or UTC.
- **Recurrence**: `RRULE`s with FREQ=DAILY/WEEKLY/MONTHLY/YEARLY, INTERVAL, COUNT, UNTIL,
  BYDAY (weekly) and BYMONTHDAY/BYMONTH are expanded for the requested window. Complex rules
  (BYSETPOS, EXDATE overrides, RDATE) are not expanded — the series start is used.
- **Tasks**: VTODO items are read from every calendar collection (many servers keep to-dos
  there); completion rewrites `STATUS`, `PERCENT-COMPLETE` and `COMPLETED` in place with an
  `If-Match` guard.
- **Contacts**: CardDAV address books are searched read-only (no contact creation).
- **No background work**: nothing runs between commands; no subprocesses, no telemetry.

## Limitations

- No scheduling/invitations (ATTENDEE/PARTSTAT) — events are created on your own calendar.
- Recurrence expansion is best-effort (subset of RRULE, see above).
- Address books are read-only; write support could be added the same way as events.
- Write access to a shared calendar depends on what the owner granted the account.

## Tests

```bash
uv run --python "$(command -v python3.14)" --with pytest pytest -q tests
```

16 offline tests cover the iCalendar/vCard parser, recurrence expansion, DNS discovery
candidates, a fake CalDAV/CardDAV HTTP server for the client + service flows (list, add,
complete, delete, sync cache, module switches, read-only calendar refusal), the CLI and the
tools through `hermes_sdk.testing.TestHost`.
