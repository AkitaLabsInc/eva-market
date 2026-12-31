# Google Meet for Eva

Let Eva join a Google Meet call, transcribe it, optionally speak in it, and do the follow-up work
afterwards. Transcribe-only is the default; `mode='realtime'` adds speech out through OpenAI
Realtime; a remote node host can run the bot on another machine than the gateway.

Formerly bundled with Eva core as `google_meet`; this is the first-party Eva SDK port. Tool names
(`meet_join`, `meet_status`, `meet_transcript`, `meet_leave`, `meet_say`), the `google_meet`
toolset, the `HERMES_MEET_*` environment names and `eva meet ...` stay the same.

## Install

```bash
eva plugins install google-meet
eva meet install                                      # browser + Python deps (transcribe-only)
eva meet setup                                        # preflight
eva meet auth                                         # optional Google sign-in
eva meet join https://meet.google.com/abc-defg-hij    # join
```

- **Linux / macOS / Windows** — `eva meet install` checks the Python dependencies, then downloads
  Chromium with `python -m playwright install chromium`.
- **NetBSD / FreeBSD** — Playwright publishes no wheels there, so the plugin drives the system
  Chromium through **Selenium + ChromeDriver** instead. `eva meet install` checks `selenium` and
  `websockets`, then installs `chromium` (and `chromedriver` on FreeBSD) with `pkgin` / `pkg` after
  a prompt (`--yes` skips it). You can also install them yourself: `pkgin install chromium` (pkgsrc
  ships `chromedriver` with the browser) or `pkg install chromium chromedriver`.

`eva meet install --realtime` also asks before running `apt-get install pulseaudio-utils` (Linux),
`brew install blackhole-2ch ffmpeg` (macOS), or `pkgin install pulseaudio` / `pkg install pulseaudio`
(NetBSD/FreeBSD); `--yes` skips the prompt. It never changes your macOS default audio input — open
System Settings → Sound → Input and pick **BlackHole 2ch** yourself.

## Platforms

| Platform | Browser driver | Install | Realtime audio |
|---|---|---|---|
| Linux | Playwright (downloaded Chromium) | `eva meet install` → `python -m playwright install chromium` | PulseAudio (`pulseaudio-utils`) |
| macOS | Playwright (downloaded Chromium) | `eva meet install` | BlackHole 2ch + ffmpeg |
| Windows | Playwright (downloaded Chromium) | `eva meet install` | not supported (transcribe mode works) |
| NetBSD | Selenium + system Chromium/ChromeDriver | `pkgin install chromium` (ships `chromedriver`), then `eva meet install` | PulseAudio (`pkgin install pulseaudio`), untested on a live call |
| FreeBSD | Selenium + system Chromium/ChromeDriver | `pkg install chromium chromedriver`, then `eva meet install` | PulseAudio (`pkg install pulseaudio`), untested on a live call |
| Adamantium | Selenium + system Chromium/ChromeDriver (FreeBSD ABI) | `sudo adam apps install chromium` (app catalog; its package names match FreeBSD 15.x ports, so `chromium`/`chromedriver` and `pulseaudio` are the same names — enable the FreeBSD package repositories and `pkg install chromium chromedriver` also works), then `eva meet install` | PulseAudio (`sudo adam apps install pulseaudio`), untested on a live call |

The backend is chosen automatically: Playwright on Linux/macOS/Windows when it is importable,
otherwise Selenium with the system Chromium and ChromeDriver (NetBSD/FreeBSD). `EVA_MEET_BROWSER_BACKEND`
(`playwright` or `selenium`) forces a backend; `EVA_MEET_CHROME` and `EVA_MEET_CHROMEDRIVER` override
the binary paths. On NetBSD/FreeBSD the bot needs the `selenium` package (declared in `pyproject.toml`
for `netbsd*`/`freebsd*`), a Chromium binary (`/usr/pkg/bin/chromium`, `/usr/local/bin/chromium`,
`$EVA_MEET_CHROME` or PATH) and a matching `chromedriver` (`/usr/pkg/bin/chromedriver`,
`/usr/local/bin/chromedriver`, `$EVA_MEET_CHROMEDRIVER` or PATH). The Selenium backend runs headless
Chromium with `--no-sandbox` when started as root, passes the same fake media-stream flags as the
Playwright path, and implements the small locator surface the bot uses (`get_by_role` with accessible
names and implicit roles, `get_by_text`, CSS/XPath `locator`, click/fill/press/hover,
`evaluate`, keyboard, mouse) in page JavaScript.

