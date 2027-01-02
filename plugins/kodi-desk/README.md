# kodi-desk

Eva plugin `kodi-desk` — registry-only control of local **Kodi** media centers over
the Kodi JSON-RPC 2.0 API on Kodi's HTTP web server. Six tools (`kodi-desk` toolset)
plus `eva kodi …` CLI. Python standard library only (`urllib`, `json`, `base64`), no
cloud keys, no telemetry, no subprocesses and no file writes. See `plugin.yaml` for
the manifest.

## Tools

| Tool | Arguments | State-changing? | What it does |
| --- | --- | --- | --- |
| `kodi_status` | — | no | Device count/ids/names, settings (`request_timeout_seconds`, default port, `/jsonrpc` path), invalid-entry count, safety policy and Kodi notes. Never contacts the network and never includes hosts or credentials. |
| `kodi_devices` | `probe` (bool, default false) | no | Lists registry entries (`device_id`, `name`, `host`, `port`, `url`, `has_credentials`). `probe=true` sends `JSONRPC.Ping` to each Kodi with per-device errors isolated. |
| `kodi_now_playing` | `device_id` | no | Volume/muted, Kodi name/version and active players with item details (`Application.GetProperties`, `Player.GetActivePlayers`, `Player.GetItem`). |
| `kodi_control` | `device_id`, `action`, `volume` (0-100, `set_volume` only) | **yes** | Playback and volume control. Actions: `play`, `pause`, `toggle`, `stop`, `next`, `previous`, `volume_up`, `volume_down`, `mute`, `set_volume`. Re-reads state after the change. |
| `kodi_search` | `device_id`, `query`, `library` (`all` default, `movies`, `tvshows`, `music`), `limit` (default 10, max 25) | no | Library search with JSON-RPC filters; returns normalized rows with `kodi_id` for `kodi_play`. |
| `kodi_play` | `device_id`, `media_type`, and `item_id` or `query` (not both) | **yes** | Starts playback with `Player.Open {item: {movieid\|episodeid\|songid\|albumid: id}}`. `query` resolves the title through the matching library first. |

CLI (all support `--json`; errors print `✗ …` and exit 1):

```
eva kodi status [--json]
eva kodi devices [--probe] [--json]
eva kodi now-playing DEVICE_ID [--json]
eva kodi control DEVICE_ID ACTION [--volume 0-100] [--json]
eva kodi search DEVICE_ID QUERY [--library all|movies|tvshows|music] [--limit N] [--json]
eva kodi play DEVICE_ID movie|episode|song|album (--item-id ID | --query TEXT) [--json]
```

The command name `kodi` was checked statically against Eva's built-in subcommands
(`hermes_cli/console_engine.py` `_BUILTIN_COMMANDS` and the argparse setup) and the
eva-market plugin CLI root names; no conflict exists. `kodi-desk` remains the
plugin/package name if a future conflict ever appears; the CLI root is `kodi`.

## Configuration

Settings live under `plugins.entries.kodi-desk.settings`:

| Setting | Type | Default | Notes |
| --- | --- | --- | --- |
| `devices` | str (JSON) | `"[]"` | JSON array of Kodi registry entries (see below). |
| `request_timeout_seconds` | int | `10` | Per-request timeout, clamped to 1-30. |

### Device registry example

```json
[
  {
    "id": "living-room",
    "name": "Living Room Kodi",
    "host": "192.168.1.70",
    "port": 8080,
    "username": "",
    "password": ""
  },
  {
    "id": "bedroom",
    "name": "Bedroom Kodi",
    "host": "kodi-bedroom.local",
    "port": 8080
  }
]
```

Entry fields:

- `id` (required): 1-64 characters of letters, digits, `_`, `.`, `-`, starting with a
  letter or digit. Tools accept only this id — never a host, URL or path.
- `host` (required): a private/local IPv4 literal or a `.local`/`.localhost`
  hostname (see guard).
- `port` (optional): 1-65535; defaults to `8080`.
- `name` (optional): friendly label; defaults to the id.
- `username`, `password` (optional): HTTP Basic credentials for Kodi's web server
  (`Require authentication`). Stored only in plugin settings and sent only as the
  `Authorization: Basic …` header; never echoed in results, errors, CLI output or
  `repr()`.

Invalid entries (bad host/port/id, duplicates) are skipped and listed in
`config_errors` (visible through `kodi_status`); a malformed `devices` value makes
device operations return a `config` ToolError while `kodi_status` still works.

