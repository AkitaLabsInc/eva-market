# Spotify for Eva

First-party [Eva](https://github.com/AkitaLabsInc/eva) plugin for [Spotify](https://www.spotify.com/).
It gives Eva seven tools over the Spotify Web API, an `eva spotify` command for sign-in, and a
`/spotify` slash command for one-line playback control.

Converted from the retired Hermes official plugin (`spotify` 2.2.5) to Eva's plugin SDK: the
sign-in is Eva's own OAuth flow (declared under `oauth:` in `plugin.yaml`), Eva stores and
refreshes the grant, and every API call goes through `ctx.services.oauth` — the plugin never sees
a token.

| Tool | What it does |
|---|---|
| `spotify_playback` | Play, pause, skip, seek, shuffle, repeat, volume, current state, recently played |
| `spotify_devices` | List Spotify Connect devices, transfer playback |
| `spotify_queue` | Read the queue, add to it |
| `spotify_search` | Search tracks, albums, artists, playlists, shows, episodes |
| `spotify_playlists` | List, read, create, edit playlists; add and remove items; upload a cover |
| `spotify_albums` | Album metadata and track lists |
| `spotify_library` | Saved tracks and albums: list, save, remove |

## Install

From the Eva Market catalog:

```bash
eva plugins install spotify --enable
eva tools enable spotify      # the toolset is opt-in
eva spotify login
```

Plugins are installed per profile: use `eva -p <profile> plugins install spotify --enable` for
another profile. The only Python dependency is Pillow, installed with the plugin.

## Logging in

Spotify requires every user to register their own lightweight developer app (Spotify does not allow
a shared public client).

1. Open <https://developer.spotify.com/dashboard>. Click **Create app** and use
   `http://127.0.0.1:43827/spotify/callback` as the **Redirect URI**, with **Web API** checked.
   HTTP is permitted on a loopback IP literal (Spotify's [redirect URI
   rules](https://developer.spotify.com/documentation/web-api/concepts/redirect_uri) only require
   HTTPS for everything else). Paste the URI into the dashboard without a trailing space: the field
   rejects that with "This redirect URI is not secure", which reads like a policy problem rather
   than a stray character.
2. Save your **Client ID** and sign in:

```bash
eva spotify login --client-id <your-client-id>
```

   The Client ID is saved as `EVA_SPOTIFY_CLIENT_ID` in the profile's `.env`; later logins skip
   this step. A value saved under the old `HERMES_SPOTIFY_CLIENT_ID` / `HERMES_SPOTIFY_REDIRECT_URI`
   names is copied to the `EVA_*` name automatically on the next `eva spotify login`.

3. Approve access in the browser. Eva stores the grant in the profile (`store: provider` keeps the
   `providers.spotify` record a pre-SDK install used) and refreshes it automatically before each
   API call.

```bash
eva spotify login [--client-id ID] [--redirect-uri URI] [--scope "..."] [--no-browser] [--timeout S]
eva spotify status
eva spotify logout
```

`--scope` accepts a space-separated subset of the declared scopes (the defaults, including
`ugc-image-upload` which the playlist cover upload needs, are requested when it is omitted).
Over SSH, forward the callback port first (`ssh -N -L 43827:127.0.0.1:43827 user@host`) and run
`eva spotify login --no-browser`.

| Variable | Purpose |
|---|---|
| `EVA_SPOTIFY_CLIENT_ID` | Your Spotify app's Client ID (`eva spotify login --client-id` saves it) |
| `EVA_SPOTIFY_REDIRECT_URI` | Redirect URI, if you registered something other than the default |

Eva's sign-in also works from the CLI as `eva auth add spotify:spotify` (`eva auth status spotify:spotify`,
`eva auth refresh spotify:spotify`, `eva auth logout spotify:spotify`).

### Logging in again after a scope change

The requested scopes are fixed at sign-in time. A profile signed in with fewer scopes keeps its
old grant, so Spotify answers with "insufficient client scope"; run `eva spotify login` again to
pick up the declared scopes.

## Playlist covers

`spotify_playlists` with `action: "upload_cover"` replaces a playlist's cover image. It takes an
`image_url` — an `http(s)` URL or a `data:` URL — and `playlist_id`:

```json
{"action": "upload_cover", "playlist_id": "3lK9HyA9p04GNo4UcjuKvP",
 "image_url": "https://example.com/cover.png"}
```

An `http(s)` URL is fetched through Eva's image cache (`services.media.cache`), so its redirect,
address and size checks apply; a `data:` URL is decoded locally. Either way the image is re-encoded
as JPEG because Spotify's cover endpoint accepts only JPEG, in a base64 body of at most 256 KB. An
image that does not fit is shrunk until it does. Local file paths are not accepted; host an image
and pass its URL, or send the bytes as a `data:` URL.

## Gateway slash commands

`/spotify` answers one terse line instead of spending a full agent turn, in the CLI and in every
messaging gateway (Discord, Telegram, Slack, ...):

| Command | Does |
|---|---|
| `/spotify play [query]` | no query resumes; with one, plays the top track match |
| `/spotify pause` | pauses |
| `/spotify skip` | skips and names the next track |
| `/spotify np` | now playing: track, progress, device |
| `/spotify queue <track>` | queues the top track match |

Anything else prints the usage line. The subcommands call the same tool logic the model does, so
playback state, device selection and Premium restrictions behave identically; without a stored
sign-in they answer "Spotify not configured — run `eva spotify login`".

## Free vs Premium

Search, playlists, albums, library, queue reads, device lists and playback state work on a Free
account. Playback control (play, pause, skip, seek, volume, shuffle/repeat, queue add, transfer)
needs Premium and an active Spotify Connect device: open Spotify on any phone, desktop or speaker.

Full guide: [Spotify feature guide](https://github.com/AkitaLabsInc/eva/blob/main/apps/docs/content/en/user-guide/features/spotify.md)

## Default device

Playback with no `device_id` goes to whichever device Spotify considers active, which is often a
phone that is not playing anything. Name the device you mean with the plugin setting
`default_device_name`:

```bash
eva config set --force plugins.entries.spotify.settings.default_device_name "Kitchen speaker"
```

A playback or queue action that names no device now targets that device. An explicit `device_id`
in the tool call still wins, and a default device that is offline is reported by name along with
the devices that are available, rather than silently falling back to Spotify's choice.

## Plugin disclosure

- Reads and writes your Spotify account over `api.spotify.com` only; every request is sent by Eva's
  OAuth service with the stored grant's bearer token.
- Stores: the Client ID in the profile's `.env` (declared as `EVA_SPOTIFY_CLIENT_ID`), the
  OAuth grant in the profile's `auth.json` (Eva's own store), and `default_device_name` in the
  plugin's settings.
- Runs no subprocesses and writes no files of its own. `image_url` uploads go through Eva's image
  cache; local paths are refused.

## Development

Offline tests use the SDK `TestHost` (no network, no subprocesses) — run them from an Eva checkout
so `hermes_sdk` imports:

```bash
uv run --with pytest --no-project python -m pytest plugins/spotify/tests -q
eva plugins manifest plugins/spotify --check
eva plugins validate plugins/spotify --require-sdk
```

## License

MIT. Converted to the Eva SDK from NousResearch's `hermes-spotify` / `hermes-official-plugins`
(MIT, originally contributed to Hermes Agent core by @dlkakbs).
