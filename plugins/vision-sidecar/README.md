# Vision Sidecar

Hosted vision helpers for Eva's camera/object pipeline — a first-party plugin in the
`AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `vision-sidecar`): `vision_sidecar_status`, `vision_describe`, `vision_detect`
- **CLI**: `eva vision-sidecar status | describe IMAGE | detect IMAGE`
- **Backends**: OpenRouter multimodal chat completions (describe) and Roboflow hosted
  object detection (detect)
- **Requires**: Eva `>=1.1.0`; Python standard library only (no third-party packages)

## Install

From the catalog (once published), or from a local checkout:

```bash
eva plugins install vision-sidecar --enable
```

Set a backend key either in the plugin settings or as an environment/`.env` secret:

```bash
# preferred: environment variable / profile .env
export OPENROUTER_API_KEY="..."
export ROBOFLOW_API_KEY="..."
# or plugin settings (read first when non-empty)
eva config set --force plugins.entries.vision-sidecar.settings.openrouter_api_key "..."
eva config set --force plugins.entries.vision-sidecar.settings.roboflow_model_id "my-project/1"
```

## Tools

### `vision_sidecar_status`

No arguments. Reports configured backends without revealing keys:

```json
{
  "ok": true,
  "configured": true,
  "configured_backends": ["openrouter", "roboflow"],
  "backends": {
    "openrouter": {
      "configured": true,
      "key_present": true,
      "key_source": "env:OPENROUTER_API_KEY",
      "model": "openai/gpt-4o-mini",
      "default_model": "openai/gpt-4o-mini",
      "model_is_default": true
    },
    "roboflow": {
      "configured": true,
      "key_present": true,
      "key_source": "settings.roboflow_api_key",
      "model_id": "my-project/1"
    }
  },
  "settings": {"vision_model": "openai/gpt-4o-mini", "request_timeout_seconds": 30, "max_image_bytes": 8388608},
  "privacy": "..."
}
```

`key_source` is `settings.<key>`, `env:<NAME>`, `secrets:<NAME>` or `null`. OpenRouter is
configured when a key is present; Roboflow requires both a key and `roboflow_model_id`.

### `vision_describe`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `image` | string | required | Local image path (`.jpg`, `.jpeg`, `.png`, `.webp`, `.gif`, `.bmp`) or an `http(s)` image URL |
| `prompt` | string \| null | `null` | Optional instruction replacing the default prompt |
| `model` | string \| null | `null` | Optional OpenRouter vision model id overriding `vision_model` |

A local file is read (capped at `max_image_bytes`, default 8 MB) and sent as a base64
`data:` URL with MIME type chosen by extension. An `http(s)` URL is passed to OpenRouter
by reference. The request is `POST https://openrouter.ai/api/v1/chat/completions` with
`Authorization: Bearer <key>` and a system+user message asking for a strict JSON object:

```json
{"observation": "…", "confidence": 0.92, "hazards": ["…"], "recommended_action": "…"}
```

The handler parses the model reply (tolerating code fences/prose around one JSON object)
and returns:

```json
{
  "ok": true,
  "backend": "openrouter",
  "model": "openai/gpt-4o-mini",
  "observation": "…",
  "confidence": 0.92,
  "hazards": ["…"],
  "recommended_action": "…",
  "low_confidence": false,
  "image": {"kind": "file", "mime": "image/png", "bytes": 12345},
  "prompt_used": "default",
  "provider": "OpenRouter"
}
```

- `confidence` is clamped to `0..1`, or `null` when the model omitted/invalidated it.
- `low_confidence` is `true` when confidence is missing or below `0.5`. **Never act
  automatically on low-confidence output.**
- `vision_model` defaults to `openai/gpt-4o-mini`; set it (or pass `model`) to any
  vision-capable OpenRouter model id (for example `google/gemini-2.5-flash` or
  `anthropic/claude-3.5-sonnet`).
- Missing key, unreadable/oversized/unsupported image, invalid prompt/model, provider
  HTTP/auth/rate-limit errors and non-JSON model replies return a `ToolError` with a
  `reason` (never a guessed description).

### `vision_detect`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `image` | string | required | Local image path or `http(s)` image URL |
| `model_id` | string \| null | `null` | Optional Roboflow model id (`project/version`) overriding `roboflow_model_id` |

Calls Roboflow hosted inference:

- local file: raw base64 image in the POST body (`Content-Type:
  application/x-www-form-urlencoded`) to
  `https://detect.roboflow.com/{model_id}?api_key=<key>`
- URL: POST to `https://detect.roboflow.com/{model_id}?api_key=<key>&image=<url-encoded URL>`

Returns detections sorted by confidence (max 300):

