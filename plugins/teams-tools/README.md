# Teams Tools (Eva plugin)

Microsoft Teams workspace tools for Eva — list teams and channels, read channel messages,
post messages/thread replies, and export a channel slice as Markdown + JSON for the
`minutes` plugin. Uses app-only Microsoft Graph credentials, the same Entra app
registration as the `teams-pipeline` plugin.

Wave 4 of the Eva meetings & comms studio — original MIT code by Akita Labs.

## Install

```bash
eva plugins install teams-tools
```

Set the Entra app credentials (declared env, stored in Eva secrets):

```bash
eva config set teams-tools.tenant_id --prompt      # MSGRAPH_TENANT_ID
eva config set teams-tools.client_id --prompt      # MSGRAPH_CLIENT_ID
eva config set teams-tools.client_secret --prompt  # MSGRAPH_CLIENT_SECRET
```

The app needs **application permissions** with admin consent:
- `Team.ReadBasic.All` — list teams
- `Channel.ReadBasic.All` — list channels
- `ChannelMessage.Read.All` — read channel messages
- `ChannelMessage.Send` — post to channels where your tenant allows application sending
  (many tenants refuse app-only posting; Graph's 403 is returned verbatim)

## Tools (`teams` toolset)

| Tool | What it does |
|---|---|
| `teams_list` | Teams the app can read: id, name, description |
| `teams_channels` | Channels of a team (id, name, description, type standard/private/shared) |
| `teams_messages` | Channel messages: id, created (UTC), sender, plain-text body, importance, web link; `top` (1-200) and optional `since_days` |
| `teams_send` | Post a plain-text channel message, or reply to a message's thread with `reply_to` |
| `teams_export` | Day-grouped Markdown (UTC) + JSON event list of a channel slice — feeds `minutes_build` |

Team and channel names resolve case-insensitively (or use ids directly).

## CLI

```bash
eva teams list
eva teams channels "Engineering"
```

## Disclosure

- **Network:** only `login.microsoftonline.com` (app-only token) and `graph.microsoft.com`
  via Eva's HostPolicy-checked HTTP service. The access token lives in process memory, is
  refreshed before expiry, and is never logged or returned.
- **Files:** none written (no cache).
- **No subprocesses, no telemetry, no background polling.**
- Message bodies are converted from HTML to plain text; attachments are not downloaded.

## Tests

Offline suite (fake Graph HTTP; no credentials needed):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/teams-tools/tests -q
```

## Platform notes

Pure Python stdlib (plus the Eva SDK). Works on NetBSD, FreeBSD, Linux and Adamantium.
