# Slack Tools

A Slack workspace app for Eva: read the channels, members, history and threads your
token can see, search messages with a user token, post messages, and export a channel's
messages over a time window into clean, day-grouped **Markdown + JSON** that is ready to
hand to the [minutes](../minutes/) plugin for summaries and action items.

- **Tools** (toolset `slack`): `slack_channels`, `slack_users`, `slack_history`,
  `slack_thread`, `slack_search`, `slack_post`, `slack_export`
- **CLI**: `eva slack channels | users | history | thread | search | post | export`
- **Network**: Slack Web API at `https://slack.com/api/<method>` only, through
  `services.http.request`, with the token in the `Authorization: Bearer` header
- **Secrets**: `EVA_SLACK_BOT_TOKEN` (`xoxb-…`) and optional
  `EVA_SLACK_USER_TOKEN` (`xoxp-…`, needs `search:read`) through Eva secrets
- **Storage**: one SQLite lookup cache, `slack-cache.sqlite3`, under `services.data_dir`
- **Stdlib only**, no subprocesses, no telemetry, no background work, no self-updating.
  NetBSD, FreeBSD (including Adamantium), Linux, macOS and Windows.

## Quick start

```bash
# 1. Create a Slack app at https://api.slack.com/apps, add the bot scopes below,
#    install it to the workspace, and invite it to the channels you want it to read/post in:
#    /invite @YourApp

# 2. Store the tokens in the profile's .env through Eva secrets (or let Eva prompt):
#    EVA_SLACK_BOT_TOKEN=xoxb-...
#    EVA_SLACK_USER_TOKEN=xoxp-...      # optional, for slack_search only

# 3. Use it:
eva slack channels
eva slack users
eva slack history general --oldest 2026-12-01 --latest 2026-12-02
eva slack thread general 1796115600.000100
eva slack search "launch checklist in:project-falcon"
eva slack post project-falcon "Launch checklist is green."
eva slack export general --oldest 2026-12-01 --latest 2026-12-02 --out ~/exports/general.md
```

Or from a chat with Eva, the model calls the `slack_*` tools (toolset `slack`):

```text
"Export #general for 1–2 December as Markdown and JSON, then build minutes from it."
→ slack_export(channel="general", oldest="2026-12-01", latest="2026-12-02", path="...")
→ minutes_build(title="...", chat_log=<the exported Markdown>)
```

## Authentication and scopes

| Secret | Token | Needed for |
| --- | --- | --- |
| `EVA_SLACK_BOT_TOKEN` | `xoxb-…` bot token | every tool except `slack_search` (channels, users, history, thread, post, export) |
| `EVA_SLACK_USER_TOKEN` | `xoxp-…` user token | `slack_search` / `eva slack search` only; must carry `search:read` |

Bot token scopes the Slack app should request:

| Scope | Why |
| --- | --- |
| `channels:read` | list public channels and resolve channel names to ids (`conversations.list`) |
| `groups:read` | list private channels the app is in (if this is missing, name resolution falls back to public channels only) |
| `channels:history` | read public channel messages and threads (`conversations.history`, `conversations.replies`) |
| `groups:history` | read private channel messages and threads |
| `chat:write` | post messages (`chat.postMessage`) |
| `users:read` | resolve user ids to names (`users.list`) |
| `users:read.email` | include email addresses in `slack_users` where the workspace allows it (optional; without it `email` is `null`) |

Slack's `search.messages` is only available to **user** tokens; the bot token cannot call
it. `slack_search` therefore returns a `ToolError` with reason `missing_user_token`
naming `EVA_SLACK_USER_TOKEN` and `search:read` when no user token is configured — it
never substitutes another API or fabricates results.

Tokens are read from Eva secrets (`services.secrets.get`) with a process-environment
fallback (the profile secret wins). They are sent only in the `Authorization: Bearer`
header — never in URLs, cached values, tool results or error messages — and are
additionally scrubbed from every error message and redacted through
`services.redaction` when present.

## Settings

