# Eva Market — first-party plugins

Plugins built and maintained by AkitaLabs for Eva. Everything here is a normal Eva plugin
directory (`plugin.yaml` + `__init__.py` + `README.md` + `tests/`), installable from the
[Eva Market catalog](https://github.com/AkitaLabsInc/eva/tree/main/plugin-catalog) by name.

Every plugin is developed and tested on **NetBSD** first and must also work on **FreeBSD**,
**Linux** and **Adamantium** — Akita Labs' FreeBSD-based OS (FreeBSD ABI; `adam` CLI; signed
app catalog with the general FreeBSD `pkg` repositories off by default). Plugins detect
Adamantium and point install hints at `sudo adam apps install <app>` instead of `pkg`.

| Plugin | What it does | Install |
|---|---|---|
| [Soul Courier](plugins/soul-courier/README.md) | Export Eva's sealed soul archive (`eva-<host>-<date>-soul.tar.gz`) and courier it to other devices over rsync, scp, Taildrop, rclone or a local folder; pull the newest archive back for `eva setup --import`. | `eva plugins install soul-courier` |
| [Spotify](plugins/spotify/README.md) | Seven tools over the Spotify Web API (playback, devices, queue, search, playlists, albums, library), `eva spotify login|status|logout` over Eva's OAuth client, and a `/spotify play|pause|skip|np|queue` slash command. | `eva plugins install spotify` |
| [Google Meet](plugins/google-meet/README.md) | Join a `meet.google.com` call in headless Chromium, scrape live captions into a transcript, optionally speak in the call (OpenAI Realtime + virtual audio), remote node hosts, `eva meet` CLI. | `eva plugins install google-meet` |
| [Home Assistant](plugins/homeassistant/README.md) | Gateway platform (WebSocket event subscription → agent; replies as HA notifications) plus the `ha_*` tools over the REST API. | `eva plugins install homeassistant` |
| [Teams Meeting Pipeline](plugins/teams-pipeline/README.md) | Microsoft Teams meetings via Graph: transcript (or recording transcription), model summary, delivery to Teams / Notion / Linear, durable job store and `eva teams-pipeline` CLI. | `eva plugins install teams-pipeline` |
| [Google Gemini](plugins/google/README.md) | Model provider `gemini`: native Gemini client (Interactions API / generateContent) with `GOOGLE_API_KEY` or `GEMINI_API_KEY`. | `eva plugins install google` |
| [GitHub Copilot](plugins/github-copilot/README.md) | Model providers `copilot` (Copilot API with a GitHub token) and `copilot-acp` (your installed Copilot CLI over ACP). | `eva plugins install github-copilot` |
| [MCP Serve](plugins/mcp-serve/README.md) | `eva mcp-serve`: run Eva as a stdio MCP server exposing the profile's conversations, messages and event polling to any MCP client (stdlib JSON-RPC, no dependencies). | `eva plugins install mcp-serve` |
| [Agent Importers](plugins/agent-importers/README.md) | `eva import-agent`: import OpenClaw, Claude Code, Codex, Cursor, Antigravity, Grok Bot and OpenBot setups into Eva (instructions, memories, skills, MCP servers, hooks, cron); `eva claw migrate|cleanup` kept. | `eva plugins install agent-importers` |
| [CalDAV Connector](plugins/caldav/README.md) | Calendars (VEVENT), tasks (VTODO) and CardDAV address books behind one connector — each module (calendar / tasks / contacts) switchable, DNS SRV auto-discovery, stdlib-only client for NetBSD/Linux/FreeBSD, `eva caldav` CLI, seven tools, local snapshot sync. | `eva plugins install caldav` |
| [Jailbox](plugins/jailbox/README.md) | Throwaway FreeBSD jail sandboxes cloned from ZFS template snapshots: `eva jailbox init`, `eva jailbox run "cmd"`, optional nullfs mounts, VNET isolation by default; tools `jailbox_run|templates|status|gc`. | `eva plugins install jailbox` |
| [Jail Warden](plugins/jail-warden/README.md) | List, inspect, start, stop, restart and exec into FreeBSD jails from jls + jail.conf; tools `jail_list|status|start|stop|restart|exec`; optional snapshot before stop. | `eva plugins install jail-warden` |
| [Jail Time Machine](plugins/jail-rewind/README.md) | ZFS snapshot timeline, one-command rollback (stops/restarts the jail) and pruning for FreeBSD jails; tools `jail_snapshots|snapshot|restore`. | `eva plugins install jail-rewind` |
| [Obsidian](plugins/obsidian/README.md) | Obsidian vault skills for Eva: Obsidian Flavored Markdown, Bases, JSON Canvas, the Obsidian CLI, Obsidian Headless (Sync/Publish), Defuddle and Knap, bundled as one plugin (adapted from `obsidianmd/obsidian-skills`, MIT). | `eva plugins install obsidian` |
| [Weather Cards](plugins/weather-cards/README.md) | Local conditions and hourly forecasts rendered as responsive inline cards in a conversation (Open-Meteo, no API key, stdlib script + bundled skill). | `eva plugins install weather-cards` |
| [PDF Shrink](plugins/pdf-shrink/README.md) | `pdf_inspect` + `pdf_shrink`: fit a PDF under a file size limit entirely on your machine — measured quality ladder, never overwrites, honest when the limit is unreachable. Uses pkgsrc/ports pikepdf on NetBSD/FreeBSD. | `eva plugins install pdf-shrink` |
| [Calendar Agenda](plugins/calendar-agenda/README.md) | `calendar_agenda_list_today` + `calendar_agenda_set_state`: bring today's Google Calendar events into Eva's daily brief, with per-event done/interrupted/skipped state (Google OAuth). | `eva plugins install calendar-agenda` |
| [Git Review](plugins/git-review/README.md) | `git_review_select` + a Desktop pane: review the file changes from the last turn alongside your chat. | `eva plugins install git-review` |
| [RSS Reader](plugins/rss-reader/README.md) | `rss_reader` tool + Desktop reader pane: organize feeds, mute topics and save searches for later (optional Reddit OAuth). | `eva plugins install rss-reader` |

## Layout

```
plugins/
  <name>/            one complete Eva plugin (plugin.yaml, __init__.py, README.md, tests/)
scripts/validate_all.sh   run the catalog's validation gate over every plugin here
.github/workflows/validate.yml   the same check on push / pull request
```

## Validate a plugin

The gate is the one catalog CI runs:

```bash
eva plugins validate plugins/<name> --require-sdk
eva plugins validate plugins/<name> --catalog-entry path/to/plugin-catalog/<name>.yaml --require-sdk
scripts/validate_all.sh          # every plugin directory
```

## Publish a change / a new plugin

1. Edit or add the plugin directory, run `scripts/validate_all.sh`.
2. Commit here.
3. In `AkitaLabsInc/eva` add (or update) `plugin-catalog/<name>.yaml`:

   ```yaml
   repo: https://github.com/AkitaLabsInc/eva-market
   subdir: plugins/<name>
   sha: <40-char commit sha in this repo>
   ```

   and open the catalog PR. The entry pins the exact commit — bump `sha` in the same PR as every
   plugin change, exactly like any other catalog entry.

## Scope

First-party (AkitaLabs-owned) plugins live here. Community and third-party plugins keep their own
repositories and get their own catalog entries — see the catalog admission rules.

## License

MIT, unless a plugin's own `plugin.yaml` / `LICENSE` says otherwise.
