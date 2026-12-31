# GitHub Copilot

Use your GitHub Copilot subscription as an Eva model provider. One plugin, two providers:

| Provider | What it talks to | Sign-in |
|---|---|---|
| `copilot` (aliases `github-copilot`, `github-models`, `github-model`, `github`) | The Copilot API (`api.githubcopilot.com`, business/enterprise `api.<plan>.githubcopilot.com`, GitHub Models at `models.github.ai`) with your GitHub account | `COPILOT_GITHUB_TOKEN` / `GH_TOKEN` / `GITHUB_TOKEN`, or `eva auth add copilot --api-key <token>` |
| `copilot-acp` (aliases `github-copilot-acp`, `copilot-acp-agent`) | Your installed [GitHub Copilot CLI](https://github.com/github/copilot-cli), driven over ACP (`copilot --acp --stdio`) | The CLI's own `copilot login` (or a supported token in `COPILOT_GITHUB_TOKEN` / `GH_TOKEN` / `GITHUB_TOKEN`) |

Both profiles are declared through the Eva Python plugin SDK (`kind: model-provider`,
`plugin.model_provider(factory)`); `copilot-acp` uses the SDK's built-in ACP client
(`ExternalProcess(acp=AcpOptions(...))`), so Eva's `plugins.isolation: host` mode runs both
profiles in the plugin host. Requires Eva 1.1.0 or later.

## Install

```bash
eva plugins install github-copilot --enable
```

Or, from a checkout: `eva plugins validate <dir> --require-sdk`, `eva plugins doctor <dir>`, then
copy the directory into `$HERMES_HOME/plugins/github-copilot` and `eva plugins enable github-copilot`.

## Sign in

**`copilot`:** put a GitHub token in one of these declared secrets (the first supported one wins,
in the Copilot CLI's order):

| Env var | Notes |
|---|---|
| `COPILOT_GITHUB_TOKEN` | Copilot's own token variable. Setting it marks the home as having chosen Copilot, so the model picker may read the live account catalog. |
| `GH_TOKEN` | Shared with other GitHub tools. |
| `GITHUB_TOKEN` | Shared with other GitHub tools. |

Or `eva auth add copilot --api-key <token>` stores a token in Eva's credential pool; when Eva
routes a request through `copilot`, the plugin exchanges that pooled token for a Copilot API token
(`prepare_pool_entry`).

Supported token types: OAuth `gho_*`, GitHub App `ghu_*`, fine-grained PAT `github_pat_*` with the
Copilot Requests permission. Classic PATs (`ghp_*`) are rejected by the Copilot API (and by
`eva model`'s key check). `COPILOT_API_BASE_URL` overrides the API base URL; on GitHub Enterprise
Cloud set `COPILOT_GH_HOST` to `<enterprise>.ghe.com` so the token exchange runs on
`api.<enterprise>.ghe.com` and the API falls back to `copilot-api.<enterprise>.ghe.com`.

`GH_TOKEN` and `GITHUB_TOKEN` are shared with other GitHub tools, so the plugin's ambient paths
(the picker's live catalog and credential-pool seeding) contact GitHub only when
`COPILOT_GITHUB_TOKEN` is set or a user-started Copilot flow is active; a home holding only
`GH_TOKEN` shows the curated model list and seeds the raw token without an exchange. When Eva
actually resolves Copilot credentials (`eva status`, `eva model`, a request), the token is
exchanged for a Copilot API token at `api.github.com/copilot_internal/v2/token`.

**`copilot-acp`:** install the CLI (`npm install -g @github/copilot`) and run `copilot login`.
Eva starts `copilot --acp --stdio` per request; point it elsewhere with `HERMES_COPILOT_ACP_COMMAND`
(or `COPILOT_CLI_PATH`) and `HERMES_COPILOT_ACP_ARGS`. The profile's declared token variables are
passed to the child process (`acp_keep_env`); every other Eva secret is stripped.

## Premium requests

Copilot reads the `x-initiator` header to tell a request you started (`user`) from an agent
follow-up (`agent`). By design, `copilot` sends `x-initiator: agent` on every request, except the
first request of a user turn on the exact host `api.githubcopilot.com` (and GitHub Models,
`models.github.ai`), which says `user`. Accounts whose token exchange hands out a plan host
(`api.individual.`, `api.business.` or `api.enterprise.githubcopilot.com`) send `agent` on every
request.

## HTTP protocol selection

When Eva passes an API key to the per-model hook (runtime resolution and `/model`), the plugin uses
that account's catalog `supported_endpoints`: an exclusive HTTP `/responses` or `/chat/completions`
endpoint wins over the model-name default. If both are advertised, GPT-5+ keeps Responses except
`gpt-5-mini`, `mai-code-*` models also prefer Responses, and other families keep Chat Completions.
Claude does not switch to the native Anthropic adapter just because the catalog advertises
`/v1/messages`.

Eva's keyless hooks (direct agent init, auxiliary clients and fallback) must not perform I/O or
borrow another account's catalog. They normalize model aliases and use offline defaults: GPT-5+
except `gpt-5-mini`, `mai-code-*`, and Grok use Responses; other families use Chat Completions.
Unknown Responses-only models need credentialed resolution or an explicit `api_mode:
codex_responses` on those keyless paths.

## What the SDK port changed

The plugin was rewritten for Eva's Python plugin SDK (`hermes_sdk.providers.ProviderProfile` and
`hermes_sdk.models`); it imports nothing from Eva's core modules. Capabilities kept:

- Both provider ids, aliases, display names, picker/group metadata, registry row placement, and the
  model-picker catalog / curated fallback list.
- `copilot`: token validation, the GitHub → Copilot token exchange (endpoints.api / proxy-ep / GHE
  hosts), per-model `api_mode`, editor/initiator/vision headers, `max_tokens_param`,
  catalog-clamped reasoning efforts and payloads, Responses-route replay carriers and the
  stale-credential (403 forbidden / 400 integrator) refresh path, credential-pool seeding and
  `prepare_pool_entry`, account usage for `/usage`, `/models` probe, context windows and id
  normalization.
- `copilot-acp`: the ACP CLI launch spec (env overrides kept), env-token sign-in evidence,
  Accounts-card status, shared account catalog for the picker, context windows, id normalization,
  install/login hints.

Dropped, because the SDK has no seam for it (the plugin imports only public `hermes_sdk` API):

- **In-app GitHub device-code sign-in** (`start_device_login` / `poll_device_login` /
  `save_device_login`) and the plugin's own `eva model` setup flow / `eva auth add copilot`
  `auth_handler`. A model-provider package's `services.secrets` is read-only (no `.set`), so the
  plugin cannot persist a device-flow token, and it cannot prompt with Eva's model picker. Sign in
  by setting `COPILOT_GITHUB_TOKEN` (or another token var) or with
  `eva auth add copilot --api-key <token>`; `eva model` uses the generic API-key flow, which still
  calls the profile's `validate_setup_api_key`.
- **Reading the credential pool directly** (`agent.credential_pool`): pool-only status is not
  visible to `account_status`, so the Accounts card reads "not signed in" for a token stored only
  in the pool. Runtime use of a pooled token is unaffected (`prepare_pool_entry`).
- **Explicit-configuration gate** (`hermes_cli.config`): the plugin cannot see whether `copilot`
  is in `config.yaml`, so the gate approximates it with `COPILOT_GITHUB_TOKEN` (plus user flows).
  As a result `resolve_api_key_secret` exchanges a `GH_TOKEN`/`GITHUB_TOKEN` when Eva resolves the
  profile, instead of first checking the config.
- **`copilot-acp` session model discovery** (`fetch_models` by spawning a CLI session) and the
  custom ACP client (deprecated `gh copilot` banner, org-disabled model filtering). Eva's built-in
  ACP client is the transport, and a plugin-hosted profile may not override `create_client`.
- **`gh auth token` / gh and Copilot CLI token-file reading** — never shipped by this plugin (see
  below), unchanged from the legacy plugin.

## No gh or Copilot CLI token files

The plugin never runs `gh auth token` and never reads the gh CLI's or the Copilot CLI's token files
(`~/.config/gh/hosts.yml`, `~/.copilot/config.json`, `~/.config/github-copilot/hosts.json` and
`apps.json`). A GitHub token reaches it only through Eva: the declared env vars above (`.env` or
the process environment) or a credential-pool row. If you relied on `gh auth login`, export
`GH_TOKEN="$(gh auth token)"` yourself or run `eva auth add copilot --api-key <token>`.

`copilot-acp` is unaffected: the Copilot CLI still uses its own login. Eva does not peek at the
CLI's files to show "signed in"; without an env token the Accounts card reads "Managed by the
GitHub Copilot CLI".

## Disclosure

- `copilot` talks to `api.github.com` (`/copilot_internal/v2/token` for the GitHub → Copilot token
  exchange and `/copilot_internal/user` for `/usage` quota checks) and `api.githubcopilot.com` /
  your plan's Copilot host / `models.github.ai` (model list and inference). Requests carry
  VS Code-style editor headers (`Editor-Version`, `Copilot-Integration-Id: vscode-chat`), as
  Copilot requires. No redirect carries the `Authorization` header to another origin.
- Secrets are read from the profile's declared env vars (`optional_env` in `plugin.yaml`); the
  plugin never writes them. The exchanged Copilot token (~30 min lifetime) is cached in-process and
  in `$HERMES_HOME/plugin-data/<id>/.copilot_jwt.json` (mode 0600) so a restart during a network
  blip can reuse it.
- `copilot-acp` runs your own `copilot` CLI as a subprocess (Eva's built-in ACP client). Whatever
  that CLI does under its own login and settings is between you and GitHub; Eva sends it the
  conversation and reads its replies.
- No telemetry. No subprocesses in the `copilot` profile.

## Tests

```bash
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/github-copilot/tests -q
```

Offline and SDK-only: `FakeServices`/`FakeSecrets` (declared names enforced) plus a minimal
`ModelServices` host stub, with `helpers.get_json` stubbed per test and an autouse guard that fails
any un-stubbed GitHub request. No network, no subprocesses.
