# Holographic — local fact-store memory for Eva

Holographic is a first-party Eva SDK memory-provider plugin converted from
[itpartypattaya/hermes-plugin-holographic](https://github.com/itpartypattaya/hermes-plugin-holographic) (MIT,
original plugin by dusterbloom). It gives Eva a local, structured long-term memory:

- **SQLite + FTS5** fact store under the profile's plugin data directory, with keyword search that matches
  word forms (Snowball stemmers + bundled dictionaries for English, Russian, Spanish, French, Portuguese,
  Indonesian, German, Hindi, Arabic, Bengali, Italian, Turkish, Polish, Dutch, Estonian, Finnish, plus
  Ukrainian, Belarusian, Swahili, Hausa, Yoruba, Somali, Zulu, Afrikaans, Amharic and Tigrinya; Chinese,
  Japanese, Korean and Thai by character n-grams).
- **Trust scores**, entities with aliases, a fact history (change / end / correct / revert / forget / merge),
  duplicate/conflict hints, optional auto-extraction of stated preferences and decisions, and optional
  HRR (holographic reduced representation) compositional recall.
- **No network, no API key and no model calls by default.** Search by meaning (`embeddings`) and
  cross-encoder rescoring (`rerank`) are optional and off unless switched on.

Adapted from `itpartypattaya/hermes-plugin-holographic` (MIT). The original `LICENSE` and the bundled
language-data licences in `LICENSES/` are kept unchanged.

## Requirements

- Eva with the Python SDK (`requires_hermes: ">=1.1.0"`).
- Python 3.11+ with SQLite FTS5 (included in the Python builds Eva uses).
- **Optional** `snowballstemmer>=2.2,<4` — pure Python, installs on NetBSD/FreeBSD/Linux/macOS/Windows.
  Without it, words compare exactly; Arabic and Bengali keep their built-in light stemmers.
- **Optional** `numpy>=1.26,<3` — needed only for HRR vectors and search-by-meaning. There is no NetBSD
  wheel and it does not build from source on this host (needs ninja/scikit-build-core). On NetBSD/FreeBSD
  install the pkgsrc/ports package instead:

  ```sh
  pkgin install py314-numpy     # NetBSD
  pkg install py311-numpy       # FreeBSD
  ```

  The plugin loads numpy lazily on first use and appends `/usr/pkg/lib/pythonX.Y/site-packages` (NetBSD) or
  `/usr/local/lib/pythonX.Y/site-packages` (FreeBSD) to the end of `sys.path` when the venv has no numpy.
  **Without numpy, FTS5 keyword recall and all tools still work**; HRR/structural recall and
  search-by-meaning stay off and say so in `fact_store stats` / the system prompt line.

## Install and enable

```sh
eva plugins install <catalog-name-or-git-url> --enable
# or from a local checkout:
eva plugins install file:///srv/eva-market/plugins/holographic --ref <sha> --enable
```

A memory provider is selected by `memory.provider`, not by the general plugin list:

```sh
eva config set --force memory.provider holographic
```

(`eva plugins install ... --enable` asks and sets it for you.) New sessions use it. To go back to Eva's
built-in memory: `eva config set --force memory.provider default`.

## Settings

Settings are declared in `plugin.yaml` `config_schema`; Eva stores them under
`plugins.entries.holographic.settings` in the profile's `config.yaml`:

```sh
eva config set --force plugins.entries.holographic.settings.auto_extract true
eva config set --force plugins.entries.holographic.settings.embeddings on
eva config set --force plugins.entries.holographic.settings.embedding_key_env OPENAI_API_KEY
```

They also appear in the Desktop Plugins settings form. The old community plugin's
`plugins.hermes-memory-store` section is read as a fallback, so existing config keeps working.
`eva memory setup holographic` / the Desktop config panel use `get_config_schema()`, `save_config()`,
`read_config_fields()` and `write_config_fields()`; `save_config` writes the same
`plugins.entries.holographic.settings` block (needs `ruamel.yaml` or PyYAML in the plugin environment,
which Eva ships).

The full key list and descriptions are in `plugin.yaml`. The important ones:

