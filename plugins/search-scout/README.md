# search-scout

Eva plugin `search-scout` — federated web and news search across Tavily, Brave Search and Perplexity, plus a Perplexity-only synthesized answer tool. See `plugin.yaml`. Tests: `uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/search-scout/tests -q`.

## Tools and CLI

| Tool | CLI | Purpose |
|---|---|---|
| `search_status` | `eva search status [--json]` | Configured providers, key sources, Perplexity model, limits and last-check notes. No network, no secrets. |
| `search_web` | `eva search web QUERY [--providers tavily,brave,perplexity] [--limit N] [--freshness day\|week\|month\|year] [--json]` | Federated web search. `limit` 1–20 (default 10). |
| `search_news` | `eva search news QUERY [--days N] [--providers ...] [--limit N] [--json]` | News-biased federated search. `days` 1–365 (default 7); `limit` 1–20. |
| `search_answer` | `eva search answer QUERY [--freshness ...] [--json]` | Perplexity-synthesized answer with numbered citations. |

`search_web` and `search_news` return `results` normalized to `{provider, providers, title, url, snippet, score?, published?}`, deduped by URL and ranked with reciprocal rank fusion (k=60). `score` is the provider-native relevance score when supplied (Tavily). Perplexity's synthesized answer, when present, is in `answers.perplexity`. Each provider failure is listed in `errors` `{provider, reason, error}` with `partial: true`; the remaining providers still return results. If every queried provider fails, or no key is configured, the tools return a `ToolError` (`missing_key`, `all_failed`, `auth`, `rate_limited`, `plan_limit`, `invalid_arguments`, `bad_upstream_response`, `network`).

## Keys and settings

All keys are optional individually; any configured subset works. Keys come from the plugin settings or the profile secret/environment, are never logged or echoed, and are redacted from error messages. Request URLs never carry credentials.

| Setting | Env | Default | Notes |
|---|---|---|---|
| `tavily_api_key` | `TAVILY_API_KEY` | `""` | Sent as `Authorization: Bearer`. |
| `brave_api_key` | `BRAVE_API_KEY` | `""` | Sent as `X-Subscription-Token`. |
| `perplexity_api_key` | `PERPLEXITY_API_KEY` | `""` | Sent as `Authorization: Bearer`. |
| `perplexity_model` | — | `sonar` | Sent to Perplexity `/chat/completions`. |
| `request_timeout_seconds` | — | `20` | Per request, clamped 5–60. |

## Provider shapes (checked 2027-01-02)

- **Tavily** — `POST https://api.tavily.com/search` with `Authorization: Bearer <key>`. Body: `query`, `topic` (`general` or `news`), `search_depth: basic`, `max_results` 1–20, `include_published_date: true`; web freshness uses `time_range` (`day|week|month|year`), news uses `start_date` (`YYYY-MM-DD`). Results come from `results[]` (`title`, `url`, `content`, `score`, `published_date`).
- **Brave Search** — `GET https://api.search.brave.com/res/v1/web/search` and `/res/v1/news/search` with `X-Subscription-Token`. Query: `q`, `count` 1–20, `extra_snippets=false`, `freshness` (`pd|pw|pm|py` or custom `YYYY-MM-DDtoYYYY-MM-DD`), and `text_decorations=false` for web. Web results come from `web.results[]`; news results from `results[]`; snippet from `description`, published from `page_age`/`age`.
- **Perplexity** — `POST https://api.perplexity.ai/chat/completions` with `Authorization: Bearer <key>` and `{model, messages, stream: false, search_recency_filter?}`. Answer from `choices[0].message.content`; sources from `search_results[]` and `citations[]`. `citations` order is preserved in `search_answer` so inline `[n]` markers map to citation `index`.

### Verified vs unverified

Unauthenticated live probes on 2027-01-02 confirmed all three endpoints exist and their auth headers are required: Tavily returned HTTP 401 `detail.error`; Brave returned HTTP 422 `VALIDATION` naming the missing `x-subscription-token` header for both web and news; Perplexity returned HTTP 401 `invalid_api_key`. Authenticated 200 response bodies were **not** exercised (no keys in this checkout); normalizers follow the provider docs and are covered offline against documented fixtures.

### Caveats

- **Perplexity migration:** current Perplexity docs recommend the Agent API (`POST /v1/agent`) and state Sonar Chat Completions support ended 2026-09-27, with synchronous `/chat/completions` requests still working while being reformulated by model. If `sonar` or another configured `perplexity_model` is rejected, the provider error is reported in `errors` while other providers still return results. Update `perplexity_model` if Perplexity changes model ids.
- **Brave plans:** News Search requires a plan that includes it; otherwise Brave returns HTTP 400 `OPTION_NOT_IN_PLAN` or 403 `API_KEY_NOT_GRANTED`, surfaced per provider.
- **Tavily credits:** `search_depth: basic` uses 1 API credit per request; `include_answer`/`include_raw_content` are disabled.
- **Privacy:** queries leave the machine to the selected providers (Tavily, Brave, Perplexity) under their terms and retention policies. Don't send secrets or sensitive personal data; cite source URLs and verify claims, especially Perplexity's AI-synthesized answers.
- No telemetry, no subprocesses, no extra dependencies; stdlib `urllib` only with fixed HTTPS URLs and per-request timeouts.
