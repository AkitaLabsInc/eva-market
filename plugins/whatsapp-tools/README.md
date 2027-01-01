# WhatsApp Tools (`whatsapp-tools`)

First-party Eva plugin for **WhatsApp chat exports** — wave 4 of the meetings & comms studio.

It reads the `.txt` file WhatsApp produces from **Chat → More → Export chat** (Android
`WhatsApp Chat with <name>.txt` and iPhone `_chat.txt`, with or without media), parses it
into structured messages, computes statistics and exports a day-grouped Markdown
transcript plus a JSON event document shaped for the **minutes** plugin.

- **Toolset:** `whatsapp` — `whatsapp_parse`, `whatsapp_stats`, `whatsapp_export`
- **CLI:** `eva whatsapp parse|stats|export PATH ...`
- **No network, no WhatsApp servers, no subprocesses, no telemetry, no background work.**
- **Platforms:** NetBSD, FreeBSD (incl. Adamantium), Linux, macOS and Windows — pure
  Python standard library, no dependencies beyond the SDK.

> **Why there is no live chat digest (`wa_digest`):** Eva's native WhatsApp platform
> adapter is driven by the Baileys bridge at `/srv/eva-agent/scripts/whatsapp-bridge`.
> That bridge keeps **no persistent message store**: its message cache
> (`createBoundedMessageStore(512)`) lives in memory and is used only for quoting polls
> and replies, `syncFullHistory` is `false`, and the session directory
> (`$HERMES_HOME/platforms/whatsapp/session` or `~/.hermes/whatsapp/session`) contains
> only Baileys auth files (`creds.json`, `lid-mapping-*.json`, prekeys, app-state) and
> `bridge.log`. The core gateway does keep a small reply-quoting index
> (`$HERMES_HOME/state/rich_sent_index.json`, the last ~1000 sent/received snippets) and
> its own generic session transcripts, but neither is a bridge chat archive nor exposed
> through the SDK. Rather than fake a digest source, this plugin deliberately does
> **not** touch the bridge — it processes export files only. If a persistent bridge
> store is added later, a read-only digest tool can be layered on top.

---

## Install

From the Eva Market (once the catalog entry is published):

```bash
eva plugins install whatsapp-tools --enable
```

From a local checkout (development):

```bash
eva plugins install file:///abs/path/to/whatsapp-tools --enable
# or, without git:
eva plugins validate /path/to/whatsapp-tools --require-sdk
eva plugins doctor /path/to/whatsapp-tools
```

Enabled tools appear in the `whatsapp` toolset; no API keys or environment variables are
needed.

### Settings

Set settings with:

```bash
eva config set --force plugins.entries.whatsapp-tools.settings.timezone "Europe/Berlin"
eva config set --force plugins.entries.whatsapp-tools.settings.date_order "dmy"
eva config set --force plugins.entries.whatsapp-tools.settings.max_messages 10000
```

| Setting | Type | Default | Description |
|---|---|---|---|
| `max_messages` | int | `5000` | Upper bound on messages parsed / counted / exported per call (1–100000). For `whatsapp_export` the cap is applied **after** the `since`/`until` window is filtered. |
| `timezone` | str | `UTC` | IANA timezone used to interpret export timestamps (WhatsApp exports carry local wall-clock times without a zone), to group days, and to interpret `since`/`until` dates. e.g. `Europe/Berlin`, `America/New_York`. |
| `date_order` | str | `auto` | How numeric dates are read: `auto` (day/month when any date in the file proves it, otherwise month/day with a warning), `mdy` (month/day) or `dmy` (day/month). |

The `timezone` and `date_order` settings also have per-call overrides (`--date-order`,
`date_order` tool argument); `max_messages` has a per-call override too.

---

## Quick start

```bash
# Copy the export from your phone to the host, e.g. ~/exports/launch.txt
eva whatsapp parse ~/exports/launch.txt
eva whatsapp parse ~/exports/launch.txt --json        # full structured JSON
eva whatsapp stats ~/exports/launch.txt
eva whatsapp export ~/exports/launch.txt --out reports/launch
eva whatsapp export ~/exports/launch.txt --since 2027-01-01 --until 2027-01-31
```

From a chat, just ask Eva to parse, analyse or export the chat file by path.

---

## Tools