| Key | Default | Meaning |
| --- | --- | --- |
| `db_path` | `$HERMES_HOME/plugin-data/holographic/memory_store.db` | SQLite file; set to `$HERMES_HOME/memory_store.db` to reuse a legacy store. |
| `scope` | `profile` | `profile`, or a separate store per `user`, `chat` or `thread` (under `holographic-users/` / `holographic-chats/` next to the DB). |
| `auto_extract` | `false` | Store user sentences stating a preference or decision after turns. |
| `default_trust`, `min_trust_threshold`, `temporal_decay_half_life` | `0.5`, `0.3`, `0` | Trust scoring and decay. |
| `hrr_dim`, `hrr_weight` | `1024`, `0.3` | HRR vectors (need numpy). |
| `prefetch_min_coverage`, `prefetch_repeat_turns`, `prefetch_line_chars`, `prefetch_max_tokens`, `prefetch_max_hints`, `prefetch_skip_phrases`, `prefetch_presence_gate` | `0.3`, `6`, `600`, `0`, `0`, `[]`, `false` | Recall-before-turn tuning. |
| `recall_indicator`, `recall_source`, `recall_history`, `recall_workspace`, `feedback_hint` | `true`, `off`, `true`, `false`, `false` | Recall block annotations and indicator. |
| `compact_tools` | `false` | Shorter `fact_store` / `fact_feedback` tool descriptions (about 2.4 KB instead of 9 KB; `action: help` gives the full text). |
| `embeddings` | `off` | Search by meaning: sends fact texts, non-trivial messages and searches to the configured embeddings endpoint. |
| `embedding_url`, `embedding_model`, `embedding_key_env` | OpenAI defaults | OpenAI-compatible endpoint, model and the **name** of the env var holding its key. |
| `embedding_dimensions`, `embedding_timeout`, `embedding_min_score`, `embedding_floor_admits`, `embedding_prefetch_facts`, `embedding_weight`, `embedding_space`, `embedding_catch_up_seconds` | see manifest | Optional embeddings tuning. |
| `embedding_fallback_url` / `_model` / `_key_env` | empty | Spare endpoint serving the same model, used while the first cannot answer. |
| `embedding_reserve_url` / `_model` / `_key_env` | empty | Reserve model with vectors of its own. |
| `rerank` | `off` | Cross-encoder rescoring of the recall candidate pool (offline-safe when pointed at a local model server; URL is `rerank_url`). |
| `rerank_url`, `rerank_model`, `rerank_top_k`, `rerank_weight`, `rerank_window`, `rerank_scale`, `rerank_timeout` | local defaults | Reranker settings; no credential is sent. |
| `experience`, `experience_trace` | `off` | Opt-in local task-outcome journal (`fact_experience`). |
| `bridge_received` | `{}` | Opt-in fact bridge received stores (per pair; owner-only, private chats). |
| `mirror_memory_writes`, `cron_writes`, `graph_expansion`, `absolute_dates`, `prefetch_clause_coverage` | see manifest | Other switches (all default to the upstream behaviour). |

## Tools the model sees

The MemoryProvider contract offers these through `get_tool_schemas()` / `handle_tool_call()`, and
`fact_store` / `fact_feedback` are also declared as `@plugin.tool` (toolset `holographic`) so the
general SDK surface, `manifest`, `validate` and `doctor` see them; their handlers build a provider
from the calling `ToolCall`'s `services.settings` / `services.data_dir` and work if called directly.
At runtime the memory manager injects the provider's schema tools:

- `fact_store` — `add`, `search`, `probe`, `related`, `reason`, `contradict`, `update`, `change`, `end`,
  `correct`, `revert`, `forget`, `merge`, `history`, `remove`, `list`, `stats`, `export`, `review`,
  `entities`, `alias`, `rename`, `delete_entity`, `split`, `rebuild_entities`, `enrich`.
- `fact_feedback` — `helpful`, `unhelpful`, `confirmed`.
- `fact_experience` — only when `experience` is `on`.
- `fact_bridge` — only when a `bridge_received` pair has `send_from`.

`manifest --check` / `validate` see `fact_store` and `fact_feedback` in the manifest's `provides_tools`.

## Disclosure

**Local storage.** One SQLite database per profile at
`$HERMES_HOME/plugin-data/holographic/memory_store.db` by default (equals Eva's `services.data_dir` for this
plugin), or at `db_path`. With `scope: user` / `chat` / `thread`, per-identity files live in
`holographic-users/` or `holographic-chats/` beside it. The legacy config section
`plugins.hermes-memory-store` and an explicitly configured `$HERMES_HOME/memory_store.db` continue to work.
Each fact version records provenance (platform, chat type, chat/thread id, session id, author id/display
name, origin said/confirmed/inferred; never chat titles); recall hides the source unless `recall_source:
short`. `forget` deletes facts, versions, vectors, sources and confirmations and keeps only keyed HMAC
tombstones; `delete_entity` removes names/aliases/links (never facts) with keyed name tombstones; both
rewrite the file so freed pages keep no copy.

