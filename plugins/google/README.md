# Google Gemini (`google`)

First-party Eva model-provider plugin for [Eva](https://github.com/AkitaLabsInc/eva). It registers the **`gemini`** provider so Eva can run Gemini models with a Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).

- **Provider id:** `gemini` (aliases `google`, `google-gemini`, `google-ai-studio`)
- **Credentials:** `GOOGLE_API_KEY` or `GEMINI_API_KEY`
- **Base URL:** `https://generativelanguage.googleapis.com/v1beta` (override with `GEMINI_BASE_URL`)
- **No extra Python packages:** the plugin uses the Eva Python SDK and the `httpx` client Eva already maintains.

The provider keeps `api_mode="chat_completions"` so Eva's agent loop stays OpenAI-shaped, while its native client translates each call to Google's API:

- **Interactions API** for Gemini 3 and later (including `gemini-*-latest` aliases and `gemini-helium`), Google's recommended API for them.
- **`generateContent`** for Gemini 2.x, Gemma and other ids, with native tool schemas, streaming and thought-signature replay.
- Thinking/reasoning translation, long-decode output budgets, tool-result JSON repair, retry/HTTP error guidance, and Gemini's turn-order repairs (e.g. a leading function call).

## Install

Install `google` from Eva Market or point Eva at this directory:

```bash
eva plugins install google
```

Model-provider plugins load through Eva's provider discovery; a freshly installed copy is picked up on the next provider lookup.

## Quick start — Gemini API key

1. Get a key at <https://aistudio.google.com/apikey>.
2. Set `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) in your Eva profile's `.env`, or run `eva setup` and choose Google / Gemini.
3. Select the provider and model:

```bash
eva model
```

Or configure a model directly, for example:

```bash
eva config set model.provider gemini
eva config set model.model gemini-3.6-flash
```

`GEMINI_BASE_URL` overrides the native endpoint (a Vertex express base such as `https://aiplatform.googleapis.com/v1beta1` is supported; an OpenAI-compatible `…/openai` base keeps Eva's standard OpenAI client instead of the native adapter).

The plugin refuses free-tier Gemini keys during interactive setup, because a free key cannot sustain an agent session's tool loop; enable billing on your Google Cloud project and regenerate the key if you see that notice.

## Verify

```bash
eva doctor
eva model
```

## Notes and limitations

- **Google AI Ultra account sign-in is not available in this SDK version.** The Eva model-provider SDK (`ModelServices`) exposes declared secrets and package storage, but no OAuth client service; the legacy account flow also needed an allowlisted Google desktop client and DPoP-bound token exchange that the plugin SDK does not expose. Use the Gemini API key path above.
- Per-model `providers.gemini.gemini_api` config overrides (`interactions` / `generate_content` / `auto`) are not readable from the SDK model-provider services; calls use the automatic routing (Interactions for Gemini 3+, `generateContent` for 2.x and other ids).
- Account-usage reporting for a Google AI Ultra allowance is not registered, because there is no account sign-in to read it from.

## Development

From the Eva checkout:

```bash
eva plugins manifest /path/to/plugins/google
eva plugins manifest /path/to/plugins/google --check
eva plugins validate /path/to/plugins/google --require-sdk
eva plugins doctor /path/to/plugins/google
uv run --with pytest --with httpx --no-project python -m pytest /path/to/plugins/google/tests -q
```

## License

MIT — see [LICENSE](LICENSE).
