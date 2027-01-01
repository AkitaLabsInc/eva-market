# Zoom for Eva

First-party Eva SDK plugin (`zoom` 0.1.0): schedule and manage Zoom meetings, list
cloud recordings, turn recording transcripts into speaker turns and plain text,
and fetch past-meeting participant reports — from Eva's chat tools and the CLI.

- **Tools** (toolset `zoom`): `zoom_meetings`, `zoom_meeting_create`,
  `zoom_meeting_update`, `zoom_meeting_delete`, `zoom_recordings`,
  `zoom_transcript`, `zoom_participants`
- **CLI**: `eva zoom meetings`, `eva zoom recordings`, `eva zoom transcript`,
  `eva zoom status`
- **Auth**: Zoom Server-to-Server OAuth app (`EVA_ZOOM_ACCOUNT_ID`,
  `EVA_ZOOM_CLIENT_ID`, `EVA_ZOOM_CLIENT_SECRET`), optional until you use a
  Zoom tool
- **Network**: only through `services.http.request` — `zoom.us` (OAuth token),
  `api.zoom.us` (meetings, cloud recordings, participant reports) and Zoom
  recording download hosts under `*.zoom.us`
- **Storage**: one JSON cache (`cache.json`) under `services.data_dir`; an
  optional transcript file only when you pass `save_path`
- **Dependencies**: Python standard library only (plus the SDK/pydantic that Eva
  provides)
- **Platforms**: NetBSD, FreeBSD, Linux, macOS, Windows and Adamantium (no OS
  specific code; no `platforms` gate in `plugin.yaml`)

---

## Install

From a checkout of the plugin directory:

```bash
eva plugins validate /srv/eva-market/plugins/zoom --require-sdk
eva plugins doctor /srv/eva-market/plugins/zoom
# install a pinned local git checkout:
eva plugins install file:///abs/path/to/zoom --ref <40-char-sha> --enable
# or copy the directory into $HERMES_HOME/plugins/zoom and:
eva plugins enable zoom
```

Review the manifest disclosure in `plugin.yaml` before installing from a source
you have not read.

## Quick start

```bash
eva zoom status                       # check configuration and cache file (no network)
eva zoom meetings                     # upcoming meetings, local start times
eva zoom meetings --type scheduled --limit 10 --timezone Europe/London
eva zoom recordings --from-date 2026-12-01 --to-date 2027-01-01
eva zoom transcript 97763643886       # speaker turns + plain text for a recording
eva zoom transcript 97763643886 --save transcripts/weekly.txt --format turns
```

In chat, the same operations are the `zoom_*` tools (toolset `zoom`). Example
prompts: *"What Zoom meetings do I have coming up?"*, *"Schedule a 45-minute
Zoom meeting Tuesday at 10:00 New York time called Vendor sync with a waiting
room"*, *"List my cloud recordings from this month and get the transcript of the
weekly planning one."*

---

## Authentication: Zoom Server-to-Server OAuth app

All Zoom endpoints this plugin calls need an access token. The plugin supports
Zoom's **Server-to-Server OAuth** (`account_credentials`) grant — no browser
sign-in and no refresh token; the plugin exchanges the three app credentials for
a short-lived bearer token (about one hour), caches it in memory until shortly
before expiry, and fetches a new one when it expires or when Zoom answers 401.

### Create the app

