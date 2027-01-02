# Eva Market — first-party plugins

Plugins built and maintained by AkitaLabs for Eva. Everything here is a normal Eva plugin
directory (`plugin.yaml` + `__init__.py` + `README.md` + `tests/`), installable from the
[Eva Market catalog](https://github.com/AkitaLabsInc/eva/tree/main/plugin-catalog) by name.

**Project direction** · Shaun Ollivierre, CEO of Akita Labs Inc., leads Eva Market’s first-party plugin program. The [Memory Atlas](plugins/memory-atlas/README.md) guide shows how a plugin can connect local files with Eva’s decision history.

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
| [Tor](plugins/tor/README.md) | System Tor client status, configuration and service control from chat or shell: settings (SOCKS/control ports, exit country, bridges) rendered into a `tor --verify-config`-checked torrc `%include` fragment, rc.d/service/systemd start-stop, control-port bootstrap; tools `tor_status|start|stop|apply|bootstrap`. | `eva plugins install tor` |
| [Mullvad](plugins/mullvad/README.md) | Mullvad VPN via the official `mullvad` CLI, or a generated WireGuard config (token exchange, device registration, relay pick from the public relays list, wg-quick up/down) when the app isn't installed; tools `mullvad_status|servers|setup|up|down`. | `eva plugins install mullvad` |
| [Memory Atlas](plugins/memory-atlas/README.md) | Which meeting changed the launch date? Follow backlinks from the plan to the minutes, search scanned images and compare past decisions from Eva Echo. Explore the connections in a local 3D map. | `eva plugins install memory-atlas --enable` |
| [Obsidian](plugins/obsidian/README.md) | Obsidian vault skills for Eva: Obsidian Flavored Markdown, Bases, JSON Canvas, the Obsidian CLI, Obsidian Headless (Sync/Publish), Defuddle and Knap, bundled as one plugin (adapted from `obsidianmd/obsidian-skills`, MIT). | `eva plugins install obsidian` |
| [Weather Cards](plugins/weather-cards/README.md) | Local conditions and hourly forecasts rendered as responsive inline cards in a conversation (Open-Meteo, no API key, stdlib script + bundled skill). | `eva plugins install weather-cards` |
| [PDF Shrink](plugins/pdf-shrink/README.md) | `pdf_inspect` + `pdf_shrink`: fit a PDF under a file size limit entirely on your machine — measured quality ladder, never overwrites, honest when the limit is unreachable. Uses pkgsrc/ports pikepdf on NetBSD/FreeBSD. | `eva plugins install pdf-shrink` |
| [Calendar Agenda](plugins/calendar-agenda/README.md) | `calendar_agenda_list_today` + `calendar_agenda_set_state`: bring today's Google Calendar events into Eva's daily brief, with per-event done/interrupted/skipped state (Google OAuth). | `eva plugins install calendar-agenda` |
| [Git Review](plugins/git-review/README.md) | `git_review_select` + a Desktop pane: review the file changes from the last turn alongside your chat. | `eva plugins install git-review` |
| [RSS Reader](plugins/rss-reader/README.md) | `rss_reader` tool + Desktop reader pane: organize feeds, mute topics and save searches for later (optional Reddit OAuth). | `eva plugins install rss-reader` |
| [Offline Mail](plugins/offline-mail/README.md) | Search and read local mbox / Maildir archives (`mail_folders`, `mail_search`, `mail_read`) with read-policy gates, stdlib only (adapted from `nftpoetrist/hermes-offline-mail`, MIT). | `eva plugins install offline-mail` |
| [Calibre Library](plugins/calibre-library/README.md) | Search a Calibre `metadata.db`, inspect books and read EPUB/TXT text (`calibre_search`, `calibre_book`, `calibre_read`) (adapted from `nftpoetrist/hermes-calibre-library`, MIT). | `eva plugins install calibre-library` |
| [E-reader Highlights](plugins/ereader-highlights/README.md) | Kindle `My Clippings.txt` and KOReader highlight sidecars: list books, search and read highlights (`highlights_books`, `highlights_search`, `highlights_book`) (adapted from `nftpoetrist/hermes-ereader-highlights`, MIT). | `eva plugins install ereader-highlights` |
| [Cooklang Recipes](plugins/cooklang-recipes/README.md) | Parse `.cook`/`.menu` recipes with scaling, pantry and aisle helpers (adapted from `nftpoetrist/hermes-cooklang-recipes`, MIT). | `eva plugins install cooklang-recipes` |
| [Zotero](plugins/zotero/README.md) | Local SQLite FTS5 index of your Zotero library: search, read, annotations, tables, status, `eva zotero` CLI and a library skill (adapted from Gábor Erdősi's hermes-zotero, MIT). | `eva plugins install zotero` |
| [Citation Guard](plugins/citation-guard/README.md) | Verify DOIs/PMIDs/arXiv ids against Crossref/PubMed/arXiv, append a verification footer to replies and `/citecheck` a draft (adapted from ChienNguyen23/citation-guard, MIT). | `eva plugins install citation-guard` |
| [Pass Secrets](plugins/pass-secrets/README.md) | `pass` password-store secret source via Eva's provider seam plus `/secret` to store values from chat (adapted from `dyiapanis/pass-secrets`, MIT). | `eva plugins install pass-secrets` |
| [S3 Backup](plugins/s3/README.md) | Push/pull/list/remove backups on S3-compatible storage (`s3_push`, `s3_pull`, `s3_ls`, `s3_rm`), `eva s3` CLI and skill (adapted from `lagoon-labs/hermes-s3-plugin`, MIT). | `eva plugins install s3` |
| [MQTT](plugins/mqtt/README.md) | Stdlib MQTT 3.1.1/5.0 platform adapter: subscribe topics into Eva chats and publish replies with an allowlist (adapted from `JasonSwindle/hermes-mqtt`, MIT). | `eva plugins install mqtt` |
| [Holographic](plugins/holographic/README.md) | Local SQLite FTS5 memory provider with fact store/feedback tools and optional embeddings (adapted from `itpartypattaya/hermes-plugin-holographic`, MIT). | `eva plugins install holographic` |
| [Data Lens](plugins/data-lens/README.md) | Structural maps of CSV/TSV/JSON files and safe Decimal queries; intercepts `read_file` for huge tabular files via tool middleware (adapted from `itsolaph/data-lens`, MIT). | `eva plugins install data-lens` |
| [Tabella](plugins/tabella/README.md) | Create, convert and read documents — DOCX/XLSX/PPTX/ODF/CSV/EPUB/RTF plus PDF via pandoc/tesseract when installed: `doc_read`, `doc_convert`, `doc_create` (adapted from D. Yiapanis' tabella, MIT). | `eva plugins install tabella` |
| [Agenda](plugins/agenda/README.md) | Task and reminder list with due-item context injection and one-shot Eva cron reminders (adapted from `zzzubair/hermes-agenda`, MIT). | `eva plugins install agenda` |
| [MyFolks](plugins/myfolks/README.md) | Encrypted local contacts memory: AES-256-GCM vault, backups, vCard/CSV import, Google Contacts sync (OAuth), owner-gated messaging use (adapted from fresfrida/myfolks, MIT). | `eva plugins install myfolks` |
| [Markets](plugins/markets/README.md) | Unified market data: quotes, OHLCV history, symbol search and FX conversion. Keyless crypto (Coinbase/Kraken) and FX (Frankfurter/ECB/BoC); equities with your own Finnhub/Twelve Data/FMP/Alpha Vantage key; honest realtime/delayed/EOD labels. | `eva plugins install markets` |
| [Portfolio](plugins/portfolio/README.md) | Local-first investment ledger: multi-account holdings with FIFO/ACB lots, dividends, splits and transfers, valuations in your base currency, P&L, allocation, CSV import/export and snapshots. | `eva plugins install portfolio` |
| [Finance News](plugins/finance-news/README.md) | Breaking finance news stream from official feeds (Fed, SEC, BLS, BEA) with watchlists, dedupe, priority scoring, cron polling and delivery; tools `news_latest`, `news_search`, `news_watch`, `news_sources`, `news_symbol`, `news_poll` + CLI. | `eva plugins install finance-news` |
| [SEC EDGAR](plugins/sec-edgar/README.md) | Keyless official SEC access: company profiles, filings by form, full-text search (EFTS), XBRL financials/concepts, document text with paging, Form 4 insider trades and filing-change watches; 8 `edgar_*` tools + `eva edgar` CLI. | `eva plugins install sec-edgar` |
| [Macro Data](plugins/macro-data/README.md) | Keyless US Treasury yield curve with 10y-2y / 10y-3m spreads and inversion flags, FRED macro series with `EVA_FINANCE_FRED_API_KEY`, and a recession-watch dashboard (curve, Sahm-rule-style unemployment check, claims, payrolls, CPI/core PCE YoY); `eva macro` CLI. | `eva plugins install macro-data` |
| [DeFi Yields](plugins/defi-yields/README.md) | Keyless DeFiLlama research: yield pools with filters, protocol TVL and history, stablecoin pegs and flows, plus a SQLite watch list and deduped alert polling (`defi_yields`, `defi_protocols`, `defi_stablecoins`, `defi_watch`, `defi_poll` + `eva defi` CLI). | `eva plugins install defi-yields` |
| [Options Lab](plugins/options-lab/README.md) | Option chains and a local Black-Scholes engine: `options_chain`, `options_summary` (put/call, max pain, ATM IV, IV rank), `options_greeks`, `options_screener` (covered calls / cash-secured puts) and `options_unusual`; keyless CBOE delayed chains + Deribit crypto options, optional marketdata.app key, `eva options` CLI. | `eva plugins install options-lab` |
| [Market Calendar](plugins/market-calendar/README.md) | Combined financial calendar: FOMC meetings, FRED release dates, Nasdaq earnings and dividends, a merged day-grouped agenda, and one-shot cron reminders; 6 `calendar_*` tools + `eva mkt-calendar` CLI. | `eva plugins install market-calendar` |
| [Strategy Lab](plugins/strategy-lab/README.md) | YAML-rule strategy backtester: templates (buy & hold, MA cross/trend, RSI mean reversion, dual momentum), strict no-look-ahead execution, full metrics, walk-forward optimisation, saved strategies; keyless crypto or BYO-key equities or CSV; 6 `strategy_*` tools + `eva strategy` CLI. | `eva plugins install strategy-lab` |
| [Market Alerts](plugins/market-alerts/README.md) | Watchlists and a rule engine: 11 rule types (price, day %, RSI, SMA cross, volume spike, 52w high/low, crypto spread) with per-rule cooldown and quiet hours, deduped triggered/resolved alerts, cron-friendly checks and alert history; 4 `alerts_*` tools + `eva alerts` CLI. | `eva plugins install market-alerts` |
| [Minutes](plugins/minutes/README.md) | Meeting/event minutes studio: transcript/chat/notes → structured minutes, Mermaid/offline-HTML mindmaps, Markdown/HTML/PDF export, SMTP email and translation; 5 `minutes_*` tools + `eva minutes` CLI. | `eva plugins install minutes` |
| [IRC](plugins/irc/README.md) | Working IRC platform adapter (any ircd: ngircd, ircd-hybrid, unrealircd; TLS + SASL): allowlisted chats, channels, SQLite history, `irc_status`/`irc_channels`/`irc_send`/`irc_history`/`irc_join`/`irc_part` + `eva irc` CLI. | `eva plugins install irc` |
| [Zoom](plugins/zoom/README.md) | Zoom meetings manager + cloud recordings: list/create/update/delete meetings, recordings and VTT transcripts (→ minutes), participant reports; S2S OAuth (`EVA_ZOOM_*`), `eva zoom` CLI. | `eva plugins install zoom` |
| [Slack Tools](plugins/slack-tools/README.md) | Slack workspace app: channels, users, history, threads, search, post, and channel export (Markdown+JSON for minutes); bot token (`EVA_SLACK_BOT_TOKEN`) + optional user token, `eva slack` CLI. | `eva plugins install slack-tools` |
| [Teams Tools](plugins/teams-tools/README.md) | Microsoft Teams workspace app: teams, channels, messages (plain-text bodies), send / thread reply, and day-grouped export for minutes; app-only Graph (`MSGRAPH_*`), `eva teams` CLI. | `eva plugins install teams-tools` |
| [Telegram Tools](plugins/telegram-tools/README.md) | Telegram Bot API app: chat info, members, send (4096-char splitting), polls, admin actions (invite links/pin/title/ban), getUpdates digest → SQLite and Markdown export for minutes; `EVA_TELEGRAM_BOT_TOKEN`, `eva telegram` CLI. | `eva plugins install telegram-tools` |
| [WhatsApp Tools](plugins/whatsapp-tools/README.md) | WhatsApp chat-export processor: parses Android/iOS "Export chat" text (media, deleted, edited, multiline), stats, and day-grouped Markdown+JSON for minutes; `eva whatsapp` CLI. | `eva plugins install whatsapp-tools` |
| [Comms Digest](plugins/comms-digest/README.md) | Cross-service briefing: merges Slack/Teams/Telegram/WhatsApp/minutes/IRC exports into one UTC-day timeline with counts, highlights and carry-over actions; Markdown/HTML/text output; `eva digest` CLI. | `eva plugins install comms-digest` |
| [Home Security](plugins/home-security/README.md) | Home alarm & safety control plane: sensors, arm/disarm with delays, life-safety zones, rules, sirens/lights/locks via drivers, escalation plan + human-confirmed authority dial, incidents + reports, hashed user codes; `eva homesec` CLI. | `eva plugins install home-security` |
| [Office Security](plugins/office-security/README.md) | Office access control: badge swipe decisions (schedules, clearance, anti-passback), door forced/held alarms, presence, visitors, muster, lockdown modes, closing checklist, chain-of-custody incident reports; `eva officesec` CLI. | `eva plugins install office-security` |
| [Swarm Ops](plugins/swarm-ops/README.md) | Swarm/task-graph orchestration: blueprints with roles + DAG tasks, leases, acceptance checks (+ optional LLM verdict), blackboard, budget-capped autopilot via Eva cron, report + HTML dashboard, factory; `eva swarm` CLI. | `eva plugins install swarm-ops` |
| [Weather Alerts](plugins/weather-alerts/README.md) | Official keyless severe-weather alerts: US NWS and Canadian ECCC feeds as three tools (`alerts_active`, `alert_detail`, `alerts_for_point`) for a US state/province code, alert id or latitude/longitude; derived ECCC severity labelled honestly, no cache or storage. | `eva plugins install weather-alerts` |
| [Tailscale](plugins/tailscale/README.md) | Tailnet control through the official `tailscale` CLI: status, devices, ping, serve handlers, connect/disconnect, exit node, file send; 8 tools (toolset `tailscale`) + `eva tailscale` CLI. | `eva plugins install tailscale` |
| [UniFi Network](plugins/unifi-network/README.md) | Read-only UniFi Network console insight via the local Integration API (`X-API-KEY`): sites, devices, clients, networks, client lookup; 5 tools (toolset `unifi`) + `eva unifi` CLI. | `eva plugins install unifi-network` |
| [Printers](plugins/printers/README.md) | 3D printer control over the network: OctoPrint REST (OctoPi and OctoEverywhere shared URLs) and Moonraker/Klipper; status, files, start/pause/resume/cancel, preheat, gcode; 9 tools (toolset `printers`) + `eva printers` CLI. | `eva plugins install printers` |
| [Flightradar](plugins/flightradar/README.md) | Live aircraft from free community ADS-B feeds (adsb.lol, OpenSky): near, box, lookup, military, airport; 5 tools (toolset `flights`) + `eva flightradar` CLI. Not FlightRadar24, not for operational use. | `eva plugins install flightradar` |
| [Border Waits](plugins/border-waits/README.md) | US CBP and CBSA keyless feeds: crossings, wait times (into US / into Canada; passenger, commercial, pedestrian) and summary; 3 tools (toolset `border`) + `eva border-waits` CLI. | `eva plugins install border-waits` |
| [Seaway Bridges](plugins/seaway-bridges/README.md) | St. Lawrence Seaway lift-bridge status scraped from the official SLSMC pages (St Catharines/Thorold, Port Colborne, Salaberry/Beauharnois/Suroît, Montreal South Shore, Kahnawake): status, closures, lookup; 3 tools (toolset `bridges`) + `eva seaway-bridges` CLI. | `eva plugins install seaway-bridges` |
| [Highway Cameras](plugins/highway-cameras/README.md) | Ontario 511 highway cameras: search, near (place or lat/lon), info, snapshot JPEG download; 4 tools (toolset `cameras`) + `eva highway-cameras` CLI; Ontario 511 attribution. | `eva plugins install highway-cameras` |
| [Eva Sentinel](plugins/sentinel/README.md) | Review local events, group incidents and queue notifications for a separate delivery service. | `eva plugins install eva-sentinel` |
| [Sentinel Bridge](plugins/sentinel-bridge/README.md) | Preview and forward filtered events to Eva Sentinel with delivery receipts. | `eva plugins install sentinel-bridge` |
| [Camera Gateway](plugins/camera-gateway/README.md) | Try simulated frames or capture a still from a configured camera. | `eva plugins install camera-gateway` |
| [Object Recognizer](plugins/object-recognizer/README.md) | Review labeled detections from fixtures or a configured detector. | `eva plugins install object-recognizer` |
| [Object Tracker](plugins/tracker/README.md) | Follow a detected object across frames and measure dwell time. | `eva plugins install tracker` |
| [Face Recognizer](plugins/face-recognizer/README.md) | Compare supplied vectors with a local, consent-based enrollment list. | `eva plugins install face-recognizer` |
| [Plate Reader](plugins/plate-reader/README.md) | Record plate text or read an image using local Tesseract. | `eva plugins install plate-reader` |
| [Meshtastic Radio](plugins/meshtastic/README.md) | Try a simulated mesh conversation before connecting a radio. | `eva plugins install meshtastic` |
| [Reticulum](plugins/reticulum/README.md) | Try a local messaging simulation or configure Reticulum and LXMF. | `eva plugins install reticulum` |
| [MAVLink](plugins/mavlink/README.md) | Explore vehicle telemetry using the built-in simulator. | `eva plugins install mavlink` |
| [Traffic](plugins/traffic/README.md) | Ontario 511 traffic: incidents and closures, roadwork and construction projects, road conditions, alerts; 4 tools (toolset `traffic`) + `eva traffic` CLI; keyless public feeds with optional `ONTARIO_511_API_KEY`. | `eva plugins install traffic` |
| [Plow Tracker](plugins/plow-tracker/README.md) | Town of Niagara-on-the-Lake snow plow tracker (Telus FOCUS): plow positions, street/sidewalk service records with derived state categories, portal summary; 3 tools (toolset `plows`); keyless. | `eva plugins install plow-tracker` |
| [Package Tracker](plugins/package-tracker/README.md) | Parcel tracking across Canada Post, USPS, UPS, FedEx, DHL and Dragonfly (Intelcom) with per-carrier credentials or an optional aggregator key; 3 tools (toolset `parcels`: `track_parcel`, `track_list`, `carrier_list`) + `eva package-tracker` CLI. | `eva plugins install package-tracker` |
| [Transit](plugins/transit/README.md) | Transit for Eva: world-wide GTFS feed discovery from the Mobility Database, Transitland nearby stops and departures, keyless TTC GTFS-RT textproto (vehicles, subway/bus trips, alerts), plus GO, STM and TransLink realtime; 6 tools (toolset `transit`) + `eva transit` CLI. | `eva plugins install transit` |
| [USB Phones](plugins/usb-phones/README.md) | Cell phones over USB: Android ADB and iOS libimobiledevice discovery/info/files, confirm-gated pulls to the plugin data dir, Android screenshots; fixed argv templates only, never arbitrary shell; graceful missing-tool errors. | `eva plugins install usb-phones` |
| [Webcams](plugins/webcams/README.md) | USB/UVC webcams (incl. Logitech): discovery, info, single-frame snapshots and short clips via ffmpeg backends (v4l2/avfoundation/dshow); capture only on explicit calls, frames feed the camera pipeline as files. | `eva plugins install webcams` |
| [Removable Media](plugins/removable-media/README.md) | USB sticks and SD cards: disk/mount enumeration, confirm-gated read-only-first mount/unmount with a system-disk denylist, inventory and ffprobe/SHA-256 analysis for instructed ingest; never auto-formats or fscks. | `eva plugins install removable-media` |
| [CUPS Printers](plugins/cups-printers/README.md) | Paper printers via CUPS: queue status/list/info/jobs, confirm-gated print/cancel/enable/disable/set-default over `lpstat`/`lp` argv tools; distinct from the 3D-printer `printers` plugin. | `eva plugins install cups-printers` |
| [Robotics](plugins/robotics/README.md) | General robot registry and safety-gated control: sim/ROS 2/serial backends, confirm-gated motion with per-robot speed caps, latched e-stop (no confirmation needed), dry-run by default; MAVLink robots delegated to the `mavlink` tools. | `eva plugins install robotics` |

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

## Platform focus

Eva supports NetBSD (EvaOS), FreeBSD, and Linux equally. NetBSD/EvaOS offers our
tightest integration for autonomy, so NetBSD-first or NetBSD-compatible plugins
are especially valuable. Eva's focus differs from Hermes: deep host integration,
stability, and speed come first. Hermes-compatible plugins remain welcome when
they meet those priorities.

## Scope

First-party (AkitaLabs-owned) plugins live here. Community and third-party plugins keep their own
repositories and get their own catalog entries — see the catalog admission rules. To propose a
community mod, open the [Submit a Mod](https://github.com/AkitaLabsInc/eva-market/issues/new?template=submit-mod.yml)
issue form.

## License

MIT, unless a plugin's own `plugin.yaml` / `LICENSE` says otherwise.