## Commands

| Command | What it does |
|---|---|
| `eva meet setup` | Preflight: platform, browser backend (Playwright or Selenium), Chromium, saved Google auth |
| `eva meet install [--realtime] [--yes]` | Install the browser prerequisites (Playwright Chromium, or pkgin/pkg chromium + chromedriver on NetBSD/FreeBSD) and optional audio tools |
| `eva meet auth` | Open a plain Chrome/Chromium window, sign in to Google, save the session (0600) |
| `eva meet join <url> [--guest-name N] [--duration 30m] [--headed] [--mode transcribe\|realtime] [--node NAME]` | Join a Meet URL |
| `eva meet status` | Print the active meeting's state JSON |
| `eva meet transcript [--last N]` | Print the scraped transcript |
| `eva meet say <text> [--node NAME]` | Speak text in a realtime meeting |
| `eva meet stop` | Leave the current meeting |
| `eva meet node run\|list\|approve\|remove\|status\|ping ...` | Remote node host management |

The five tools (`meet_join`, `meet_status`, `meet_transcript`, `meet_leave`, `meet_say`) give the
agent the same functions. They are offered only where the local prerequisites exist (a supported
platform with a usable browser backend: Playwright on Linux/macOS/Windows, or selenium + Chromium +
ChromeDriver on NetBSD/FreeBSD); a call with `node=` still works on a machine without them.

## Realtime mode

Linux (most automated):

```bash
eva meet install --realtime
eva config set --force plugins.entries.google-meet.settings.guest_name "Note bot"   # optional
# put the key in the profile's .env (or set it with `eva setup`):
#   OPENAI_API_KEY=sk-...        (or HERMES_MEET_REALTIME_KEY=...)
eva meet join https://meet.google.com/abc-defg-hij --mode realtime
eva meet say "Good morning everyone, I'm the note-taking bot."
```

macOS: install BlackHole + ffmpeg, select BlackHole 2ch as the **input** in System Settings
manually, then join with `--mode realtime`.

NetBSD/FreeBSD: the audio bridge uses PulseAudio (`pactl` to create the null-sink and virtual
source, `paplay` to play the returned audio) exactly like Linux — install it with
`pkgin install pulseaudio` / `pkg install pulseaudio` and keep a PulseAudio server running.
Without `pactl` the bot falls back to transcribe mode and reports it in `meet_status().error`.

Realtime mode is **speak-only**: `speaker.pcm` is streamed into the virtual microphone by a
stdin-fed `paplay` / `ffmpeg` pump that follows the file as Realtime appends audio. Listening stays
the caption scrape — meeting audio is never sent to OpenAI, so there is no STT billing. After
admission the bot unmutes itself if Meet seated it muted (`micState`: `unmuted`,
`unmuted_clicked`, `unknown`). Transcribe mode turns the camera and the mic off before joining
and never unmutes (`micState` `muted`); realtime turns only the camera off.

The key is read from the profile's declared secrets when the bot is spawned: `HERMES_MEET_REALTIME_KEY`
first, then `OPENAI_API_KEY`. Without one, realtime falls back to transcribe and `meet_status`
reports why. Both are declared as `optional_env` in `plugin.yaml`.

## Remote node host

On the node machine (e.g. a Mac with a signed-in Chrome):

```bash
eva plugins install google-meet
eva meet install
eva meet node run --display-name my-mac --host 0.0.0.0 --port 18789
# prints the bearer token on first run; copy it
```

On the gateway:

```bash
eva meet node approve my-mac ws://<mac-ip>:18789 <token>
eva meet node ping my-mac
# now any meet_* tool call accepts node='my-mac' (or 'auto' for the sole node)
```

## Settings

Plugin settings live in the profile's `plugins.entries.google-meet.settings` block and are read with
`services.settings.get`:

