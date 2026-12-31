# RSS Reader for Eva

First-party [Eva](https://github.com/AkitaLabsInc/eva) plugin for RSS, Atom and Reddit
communities: a three-column Desktop reader (folders, mute rules, saved searches,
reader-mode capture, summaries, AI grading, OPML export, optional headline ticker), plus
the `rss_reader` tool, the `/rss` slash command and a `daily-digest` automation blueprint.

Converted from the community plugin
[`apoapostolov/hermes-agent-awesome-plugins` `public/rss-reader`](https://github.com/apoapostolov/hermes-agent-awesome-plugins/tree/main/public/rss-reader)
(MIT, © Apostol Apostolov; itself a fork of Adolanium's `hermes-rss`) to Eva's Python
plugin SDK. The Desktop UI is the same reader, rebranded for Eva.

## Install

```bash
eva plugins install rss-reader --enable
```

Installed per profile: use `eva -p <profile> plugins install rss-reader --enable` for another
profile. The plugin has no third-party Python dependencies (stdlib plus the FastAPI/Pydantic
Eva already ships). NetBSD, FreeBSD and Linux are supported.

Enable **RSS Reader** under **Capabilities → Plugins**, add a feed URL, and press **Refresh**.
The reader is a Desktop page (`/rss`); the Python half serves the dashboard API and chat
commands.

## What you can do

- Subscribe to RSS 2.0 and Atom feeds, Reddit `r/...` communities, YouTube channels and
  playlists, and Substack pages. Starter pills fill common sources.
- Organize feeds in folders (including nested folders) and move them between folders.
- Work from unread, saved, feed, folder, mute and search views without losing the open
  article. Saved stories survive feed removal.
- Capture full articles into reader mode (images and tables kept when useful). Small
  images (largest dimension 480 px or less) stay capped beside text.
- Play YouTube posts from a 16:9 poster through the Desktop Browser pane; chapter
  timestamps open the video at that mark. Playlist feeds list oldest first.
- Set a User-Agent and optional YouTube cookies under Settings → Advanced. Cookie *file
  paths* are rejected; paste header text or Netscape cookie-export text.
- Ask Eva for summaries, discussions, evidence checks and digests only when you choose.
  AI actions receive only the selected or bounded article context.
- Optionally register the `rss_reader` tool so the agent can read, find, tag, filter and
  manage subscriptions. The toggle lives in RSS Reader settings (Settings → Register Eva
  Tools) and is stored in `tools-enabled.json` in the plugin data directory.
- Optionally show an animated headline ticker with grade colors and tag pills.
- Run a scheduled digest as an Automation Blueprint:
  `/blueprint rss-reader:daily-digest` picks the days, time, article scope and destination.
- Post a digest into the current chat with `/rss digest-post [unread|saved|all]`.

In Unread view, a selected story is marked read after one second but stays visible until
focus moves. Other views mark immediately.

## Chat commands

```text
/rss refresh [5m|10m|15m|30m|60m|120m|180m]
/rss mute <keyword or phrase>
/rss mute tag <tag key>
/rss unmute <keyword or tag>
/rss tag <tag key> <article>
/rss untag <article>
/rss refine [starred|XXd]
/rss add <url or website>[, name] [to <folder>]
/rss remove <feed>
/rss find <text>
/rss mark-read {all|feed <name>|folder <name>}
/rss digest {unread [XXd]|saved}
/rss digest-post [unread|saved|all]
/rss health
```

`/rss` commands drive the open Desktop reader: the Python half emits
`plugin.rss-reader.command`, the Desktop half executes it against the local library and
returns results through the dashboard API. `rss_reader` exposes the same library actions to
the model (`list_feeds`, `list_articles`, `find`, `get_article`, `capture_article`,
`add_feed`, `remove_feed`, `move_feed`, `list_folders`, `add_folder`, `refresh`, `health`,
`tag_article`, `untag_article`, `reclassify`, `list_filters`, `add_filter`, `remove_filter`,
`mark_read`, `star`).

## Reddit feeds

Reddit's public RSS feed retired in 2026. RSS Reader reads subreddits through its own
OAuth client until Reddit Data API access ends (the bridge is scheduled for retirement
before March 2027).

1. Create a Reddit app (script type) and save its client ID and secret in the profile's
   `.env`:

   ```bash
   RSS_READER_REDDIT_CLIENT_ID=...
   RSS_READER_REDDIT_CLIENT_SECRET=...
   ```

   They are declared in `plugin.yaml` as optional env vars. The sign-in listens on a
   loopback callback (`http://127.0.0.1:<port>/callback`) and prints the exact URL it is
   waiting on; register that URL as the Reddit app's redirect URI (the manifest keeps the
   community plugin's `oauth:` block without a pinned port).

2. Sign in:

   ```bash
   eva auth add rss-reader:reddit
   ```

   Eva stores and refreshes the grant in the profile's `auth.json`; the plugin never sees
   a token. Check **Settings → Services** in the reader for the connection badge and a
   connection test. `eva auth status rss-reader:reddit` and
   `eva auth logout rss-reader:reddit` manage the grant.

The `oauth:` block in `plugin.yaml` declares `oauth.reddit.com` as the only host the bearer
is sent to. Reads are paced, cached for 90 seconds (bounded to 32 subreddits) and mapped to
safe user-facing messages.

## Plugin disclosure

- **Network:** public RSS/Atom/HTML feeds and articles over `http`/`https` through stdlib
  `urllib` (2 MB decoded limit, gzip-layer and compression-bomb bounds, standard ports
  only, no URL credentials, private/local hosts and non-public IPv4 addresses blocked).
  Feed discovery calls `https://feedsearch.dev/api/v1/search`. Reddit reads call
  `https://oauth.reddit.com` through Eva's OAuth service with the stored grant. No
  paywall-bypass or archive mirrors are used.
- **Files:** `services.data_dir` holds `tools-enabled.json`, `results/*.json` (command
  results until read), `saved.json` and `preference-report.md` (only when you export them
  from Settings). The reader keeps feeds, articles, mute rules, saved searches, folders,
  settings and the reader cache in Desktop storage (IndexedDB `hermes-rss-library` and
  plugin `ctx.storage`), not on the Python side. The AI grading setting names a profile
  skill (default `rss-reader-plugin`) read and created/updated at
  `<profile>/skills/<name>/SKILL.md`; the reader reads it and can create a scaffold, and an
  Eva session you start from the reader may edit it. Pre-SDK files under
  `<profile>/rss-reader/` are copied once into the plugin data directory when present.
- **Processes:** no subprocesses and no shell execution.
- **Secrets:** `RSS_READER_REDDIT_CLIENT_ID`, `RSS_READER_REDDIT_CLIENT_SECRET` (declared
  optional env vars, stored in the profile's `.env`), and the Reddit OAuth grant stored and
  refreshed by Eva. Optional `RSS_READER_FAKEIP_COMPAT=1` relaxes the public-IPv4 check
  only for hosts that resolve exclusively to `198.18.0.0/15` fake-IP addresses.
- **Events:** emits `plugin.rss-reader.command` and `plugin.rss-reader.preview` through
  `services.events`.

## Changes from the community plugin

- Uses the Eva Python plugin SDK (`plugin = Plugin()`, `@plugin.tool`, `@plugin.command`,
  `plugin.blueprint`) instead of legacy `register(ctx)`.
- Event broadcasts use `ctx.services.events.emit`; dashboard routes are a FastAPI
  `dashboard_backend` router that receives `Services` from the SDK and imports no Eva
  internal module. They stay under `/api/plugins/rss-reader/` because that is the namespace
  Desktop's `ctx.rest` reaches (the SDK's `@plugin.http_route` mounts on the gateway API
  server at `/plugins/<id>`, not on the Desktop dashboard).
- Reddit reads use `services.oauth.request("reddit", ...)`; the manifest's `oauth:` block
  is unchanged.
- Python-side state moves from `<profile>/rss-reader/` to `services.data_dir`.
- **Dropped:** the community plugin's Telegram/Discord adapter hooks (inline Save / Open /
  Mute buttons on posted digests and callback handling) and the blueprint's interactive
  posting path. The public SDK has no seam for attaching handlers to a core platform
  adapter (`Platform`/`PlatformAdapter` adds a new transport, not an extension of Telegram
  or Discord) and no API to send an inline keyboard from a slash command. `/rss digest-post`
  now posts the rendered plain-text digest into the current chat through `session.post`
  (or returns it as the command reply); the `rss-reader:daily-digest` blueprint remains.
- The Desktop reader's browser pane uses the SDK `SandboxedFrame`; no Electron `<webview>`
  and no app layout-store reads.

## Requirements and limits

- Requires Eva with Python plugin SDK support, `requires_hermes: ">=1.1.0"`.
- Desktop reader plus the local Python API for feed, article, grading and preference work.
- Feed and article downloads are bounded; public HTTP(S) only; no embedded credentials;
  private hosts blocked. A feed entry may be excerpt-only; full capture depends on the
  original page.
- Reddit reads need the sign-in above and retire before March 2027.

## Development

Offline tests use the SDK `TestHost`/`FakeServices`, fake HTTP/opener objects and a fake
OAuth responder — no network, no subprocesses. Run from an Eva checkout so `hermes_sdk`
imports:

```bash
uv run --with pytest --no-project python -m pytest plugins/rss-reader/tests -q
eva plugins manifest plugins/rss-reader --check
eva plugins validate plugins/rss-reader --require-sdk
eva plugins doctor plugins/rss-reader
node --check plugins/rss-reader/desktop/plugin.js
```

## License

MIT. Copyright © 2026 Apostol Apostolov and Adolanium (original `hermes-rss`); see
[LICENSE](LICENSE). Adapted for Eva from
`apoapostolov/hermes-agent-awesome-plugins` `public/rss-reader` (MIT).