### Host guard (SSRF / safety)

A host is accepted **only** if it is:

- an IPv4 literal in `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
  `127.0.0.0/8` or `169.254.0.0/16`; or
- `localhost`, `*.localhost` or `*.local` with plain DNS labels.

Everything else is rejected at registry parse time: public IPv4, IPv6 (including
`::1`), decimal/hex/octal IP encodings, arbitrary hostnames (`evil.com`,
`kodi.local.evil.com`), URL-shaped hosts (`http://…`, `host/path`, `host:port`,
`user@host`) and `host?query`. There is no override setting; the registry is the
only allowlist and the private/local rule always applies.

## Normalized results

### `kodi_now_playing`

```json
{
  "ok": true,
  "device_id": "living-room",
  "name": "Living Room Kodi",
  "volume": 55,
  "muted": false,
  "kodi_name": "Kodi",
  "kodi_version": "21.2",
  "active": true,
  "player_count": 1,
  "players": [
    {
      "playerid": 1,
      "type": "video",
      "item": {
        "title": "Dune",
        "showtitle": null,
        "artist": [],
        "album": null,
        "duration": 9300,
        "thumbnail": "image://…",
        "file": "/storage/movies/Dune.mkv"
      }
    }
  ],
  "skipped": 0
}
```

Malformed `Player.GetActivePlayers` entries are skipped and counted in `skipped`.
`duration` is whole seconds when Kodi reports an integer; `artist` is a list of up to
10 non-empty names.

### `kodi_control`

Actions map to Kodi JSON-RPC as follows:

| Action | Request(s) |
| --- | --- |
| `play` | active player → `Player.PlayPause {playerid, play: true}` |
| `pause` | active player → `Player.PlayPause {playerid, play: false}` |
| `toggle` | active player → `Player.PlayPause {playerid, play: "toggle"}` |
| `stop` | active player → `Player.Stop {playerid}` |
| `next` / `previous` | active player → `Player.GoTo {playerid, to: "next"|"previous"}` |
| `volume_up` / `volume_down` | `Application.GetProperties` volume, then `Application.SetVolume {volume: clamp(volume ± 5, 0, 100)}` |
| `mute` | `Application.SetMute {mute: "toggle"}` |
| `set_volume` | `Application.SetVolume {volume: N}` (integer 0-100 required) |

For playback actions the active player is chosen with preference `video` → `audio` →
`picture`, then the first entry. No active player returns a `no_player` ToolError.
Control results include `{ok, device_id, name, action, requested, sent: true,
state_changing: true, result, playing?, state, warning?}`: `playing` is present for
`play`/`pause`/`toggle` (from the returned speed), and `state` is the `kodi_now_playing`
summary re-read after the change. If the re-read fails the action still reports
`ok: true` with `state: null` and a `warning`.

### `kodi_search`

Result: `{ok, device_id, name, query, library, limit, count, total, results, skipped}`.
Each row is normalized to `{media, title, year?, artist?, album?, rating?, kodi_id}`
plus episode fields `showtitle?`, `season?`, `episode?`:

- `movies` → `VideoLibrary.GetMovies` with filter
  `{field: "title", operator: "contains", value: query}`, properties
  `["title", "year", "rating"]`, `limits {start: 0, end: limit}`. Rows are `media:
  "movie"`, `kodi_id: movieid`.
- `tvshows` → `VideoLibrary.GetEpisodes` with an OR filter on
  `{field: "tvshow", operator: "contains", value: query}` and
  `{field: "title", operator: "contains", value: query}`, properties
  `["title", "showtitle", "season", "episode", "rating"]`. Rows are `media: "episode"`,
  `kodi_id: episodeid`, and are directly playable with `kodi_play media_type=episode`.
- `music` → `AudioLibrary.GetSongs` (OR over `title`/`artist`/`album` contains) and
  `AudioLibrary.GetAlbums` (OR over `album`/`artist` contains). Rows are `media:
  "song"` (`kodi_id: songid`, artist joined to a string) and `media: "album"`
  (`kodi_id: albumid`).
- `all` (default) → all four queries, merged round-robin (movie, episode, song,
  album) and trimmed to `limit`.
- `limit` above 25 is clamped to 25; `limit` below 1 or non-integer is rejected.
- Malformed entries are skipped and counted in `skipped`; `total` is the sum of the
  Kodi `limits.total` values reported by the queries (falling back to the returned
  array length).

### `kodi_play`

