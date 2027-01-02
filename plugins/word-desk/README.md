# word-desk

Eva plugin `word-desk` — keyless dictionary, thesaurus, rhymes and autocomplete (toolset `word`): `word_status`, `word_define`, `word_related`, `word_suggest`, plus the `eva word status|define|related|suggest` CLI. See `plugin.yaml`.

## Sources (verified 2027-01-02)

Two free public APIs, no API key required today; production transport is stdlib `urllib` only.

- **Free Dictionary API** — `GET https://api.dictionaryapi.dev/api/v2/entries/en/{word}` → JSON array of entries with `word, phonetic, phonetics[{text, audio, ...}], meanings[{partOfSpeech, definitions[{definition, example?, synonyms[], antonyms[]}], synonyms[], antonyms[]}], license, sourceUrls`.
  - `/entries/en/serendipity` → HTTP 200 with one entry, phonetic `/ˌsɛɹ.ənˈdɪp.ɪ.ti/`, audio URLs under `api.dictionaryapi.dev/media/...`, license `CC BY-SA 4.0`, `sourceUrls` Wiktionary.
  - `/entries/en/happy` → HTTP 200 with one entry, `phonetic: "/ˈhæpi/"`, 3 meanings (adjective 8 definitions, noun 1, verb 2).
  - `/entries/en/zzzznotawordxyz` → **HTTP 404** `{"title":"No Definitions Found","message":"Sorry pal, we couldn't find definitions for the word you were looking for.","resolution":"..."}`.
  - No auth header was required; `https://dictionaryapi.dev/` publishes no numeric rate limit.
- **Datamuse** — `GET https://api.datamuse.com/words` and `/sug` → JSON list of `{word, score?, numSyllables?, tags?}` rows.
  - `/words?rel_syn=happy&max=5` → HTTP 200 `[{word:"blessed",score:1001}, ...]` (5 rows); `rel_ant=happy&max=3` → `sad`, `distressed`, `unhappy`; `rel_rhy=orange&max=3` → `[{word:"door hinge",score:6,numSyllables:2}]` (multi-word); `ml=serendipity&max=3` → `luck`, `godsend`, `trouvaille`; `sp=seren*&max=3` → `serenity`, `serene`, `serendipity`.
  - `/sug?s=seren&max=5` → HTTP 200 `[{word:"serenity",score:224065}, ...]`. Unknown queries return HTTP 200 `[]`.
  - **Key deadline:** Datamuse's API page says that starting **2027-02-01** an API key will be required in all requests, limited to 100,000 requests/day per key; until then keyless use is allowed up to 100,000 requests/day and may be throttled beyond. Datamuse has not published how clients should send a key, so this plugin sends none (it does not guess a parameter/header). `word_related` and `word_suggest` will likely fail after that date until Datamuse documents the key mechanism and the plugin is updated.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `word_status` | none | `{ok, plugin, keyless, sources, attribution, disclaimer, timeout_seconds, limits, endpoints, caveats, verified, verified_notes, notes}`. No network. |
| `word_define` | `word` (single word), `limit?` (1-10 definitions per part of speech, default 3) | `{ok, service, word, phonetic?, audio?, meanings:[{part_of_speech, definitions:[{definition, example?, synonyms?}]}], source_urls?, source, attribution, disclaimer, request_url}`. |
| `word_related` | `word`, `kind?` (`synonyms|antonyms|rhymes|means_like`, default `synonyms`), `limit?` (1-20, default 10) | `{ok, service, word, kind, count, results:[{word, score?}], source, attribution, disclaimer, request_url, note?}`. |
| `word_suggest` | `prefix`, `limit?` (1-10, default 5) | `{ok, service, prefix, count, results:[{word, score?}], source, attribution, disclaimer, request_url, note?}`. |

