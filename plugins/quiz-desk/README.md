# Quiz Desk

Open Trivia Database ([opentdb.com](https://opentdb.com)) trivia helper for Eva — a
first-party plugin in the `AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `quiz-desk`): `quiz_status`, `quiz_categories`, `quiz_count`, `quiz_questions`
- **CLI**: `eva quiz status | categories | count | questions`
- **API**: Open Trivia DB — `api.php`, `api_category.php`, `api_count.php`
- **Requires**: Eva `>=1.1.0`; Python standard library only; no API key, no account

## Install

```bash
eva plugins install quiz-desk --enable
```

The plugin works out of the box; Open Trivia DB is keyless.

## Tools

### `quiz_status`

No arguments and no network request. Reports the source, endpoints, effective
limits, settings, known-category snapshot, rate limit and licence notes:

```json
{
  "ok": true,
  "provider": "Open Trivia DB",
  "source": "https://opentdb.com",
  "docs": "https://opentdb.com/api_config.php",
  "endpoints": {
    "questions": "https://opentdb.com/api.php",
    "categories": "https://opentdb.com/api_category.php",
    "count": "https://opentdb.com/api_count.php"
  },
  "encoding": "Default HTML entities (decoded with html.unescape); verified live 2027-01-02. Open Trivia DB also documents encode=url3986.",
  "limits": {
    "min_amount": 1,
    "default_amount": 5,
    "max_amount": 10,
    "public_api_max_amount": 50,
    "difficulties": ["easy", "medium", "hard"],
    "types": ["multiple", "boolean"],
    "default_type": "multiple",
    "category_id_optional": true,
    "token_sessions_used": false,
    "cached": false
  },
  "request_timeout_seconds": 15,
  "known_categories": {
    "count": 24,
    "id_min": 9,
    "id_max": 32,
    "verified": "2027-01-02",
    "note": "Snapshot of api_category.php on 2027-01-02; call quiz_categories for the live list."
  },
  "rate_limit": "…",
  "license": "…"
}
```

`known_categories` is a dated snapshot (24 categories, ids 9–32, verified on
2027-01-02); run `quiz_categories` for the live list.

### `quiz_categories`

Calls `GET https://opentdb.com/api_category.php` and returns:

```json
{
  "ok": true,
  "provider": "Open Trivia DB",
  "count": 24,
  "categories": [{"id": 9, "name": "General Knowledge"}],
  "note": "…"
}
```

Categories are normalized to `{id, name}`, HTML-entity decoded, and sorted by id.
Use an `id` as `category_id` for `quiz_questions` or `quiz_count`.

### `quiz_count`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `category_id` | int | required | Category id from `quiz_categories` |

Calls `GET https://opentdb.com/api_count.php?category=<id>` and returns
`{ok, provider, category_id, total, easy, medium, hard, note}`. An unknown category
id makes Open Trivia DB answer with an empty body; that is reported as a tool error
(`invalid_response`) explaining the category may not exist.

### `quiz_questions`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `amount` | int \| null | setting `default_amount` (5) | Questions to request, 1–`max_amount` (10) |
| `category_id` | int \| null | `null` | Optional category id; omit for any category |
| `difficulty` | `easy` \| `medium` \| `hard` \| null | `null` | Optional difficulty; omit for any |
| `type` | `multiple` \| `boolean` | `multiple` | Question type |

Calls `GET https://opentdb.com/api.php?amount=&category=&difficulty=&type=` (no
session token; filters are omitted when not supplied) and returns:

```json
{
  "ok": true,
  "provider": "Open Trivia DB",
  "questions": [
    {
      "question": "What's the capital of \"France\"?",
      "correct_answer": "Paris",
      "incorrect_answers": ["Lyon & Co", "Marseille", "Nice"],
      "all_answers": ["Marseille", "Paris", "Nice", "Lyon & Co"],
      "category": "General Knowledge",
      "difficulty": "easy",
      "type": "multiple"
    }
  ],
  "count": 1,
  "note": "Questions from Open Trivia DB (https://opentdb.com); user-contributed, available under CC BY-SA 4.0 per opentdb.com (checked 2027-01-02), and may contain errors."
}
```

- Text fields (`question`, `correct_answer`, `incorrect_answers`, `category`,
  `difficulty`, `type`) are decoded from the API's default HTML entities with
  `html.unescape` and whitespace-normalized.
- `all_answers` is a shuffled permutation of `[correct_answer, *incorrect_answers]`
  using `random.SystemRandom().shuffle`; `incorrect_answers` keeps the API order.
- `count` is the number of normalized questions returned. If the API returns fewer
  than requested, `note` says so.
- `amount` defaults to the `default_amount` setting when omitted and is validated
  against `max_amount`.

#### Response codes and errors

Open Trivia DB returns HTTP 200 with a `response_code` field. Non-zero codes and
transport failures come back as a `ToolError` with `details.reason` (plus
`response_code` when the API supplied one):

| `response_code` | `reason` | Meaning |
|---|---|---|
| 0 | — | Success |
| 1 | `no_results` | Not enough questions match the query |
| 2 | `invalid_parameter` | Invalid parameter passed to the API |
| 3 | `token_not_found` | Session token not found (quiz-desk never sends one) |
| 4 | `token_empty` | Session token exhausted (quiz-desk never sends one) |
| 5 | `rate_limited` | Too many requests — about one per 5 seconds per IP |

Other `reason` values: `invalid_amount`, `invalid_category`, `invalid_difficulty`,
`invalid_type`, `invalid_url`, `invalid_response`, `empty_response`,
`response_too_large`, `network_error`, `http_error`, `rate_limited` (HTTP 429),
`internal_error`.

## CLI

```bash
eva quiz                                                              # usage
eva quiz status [--json]
eva quiz categories [--json]
eva quiz count --category-id ID [--json]
eva quiz questions [--amount N] [--category-id ID] \
  [--difficulty easy|medium|hard] [--type multiple|boolean] [--json]
```

Errors exit `1` with an `✗ …` line.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request timeout, clamped to 5–120 |
| `default_amount` | `5` | Questions requested when `amount` is omitted, clamped to 1–`max_amount` |
| `max_amount` | `10` | Upper bound for `amount`, clamped to 1–10 |

`max_amount` is capped at 10 by design even if configured higher; `quiz-desk` never
requests more than 10 questions per call (well under the public API's documented
50-per-call maximum).

## Live verification (2027-01-02)

Checked against the live service on 2027-01-02:

- `GET https://opentdb.com/api_category.php` → HTTP 200, 24 categories with ids
  9–32 (first: 9 General Knowledge; last: 32 Entertainment: Cartoon & Animations).
- `GET https://opentdb.com/api_count.php?category=9` → HTTP 200:
  `{"category_id":9,"category_question_count":{"total_question_count":469,"total_easy_question_count":215,"total_medium_question_count":177,"total_hard_question_count":77}}`.
- `GET https://opentdb.com/api.php?amount=2&category=9&difficulty=easy&type=multiple`
  → HTTP 200, `response_code: 0`; question text contained default HTML entities
  (for example `What&#039;s`, `&quot;`) in unencoded mode.
- `GET https://opentdb.com/api.php?amount=2&category=9&encode=url3986` → HTTP 200,
  percent-encoded UTF-8 (for example `%20`, `%22`), confirming the alternative
  `encode=url3986` mode. The plugin uses the default mode and decodes HTML entities.
- `GET https://opentdb.com/api.php?amount=1&category=999` → HTTP 200 with
  `response_code: 1` (unknown category behaves as "no results").
- `GET https://opentdb.com/api.php?amount=1&category=9&difficulty=impossible` →
  HTTP 200 with `response_code: 2`.
- `GET https://opentdb.com/api_count.php?category=999` → HTTP 200 with an **empty
  body**; `quiz_count` maps this to an `invalid_response` tool error.
- Rapid back-to-back calls drew **HTTP 429** during testing; the documented limit
  is one request every 5 seconds per IP.

## Rate limits

Open Trivia DB's API documentation states each IP can access the API once every 5
seconds; rapid calls get HTTP 429 or `response_code` 5. `quiz-desk`:

- makes exactly one HTTP request per tool call (each tool call = one endpoint),
- performs no automatic retry and no background polling,
- keeps no cache and writes nothing to disk.

If a call fails with `rate_limited`, wait about 5 seconds before retrying.

## Data source, licence and disclosure

- **Network**: read-only HTTPS `GET` requests to `opentdb.com` only, via the Python
  standard library `urllib` with an explicit timeout and a 2 MiB response cap.
  No telemetry, no subprocesses, no background jobs, no self-updating, no caching,
  nothing written to disk. No API key or credentials are sent.
- **Encoding**: the default `api.php` response contains HTML entities; every text
  field is decoded with `html.unescape`. `api_category.php` and `api_count.php` are
  JSON with literal `&` in names and are normalized the same way.
- **Licence/attribution**: Open Trivia DB's API page
  (<https://opentdb.com/api_config.php>, checked 2027-01-02) states: *"All data
  provided by the API is available under the Creative Commons Attribution-ShareAlike
  4.0 International License."* That is **CC BY-SA 4.0**. Questions are
  user-contributed.
- **Accuracy caveat**: the trivia is user-contributed and may contain errors,
  outdated facts or ambiguity. Treat questions and answers as trivia, not as
  verified reference material; check an authoritative source before relying on an
  answer for anything important. Attribution and share-alike terms apply when
  redistributing question text.
- **No session tokens**: `quiz-desk` never requests or sends a session token, so
  repeated calls can return repeated questions.

## Tests

Fully offline (fake fetcher replaces `store.fetch_json`; `urllib.request.urlopen` is
monkeypatched for transport tests; no network, no subprocesses):

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/quiz-desk/tests -q
```

Coverage: manifest/CLI registration, status/limits and settings clamping, category
normalization/sorting/entity decoding, category counts and empty-body mapping,
question decoding/shuffling/filters, response codes 1–5 and unknown codes,
argument validation, `fetch_json` HTTPS/headers/timeout/HTTP-error/network/parse/size
handling, `ToolError` returns from handlers, TestHost tool calls and CLI output/exit
codes.

## Platform notes

Pure Python standard library; no OS-specific code. Works on Linux, macOS, Windows,
FreeBSD, NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object and tool declarations |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | Settings, validation, Open Trivia DB requests and normalization |
| `cli.py` | `eva quiz …` formatting |
| `tests/` | Offline tests and test support module |
