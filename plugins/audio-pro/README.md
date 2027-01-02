# audio-pro

Eva plugin `audio-pro` — optional Deepgram speech-to-text and ElevenLabs text-to-speech,
provided both as host speech providers and as standalone tools/CLI.

- Registers a **Deepgram transcription provider** named `deepgram` (`stt.provider: deepgram`).
- Registers an **ElevenLabs TTS provider** named `elevenlabs-pro` (`tts.provider: elevenlabs-pro`).
  The built-in `elevenlabs` provider always wins, so the plugin provider uses `elevenlabs-pro`.
- Tools (toolset `audio-pro`): `audio_status`, `audio_transcribe`, `audio_speak`.
- CLI: `eva audio status | transcribe | speak` (add `--json` for machine-readable output).

## Settings and keys

Settings live under `plugins.entries.audio-pro.settings`:

| Setting | Default | Purpose |
| --- | --- | --- |
| `deepgram_api_key` | `""` | Deepgram key; when empty, `DEEPGRAM_API_KEY` from profile secrets/env is used. |
| `elevenlabs_api_key` | `""` | ElevenLabs key; when empty, `ELEVENLABS_API_KEY` from profile secrets/env is used. |
| `deepgram_model` | `nova-2` | Deepgram model for `audio_transcribe` and the `deepgram` provider (Deepgram also supports `nova-3`; set it here to opt in). |
| `elevenlabs_model` | `eleven_multilingual_v2` | ElevenLabs TTS model id. |
| `elevenlabs_voice_id` | `21m00Tcm4TlvDq8ikWAM` | Default voice id when none is passed. See the voice note below. |
| `max_audio_bytes` | `26214400` (25 MB) | Largest audio file `audio_transcribe` accepts (1–104857600). |
| `request_timeout_seconds` | `60` | Per-request timeout (1–300). |

Keys are sent only to their own provider, never logged or echoed, and redacted from error
messages. A missing key returns a `ToolError` with reason `missing_key` (CLI exits 1 with `✗ …`).
`DEEPGRAM_API_KEY` and `ELEVENLABS_API_KEY` can also be stored with the profile `.env`
(`optional_env` in `plugin.yaml`).

## Tools

### `audio_status`

No network. Returns provider names (`deepgram`, `elevenlabs-pro`), whether each key is
present and its source (`settings` or `environment`), model ids, configured voice id,
limits and notes. No secret values are included.

### `audio_transcribe`

`path` (required), `language` (optional BCP-47 hint such as `en` or `en-US`).

POSTs the raw audio bytes to
`https://api.deepgram.com/v1/listen?model=<deepgram_model>&smart_format=true[&language=<language>]`
with `Authorization: Token <key>` and a content type derived from the file extension.
Parses `results.channels[0].alternatives[0].transcript` (also accepts a top-level
`channels` object). Returns `{ok, provider, model, transcript, confidence, language,
duration_seconds, request_id, characters, key_source}`.

Checks: file exists, is a regular file, is non-empty, and is at most `max_audio_bytes`.
Errors are ToolErrors (`missing_key`, `file_not_found`, `empty_file`, `too_large`,
`invalid_arguments`, `policy_denied`, `auth`, `rate_limited`, `http`, `network`,
`bad_upstream_response`).

### `audio_speak`

`text` (required, ≤ 5000 characters), `output_path` (optional `.mp3` filename inside the
plugin data directory's `audio/` folder), `voice_id` (optional), `model_id` (optional).

POSTs JSON `{text, model_id}` to
`https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=mp3_44100_128`
with the `xi-api-key` header. Writes the MP3 bytes under
`<plugin data dir>/audio/`. `output_path` must be a plain filename (no `/`, `\`, `..`,
no other extension); omitted generates `speech-YYYYMMDD-HHMMSS-<hex>.mp3`. Existing
files are never overwritten. Returns `{ok, provider, model_id, voice_id, output_format,
path, bytes, characters}`.

### Provider use

- Transcription provider `deepgram`: set `stt.provider: deepgram`; `transcribe()` returns
  Eva's `{success, transcript, provider}` envelope and never raises.
- TTS provider `elevenlabs-pro`: set `tts.provider: elevenlabs-pro`; `synthesize()` writes
  the requested `output_path`. MP3 is the default; `opus`/`ogg` map to
  `opus_48000_128`, `wav` maps to `wav_24000`, and unsupported formats fall back to MP3
  with an `.mp3` path. `is_available()` checks for a key without network calls.

## CLI

```
eva audio status [--json]
eva audio transcribe <path> [--language LANG] [--json]
eva audio speak <text> [--output FILENAME] [--voice-id ID] [--model-id ID] [--json]
```

## API notes and verification

- **Deepgram**: endpoint, `Authorization: Token`, raw-body upload, `model`/`smart_format`
  query parameters and the `results.channels[0].alternatives[0].transcript` response path
  were checked against Deepgram's pre-recorded REST reference. A live no-key probe of
  `POST https://api.deepgram.com/v1/listen` returned HTTP 401 `INVALID_AUTH`, confirming
  the host/path/TLS; a successful transcription was **not** tested because no Deepgram
  key is available in this environment.
- **ElevenLabs**: endpoint, `xi-api-key` header, JSON `{text, model_id}`, and
  `output_format=mp3_44100_128` match ElevenLabs' create-speech API reference. A live
  no-key probe returned HTTP 401 `invalid_api_key`. Success was **not** tested with a
  real key. Output formats other than MP3 are mapped per the documented `output_format`
  values but were not exercised live.
- **Voice id**: the default `21m00Tcm4TlvDq8ikWAM` (Rachel) is kept as the configurable
  default. ElevenLabs retired its default voices on 2026-12-31; this legacy id now routes
  to Janet where legacy routing is available, and accounts created since March 2026 must
  choose a voice id from their own ElevenLabs voice library. Set `elevenlabs_voice_id`
  accordingly.
- **Security**: stdlib `urllib` only; fixed HTTPS endpoints; timeouts; query strings built
  with `urlencode`; voice/model/identifiers validated against strict character sets and
  URL-quoted. No telemetry, subprocesses, cache, or background work.

## Privacy and terms

Audio files and text are sent only to the provider you select (Deepgram for
transcription, ElevenLabs for synthesis). Both services have their own terms and privacy
policies; check them before sending confidential recordings or text. Record only with
consent and in line with applicable law; do not use synthesized speech to impersonate
people or commit fraud. Plugin code is MIT licensed.

## Tests

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/audio-pro/tests -q
```

Tests are offline: injected fake fetchers exercise the request/response and provider
paths, and monkeypatched `urllib.request.urlopen` exercises the production transport.