1. Sign in to the [Zoom App Marketplace](https://marketplace.zoom.us/) with a
   Zoom account owner or admin who has the Meeting/Recording/Report permissions
   you need.
2. **Develop → Build App → Server-to-Server OAuth → Create**. Give it a name.
3. The app's **Basic Information / App Credentials** page shows the three values
   you need:
   - **Account ID** → `EVA_ZOOM_ACCOUNT_ID`
   - **Client ID** → `EVA_ZOOM_CLIENT_ID`
   - **Client Secret** → `EVA_ZOOM_CLIENT_SECRET`
4. Under **Scopes**, add the scopes for the features you will use (see below),
   then **Continue** and **Activate** the app. Server-to-Server apps are
   account-level, so the `:admin` variants are normally the ones offered.

| Feature | Classic scopes | Granular scopes (current Marketplace labels) |
| --- | --- | --- |
| `zoom_meetings` | `meeting:read:admin` | `meeting:read:list_meetings:admin`, `meeting:read:meeting:admin` |
| `zoom_meeting_create` | `meeting:write:admin` | `meeting:write:meeting:admin` |
| `zoom_meeting_update` | `meeting:write:admin` | `meeting:update:meeting:admin` |
| `zoom_meeting_delete` | `meeting:write:admin` | `meeting:delete:meeting:admin` |
| `zoom_recordings`, `zoom_transcript` | `recording:read:admin` | `cloud_recording:read:list_user_recordings:admin`, `cloud_recording:read:list_recording_files:admin` |
| `zoom_participants` | `report:read:admin` | `report:read:list_meeting_participants:admin` |

Scope names occasionally change on Zoom's side — the **Scopes** page and each
endpoint's docs at <https://developers.zoom.us/docs/api/> list the exact names
available to your app. A missing scope comes back from Zoom as an HTTP 401/403
error which the plugin relays with Zoom's message; add the scope, reactivate or
re-authorize the app if needed, and retry.

### Save the credentials

`plugin.yaml` declares the three names under `optional_env`:

```dotenv
# $HERMES_HOME/.env (the profile's secrets file; never config.yaml)
EVA_ZOOM_ACCOUNT_ID=your-account-id
EVA_ZOOM_CLIENT_ID=your-client-id
EVA_ZOOM_CLIENT_SECRET=your-client-secret
```

Add them to the active profile's `.env` (or let Eva's secret prompt write them;
`services.secrets.set` is allowed for declared names). `eva zoom status` and
every Zoom tool read them through `services.secrets.get`.

Without all three, no network call is made: every Zoom tool and CLI subcommand
returns a clear error naming the missing `EVA_ZOOM_*` variables and how to
create the app (`reason: "not_configured"` for tools).

### Token handling

- The token request is `POST https://zoom.us/oauth/token?grant_type=account_credentials&account_id=<id>`
  with `Authorization: Basic base64(client_id:client_secret)`, exactly as Zoom's
  Server-to-Server OAuth docs specify.
- Tokens are held in memory only (shared per profile + credential set within a
  process), refreshed 120 seconds before `expires_in` (or 10% for short-lived
  tokens), and invalidated on any 401 so the request is retried once with a fresh
  token.
- Tokens are **never logged, never returned in tool results or CLI output, and
  never written to disk** (neither the cache nor anywhere else). Errors carry
  Zoom's message/reason only, never request headers or secrets.

---

## Settings

Set with:

