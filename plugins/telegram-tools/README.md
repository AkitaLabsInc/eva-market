# Telegram Tools (Eva plugin)

Telegram Bot API tools for Eva — chat/member lookup, sending, polls, admin actions, and an
update digest that can be exported to the `minutes` plugin. Complements Eva's native
Telegram platform adapter with workspace-management tools.

Wave 4 of the Eva meetings & comms studio — original MIT code by Akita Labs.

## Install

```bash
eva plugins install telegram-tools
```

Set the bot token (from @BotFather) — declared env, stored in Eva secrets:

```bash
eva config set telegram-tools.bot_token --prompt   # or put EVA_TELEGRAM_BOT_TOKEN in the profile .env
```

The bot must be a member of a chat to read it, and an **administrator** for manage actions.
Delete any webhook (`deleteWebhook`) before using `telegram_digest` — getUpdates only works
when no webhook is set. The bot must also have no other polling consumer (stop Eva's native
Telegram polling if the same bot token is used there, or use a dedicated bot).

## Tools (`telegram` toolset)

| Tool | What it does |
|---|---|
| `telegram_chat_info` | `getChat` + member count: id, type, title, username, description, invite link, permissions |
| `telegram_members` | Administrators (user id, username, name, status, custom title) + total member count |
| `telegram_send` | `sendMessage`; long text split under 4096 chars; optional `parse_mode` (`HTML`, `Markdown`, `MarkdownV2`), `reply_to`, `disable_notification` |
| `telegram_poll` | `sendPoll` (2–10 options, anonymous by default) |
| `telegram_manage` | `create_invite_link`, `pin`/`unpin`, `set_title`, `set_description`, `ban`/`unban` |
| `telegram_digest` | Drain `getUpdates` (offset-tracked, up to `digest_max_pages` pages of 100) into the local SQLite digest |
| `telegram_export` | Day-grouped Markdown (UTC) + JSON events from the digest, filterable by chat and last N days — feeds `minutes_build` |

Note: `telegram_manage` actions other than `create_invite_link` are currently limited —
`revoke_invite_link` needs the link argument and returns `unsupported`; the rest work as listed.

## CLI

```bash
eva telegram chat -1001234567890
eva telegram send -1001234567890 "Deploy done ✅"
```

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `digest_max_pages` | 5 | getUpdates pages (100 updates each) one `telegram_digest` call may drain |

State: `telegram-tools.sqlite3` under the plugin data directory (digest rows + update offset).

## Disclosure

- **Network:** only `https://api.telegram.org` via Eva's HostPolicy-checked HTTP service. The bot
  token travels in the Bot API URL path (a Telegram requirement); it is never logged, echoed or
  returned in results or errors.
- **Files:** one SQLite file under the plugin data directory.
- **No subprocesses, no telemetry, no background polling** — the digest only runs when called
  (or by a cron job you create). Nothing is deleted on Telegram.
- Respect Telegram's terms and your chats' privacy when exporting digests.

## Tests

Offline suite (fake Bot API HTTP; no token needed):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/telegram-tools/tests -q
```

## Platform notes

Pure Python stdlib (plus the Eva SDK). Works on NetBSD, FreeBSD, Linux and Adamantium.