- `item_id` → `Player.Open {item: {movieid|episodeid|songid|albumid: item_id}}`.
- `query` → searches the matching library (`movie→movies`, `episode→tvshows`,
  `song`/`album→music`), keeps rows of the requested `media_type`, then picks the
  exact case-insensitive title match, else the single match; several matches return
  an `ambiguous` ToolError with up to 5 candidates, and none returns `not_found`.
- Result: `{ok, device_id, name, media_type, item_id, sent: true, state_changing:
  true, result: "OK", query?, title?}`. `Player.Open` must answer `"OK"`; anything
  else is a `protocol` error.

## Enabling Kodi's web server

Kodi's web server is **disabled by default**. In Kodi:

1. **Settings → Services → Control** → enable **Allow remote control via HTTP**.
2. Leave **Port** at `8080` unless you changed it (and put the same port in the
   registry).
3. Optional: enable **Require authentication**, set **Username** and **Password**,
   and copy the same values into the registry entry. Kodi's HTTP interface uses
   HTTP Basic Access Authentication; the plugin sends a pre-emptive
   `Authorization: Basic …` header.
4. JSON-RPC is served at `http://<host>:8080/jsonrpc` via `POST` with a
   `Content-Type: application/json` body.

`Allow remote control from applications on other systems` (JSON-RPC TCP/WebSocket on
port 9090) is **not** required for HTTP JSON-RPC; the plugin does not use port 9090.
The web server is plain HTTP with no TLS support in this plugin — keep it on a
trusted LAN and never port-forward the Kodi web server port to the internet.

## Safety and privacy

- **No automatic actions.** The plugin registers no hooks, timers, middleware or
  polling. State changes happen only through explicit `kodi_control` / `kodi_play`
  calls (or the matching CLI commands).
- **Confirm disruptive actions.** `stop`, `next`/`previous`, `kodi_play` (interrupts
  whatever is playing), and volume changes affect what people are watching or
  hearing; restate the device and action and confirm before sending them.
- **Private-network-only guard** as described above; no host, URL or path is ever
  accepted from tool arguments.
- **Redirects are refused** (custom no-redirect urllib handler plus a 3xx status
  check) so a device cannot bounce a request to another host.
- **Proxy bypass**: the opener is built with an empty `ProxyHandler({})` so
  environment proxy variables do not reroute LAN requests.
- **Bounded I/O**: 512 KiB response cap, 1-30 s timeout (default 10), JSON-only
  responses, single `POST /jsonrpc` path.
- **Secrets**: usernames/passwords live only in plugin settings; they are never
  included in results, error messages, CLI output or `repr()`. Errors report only
  device ids and fixed reason phrases — never request URLs, credentials or the raw
  `Authorization` header.
- **No TLS**: the transport is plain HTTP; do not use this plugin over untrusted
  networks. Credentials cross the LAN in Basic auth (base64, not encryption).

## Error reasons

`ToolError.details.reason` / `KodiError.reason` is one of: `unsafe_host`, `config`,
`unknown_device`, `invalid_args`, `invalid_action`, `no_player`, `timeout`,
`unreachable`, `redirect`, `auth`, `not_found`, `http`, `unsupported`,
`invalid_params`, `kodi_error`, `protocol`, `ambiguous`, `error`.

- `401`/`403` → `auth`; `404` → `not_found` (mentions the web server setting);
  `3xx` → `redirect`.
- JSON-RPC error `-32601` → `unsupported`, `-32602` → `invalid_params`, other codes
  → `kodi_error`.
- Transport errors distinguish `timeout` (socket timeout) from `unreachable`
  (refused/unresolvable/reset) and include a hint about enabling the web server.

## Endpoint documentation verification (2027-01-02)

Verified against the official Kodi wiki (raw pages for JSON-RPC API v13.5/Omega) and
the upstream schema (`xbmc/xbmc` `xbmc/interfaces/json-rpc/schema/methods.json` and
`types.json` on master):

- **Transport**: `POST /jsonrpc` with JSON-RPC 2.0 body (`jsonrpc`, `method`,
  `params`, `id`); `Content-Type: application/json`. Kodi's web server is disabled
  by default and enabled via **Settings → Services → Control → Allow remote control
  via HTTP**; the setting page notes it must never be exposed to the internet.
  Authentication is HTTP Basic Access Authentication with a configured username and
  password (optional). Docs: https://kodi.wiki/view/Settings/Services/Control and
  https://kodi.wiki/view/Web_interface.