All tools read the export file **only after `services.policy.check_read` allows the
resolved path**; export writes are checked with `services.policy.check_write`. Relative
**output** paths are written under `services.data_dir` (the plugin's own data directory).
Tools return `ToolError` with a stable `reason` on expected failures.

### `whatsapp_parse`

Parse a WhatsApp `Export chat` `.txt` into structured messages.

| Argument | Type | Default | Description |
|---|---|---|---|
| `path` | str | — | Path to the export `.txt` (absolute, `~`, or relative to the working directory). |
| `format` | `"auto" \| "android" \| "ios"` | `"auto"` | `auto` detects bracket (iOS) vs dash (Android) headers; force one when needed. |
| `max_messages` | int? (1–100000) | setting | Cap on messages returned (first N in file order). |
| `date_order` | `"auto" \| "mdy" \| "dmy"`? | setting | Numeric date order override. |

Returns:

```json
{
  "path": "/abs/chat.txt",
  "file_name": "chat.txt",
  "format": "android",
  "date_order": "mdy",
  "timezone": "UTC",
  "message_count": 16,
  "total_messages": 16,
  "truncated": false,
  "participants": ["Alice", "Bob", "Carol"],
  "participant_counts": {"Alice": 6, "Bob": 5, "Carol": 2},
  "date_range": {
    "first": "2026-12-31T21:15:00+00:00",
    "last": "2027-01-01T08:07:00+00:00",
    "first_date": "2026-12-31",
    "last_date": "2027-01-01"
  },
  "counts": {"total": 16, "text": 9, "media": 3, "system": 3, "deleted": 1, "edited": 1},
  "messages": [
    {
      "index": 1, "ts": 1798751700, "iso": "2026-12-31T21:15:00+00:00",
      "date": "2026-12-31", "time": "21:15", "sender": null,
      "text": "Messages and calls are end-to-end encrypted...",
      "type": "system", "media": null, "attachments": [], "edited": false
    }
  ],
  "preamble": null,
  "warnings": []
}
```

- `type` is one of `text`, `media`, `system`, `deleted`.
- `edited` is a flag on text/media messages whose ` <This message was edited>` (or
  ` (edited)`) suffix was stripped; `counts.edited` counts flagged messages (it overlaps
  the exclusive type counts).
- `sender` is `null` for system notices. `participants` / `participant_counts` cover
  authored messages (text, media, deleted) and are sorted by count descending.
- `media` is the media kind (`image`, `video`, `audio`, `sticker`, `document`, `gif`,
  `contact`, `location` or `media` when unknown); `attachments` lists filenames from
  `<attached: …>` tags or Android `… (file attached)` lines; `text` holds the caption
  (empty when there is none).
- `truncated` is true when `max_messages` stopped the parse; `total_messages` keeps the
  full count from the file, while counts/participants/date range describe the returned
  messages.

### `whatsapp_stats`

Statistics from the same parse. Arguments are identical to `whatsapp_parse` (`path`,
`format`, `max_messages`, `date_order`).

Returns the parse summary plus:

| Field | Description |
|---|---|
| `authored_count` | Messages with a sender (`text` + `media` + `deleted`). |
| `day_count` | Number of days with at least one message (system only days included). |
| `per_participant` | `[{name, messages, share, text, media, deleted, edited, chars, first, last}]`, sorted by authored count. |
| `per_day` | `[{date, weekday, messages, text, media, deleted, system, edited, by_participant}]` (authored `messages`; system notices counted separately). |
| `by_hour` | 24 entries `{hour, messages}` — authored messages by hour of day. |
| `busiest_hours` | Up to three `{hour, messages}` entries with the most authored messages (ties by earlier hour). |
| `busiest_day` | `{date, messages}` or `null` when there are no authored messages. |
| `media` | `{total, by_kind: {...}, by_participant: {...}}`. |

System notices (no sender) are excluded from `per_participant` and `by_hour`, and are
counted under `system` in each `per_day` row.

### `whatsapp_export`

Day-grouped Markdown + JSON for the minutes plugin.

| Argument | Type | Default | Description |
|---|---|---|---|
| `path` | str | — | Export `.txt` path. |
| `out` | str? | `null` | Output path. Markdown goes here; JSON is written beside it with `.json` (a `.json` path writes JSON there and Markdown beside it with `.md`; a suffix-less path gets both). **Relative paths are written under `services.data_dir`.** Both paths are checked with `services.policy.check_write`. Omit for inline output. |
| `since` | str? | `null` | Only messages dated on or after `YYYY-MM-DD` (inclusive, configured timezone). |
| `until` | str? | `null` | Only messages dated on or before `YYYY-MM-DD` (inclusive). |
| `format` | `"auto" \| "android" \| "ios"` | `"auto"` | Layout override. |
| `max_messages` | int? (1–100000) | setting | Cap on exported events, applied **after** the window filter. |
| `date_order` | `"auto" \| "mdy" \| "dmy"`? | setting | Numeric date order override. |

**Inline** (`out` omitted/blank) returns:

```json
{
  "written": false,
  "schema": "eva.whatsapp-export/1",
  "message_count": 16, "authored_count": 13, "system_count": 3,
  "day_count": 2, "matched_count": 16, "truncated": false,
  "warnings": [], "window": {...}, "source": {...},
  "markdown": "# WhatsApp export — android_chat.txt\n...",
  "json": { "schema": "eva.whatsapp-export/1", "events": [...], "days": [...] }
}
```

**Written** (`out` given) returns `written: true`, `path` (Markdown), `json_path`,
`markdown_bytes`, `json_bytes`, `files: [{format, path, bytes}]` plus the summary
fields; the Markdown and JSON are **not** repeated inline.

#### Markdown shape

```markdown
# WhatsApp export — android_chat.txt

- **Source** — `android_chat.txt` (Android export)
- **Participants** — Alice (6), Bob (5), Carol (2)
- **Messages** — 13 authored, 3 system notice(s) (system notices are in the JSON only)
- **Window** — 2026-12-31 → 2027-01-01
- **Timezone** — UTC
- **Exported** — 2027-01-01

## 2026-12-31 (Thursday)

**Alice** (21:16): Hey team, quick sync on the launch plan.

**Alice** (21:16): Agenda:
1. Pricing page
2. Partner emails
3. Launch date

**Bob** (21:18): [media omitted]

**Alice** (21:19): [image omitted]

**Carol** (21:22): [deleted message]
```

- Day headings are `## YYYY-MM-DD (Weekday)`.
- Each authored message starts `**Name** (HH:MM): text` — the exact chat-log shape
  minutes' `parse_discussion_text(..., "chat_log")` reads (`_SPEAKER_TS_RE`). Multiline
  messages continue on the following lines.
- Media placeholders are colon-free (`[image omitted]`, `[video omitted]`,
  `[audio omitted]`, `[sticker omitted]`, `[document omitted]`, `[gif omitted]`,
  `[contact card]`, `[location]`, `[media omitted]`); deleted messages render as
  `[deleted message]`; captions appear before their media placeholder.
- Metadata lines use `**Label** — value` (no colon) and the window/export lines carry
  dates only, so minutes' parser cannot mistake them for extra speakers. The JSON keeps
  exact ISO timestamps.
- **System notices are not in the Markdown** — the transcript contains real speakers and
  their messages only. Every event (including `system`) is in the JSON `events` and
  `days[].messages`.
- Note: minutes' chat-log parser attaches a day-heading line (and the document title) to
  the preceding turn as continuation text — a parser limitation shared with slack-tools
  exports. Speaker turns and timestamps come out correct.

#### JSON document (`eva.whatsapp-export/1`)

```json
{
  "schema": "eva.whatsapp-export/1",
  "generated_at": "2027-01-01T00:00:00Z",
  "source": {
    "path": "/abs/android_chat.txt", "file_name": "android_chat.txt",
    "format": "android", "date_order": "mdy",
    "participants": ["Alice", "Bob", "Carol"],
    "participant_counts": {"Alice": 6, "Bob": 5, "Carol": 2}
  },
  "window": {"since": null, "until": null,
             "first": "2026-12-31T21:15:00+00:00", "last": "2027-01-01T08:07:00+00:00"},
  "timezone": "UTC",
  "message_count": 16, "authored_count": 13, "system_count": 3,
  "matched_count": 16, "total_in_file": 16, "truncated": false,
  "warnings": [],
  "days": [
    {"date": "2026-12-31", "weekday": "Thursday",
     "message_count": 13, "authored_count": 11,
     "messages": [ /* events, same objects as in events */ ]}
  ],
  "events": [
    {"index": 1, "ts": 1798751700, "iso": "2026-12-31T21:15:00+00:00",
     "date": "2026-12-31", "time": "21:15", "sender": null,
     "text": "Messages and calls are end-to-end encrypted...",
     "type": "system", "media": null, "attachments": [], "edited": false}
  ]
}
```

`message_count` counts every event in the window (authored + system); `authored_count`
excludes system; `matched_count` is how many messages matched the window before the
`max_messages` cap; `total_in_file` is the message count of the whole export file.

---

## CLI

```text
eva whatsapp parse PATH [--format auto|android|ios] [--max-messages N]
                        [--date-order auto|mdy|dmy] [--json]
eva whatsapp stats PATH [--format ...] [--max-messages N] [--date-order ...] [--json]
eva whatsapp export PATH [--out OUT] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
                        [--format ...] [--max-messages N] [--date-order ...] [--json]
```

- `parse` / `stats` print a human summary; `--json` prints the full JSON result.
- `export` prints the Markdown transcript to stdout; `--json` prints the JSON document
  instead; `--out OUT` writes Markdown + JSON siblings and prints their paths and sizes.
- Input files are read only after `services.policy.check_read`; `--out` files only after
  `services.policy.check_write` (relative `--out` goes under the plugin data directory).
- Errors print a clear message and exit with status 1.

---

## Parsing rules

| Feature | Supported |
|---|---|
| **Android headers** | `12/31/26, 9:15 PM - Alice: text`; 24-hour `14/03/2026, 21:15 -`; date/time fillers `à`, `às`, `a las`, `a les`, `um`, `at`; `14.03.26` dotted dates; optional ISO year-first `2026-12-31, 09:15 -`. |
| **iOS headers** | `[12/31/26, 9:15:30 PM] Alice: text`; seconds optional; 24-hour; `/ . -` dates; year-first; U+200E/U+200F bidi marks and U+202F narrow no-break spaces stripped. |
| **Time** | 12-hour `AM`/`PM` (with or without dots/spaces, `a. m.`, `p. m.`), German `vorm.`/`nachm.`, and 24-hour. `12:00 AM` → 00:00, `12:30 PM` → 12:30. |
| **Dates** | `dd/mm/yy`, `mm/dd/yy`, `dd.mm.yyyy`, `yyyy-mm-dd`; 2-digit years read as 20xx, 4-digit as given. Order is resolved once for the whole file: any day > 12 proves day-first/month-first; with no evidence it defaults to **month/day** and emits a warning. `date_order` (`auto`/`mdy`/`dmy`) forces it. Impossible dates (e.g. 31 Feb) are skipped with a warning and the line is kept as message text. |
| **System notices** | Timestamped lines with no `Name: text` sender (encryption notice, group created, added/removed, subject/icon changes, security code, etc.). iOS lines prefixed with U+200E are handled. System phrases with a colon in the body are detected by sender-side keywords. |
| **Media** | `<Media omitted>`, `image/video/audio/sticker/document/GIF omitted`, `image omitted` following a caption line, `[Photo]`/`[Image]`/`[Video]`/`[Audio]`/`[Sticker]`/`[Document]`/`[Contact card]`/`[Location]`, iOS `<attached: filename>` (captions before tags supported, multiple tags → `attachments` list), Android `filename.jpg (file attached)` (caption on earlier lines supported). Kind inferred from filename prefix (`PHOTO-`, `VID-`, `PTT-`, `AUDIO-`, `STICKER-`) or extension. |
| **Deleted** | `This message was deleted` and `You deleted this message` → `type: "deleted"`, sender kept, `text: ""`. |
| **Edited** | Trailing `<This message was edited>` or ` (edited)` stripped → `edited: true`. |
| **Multiline** | Any line without a timestamp header continues the previous message (blank lines preserved inside the message). Text before the first header is returned as `preamble` with a warning. |
| **Encoding** | UTF-8 (BOM tolerated) and UTF-16 with BOM; `\r\n`/`\r` normalised. |
| **Format detection** | `auto` picks bracket (iOS) vs dash (Android) by which header style matches more lines; forcing `format` errors with `unparseable` when none match. |

### Limits and honest caveats

- **Local wall-clock times, no zone.** The export has no timezone; timestamps are
  interpreted in the configured `timezone` (default `UTC`). Set it to your phone's zone
  for correct UTC offsets and day grouping.
- **Ambiguous dates.** A file whose every numeric date has both parts ≤ 12 cannot prove
  its order. It is read as month/day and flagged in `warnings`; set `date_order=dmy` for
  European exports. A single date above 12 settles it for the whole file.
- **English markers only.** Placeholder, deleted and edited phrases are recognised in
  English (the wording in WhatsApp's English UI). Exports in other languages still parse
  their timestamps, senders and text; localized markers appear as ordinary text (e.g. a
  Spanish `imagen omitida` stays `type: "text"`). Dates/times in Western-European
  formats and `vorm.`/`nachm.` are supported.
- **Year is required** in the timestamp. Current WhatsApp exports include the year;
  yearless timestamp lines are not recognized as headers and stay as message text.
- **Media files are never read.** Only the placeholder/tag text in the `.txt` is parsed;
  `<attached: …>` names appear in `attachments` but the files beside the export are not
  opened.
- **Edited notes** are flags/suffixes; this plugin does not reconstruct edit history.
- **Size caps.** Input files over 25 MiB are refused (`too_large`); `max_messages`
  (default 5000, max 100000) caps the messages processed. For `whatsapp_export` the cap
  applies after `since`/`until` filtering.
- **System notices** appear in JSON only, not in the Markdown transcript (keeps the
  minutes transcript free of synthetic speakers).
- **Not affiliated with WhatsApp.** Respect chat privacy and WhatsApp's terms when
  handling exports.

---

## Privacy, policy and disclosure

- **Reads:** only the export `.txt` path you pass (tool `path` / CLI `PATH`), after
  `services.policy.check_read(str(resolved_path))` returns no refusal. The file is read
  as UTF-8/UTF-16 text; nothing else on disk is read.
- **Writes:** only what you name in `out` / `--out` (plus its `.md`/`.json` sibling) —
  tool result inline otherwise. Each path is checked with
  `services.policy.check_write(str(resolved_path))` before anything is written. Relative
  output paths resolve under `services.data_dir`. Nothing is written without a path you
  supply.
- **Network:** none. No HTTP client, no WhatsApp servers, no WebSocket, no bridge
  connection, no subprocesses, no telemetry, no background work, no self-updating.
- **State:** none persisted; no database or cache. Every call re-reads the export file.
- **Secrets:** none required or read.
- **Bridge:** Eva's WhatsApp bridge is not read or modified. It keeps no chat archive to
  read (see the note at the top).

---

## Tests

Offline suite (`tests/`): fixtures for Android (`android_chat.txt`), iOS (`ios_chat.txt`)
and a day-first 24-hour iOS export (`ios_eu_24h.txt`), parser edge cases, statistics,
export windows/Markdown/JSON, minutes chat-log compatibility (when the minutes plugin is
present beside this one) and TestHost tool/CLI/policy tests.

```bash
cd /srv/eva-agent
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/whatsapp-tools/tests -q
```

Validation:

```bash
eva plugins manifest /srv/eva-market/plugins/whatsapp-tools
eva plugins validate /srv/eva-market/plugins/whatsapp-tools --require-sdk
eva plugins manifest /srv/eva-market/plugins/whatsapp-tools --check
eva plugins doctor /srv/eva-market/plugins/whatsapp-tools
```

`tests/conftest.py` includes the `_RootIsNotATestPackage` hook (the plugin root is not a
pytest package) and loads the package by path; tests run fully offline against
`FakeServices`/`TestHost`, no network or bridge.

---

## Platform notes

- Pure Python standard library (`re`, `datetime`, `zoneinfo`, `pathlib`, `json`, `os`) plus
  the Eva SDK (`hermes_sdk`) and pydantic (provided by the Eva runtime). `pyproject.toml`
  declares **no dependencies**.
- `zoneinfo` needs the OS tz database (present on NetBSD, FreeBSD, Adamantium and Linux;
  `UTC` always works even without it).
- Tested on NetBSD 11.1 with Python 3.14; works on FreeBSD/Linux/macOS/Windows.
- No `platforms:` restriction in `plugin.yaml`; path handling uses `pathlib`.

## License

MIT © 2026 Akita Labs Inc. See [LICENSE](LICENSE).