```bash
eva config set --force plugins.entries.google-meet.settings.caption_language French
eva config set --force plugins.entries.google-meet.settings.guest_name "Acme Notetaker"
eva config set --force plugins.entries.google-meet.settings.join_notice "Hi, this is a note-taking bot."
```

- **`caption_language`** — the exact language name in Meet's English caption settings (for example
  `French`). Blank uses Meet's default. If the bot cannot select it, `meet_status` reports
  `captionLanguageError` and Meet keeps its current language.
- **`guest_name`** — the display name when joining as a guest. Blank uses `Eva Agent`.
- **`join_notice`** — one message (up to 500 characters) the bot posts in the meeting chat after it
  is let in. Blank posts nothing. `meet_status` reports `joinNoticeAt` or `joinNoticeError`.

For a remote node, set these in the node's own profile.

## Files

| Path | Purpose |
|---|---|
| `plugin.yaml` | manifest (tools, hook, optional env, settings) |
| `__init__.py` | SDK declarations: 5 tools, `session.close` hook, `eva meet` CLI, bundled skill |
| `browser_driver.py` | Playwright-compatible adapter: Playwright backend (Linux/macOS/Windows), Selenium + system ChromeDriver backend (NetBSD/FreeBSD) |
| `meet_bot.py` | bot subprocess (browser driver, caption scraper, join flow, realtime wiring) |
| `process_manager.py` | local bot lifecycle, active-meeting record, `enqueue_say`, child env |
| `tools.py` | agent-facing tool handlers + node routing |
| `cli.py` | `eva meet setup / install / auth / join / status / transcript / say / stop` |
| `_jsonfile.py` | atomic JSON writes (0600 for credentials) + cross-process say-queue lock |
| `audio_bridge.py` | realtime: PulseAudio null-sink (Linux/NetBSD/FreeBSD) + BlackHole probe (macOS) |
| `realtime/openai_client.py` | realtime: OpenAI Realtime WS client + say-queue speaker |
| `node/protocol.py` | remote node: message envelope + validation |
| `node/registry.py` | remote node: approved nodes (`meetings/nodes.json`) |
| `node/server.py` | remote node: `NodeServer` (runs on the node host) |
| `node/client.py` | remote node: `NodeClient` (tool handlers + CLI on the gateway) |
| `node/cli.py` | remote node: `eva meet node ...` handlers |
| `SKILL.md` | agent usage guide, published as the `google-meet:google_meet` skill |

## Where the files go

Everything the plugin writes lives in its own data directory (`services.data_dir`), under
`meetings/`: `.active.json`, `auth.json`, `nodes.json`, `node_token.json` and
`<meeting-id>/{transcript.txt,status.json,log, say_queue.jsonl}`. Credential files (`auth.json`,
`nodes.json`, `node_token.json`, Google sign-in state) are created mode 0600 before any byte is
written.

Upgrading from 0.6.0: a saved Google session or node registry in the old
`$HERMES_HOME/workspace/meetings/` location is read as a fallback until you run `eva meet auth`
or approve a node again, which writes to the new location.

## What leaves your machine