Set with `eva config set --force plugins.entries.slack-tools.settings.<key> <value>`.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `channels_cache_ttl_seconds` | int | `900` | Seconds the fully paginated `conversations.list` directory stays cached for channel-name resolution (0–86400; `0` disables the channel cache). |
| `users_cache_ttl_seconds` | int | `900` | Seconds the fully paginated `users.list` directory stays cached for user-id→name resolution (0–86400; `0` disables the user cache). |
| `default_limit` | int | `50` | Default page size for `slack_channels`, `slack_users`, `slack_history`, `slack_thread` and `slack_search` when `limit` is omitted (1–200; search is capped at 100). |
| `max_export_messages` | int | `2000` | Upper bound for `slack_export`'s message budget, including fetched thread replies (1–20000). |
| `timezone` | str | `UTC` | IANA timezone for export day grouping/times and date-only `oldest`/`latest` values. Unknown names fall back to UTC. |
| `rate_limit_max_wait_seconds` | int | `15` | On HTTP 429 with `Retry-After`, wait and retry once when the advertised wait is at most this many seconds (0–120; `0` never waits). Longer waits are reported immediately. |

Example:

```bash
eva config set --force plugins.entries.slack-tools.settings.timezone America/New_York
eva config set --force plugins.entries.slack-tools.settings.max_export_messages 5000
```

## Tools

All seven tools are SDK `ToolParams` handlers in toolset `slack`. Success returns a
JSON-serialisable dict; expected failures return a `ToolError` whose `details.reason`
is one of: `not_configured`, `missing_user_token`, `missing_scope`, `invalid_auth`,
`not_in_channel`, `channel_not_found`, `thread_not_found`, `user_not_found`,
`is_archived`, `rate_limited`, `invalid_arguments`, `blocked`, `unavailable`, `parse`,
`write_denied`, `write_failed`, `api_error`. Where Slack supplies them, `details` also
carries `slack_error`, `needed`, `provided`, `retry_after` and `method`.

### `slack_channels(limit?, cursor?, include_private?, include_archived?)`

Lists conversations the bot token can see (`conversations.list`). Default types are
`public_channel,private_channel` (private channels the app is a member of); set
`include_private=false` for public only. Archived channels are excluded unless
`include_archived=true`. `limit` is 1–200 (default from `default_limit`).

Returns:

```json
{
  "channels": [
    {
      "id": "C012AB3CD",
      "name": "general",
      "is_private": false,
      "is_archived": false,
      "is_member": true,
      "topic": "Company-wide announcements and work-based matters",
      "purpose": "This channel is for team-wide communication and announcements.",
      "member_count": 12
    }
  ],
  "count": 1,
  "next_cursor": "dGVhbTpDMDYxRkE1UEI=",
  "has_more": true,
  "limit": 50,
  "types": "public_channel,private_channel"
}
```

`member_count` is `null` when Slack did not include `num_members`. Pass `next_cursor`
back as `cursor` for the next page. Channel names/ids from here work with `slack_history`,
`slack_thread`, `slack_post` and `slack_export` (which resolve names through the same
cached `conversations.list` directory).

### `slack_users(limit?, cursor?)`

Lists the workspace member directory (`users.list`). One page per call; `cursor` from a
previous `next_cursor`; `limit` 1–200 (default from `default_limit`).

Returns:

```json
{
  "users": [
    {
      "id": "U061F7AUR",
      "name": "alice",
      "real_name": "Alice Chen",
      "display_name": "Alice Chen",
      "email": "alice@acme.example.com",
      "is_bot": false,
      "deleted": false,
      "title": "Head of Operations",
      "timezone": "America/New_York"
    }
  ],
  "count": 1,
  "next_cursor": null,
  "has_more": false,
  "limit": 50
}
```

`email` is `null` unless the token can see it (`users:read.email` and workspace
settings). Deleted and bot members are returned as Slack sends them, flagged by
`deleted`/`is_bot`.

### `slack_history(channel, oldest?, latest?, limit?, cursor?)`

Reads a channel's messages with `conversations.history`.

- `channel` — channel name (`general`, `#general`; resolved case-insensitively through
  the cached directory) or channel id (`C012AB3CD`). Ids skip the directory fetch.
- `oldest` / `latest` — Slack ts (`1764547200.000100`) or ISO date/datetime
  (`2026-12-01`, `2026-12-01T09:00[:SS]`, optional offset/`Z`). Date-only values use the
  configured `timezone`: `oldest` is 00:00:00, `latest` is 23:59:59.999999 (the whole
  day). Naive datetimes use `timezone`; aware datetimes are converted to UTC. Window
  boundaries are inclusive (`inclusive=true` is sent whenever a boundary is given).