**Network — off by default.**

- `embeddings: on` sends fact texts, non-trivial messages and `fact_store` search queries to the
  OpenAI-compatible endpoint in `embedding_url` (HTTPS; plain HTTP only to localhost/private/local names),
  with a Bearer token whose variable name is `embedding_key_env` (default `OPENAI_API_KEY`). The key is
  read from the process environment, or the profile's `.env` file when the environment lacks it; it is
  never written to config or logs. Redirects are not followed. Secret-looking texts and non-recallable
  facts are screened out. Vectors are stored in the same SQLite file and dropped when the option is
  switched off. The spare/reserve endpoints (`embedding_fallback_*`, `embedding_reserve_*`) receive the
  same texts when configured.
- `rerank: on` sends the user's message and up to `rerank_top_k` (40) candidate fact texts to the
  Cohere-shaped endpoint in `rerank_url` (default `http://127.0.0.1:8080/v1/rerank`) with no credential
  and no redirects; secret-looking texts are screened out, nothing returned is stored, and a failure pauses
  the endpoint and keeps the first-stage order.
- `bridge_received` (absent/empty by default) reads a separate store under
  `$HERMES_HOME/holographic-bridge/<pair>.db` only for the configured owner in private chats.
- No subprocesses, no telemetry, no other network calls. Debug logs carry fact ids and scores, never text.

**Optional journal.** `experience: on` records bounded local task outcomes (`fact_experience`) for 30 days
(max 1000 attempts per store); `experience_trace: on` adds candidate/stage ids. Forgetting a referenced
fact removes its dependent attempts.

## SDK conversion notes

- The plugin exports `plugin = Plugin()` and registers `plugin.memory(_make_provider)` — each memory manager
  gets a fresh `HolographicMemoryProvider` (the SDK's multiplexing contract). No `register(ctx)` remains.
- All Eva/core imports were removed (`agent.*`, `hermes_cli.*`, `hermes_constants`, `tools.registry`,
  `utils`, `plugins.memory.config_schema`, `session_rules`, `hermes_time`). The old `config_schema.py`
  desktop panel was dropped in favour of `plugin.yaml` `config_schema`; the compaction/skill helpers
  auto-extract used were copied locally; timezone comes from `timezone` in `config.yaml` (or
  `HERMES_TIMEZONE`/`EVA_TIMEZONE`); the secret lookup is environment then profile `.env`.
- **SDK gap:** `plugin.memory(factory)` gives the factory no `Services` object, so a memory provider
  cannot call `services.settings` / `services.data_dir` / `services.secrets` at construction or in
  `initialize()`. The provider reads the same profile `config.yaml` keys that `services.settings` exposes
  (`plugins.entries.holographic.settings`, with the legacy section as fallback), uses
  `plugin-data/holographic` (what `services.data_dir` resolves to for this plugin id), and reads keys
  from the process environment / profile `.env`. `HolographicMemoryProvider(settings=...)` accepts a
  `SettingsService`-like object when a caller has one (tests do).
- `numpy` and `snowballstemmer` are imported lazily/optionally; `validate`, `doctor` and listing work
  without either, and FTS5 recall works without numpy.

## Tests

From the Eva checkout (offline, no network):

```sh
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/holographic/tests -q
```

The suite loads the package by path as `hermes_plugin_holographic` (upstream test imports), uses
`FakeServices`/`TestHost` for SDK wiring, and needs no numpy. With numpy available the same command works;
the upstream language/HRR suites are not shipped here (they require numpy).

## Documentation

- [docs/history.md](docs/history.md) — versions, change/end/correct/revert/forget/merge, as-of search.
- [docs/memory-graph.md](docs/memory-graph.md) — optional entity-graph expansion.
- [docs/context-budget.md](docs/context-budget.md) — tool-description size and compact tools.
- [docs/experience.md](docs/experience.md) — optional task-outcome journal.
- [docs/presence-gate.md](docs/presence-gate.md) — optional presence gate.
- [docs/bridge.md](docs/bridge.md) — optional fact bridge to a PC.
- [docs/wiki-pointer-entities.md](docs/wiki-pointer-entities.md) — wiki pointer entities.

Upstream attribution: this package is adapted from `itpartypattaya/hermes-plugin-holographic` (MIT),
which itself descends from the original holographic plugin by dusterbloom. Bundled language dictionary
sources and licences are in `LICENSES/`.
