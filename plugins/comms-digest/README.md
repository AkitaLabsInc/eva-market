# Comms Digest

**One cross-service briefing from your team's exports — offline, deterministic, no network.**

Comms Digest is the capstone of the meetings & comms studio. The other comms plugins produce
export files (Slack, Teams, Telegram, minutes, WhatsApp-style chats, IRC, notes); this plugin
reads those files, auto-detects what each one is, merges everything into one chronological UTC
timeline, counts who said what, pulls out highlights and open action items, and renders a daily
or weekly briefing as Markdown, print-ready HTML or plain text.

It never connects to Slack, Teams, Telegram or any other service, never calls a model, never
rewrites message text and never runs a subprocess. What you give it is what the digest contains.

## Install

```
eva plugins install comms-digest --enable
```

First-party plugin in `AkitaLabsInc/eva-market` (`subdir: plugins/comms-digest`). Requires Eva
`>=1.1.0`; pure Python standard library (no extra dependencies). Runs on NetBSD, FreeBSD
(including Adamantium), Linux, macOS and Windows — no `platforms` allowlist is declared.

## Quick start

```
# 1. Export from the sibling plugins (their own tools/CLI write .json/.md files)
#    e.g. slack_export, teams_export, telegram_export, minutes_export ...
# 2. Collect the exports in the plugin's inbox folder (or pass paths directly)
#    inbox:  <plugin data dir>/inbox   (e.g. $HERMES_HOME/plugin-data/comms-digest/inbox)
# 3. Build + write + read back
eva digest sources                 # what is in the inbox and which parser matched each file
eva digest build --since 2027-01-01 --until 2027-01-01
eva digest show
```

Through the agent, use the `digest` toolset: `digest_build`, `digest_write`, `digest_latest`,
`digest_sources`. With no `inputs`/`inbox` argument, `digest_build` and `digest_write` scan
`<data_dir>/inbox`; drop exports there and run it from cron for a scheduled brief.

## Tools (toolset `digest`)

| Tool | Arguments | Returns |
| --- | --- | --- |
| `digest_build` | `inputs` (list of files/dirs, optional), `inbox` (one directory, optional), `since`, `until` (`YYYY-MM-DD` or ISO-8601, UTC, inclusive), `max_items` (1-5000), `title` | `{markdown, json, sources, counts, window}` |
| `digest_write` | `format` (`markdown`\|`html`\|`text`, default `markdown`), `path` (policy-checked; optional), `digest` (the `json` from `digest_build` or its full result), `digest_json` (same as string), `inputs`/`inbox` (build fresh), `since`/`until`/`max_items`/`title` | `{written, format, path, bytes, title, generated_at, id, saved, saved_path, latest_path, saved_at, events, sources}` |
| `digest_latest` | none | the newest saved record (`found: true`, `id`, `saved_at`, `title`, `format`, `path`, `content`, `markdown`, `digest`, `counts`, `window`, `digest_path`, `saved_path`, `latest_path`) or `{found: false, message}` |
| `digest_sources` | `inbox` (optional), `inputs` (optional list) | `{inputs, inbox, exists, files: [{file, path, size, detected, source, parser, kind, title, events, actions, notes, warnings, error}], count, detected, warnings}` |

`digest_write` accepts exactly one source of content: `digest`/`digest_json`, or
`inputs`/`inbox` (fresh build), or nothing (fresh build from the default inbox). Mixing them
returns a `ToolError` with `reason: invalid_input`.

### Error reasons

`ToolError.details.reason` is one of `invalid_input` (bad window/format/mixed inputs),
`no_inputs` (no files found), `no_sources` (files exist but none were recognized),
`read_denied` (all inputs refused by `services.policy.check_read`), `write_denied`
(`services.policy.check_write` refused the target path), `write_failed` (disk error).

## CLI

```
eva digest                              # usage/help
eva digest build [PATH] [--inbox DIR] [--input PATH ...] [--since DATE] [--until DATE]
                [--max-items N] [--title TEXT] [--json]     # prints Markdown (or JSON)
eva digest show [--json]               # prints the most recently saved digest
eva digest sources [--inbox DIR] [--input PATH ...]         # parser matches for each file
```

`[PATH]` may be comma-separated; `--input` is repeatable. The CLI only prints — use
`digest_write` (or the tool) to save a file.

## Date window

* Always **UTC**; `window` carries `since`, `until`, `since_date`, `until_date`, `timezone`
  (`UTC`), `label`, `lookback_days`, `days`.
* `since`/`until` accept `YYYY-MM-DD` (expanded to `00:00:00` / `23:59:59` UTC) or an ISO-8601
  datetime; both ends are inclusive. `since` after `until` is an `invalid_input` error.