- `limit` — 1–200 (default from `default_limit`); `cursor` — `next_cursor` from a
  previous result.

Messages come back **newest first** (Slack's order). Each message:

```json
{
  "ts": "1796115600.000100",
  "datetime": "2026-12-01T09:00:00Z",
  "user": "U061F7AUR",
  "user_name": "Alice Chen",
  "text": "Morning team! Quick sync on the *launch* checklist.",
  "thread_ts": "1796115600.000100",
  "reply_count": 2,
  "is_thread_parent": true,
  "is_thread_reply": false,
  "subtype": "channel_join",
  "bot_id": "B0BOT00001"
}
```

`subtype` and `bot_id` appear only when Slack sent them. `user_name` is resolved through
the cached `users.list` directory (display name → real name → username → id); when
`users.list` is not permitted (missing scope) the result still succeeds, names fall back
to user ids, and a `warnings` entry explains why. For bot/webhook messages without a
`user`, `username` or `bot_profile.name` is used when present.

Result: `{channel: {id, name, is_private}, messages, count, has_more, next_cursor,
oldest, latest}` plus `warnings` when present. Errors include `not_in_channel` (invite
the app to the channel), `channel_not_found`, `missing_scope` and `invalid_auth`.

### `slack_thread(channel, ts, oldest?, latest?, limit?, cursor?)`

Reads a thread's parent and replies (`conversations.replies`). `ts` must be the parent
message's ts (or a message ts in the thread; Slack returns the thread). `oldest`/`latest`,
`limit` (1–200, default `default_limit`) and `cursor` work as in `slack_history`.

Result: `{channel, thread_ts, parent, replies, count, has_more, next_cursor}` —

- `parent` — the root message (same shape as `slack_history` messages) or `null` on a
  cursor page that contains only replies.
- `replies` — oldest first; each has `is_thread_reply: true`, `thread_ts` set to the
  root ts.
- `count` — number of replies in this page.

If the ts has no replies, `replies` is empty and `parent` is the message itself. Errors:
`thread_not_found`, `channel_not_found`, `missing_scope`.

### `slack_search(query, limit?, sort?, sort_dir?, page?, cursor?)`

Calls `search.messages` with the **user token** (`EVA_SLACK_USER_TOKEN`, scope
`search:read`). `query` uses Slack search syntax: `launch checklist`,
`vendor in:project-falcon`, `from:@alice has:link`. `limit` is 1–100 (default
`min(default_limit, 100)`). Paginate with `page` (1–100) or with `cursor` from a previous
`next_cursor` (when `cursor` is given, `page` is ignored). `sort` is `score` or
`timestamp`; `sort_dir` is `asc` or `desc`.

Each match:

```json
{
  "ts": "1796207400.000700",
  "datetime": "2026-12-02T10:30:00Z",
  "text": "Day two update: three items open, one blocker (vendor contract).",
  "user": "U061F7AUR",
  "user_name": "Alice Chen",
  "channel": {"id": "C012AB3CD", "name": "general", "is_private": false},
  "permalink": "https://acme.slack.com/archives/C012AB3CD/p1796207400000700",
  "team": "T012AB3C4",
  "type": "message"
}
```

Result: `{query, messages, count, total, page, page_count, next_cursor, has_more}`
plus `warnings` when user names could not be resolved. Search results follow the user's
Slack search filters and only cover what that user can see. Without a user token the
tool returns `ToolError` reason `missing_user_token` naming `EVA_SLACK_USER_TOKEN` and
`search:read`; with a missing scope it returns `missing_scope` with the same hint.

### `slack_post(channel, text, thread_ts?)`

Posts a message with `chat.postMessage` as the app's bot user. `channel` is a channel
name or id. `text` is Slack mrkdwn (`*bold*`, `_italic_`, `<https://example.com|link>`,
`<@U123>`); it must not be blank and is limited to 40,000 characters. `thread_ts` (a
parent message's ts) makes the message a thread reply instead of a channel post.

Returns:

```json
{
  "ok": true,
  "channel": "C0FALCON99",
  "channel_name": "project-falcon",
  "ts": "1796208600.000900",
  "thread_ts": null,
  "text": "Launch checklist is green.",
  "message_text": "Launch checklist is green."
}
```

`channel` is the Slack channel id (as Slack returns it); `channel_name` is filled when
the name was resolved. Requires `chat:write` and the app must be a member of the channel
(otherwise `not_in_channel`, with an `/invite` hint). **Posting is a real external
action** — only call it when the user asked for a message to be sent.

### `slack_export(channel, oldest?, latest?, path?, include_replies?, max_messages?)`

Exports a channel's messages over a time window as day-grouped Markdown + JSON, ready for
the minutes plugin. `channel` is a channel name or id. `oldest`/`latest` work as in
`slack_history`; with no window the newest messages up to the budget are exported.
`max_messages` is the message budget (1 to `max_export_messages`, default the setting).
`include_replies=true` fetches thread replies for parents (up to 50 threads and the
remaining message budget) and nests them under their parent.

**JSON document** (schema `eva.slack-export/1`):

```json
{
  "schema": "eva.slack-export/1",
  "generated_at": "2026-12-31T21:00:00Z",
  "channel": {
    "id": "C012AB3CD",
    "name": "general",
    "is_private": false,
    "topic": "Company-wide announcements and work-based matters",
    "purpose": "This channel is for team-wide communication and announcements.",
    "member_count": 12
  },
  "window": {
    "oldest": "2026-12-01T00:00:00Z",
    "latest": "2026-12-02T23:59:59Z",
    "oldest_ts": "1796083200.000000",
    "latest_ts": "1796255999.999999"
  },
  "timezone": "UTC",
  "message_count": 7,
  "top_level_count": 5,
  "reply_count": 2,
  "truncated": false,
  "warnings": [],
  "days": [
    {
      "date": "2026-12-01",
      "weekday": "Tuesday",
      "message_count": 3,
      "messages": [
        {
          "ts": "1796115600.000100",
          "datetime": "2026-12-01T09:00:00Z",
          "date": "2026-12-01",
          "time": "09:00",
          "user": "U061F7AUR",
          "user_name": "Alice Chen",
          "text": "Morning team! Quick sync on the *launch* checklist. Full doc: <https://example.com/launch|Launch doc> &amp; notes below.",
          "markdown": "Morning team! Quick sync on the **launch** checklist. Full doc: [Launch doc](https://example.com/launch) & notes below.",
          "thread_ts": "1796115600.000100",
          "reply_count": 2,
          "is_thread_parent": true,
          "is_thread_reply": false,
          "replies": [
            {
              "ts": "1796115720.000200",
              "datetime": "2026-12-01T09:02:00Z",
              "date": "2026-12-01",
              "time": "09:02",
              "user": "U0BOB00001",
              "user_name": "Bob Smith",
              "text": "Checklist is in the shared drive; I added owners.",
              "markdown": "Checklist is in the shared drive; I added owners.",
              "thread_ts": "1796115600.000100",
              "reply_count": 0,
              "is_thread_parent": false,
              "is_thread_reply": true
            }
          ]
        }
      ]
    }
  ]
}
```

- `days` group top-level messages by their date in the configured `timezone` (oldest day
  and oldest message first). `message_count` is the total including replies;
  `top_level_count` / `reply_count` split it; a day's `message_count` counts its
  top-level messages (replies stay nested under their parent).
- Each message has raw Slack mrkdwn in `text` and converted Markdown in `markdown`
  (`<url|label>` → `[label](url)`, `<@U…>` → `@Name`, `<#C…|name>` → `#name`,
  `<!here>`/`<!channel>` → `@here`/`@channel`, `*bold*` → `**bold**`, `~strike~` →
  `~~strike~~`, `•` bullets → `-`, HTML entities decoded; inline code and fenced code
  blocks untouched).
- `truncated` is `true` when the message budget, the 50-thread reply cap or a Slack
  pagination limit stopped the export early; `warnings` explains why.

**Markdown** example (same data, condensed):

```markdown
# #general — Slack export

- **Channel:** #general (`C012AB3CD`, public)
- **Topic:** Company-wide announcements and work-based matters
- **Window:** 2026-12-01 00:00 UTC → 2026-12-02 23:59 UTC
- **Messages:** 7 (5 top-level, 2 thread replies)
- **Timezone:** UTC
- **Exported:** 2026-12-31T21:00:00Z

## 2026-12-01 (Tuesday)

**Alice Chen** (09:00): Morning team! Quick sync on the **launch** checklist. Full doc: [Launch doc](https://example.com/launch) & notes below.

> **Bob Smith** (09:02): Checklist is in the shared drive; I added owners.

**Bob Smith** (09:05): I'll own the #project-falcon checklist. cc @Egon Spengler
```

Each message line follows the `**Name** (HH:MM): text` chat-log shape (replies as
blockquotes), with a `## YYYY-MM-DD (Weekday)` section per day. That is directly
usable with the minutes plugin: pass the Markdown as `minutes_build`'s `chat_log` (or
`transcript`) input — minutes' parser recognises `Speaker (HH:MM): text` turns and
assigns timestamps/speakers, and the agent can add the summary, decisions and action
items it derived from it. The JSON is there when you want structured input.

**Saving to files**: with no `path`, the result carries `markdown` and `json` inline
plus counts. With `path`:

- `.md` path → Markdown written there, JSON beside it with `.json`;
- `.json` path → JSON written there, Markdown beside it with `.md`;
- no suffix → both suffixes appended.

Both target paths are checked with `services.policy.check_write` **before** either file
is written; a denial returns `ToolError` reason `write_denied` and writes nothing.
Parent folders are created. The result then reports `written: true`, `path`,
`json_path`, `markdown_bytes`, `json_bytes` and `files` instead of the full content.

## CLI

```text
eva slack channels [--limit N] [--cursor C] [--public-only] [--include-archived] [--json]
eva slack users [--limit N] [--cursor C] [--json]
eva slack history CHANNEL [--oldest TS] [--latest TS] [--limit N] [--cursor C] [--json]
eva slack thread CHANNEL TS [--oldest TS] [--latest TS] [--limit N] [--cursor C] [--json]
eva slack search QUERY [--limit N] [--page N] [--cursor C] [--sort score|timestamp] [--sort-dir asc|desc] [--json]
eva slack post CHANNEL TEXT [--thread-ts TS] [--json]
eva slack export CHANNEL [--oldest TS] [--latest TS] [--out PATH] [--include-replies] [--max-messages N] [--json]
```

Examples:

```bash
eva slack channels --public-only
eva slack users | grep -i alice
eva slack history general --oldest 2026-12-01 --latest 2026-12-02 --limit 100
eva slack thread general 1796115600.000100
eva slack search "vendor contract in:general from:@alice"
eva slack post project-falcon "Deploy is green." --thread-ts 1796115600.000100
eva slack export general --oldest 2026-12-01 --latest 2026-12-02 --out ~/exports/general-2026-12-01.md
eva slack export general --oldest 2026-12-01 --latest 2026-12-02 --json | jq .message_count
```

- Without `--json`, each command prints human-readable text (channel table, user list,
  timestamped message lines, search hits with permalinks, post confirmation, or the
  export Markdown).
- With `--out`, `eva slack export` writes the Markdown and JSON pair (same naming rules
  and write-policy checks as the tool) and prints a one-line summary.
- With `--json`, every command prints the full tool result as pretty JSON.
- Errors print the message and exit with status 1.

## Error handling and rate limits

- **`ok:false` envelopes** are mapped honestly, never ignored:
  - `missing_scope` → `ToolError` reason `missing_scope` naming the scope Slack says is
    missing (`needed`/`provided`) and the bot or user token/scopes to grant;
  - `not_in_channel` → reason `not_in_channel` with an `/invite` hint;
  - `invalid_auth` / `not_authed` / `token_revoked` / `token_expired` /
    `account_inactive` → reason `invalid_auth` naming the token env var to check;
  - `channel_not_found`, `thread_not_found`, `user_not_found`, `is_archived`,
    `no_text`/`msg_too_long`/`invalid_cursor` → their own reasons;
  - transient codes (`service_unavailable`, `internal_error`, …) → `unavailable`;
  - anything else → reason `api_error` with the Slack code in the message/details.
- **HTTP 429 / `ok:false` `ratelimited`** — Slack's `Retry-After` header (seconds) is
  honoured: when the wait is at most `rate_limit_max_wait_seconds` (default 15), the
  plugin sleeps that long and retries the request once; if it is still limited, or the
  advertised wait is above the limit, the tool returns `ToolError` reason `rate_limited`
  with `retry_after` in `details` and does not pretend the call succeeded.
- **Transport failures** — `HttpError` reason `refused` (host policy) → `blocked`;
  other transport errors, HTTP 5xx, redirects (never followed), non-JSON bodies or
  unexpected shapes → `unavailable`/`parse` with no fabricated data.
- **Token hygiene** — error messages are scrubbed of both token values and passed
  through `services.redaction`; tokens never appear in URLs or results.

## Caching and files

- **Lookup cache** — one SQLite file, `slack-cache.sqlite3`, under
  `services.data_dir`. Two kinds of entries, keyed by a truncated SHA-256 fingerprint of
  the token (so a changed token never reads another token's cache):
  - `channels:<fp>` — the fully paginated `conversations.list` directory (all pages,
    archived included) used for channel-name → id resolution and export channel metadata;
  - `users:<fp>` — the fully paginated `users.list` directory used for user-id → display
    name resolution.
  Channels are cached for `channels_cache_ttl_seconds`, users for
  `users_cache_ttl_seconds` (both default 900 s; `0` disables that cache). History,
  threads, search results and listings are always fetched live.
- Cache reads/writes are checked with `services.policy.check_read` /
  `services.policy.check_write`; a denial, unreadable/corrupt database or disk error is
  logged and ignored — the tools keep working without the cache.
- **Export files** are written only to the paths you pass, after
  `services.policy.check_write` allows both the Markdown and JSON paths.

## Data sources and disclosure

- **Host**: `https://slack.com/api/<method>` only (`conversations.list`,
  `conversations.history`, `conversations.replies`, `users.list`, `search.messages`,
  `chat.postMessage`), every request through `services.http.request` with the profile's
  network policy applied. No other hosts are contacted.
- **What leaves the machine**: the API method, query parameters (channel ids, time
  windows, cursors, search queries), message text for `slack_post`, and the Slack token
  in the `Authorization` header.
- **What is stored**: the two directory caches in `slack-cache.sqlite3` under
  `services.data_dir`; exports only where you name a path. No message bodies are cached.
- **Secrets**: `EVA_SLACK_BOT_TOKEN` and optional `EVA_SLACK_USER_TOKEN` in the
  profile's `.env` through Eva secrets.
- **No subprocesses, no telemetry, no background work, no self-updating.**
- **Honesty**: messages and search results are shown as Slack returns them (mrkdwn
  converted for exports); the plugin does not verify, summarise or reinterpret Slack
  content, and reviewing the source thread remains the user's responsibility.

## Testing

The test suite is 100% offline: documented-shape Slack fixtures (ok/error envelopes,
cursor pagination, `Retry-After`) are served by an in-memory fake HTTP service; no live
token or network is used. Run from the Eva checkout with the runtime interpreter:

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/*/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/slack-tools/tests -q
```

Validation:

```bash
eva plugins manifest /srv/eva-market/plugins/slack-tools
eva plugins validate /srv/eva-market/plugins/slack-tools --require-sdk
eva plugins manifest /srv/eva-market/plugins/slack-tools --check
eva plugins doctor /srv/eva-market/plugins/slack-tools
```

## Platform notes

Pure Python standard library (`sqlite3`, `urllib.parse`, `zoneinfo`, `json`, `re`); no
compiled dependencies, no platform-specific code. Works on NetBSD (primary), FreeBSD
including Akita Labs Adamantium, Linux, macOS and Windows. `platforms` is intentionally
omitted from `plugin.yaml` so the plugin is available on every OS.

## Limitations

- Slack's `search.messages` requires a user token; there is no bot-token alternative.
- Name resolution needs `channels:read`/`groups:read`; without them only ids work (and
  the channel directory falls back to public channels when `groups:read` is missing).
  User names fall back to ids (with a warning) when `users:read` is missing.
- `slack_channels` and `slack_users` return one Slack page per call; page through with
  `cursor`/`next_cursor`.
- Export thread expansion fetches at most 50 threads and stays within the message
  budget; `truncated`/`warnings` say when that cut the export short.
- Message attachments/blocks are not rendered; `text` and `markdown` cover the message
  body. Files/images are not downloaded.
- Unlisted Slack apps may have lower rate limits (Tier 1, smaller page sizes) — the
  plugin passes your `limit` through and reports Slack's rate limits honestly.