```json
{
  "ok": true,
  "backend": "roboflow",
  "model_id": "coco/4",
  "count": 2,
  "detections": [
    {"label": "person", "confidence": 0.95, "bbox": [0.4, 0.25, 0.2, 0.2]}
  ],
  "image": {"width": 400, "height": 200},
  "bbox_format": "xywh_normalized_top_left",
  "image_source": {"kind": "file", "mime": "image/jpeg", "bytes": 12345},
  "provider": "Roboflow"
}
```

Roboflow reports box centre coordinates; they are converted to top-left
`[x, y, width, height]`. When the response publishes image dimensions the bbox is
normalized `0..1` (`xywh_normalized_top_left`); otherwise raw pixels are returned
(`xywh_pixels_top_left`). Missing key/model, unsafe model id, provider errors and a
response without `predictions` return a `ToolError` with a `reason`.

## CLI

```bash
eva vision-sidecar                                  # usage
eva vision-sidecar status [--json]
eva vision-sidecar describe IMAGE [--prompt TEXT] [--model MODEL] [--json]
eva vision-sidecar detect IMAGE [--model-id MODEL_ID] [--json]
```

Text output prints a short human summary; `--json` prints the same objects the tools
return. Errors exit `1` with an `✗ …` line.

## Settings and keys

| Setting | Default | Meaning |
|---|---|---|
| `openrouter_api_key` | `""` | OpenRouter API key (read first; prefer `OPENROUTER_API_KEY`) |
| `vision_model` | `openai/gpt-4o-mini` | OpenRouter vision-capable model id |
| `roboflow_api_key` | `""` | Roboflow API key (read first; prefer `ROBOFLOW_API_KEY`) |
| `roboflow_model_id` | `""` | Roboflow hosted model id (`project/version`) |
| `request_timeout_seconds` | `30` | Per-request timeout (5–120) |
| `max_image_bytes` | `8388608` | Local image size cap in bytes (1024–33554432) |

Key resolution order: plugin setting → environment variable (`OPENROUTER_API_KEY`,
`ROBOFLOW_API_KEY`) → profile declared secrets (`services.secrets`). Keys are never
logged, returned by `vision_sidecar_status` or included in error messages; provider
messages are sanitised. A missing key is a `ToolError`. Plugin settings live in
`config.yaml` in plain text — prefer the environment variable or profile `.env` secret
for credentials.

```bash
eva config set --force plugins.entries.vision-sidecar.settings.vision_model "openai/gpt-4o-mini"
```

## Privacy, guardrails and disclosure

- **Authorization and privacy first.** Images and frames leave this machine to
  OpenRouter or Roboflow only when `vision_describe` or `vision_detect` is called. Send
  frames only when you are authorized to share them. **Do not send faces, licence plates
  or other personal data to a third-party model unless you have permission.**
- **Never auto-act on low confidence.** `low_confidence: true` means the model's
  confidence is missing or below `0.5`; a person or policy gate must review the result
  before any action, alarm or actuator command.
- **Report provider errors honestly.** Auth failures, rate limits, timeouts, malformed
  responses and non-JSON model replies are returned as errors with reasons; nothing is
  invented or silently retried.
- **Network**: read-only HTTPS requests to `openrouter.ai` (`POST
  /api/v1/chat/completions`) and `detect.roboflow.com` only, through stdlib `urllib`
  with explicit timeouts and a response size cap. No telemetry, no subprocesses, no
  background jobs, no self-updating, and nothing is written to disk.
- **Third-party terms**: OpenRouter and Roboflow are hosted paid/free-tier services;
  usage is governed by their terms and privacy policies. The default
  `openai/gpt-4o-mini` model id can be changed to any vision-capable OpenRouter model.
- **Roboflow API shape**: hosted inference at `detect.roboflow.com` accepts a raw base64
  body or an `image` URL query parameter; newer Roboflow docs also show
  `serverless.roboflow.com` with Bearer auth. The configured endpoint is the
  `detect.roboflow.com` form requested for this plugin; if Roboflow changes it, a
  provider HTTP error is reported rather than masked.

## Tests

The suite is fully offline (no network, no subprocesses): a fake fetcher replaces
`store.fetch_json` and `urllib.request.urlopen` is monkeypatched for transport tests.

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/vision-sidecar/tests -q
```

Coverage: manifest/CLI declarations, status/key precedence (setting/env/secrets, no key
leakage), describe local-data-URL and URL payloads, prompt/model overrides, fenced JSON
and low-confidence handling, image validation and size cap, provider error redaction,
Roboflow local/URL request shapes, bbox normalization and pixel fallback, missing
key/model and malformed responses, `ToolError` return paths, TestHost tool calls and CLI
exit codes.

## Platform notes

Pure Python standard library; no OS-specific code. Works on Linux, macOS, Windows,
FreeBSD, NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object, tool declarations |
| `tools.py` | `ToolParams` models and tool handlers returning `ToolError` |
| `store.py` | Key resolution, image preparation, OpenRouter/Roboflow calls, normalization |
| `cli.py` | `eva vision-sidecar …` formatting |
| `tests/` | Offline tests and test support module |