| What | Goes to | Where in the code |
|---|---|---|
| The Meet URL, guest name, join notice, and the bot's camera and microphone | Google Meet (meet.google.com) through Playwright's Chromium on Linux/macOS/Windows, or the system Chromium driven by Selenium + ChromeDriver on NetBSD/FreeBSD. Fake camera off before joining and again once admitted; transcribe mode turns the fake microphone off too; realtime feeds the virtual device carrying the agent's speech | `meet_bot.py` `run_bot`, `_join`, `_mute_local_av`, `_ensure_mic_on`; `browser_driver.py` |
| Your Google session cookies, if you ran `eva meet auth` | Google, as the browser's signed-in session. `eva meet join` uses them automatically; the `meet_join` tool joins as a guest by default and passes the auth file path only with `use_saved_auth=true` (rejected for remote nodes; file contents never reach the model) | `cli.py` `cmd_auth`, `cmd_join`; `tools.py` `handle_meet_join` |
| Captions | Nowhere by themselves. The bot appends them to `transcript.txt` in the plugin data directory. They leave only when the agent reads them with `meet_transcript`, whose result goes to your configured model provider like any tool output | `meet_bot.py` `_CAPTION_OBSERVER_JS`, `_BotState.record_caption`; `process_manager.py` `transcript` |
| Realtime: session instructions, voice name and each `meet_say` text | OpenAI over `wss://api.openai.com/v1/realtime` with `HERMES_MEET_REALTIME_KEY` (or `OPENAI_API_KEY`); synthesized PCM returns to `speaker.pcm` and into the meeting via the virtual microphone | `realtime/openai_client.py` `RealtimeSession.connect`, `speak`; `meet_bot.py` `_start_pcm_pump` |
| Meeting audio | Never sent to OpenAI or anywhere else: no audio is read from the call. Barge-in sends only `response.cancel`, triggered by a caption | `realtime/openai_client.py` `cancel_response` |
| Remote node mode: requests (URL, guest name, duration, `meet_say` text) and replies (status, transcript) | The node you approved, over a plain WebSocket (`ws://`, no TLS built in) with the shared token in every request | `node/client.py`, `node/protocol.py`, `node/server.py` |
| Installation | `eva meet install` runs `python -m playwright install chromium` on Linux/macOS/Windows, or after a prompt (or `--yes`) runs `pkgin install -y chromium` (NetBSD) / `pkg install -y chromium chromedriver` (FreeBSD); with `--realtime` it asks before `apt-get`, `brew`, `pkgin install -y pulseaudio` or `pkg install -y pulseaudio` | `cli.py` `cmd_install` |

## Known limitations

- **Meet's UI is matched in English.** The bot opens Meet with `hl=en`; waiting-room, caption,
  call-ended and removed checks read Meet's English labels.
- **Remote nodes run transcribe mode only.** The node server passes `url`, `guest_name`,
  `duration`, `headed`, `auth_state`, `session_id` and `out_dir` to the bot, not `mode`, so
  `mode='realtime'` with `node=` starts a listen-only bot and `meet_say` text is queued but never
  spoken.
- **No live Meet call has been run in CI;** the tests use mocked Playwright pages, a fake Realtime
  socket and in-process node servers, plus a local headless Chromium page for the Selenium backend.
- **Platforms.** The plugin declares `platforms: [linux, macos, windows, netbsd, freebsd]`.
  Linux/macOS/Windows use Playwright; NetBSD/FreeBSD use Selenium + the system Chromium/ChromeDriver
  because Playwright publishes no wheels there. **Adamantium** (Akita Labs' FreeBSD-based OS) is
  detected via the FreeBSD ABI plus its `adam`/`adamantium` CLI: the plugin uses the same Selenium
  backend, and `eva meet install` points at the signed app catalog (`sudo adam apps install
  chromium`) instead of running `pkg` (the general FreeBSD package repositories are disabled by
  default on Adamantium; enabling them restores the `pkg install` path). Adamantium package names
  match FreeBSD 15.x ports — `chromium`, `chromedriver`, `pulseaudio`. Windows has no realtime
  audio bridge (transcribe mode works). On NetBSD/FreeBSD/Adamantium, realtime mode needs a running
  PulseAudio server and has not been exercised on a live call.
- **The Selenium backend has no live Meet call behind it yet.** Its role/text locators are
  implemented in page JavaScript and are tested against a local `file://` page and a loopback HTTP
  cookie page on a real headless Chromium (`tests/test_google_meet_browser_driver.py`), not against
  meet.google.com; selectors that Meet changes may need a tweak there.

## Safety

- URL gate: only `https://meet.google.com/abc-defg-hij`, `/new`, `/lookup/<id>`.
- No calendar scanning, no auto-dial, no automatic announcement unless you set a join notice.
- One active meeting per (gateway, node) pair; a second `meet_join` leaves the first.
- `meet_say` refuses unless the active meeting was started with `mode='realtime'`.
- The bot child process gets only the served profile's home and the `HERMES_MEET_*` values the
  plugin sets — not the launch environment's API keys or `.env`.
- Node server uses bearer-token auth; no key exchange or TLS — run it on a LAN or behind a proxy
  you trust.