- **`JSONRPC.Ping`** — no parameters; returns the string `"pong"`.
- **`Application.GetProperties`** — `{properties: ["volume", "muted", "name",
  "version"]}`; `volume` 0-100 integer, `muted` boolean, `version` object
  (`major`, `minor`, …; rendered here as `"major.minor"`).
- **`Application.SetVolume`** — `{volume: 0-100}` (also accepts
  `increment`/`decrement`) and returns the new integer volume. **`Application.SetMute`**
  — `{mute: true|false|"toggle"}` and returns the new boolean mute state.
- **`Player.GetActivePlayers`** — no parameters; returns
  `[{playerid, type, playertype}]` with `type` one of `video`, `audio`, `picture`.
  Malformed entries are skipped.
- **`Player.GetItem`** — `{playerid, properties: ["title","showtitle","artist",
  "album","duration","thumbnail","file"]}`; returns `{item: {...}}` (with Kodi's
  `label` used as a title fallback; missing fields become `null`/`[]`).
- **`Player.PlayPause`** — `{playerid, play: true|false|"toggle"}`; returns the new
  player speed (0 paused, 1 playing). **`Player.Stop`** — `{playerid}`; returns
  `"OK"`.
- **`Player.GoTo`** — `{playerid, to: "next"|"previous"}`; returns `"OK"`. The
  v13.5 method list and master schema have **no `Player.GoNext` or
  `Player.GoPrevious`** methods, so next/previous are implemented through
  `Player.GoTo` as the task brief anticipated ("maybe").
- **`Player.Open`** — `{item: {"movieid"|"episodeid"|"songid"|"albumid": id}}`;
  returns `"OK"` (the `Player.Open` schema lists those library-id item shapes under
  `Playlist.Item`).
- **Library search filters** — `VideoLibrary.GetMovies` accepts
  `{properties: ["title","year","rating"], limits: {start, end}, filter: {field:
  "title", operator: "contains", value: query}}`; `List.Filter.Operators` includes
  `"contains"` (its default). `VideoLibrary.GetEpisodes` accepts an `{or: [...]}`
  rule over verified fields `tvshow` and `title` (no `year` field exists on
  `Video.Fields.Episode`). `AudioLibrary.GetSongs` accepts an OR over `title`,
  `artist`, `album`; `AudioLibrary.GetAlbums` an OR over `album`, `artist` (the
  field is named `album` in `List.Filter.Fields.Albums`, mapped to the album title).
  `List.Limits.end` is documented as "Index of the last item to return", but Kodi's
  `HandleLimits`/`FileItemHandler` slice with `for (i = start; i < end; i++)`, so
  `{start: 0, end: limit}` returns at most `limit` items.
- Why `tvshows` search returns episodes: the playable library id for a TV show is
  an episode id (`Player.Open` has no `tvshowid` item); searching the `tvshow` field
  of episodes keeps every result directly playable.

Verification was documentation-based plus offline tests with a fake transport.
**No physical Kodi instance was contacted** during development; if a Kodi version
returns an unexpected shape it surfaces as a `protocol` error rather than a crash,
but should be reported if seen.

## Not handled here

- **PVR / live TV**, playlists, subtitles, audio/subtitle stream selection, seeking,
  remote navigation keys (`Input.*`), add-ons (`Addons.*`), system power
  (`Application.Quit`), file browsing (`Files.*`), and Kodi's plugin/YouTube search.
- **TV-shows as show-level results** (only episodes are returned for `tvshows`).
- **WebSocket/TCP JSON-RPC (port 9090)**, HTTPS, discovery (mDNS/SSDP), library
  scanning/cleaning.
- **Artists as a playable type** (`kodi_search` does not query
  `AudioLibrary.GetArtists`; `Player.Open` supports `artistid`, but the plugin keeps
  to the four requested media types: movie, episode, song, album).

## Tests

Offline tests use a stateful fake Kodi JSON-RPC simulator and a fake transport (no
network, no hardware):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/kodi-desk/tests -q
```

Coverage includes manifest/tool/CLI declarations, the host guard (private ranges and
rejected forms), registry parsing and credential redaction, JSON-RPC request/response
shape and id handling, HTTP status/network error mapping, redirect refusal, the
512 KiB response cap and 1-30 s timeout, Basic auth header construction, now-playing
normalization, every control action (play/pause/toggle/stop/next/previous/volume
step/clamp/mute/set_volume), library search filters and normalization, play-by-id
and play-by-query (exact/single/ambiguous/not-found), tool boundary behaviour and
CLI formatting/exit codes.