* Omitted bounds:
  * both omitted → the last `lookback_days` **UTC calendar days ending today**
    (1 = today only; 7 = today and the previous six days);
  * `until` only → `since` is `lookback_days` days back from that `until` day at 00:00;
  * `since` date-only → `until` is the end of that same UTC day;
  * `since` datetime → `until` is now (or `since` when it is in the future).
* Events are filtered to the window; the count of dropped events is reported in `warnings`.

## Supported exports and auto-detection

Detection uses the JSON schema/shape or the Markdown header — never the file name (the name is
only a fallback title). Each source entry in `sources[]` / `digest_sources` records the matched
`source` and `parser`.

| Input | `source` | `parser` | Recognized by |
| --- | --- | --- | --- |
| Slack export JSON (`slack_export`) | `slack` | `slack-export-json` | `schema: eva.slack-export/1`, `days[].messages[]` with `ts`/`datetime`, `user_name`, `markdown`/`text`, `subtype`, `replies[]` |
| Slack export Markdown | `slack` | `slack-export-markdown` | `# #channel — Slack export` header, `## YYYY-MM-DD (Weekday)`, `**Name** (HH:MM): text`, quoted `> **Name** (HH:MM):` thread replies |
| Teams export JSON (`teams_export`) | `teams` | `teams-events-json` | `events[]` with `created`/`from`/`text` (+ `team`/`channel`) |
| Teams export Markdown | `teams` | `teams-export-markdown` | `# Teams export — Team / Channel (N messages)`, `## YYYY-MM-DD`, `- HH:MM Name: text` |
| Telegram export JSON (`telegram_export`) | `telegram` | `telegram-events-json` | `events[]` with `ts`/`iso`, `chat`, `user`, `text` |
| Telegram export Markdown | `telegram` | `telegram-export-markdown` | `# Telegram export (N messages)`, `## YYYY-MM-DD`, `- HH:MM Name: text` |
| Minutes JSON (`minutes_build` result, canonical `eva.minutes/1`, or a raw spec) | `minutes` | `minutes-json` | `minutes` wrapper, or `title` + `actions`/`decisions`/`attendees`/`event`/`chat_log`; reads `timeline[]` or `chat_log` turns (`[HH:MM] Name: ...`) |
| Minutes Markdown (`minutes_export`) | `minutes` | `minutes-markdown` | `## Action items` table `\| ID \| Action \| Owner \| Due \| Status \|`, `## Decisions`, `## Attendees`, `**Date:**`, `## Timeline` (`- \`HH:MM\` **Name:**`) |
| WhatsApp Tools JSON | `whatsapp` | `whatsapp-export-json` | `eva.whatsapp-export/1` uses flat `events[]` with `sender` and `text`. The duplicate `days[].messages[]` view is skipped. Older files with `chat` and `messages[]` or `events[]` also work. |
| IRC export JSON | `irc` | `irc-export-json` | `messages[]` with `ts`/`channel`/`nick`/`kind`/`text` (an export of the irc plugin's store rows) |
| Generic events JSON | `events` | `events-json` | a JSON list, or `events[]` with timestamp/sender/text aliases |
| Plain Markdown notes | `notes` | `markdown-notes` | anything `.md`/`.txt` not matched above; `Date:`/`## YYYY-MM-DD`/filename date optional; `- HH:MM Name: text` lines become events, other bullets become notes |
| Day-grouped chat transcript Markdown | `notes` | `chat-transcript-markdown` | any Markdown with `## YYYY-MM-DD` headings and timed speaker lines |

Unrecognized or invalid files are listed with `detected: false` and an `error`
(`unrecognized_input`, `invalid_json`, `binary`, `too_large`, `encoding`, `read_denied`) plus a
warning; they never abort the build. Files over 10 MiB, hidden files and non-`.json`/`.md`/
`.markdown`/`.txt` files in a directory are skipped. Up to 500 input files are scanned.

## What the digest contains

`digest_build` returns `{markdown, json, sources, counts, window}`. `json` (schema
`eva.comms-digest/1`) holds:

* `title`, `generated_at`, `timezone: "UTC"`, `window`, `disclosure`
* `sources[]` — one entry per input file: `file`, `path`, `source`, `parser`, `kind`
  (`chat`/`minutes`/`notes`/`unknown`), `title`, `conversation`, `events` (in window, after
  dedupe), `system_events`, `participants`, `actions`, `decisions`, `notes`, `omitted`,
  `truncated`, `detected`, `error`, `warnings`
* `counts` — `files`, `parsed`, `events`, `messages`, `system_messages`, `participants`,
  `meetings`, `decisions`, `notes`, `actions_open`, `actions_carry_over`, `actions_closed`,
  `by_source`, `by_participant` (`[{name, count, sources}]`), `by_day`, `by_hour`
* `highlights` — `top_senders` (5), `busiest_hours` (3, from non-system messages),
  `busiest_day`, `recent_messages` (last 10 non-system messages, clipped to 240 chars)
* `timeline[]` — days sorted ascending, each `{date, weekday, count, events[]}` with
  `{ts, date, time, source, conversation, author, text, system, thread_reply}`; events sorted by
  timestamp, then source, conversation, author, text
* `actions` — `open[]`, `carry_over[]`, `decisions[]`, `closed_count`; action items carry
  `{id, action, owner, due, status, overdue, source, meeting, meeting_date}` and carry-overs add
  `age_days`
* `meetings[]` — `{title, date, time, attendees, summary, decisions, actions, questions,
  open_actions, source, parser}`
* `notes[]` — `{text, date, title, source}`
* `warnings[]` and `disclosure`

### Dedupe, system messages, cap

* **Dedupe:** files are processed JSON-first; identical events (same source, UTC timestamp,
  author, normalized text, conversation) are merged — so exporting both the Markdown and JSON of
  one Slack/Teams/minutes item does not double-count. Duplicate minutes actions/decisions and
  duplicate meetings (title + date) are merged too. The number merged is reported in `warnings`.
* **System messages** (Slack `channel_join` etc., WhatsApp `is_system`, IRC join/part, text like
  "X has joined the channel") stay on the timeline marked `system: true`, but are excluded from
  participant counts, top senders, busiest hours and recent highlights.
* **Cap:** `max_items` (setting or per-call, default 200, 1-5000) keeps the most recent N events
  from each export file and marks that source `truncated`/`omitted`. Action items, decisions and
  notes are never dropped by the cap.
* **Actions:** open = status not in done/closed/completed/cancelled/canceled/resolved. Actions
  from minutes whose meeting date is **before the window start** go to `carry_over` with
  `age_days`; others are `open`. `overdue` is true when the due date (YYYY-MM-DD found in the
  due text) is before the window's `until` date. Actions/decisions come from every supplied
  minutes file even when its chat is outside the window.

## digest_write

* Renders from a built digest or freshly builds; `format` is `markdown`, `html` (one
  self-contained page with inline CSS, `@page` and `@media print` rules, no scripts/external
  resources) or `text`.
* `path`: resolved, then checked with `services.policy.check_write`; an existing directory gets
  `digest.<ext>` inside it; a suffixless path gets `.md`/`.html`/`.txt`. Without `path`, the file
  is written under `services.data_dir/digests/<id>/digest.<ext>`.
* Every successful write saves `digests/<id>/digest.json`, `digests/<id>/saved.json` (record with
  content, markdown, counts, window) and `digests/latest.json`. `<id>` is a UTC timestamp
  (`YYYYMMDD-HHMMSS`, `-2` on collision). The newest **50** saved digests are kept; older ones
  are pruned. A denied or failed write saves nothing.

## Settings

Set with `eva config set --force plugins.entries.comms-digest.settings.<key> <value>`.

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `lookback_days` | int | `1` | UTC calendar days covered when `since`/`until` are omitted (1-365). |
| `max_items` | int | `200` | Most recent events kept from each export file (1-5000). |
| `title` | str | `Comms digest` | Default title in Markdown/HTML/text renderings. |

The plugin needs **no env vars, no credentials and no network**.

## Disclosure and privacy

* **Reads:** only the paths you pass (or files in `<data_dir>/inbox`), each after
  `services.policy.check_read`; a denied file is skipped and reported.
* **Writes:** `<data_dir>/digests/...` always; a user-supplied `path` only after
  `services.policy.check_write`. Nothing else is written.
* **Network / subprocesses / models:** none. No sockets, no HTTP, no subprocess, no LLM call;
  the digest is deterministic from the supplied files.
* **Copies of content:** saved digests include the digest text and rendered content under
  `<data_dir>/digests`; up to 50 are retained.
* **Honesty:** the digest reflects the supplied export files only. It does not verify them against
  the source services and does not summarise or rewrite anything. Treat action items and
  decisions as notes from the minutes files, not assignments. Not legal advice.

## Testing

Offline only — fixtures shaped like the sibling plugins' exports (Slack export JSON/Markdown,
Teams events JSON/Markdown, Telegram events JSON, minutes JSON/Markdown, WhatsApp-style JSON,
IRC JSON, notes, broken/unknown files) live in `tests/fixtures/`.

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/*/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/comms-digest/tests -q
```

Validation: `eva plugins validate /srv/eva-market/plugins/comms-digest --require-sdk`,
`eva plugins manifest ... --check`, `eva plugins doctor ...`.

## Platform notes

Standard library only (`datetime`, `json`, `re`, `pathlib`, `html`); no compiled dependencies
and no OS-specific calls, so it behaves the same on NetBSD 11.1, FreeBSD/Adamantium, Linux,
macOS and Windows. File paths use `pathlib` and `~` expansion; timestamps are handled in UTC.

## License

MIT © Akita Labs.