```bash
eva config set --force plugins.entries.zoom.settings.<key> <value>
```

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `default_timezone` | string | `UTC` | IANA timezone used for `start_time_local` when a call omits `timezone`, and to interpret naive `start_time` values on create/update. |
| `meetings_cache_ttl_seconds` | int | `60` | TTL for cached meeting list pages in `cache.json` (0 disables meeting caching). Cleared on create/update/delete. |
| `recordings_cache_ttl_seconds` | int | `900` | TTL for cached recording lists, recording details and participant reports (0 disables). |
| `transcript_cache_ttl_seconds` | int | `86400` | TTL for downloaded WebVTT transcript text in `cache.json` (0 disables). |
| `recording_lookback_days` | int | `30` | Days `zoom_recordings` looks back when `from_date` is omitted (clamped 1–31, Zoom's one-month window). |
| `max_retries` | int | `2` | Retries for HTTP 429, 5xx and transport failures (0 disables). Retry-After waits are capped at 8 seconds each. |

TTLs are clamped to 0–604800 seconds (7 days); invalid setting values fall back
to defaults.

---

## Tools (toolset `zoom`)

All tools are SDK `ToolParams` handlers (strict schemas: unknown keys and wrong
types are rejected before the handler runs) and return JSON-serializable dicts,
or `ToolError` with `details.reason` on an expected failure. Reasons include
`not_configured`, `invalid_arguments`, `auth_failed`, `forbidden`, `not_found`,
`bad_request`, `rate_limited`, `api_error`, `network_error`, `policy_refused`,
`policy_denied`, `no_transcript`, `transcript_not_ready`, `no_download_url`,
`invalid_transcript`, `write_failed`.

### `zoom_meetings(type?, limit?, timezone?)`

List the Zoom user's meetings with UTC and local start times.

| Argument | Type | Default | Notes |
| --- | --- | --- | --- |
| `type` | `upcoming` \| `scheduled` \| `live` \| `previous` \| `upcoming_meetings` | `upcoming` | Mapped to Zoom's `type` filter (`previous` → `previous_meetings`). |
| `limit` | int 1–300 | `25` | Pages are fetched with `next_page_token` until `limit` meetings are collected. |
| `timezone` | string | setting | IANA name for `start_time_local` (e.g. `America/New_York`). |

**Returns:** `type`, `timezone`, `count`, `total_records`, `has_more`,
`next_page_token` (when more exist), `fetched_at`, `cached`, `source`,
`meetings[]` with:

`id`, `uuid`, `topic`, `type` (numeric Zoom code), `type_name` (`scheduled`,
`recurring_fixed_time`, `recurring_no_fixed_time`, `instant`,
`personal_meeting_id` or `unknown`), `start_time` (UTC ISO-8601 with `Z`),
`start_time_local` (ISO-8601 with offset in the display timezone), `timezone`
(the meeting's own Zoom timezone), `duration_minutes`, `agenda`, `created_at`,
`join_url`.

### `zoom_meeting_create(topic, start_time, duration?, timezone?, agenda?, waiting_room?, join_before_host?, mute_upon_entry?, auto_recording?, host_video?, participant_video?)`

Create a scheduled meeting (`type: 2`) for the authenticated user.

| Argument | Type | Default | Notes |
| --- | --- | --- | --- |
| `topic` | string 1–300 | required | Trimmed; blank is rejected. |
| `start_time` | string | required | ISO 8601. `...Z` or an offset is converted to UTC; a naive value (`2027-01-05T10:00:00`) is interpreted in `timezone` (else `default_timezone`). |
| `duration` | int 1–1440 | `60` | Minutes. |
| `timezone` | string | setting | IANA name; sent to Zoom as the meeting's display timezone. |
| `agenda` | string | none | Meeting description. |
| `waiting_room` | bool | account default | Waiting Room; when true Zoom disables `join_before_host`. |
| `join_before_host` | bool | account default | Allow joining before the host. |
| `mute_upon_entry` | bool | account default | Mute on entry. |
| `auto_recording` | `none` \| `local` \| `cloud` | account default | Automatic recording mode. |
| `host_video` / `participant_video` | bool | account default | Video on at start. |

Only supplied settings are sent.

**Returns:** `created`, `id`, `uuid`, `topic`, `type`, `start_time`,
`start_time_local`, `timezone`, `duration_minutes`, `agenda`, `join_url`,
`password` (Zoom's meeting passcode when returned), `host_email`, `created_at`,
`settings` (the six settings above when Zoom returns them), `fetched_at`, `note`.
**Zoom's `start_url` is intentionally omitted** because it embeds a host launch
token; start the meeting from the Zoom app or web portal. The meetings cache is
cleared after a successful create.

### `zoom_meeting_update(meeting_id, topic?, start_time?, duration?, timezone?, agenda?, waiting_room?, join_before_host?, mute_upon_entry?, auto_recording?, host_video?, participant_video?)`

Patch selected fields of a meeting (`PATCH /meetings/{meetingId}`). At least one
change field is required. `meeting_id` accepts the numeric ID or a meeting UUID
(UUIDs are double URL-encoded per Zoom's docs). An empty `agenda` string clears
the agenda. `start_time` follows the create rules; Zoom requires the new start
time to be in the future and limits updates to 100 per meeting per day.

**Returns:** `updated`, `meeting_id`, `changes` (list such as `["topic",
"settings.waiting_room"]`), `fetched_at`, `note` (Zoom answers HTTP 204 No
Content and does not echo the updated values). Meetings cache is cleared.

### `zoom_meeting_delete(meeting_id)`

Delete a meeting (`DELETE /meetings/{meetingId}`). Numeric ID or UUID. For a
recurring meeting, deleting by ID removes the whole series (this plugin does not
pass `occurrence_id`). **Destructive**: call only when the user asked to delete
or cancel the meeting.

**Returns:** `deleted`, `meeting_id`, `fetched_at`, `note` (HTTP 204). A missing
meeting returns `not_found` with Zoom code 3001. Meetings cache is cleared.

### `zoom_recordings(from_date?, to_date?, limit?, timezone?)`

List cloud recordings for a date range.

| Argument | Type | Default | Notes |
| --- | --- | --- | --- |
| `from_date` | `YYYY-MM-DD` | `to_date` − `recording_lookback_days` | UTC, inclusive. |
| `to_date` | `YYYY-MM-DD` | today (UTC) | UTC, inclusive. |
| `limit` | int 1–300 | `25` | Auto-paginates via `next_page_token`. |
| `timezone` | string | setting | For `start_time_local`. |

Zoom's cloud recording list covers **at most a one-month window**; requests with
a span over 31 days are rejected with a clear error asking you to narrow the
range. Only metadata is fetched — no media or transcript bytes.

**Returns:** `from`, `to`, `timezone`, `count`, `total_records`, `has_more`,
`next_page_token`, `fetched_at`, `cached`, `source`, `meetings[]` with:

`id`, `uuid`, `topic`, `type`, `start_time` (UTC), `start_time_local`,
`duration_minutes`, `total_size_bytes`, `recording_count`, `share_url`,
`transcript_status` and `files[]`:

- `transcript_status`: `available` (a transcript file with `status: completed`),
  `processing` (a transcript file exists but is not completed), or
  `unavailable` (no transcript file — transcription disabled or not generated).
- Each file: `id`, `file_type` (`MP4`, `M4A`, `TRANSCRIPT`, `TIMELINE`, `CHAT`,
  ...), `file_extension`, `recording_type` (`audio_transcript`, `audio_only`,
  `active_speaker`, ...), `status`, `recording_start`, `recording_end`,
  `file_size_bytes`, `size_mb`, `download_url`, `play_url`, `is_transcript`.

### `zoom_transcript(meeting_id, recording_id?, save_path?, save_format?)`

Fetch a recording's WebVTT transcript, clean it and optionally save it.

| Argument | Type | Default | Notes |
| --- | --- | --- | --- |
| `meeting_id` | int \| string | required | Meeting ID (latest instance) or meeting UUID (one specific past instance — prefer the UUID from `zoom_recordings` for recurring meetings). |
| `recording_id` | string | none | `recording_files[].id` of a specific transcript file when a meeting has several. Passing a non-transcript file id is rejected. |
| `save_path` | string | none | Relative → resolved inside `services.data_dir` and may not escape it. Absolute → allowed only if `services.policy.check_write` approves. |
| `save_format` | `text` \| `turns` \| `vtt` | `text` | Content written when `save_path` is given: speaker-labelled lines, `[HH:MM:SS] Speaker: text` turns, or the raw WebVTT. |

Flow: `GET /meetings/{meetingId}/recordings` → locate the TRANSCRIPT file
(`file_type: TRANSCRIPT` / `recording_type: audio_transcript`) → download its
`download_url` with the bearer token, following Zoom redirects (up to 5 hops,
`services.policy.check_fetch` re-checked on every hop, `Authorization` sent only
to `*.zoom.us` hosts) → parse WebVTT.

VTT cleaning: `WEBVTT` header, `NOTE`/`STYLE`/`REGION` blocks, cue identifiers,
cue settings, BOM/CRLF and multi-line cues are handled; `<v Name>` voice tags
and leading `Name: ` prefixes become the speaker; markup tags are stripped and
HTML entities decoded; consecutive cues from the same named speaker merge into
one turn. Unnamed cues stay separate turns with `speaker: null`.

**Returns:** `meeting_id`, `meeting_uuid`, `topic`, `recording_file_id`,
`file_type`, `file_extension`, `recording_type`, `recording_start`,
`recording_end`, `cue_count`, `turn_count`, `speaker_count`, `speakers`,
`duration_seconds` (last cue end − first cue start), `turns[]` (each with
`index`, `speaker`, `start`/`end` `HH:MM:SS.mmm`, `start_seconds`/`end_seconds`,
`timestamp` `HH:MM:SS`, `text`, `cue_count`), `text` (speaker-labelled plain
text, one turn per line), `plain_text` (turn text without labels), `char_count`,
`fetched_at`, `cached`, `recording_cached`, `recording_fetched_at`, `saved_to`
(`null` unless saved), `saved_format`/`saved_chars`/`saved_bytes` when saved, and
`source`.

Errors: `no_transcript` (no transcript file), `transcript_not_ready` (Zoom still
processing), `no_download_url` (e.g. on-premise recorders return `file_path`),
`invalid_transcript` (content is not WebVTT or has no cues), `policy_denied`
(save path refused), `write_failed`. Transcript text is cached in `cache.json`
for `transcript_cache_ttl_seconds` (default 24 h).

### `zoom_participants(meeting_id, limit?)`

Fetch Zoom's past-meeting participants report
(`GET /report/meetings/{meetingId}/participants`). `meeting_id` is the meeting ID
or UUID (UUIDs double-encoded). `limit` 1–300, default 100.

Zoom's report covers **past** meetings with at least two participants (including
the host); not-yet-ended, single-participant, very old/expired reports or
accounts without report access return `not_found` with a message explaining
these limits. Guest `email`/`user_id`/`participant_id` can be `null` where Zoom
hides external participant details.

**Returns:** `meeting_id`, `count`, `total_records`, `has_more`,
`next_page_token`, `participants[]` (`name`, `email`, `user_id`,
`participant_id`, `registrant_id`, `join_time`, `leave_time`,
`duration_seconds`, `status`), `fetched_at`, `cached`, `source`, `note`.

---

## CLI

```
eva zoom meetings   [--type upcoming|scheduled|live|previous|upcoming_meetings]
                    [--limit N] [--timezone TZ] [--json]
eva zoom recordings [--from-date YYYY-MM-DD] [--to-date YYYY-MM-DD]
                    [--limit N] [--timezone TZ] [--json]
eva zoom transcript MEETING_ID [--recording-id ID] [--save PATH]
                    [--format text|turns|vtt] [--json]
eva zoom status
```

- `meetings`, `recordings` and `transcript` print compact tables/text by default
  and the full JSON payload with `--json`.
- `transcript --save PATH` writes the cleaned transcript (format chosen by
  `--format`, default `text`); relative paths resolve under the plugin data
  directory, absolute paths are policy-checked.
- `status` prints whether the three `EVA_ZOOM_*` secrets are configured, whether
  a token is cached in memory (and its remaining lifetime/scope), the default
  timezone, the cache file path and current settings. It makes **no network
  call**.
- Exit code is 0 on success and 1 on errors, with the error message printed
  (secrets and tokens are never printed).

## Data sources and endpoints

| Purpose | Endpoint | Notes |
| --- | --- | --- |
| OAuth token | `POST https://zoom.us/oauth/token?grant_type=account_credentials&account_id=...` | Basic auth with Client ID/Secret; response `access_token`, `token_type`, `expires_in`, `scope`, `api_url`. |
| List meetings | `GET https://api.zoom.us/v2/users/me/meetings?type=...&page_size=...[&next_page_token=...]` | Response `next_page_token`, `total_records`, `meetings[]`. |
| Create meeting | `POST https://api.zoom.us/v2/users/me/meetings` | Body `topic`, `type: 2`, `start_time` (UTC), `duration`, `timezone`, optional `agenda`, `settings`. 201 with the meeting object. |
| Update meeting | `PATCH https://api.zoom.us/v2/meetings/{meetingId}` | 204 No Content. |
| Delete meeting | `DELETE https://api.zoom.us/v2/meetings/{meetingId}` | 204 No Content. |
| List recordings | `GET https://api.zoom.us/v2/users/me/recordings?from=YYYY-MM-DD&to=YYYY-MM-DD&page_size=...[&next_page_token=...]` | One-month range; `meetings[].recording_files[]`. |
| Meeting recordings | `GET https://api.zoom.us/v2/meetings/{meetingId}/recordings` | Meeting ID or UUID (double-encoded); `recording_files[]` includes TRANSCRIPT/VTT. |
| Transcript download | `GET <recording_files[].download_url>` | Bearer token on `*.zoom.us`; follows 301/302/303/307/308 (max 5, policy-checked per hop; auth dropped off Zoom hosts). |
| Participants report | `GET https://api.zoom.us/v2/report/meetings/{meetingId}/participants?page_size=...[&next_page_token=...]` | Past meetings with 2+ participants; report scope and paid plan required by Zoom. |

Zoom API error bodies (`{"code": ..., "message": ...}` or OAuth
`{"reason": ..., "error": ...}`) are surfaced with their HTTP status, message
and numeric code where present. HTTP 429 honours `Retry-After` (seconds or HTTP
date, capped at 8 s per wait); 5xx and transport failures use exponential
backoff (0.5 s, 1 s, ...); 400/403/404 are not retried; a 401 triggers one token
refresh and retry.

### Caching

- Cache file: `cache.json` under the plugin's `services.data_dir`
  (`$HERMES_HOME/plugin-data/zoom/` in a standard profile), written atomically
  via `cache.json.tmp` + replace, with expired entries pruned on write.
- Every read/write is checked with `services.policy.check_read` /
  `check_write`; a refusal, corrupt JSON or read-only directory simply disables
  caching — the tool still works.
- Cached values are raw Zoom JSON payloads (meeting pages, recording lists,
  recording details, participant pages) and transcript text; tokens are never
  cached on disk. Meeting mutations clear `meetings:*` entries.
- `fetched_at` (UTC) records when the cached data was fetched; `cached: true`
  means the result came from disk. Use `eva zoom status` to see the cache path.

### Policy, privacy and disclosure

- **Network**: HTTPS only, only via `services.http.request` (the host applies
  its network policy, host allowlist and private-address checks). The plugin
  adds an explicit `services.policy.check_fetch` check before each request and
  each redirect hop. No raw sockets, no subprocesses, no telemetry, no
  background work, no self-updating.
- **Hosts contacted**: `zoom.us` (OAuth token), `api.zoom.us` (Meetings,
  Recording and Report APIs) and Zoom's recording download hosts under
  `*.zoom.us` (including redirects inside Zoom; a redirect outside Zoom drops
  the Authorization header and is still policy-checked).
- **Files read/written**: `cache.json` (+ temporary `.tmp` / `.part` siblings)
  under `services.data_dir`; a transcript file only when you pass `save_path`,
  after `services.policy.check_write` approves the target (relative paths are
  confined to `services.data_dir`; the cache file itself is refused as a save
  target).
- **Secrets**: the three declared `EVA_ZOOM_*` values are read with
  `services.secrets.get`, sent only to `https://zoom.us/oauth/token` in the
  Basic auth header, never logged or returned, and never written to disk. The
  access token is held in memory and attached only to Zoom hosts.
- **External actions**: `zoom_meeting_create`, `zoom_meeting_update` and
  `zoom_meeting_delete` change Zoom data on explicit tool/CLI calls only;
  nothing is deleted or modified in the background. Deleting a recurring
  meeting by ID removes the whole series.
- **Data currency/completeness**: meeting, recording, transcript and report data
  comes from Zoom and is subject to your account's settings, retention and
  external-guest privacy rules. This plugin is not a backup service; download
  anything you must keep. Recording or transcribing people may require consent
  under applicable law — this plugin gives no legal, privacy or compliance
  advice.

---

## Tests

The suite is 100% offline: all HTTP is served by an in-memory `FakeHttp` wired
into the SDK's `FakeServices`/`TestHost`; fixtures under `tests/fixtures/` are
**documented-shape** payloads (no live Zoom credentials exist on the build
host — see `tests/fixtures/NOTES.md` for per-file provenance and documentation
links).

Run from the Eva checkout with the runtime interpreter (do **not** run `uv sync`
or create a venv in `/srv/eva-agent`):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/zoom/tests -q
```

Validation from `/srv`:

```bash
eva plugins validate /srv/eva-market/plugins/zoom --require-sdk
eva plugins manifest /srv/eva-market/plugins/zoom --check
eva plugins doctor /srv/eva-market/plugins/zoom
```

The suite covers: credential/config errors naming `EVA_ZOOM_*`; token fetch,
expiry-aware caching, short-lived skew and refresh; client auth headers, 401
refresh-and-retry, 429/Retry-After, 5xx backoff, error mapping, policy refusal
and check-before-request; redirect-aware downloads (Zoom-host auth retention,
off-host auth drop, per-hop policy check, redirect limits, 401/429 retries);
JSON cache TTL/pruning/corruption/policy; WebVTT parsing (voice tags, prefixes,
merging, multiline, BOM/CRLF, entities, malformed input); meetings
list/filter/pagination/timezone formatting/cache; create/update/delete bodies,
UUID path encoding, cache invalidation and validation; recordings range rules,
file normalization and transcript status; transcripts end-to-end (download,
parse, cache, save formats, relative/absolute/denied/escaping paths, errors);
participants report normalization, pagination, UUID encoding and 404 message;
token non-leakage (results, CLI output, cache files); tool schema strictness and
CLI commands.

## Platform notes

- Pure standard library (`json`, `urllib.parse`, `base64`, `zoneinfo`,
  `datetime`, `threading`, `pathlib`, `re`, `html`, `hashlib`); no compiled
  dependencies, so it installs and runs on NetBSD 11.x, FreeBSD, Adamantium
  (FreeBSD ABI), Linux, macOS and Windows.
- Timezone names use Python's `zoneinfo` and the system IANA database
  (`/usr/share/zoneinfo` on NetBSD/FreeBSD/Linux, tzdata on Windows); if a zone
  is unavailable on the host, choose another IANA zone or `UTC`.
- Host clock/timezone never influences output: `default_timezone` defaults to
  `UTC`, and all Zoom timestamps are normalized to UTC plus an explicit offset.
- No `platforms` list is declared in `plugin.yaml`, which Eva treats as all
  operating systems.

## Limitations and intentionally dropped features

- **Only `/users/me`**: the plugin lists meetings and recordings for the Zoom
  user tied to the Server-to-Server token (normally the app owner/admin), not
  every user in the account; account-wide admin endpoints are not exposed.
- **No `start_url`**: deliberately omitted from create results (it embeds a host
  launch token). `join_url` and `password` are returned.
- **Scheduled meetings only**: `zoom_meeting_create` creates type 2 meetings
  (no instant meetings, webinars, recurring rules or registration management),
  and no `occurrence_id` support for editing/deleting single occurrences of a
  recurring series.
- **No media downloads**: only the TRANSCRIPT VTT file is downloaded; MP4, M4A,
  chat, timeline and summary files are listed but not fetched. The host caps a
  response body at 10 MiB, which is ample for VTT transcripts but would not suit
  video downloads.
- **No on-premise recorder downloads**: transcripts exposing only `file_path`
  (no `download_url`) return `no_download_url`.
- **Recording list window**: Zoom's one-month limit is enforced at 31 days;
  wider ranges must be queried in separate calls (not auto-chunked).
- **No raw cues in tool output**: the tool returns merged `turns`, speaker-
  labelled `text` and `plain_text`; the parser keeps raw cues internally for
  tests. Speaker detection is heuristic (Zoom's `Name:` prefix or `<v Name>`
  tags); unusual VTT without either yields `speaker: null` turns.
- **No webhooks, live transcription, recording deletion or transcript
  translation/language selection**; recordings and participant reports are
  read-only. Zoom may return empty participant names/emails for external guests
  or restricted accounts; the plugin reports what Zoom returns and does not
  fabricate missing fields.
- **Token cache is per process**: separate CLI invocations each fetch one token;
  the token is never persisted to disk.

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `Zoom is not configured: missing EVA_ZOOM_...` | Set all three secrets in the profile `.env` or secret prompt; `eva zoom status` lists what is missing. |
| `Zoom OAuth token request failed with HTTP 400/401: Invalid client_id or client_secret` | Credentials are wrong or the app is deactivated — recopy Account ID, Client ID and Client Secret; activate the app. |
| `Zoom rejected the access token (HTTP 401)` or `Zoom API error (HTTP 403)` naming a scope | Add the scope from the table above to the Server-to-Server app and reactivate/re-authorize. |
| `zoom_recordings` says the range spans more than 31 days | Split the query into one-month windows. |
| `zoom_transcript` returns `no_transcript` | Enable cloud recording audio transcription for the account/meeting; check the recording has a TRANSCRIPT file via `zoom_recordings`. |
| `zoom_transcript` returns `transcript_not_ready` | Zoom is still processing the recording; retry later. |
| `zoom_participants` returns `not_found` | Zoom's report needs a past meeting with at least two participants, a paid plan and report scope; old/expired reports are unavailable. |
| `Host policy denied writing the transcript...` | Choose a path the host policy allows (or a relative path under the plugin data directory). |
| Stale lists after a change elsewhere in Zoom | Lower `meetings_cache_ttl_seconds` / `recordings_cache_ttl_seconds` (or set 0), or wait for the TTL; local create/update/delete already clears the meetings cache. |

## License

MIT © 2026 Akita Labs. See `LICENSE`.