- **Word validation.** `word_define`/`word_related` accept 1-64 ASCII letters, hyphens or apostrophes starting with a letter (`well-known`, `can't`); `word_suggest` applies the same rule to `prefix`. Input is lower-cased for lookup; multi-word phrases are rejected (`invalid_word` / `invalid_prefix`).
- **Define normalization.** Entries are merged by `partOfSpeech` across the response array; `limit` caps definitions per part of speech (not total). Empty examples/synonyms, missing `phonetic`/`audio` and missing `source_urls` are omitted; `source_urls` are deduped. HTTP 404 (or an empty 200 array) becomes `ToolError` `not_found`. No offensive-content filtering is applied or claimed.
- **Related mapping.** `synonyms→rel_syn`, `antonyms→rel_ant`, `rhymes→rel_rhy`, `means_like→ml` on Datamuse `/words`. Results are trimmed to `limit`; `score` is kept only when Datamuse returns a finite number (some items, e.g. some rhymes, omit it) and is a ranking value only. Empty lists are successful (`count: 0`) with a `note`, not errors. `means_like`/`rhymes` can include multi-word phrases.
- **Suggest.** `word_suggest` calls `/sug?s=<prefix>&max=<limit>`; Datamuse may return spell-corrections or semantically similar terms, so results need not start with the prefix. `score` optional as above.
- **Errors.** All handlers return `hermes_sdk.ToolError` (never raise) with `details.reason`: `invalid_word`, `invalid_prefix`, `invalid_kind`, `invalid_limit`, `not_found`, `rate_limited` (with `details.status` and `details.retry_after` when sent), `invalid_request`, `http_error`, `network_error`, `response_too_large`, `invalid_response`, `invalid_url`, `internal_error`.

## Caveats

- **Not authoritative.** Definitions are community/Wiktionary-derived and can be incomplete, dated, regional or wrong; synonyms/rhymes are WordNet-based or statistical and may not fit every register. Verify legal, medical, technical or publishing usage with a recognised dictionary/style guide.
- **Licensing.** Each Free Dictionary API entry carries `license`/`sourceUrls` (often Wiktionary CC BY-SA 4.0). The plugin returns `source_urls` but does not verify or enforce licence terms; check attribution/share-alike obligations before republishing.
- **Datamuse key deadline (2027-02-01).** See above — keyless works as of 2027-01-02, but Datamuse requires an API key from 2027-02-01 and the key-sending mechanism is unpublished, so related/suggest will likely stop working after that date until updated.
- **No offensive-content filtering.** Definitions, examples, synonyms and suggestions are passed through verbatim from upstream and may include offensive, vulgar, slang or sensitive wording. The plugin does not filter, rate or censor results and makes no filtering claim.
- **No SLA.** Both upstreams are free third-party services; occasional 429/5xx, latency and coverage variation are possible. Audio/source URLs point to external sites and are not fetched or verified.
- **Network.** Production transport is stdlib `urllib` only: read-only HTTPS GETs to `api.dictionaryapi.dev` and `api.datamuse.com` with `User-Agent: EvaWordDesk/0.1 (contact@example.invalid)`, per-request timeout (5-120 s, default 20), 2 MiB response cap. No telemetry, subprocesses, extra dependencies or disk writes.

## CLI

`eva word status [--json]`
`eva word define <word> [--limit N] [--json]`
`eva word related <word> [--kind synonyms|antonyms|rhymes|means_like] [--limit N] [--json]`
`eva word suggest <prefix> [--limit N] [--json]`

Failures exit 1 with `✗ …`; `--json` prints the full payload. The CLI `word` command was checked statically against existing plugin CLI names and built-in `hermes_cli` command names; no conflict was found.

## Tests

```sh
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/word-desk/tests -q
```

Offline only: tests monkeypatch `store.fetch_json` for endpoint behavior and `urllib.request.urlopen` for transport behavior (headers, 404/429/Retry-After, size cap, invalid JSON, blocked URLs); no network in tests.
