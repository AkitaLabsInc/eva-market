# Teams Meeting Pipeline for Eva

Turns Microsoft Teams meetings into summaries. A Microsoft Graph change notification becomes a
durable job that resolves the online meeting, fetches its transcript (or downloads the recording and
transcribes it through Eva's transcription service when no usable transcript exists), summarizes it
with the profile's model and delivers the summary to Teams — plus Notion and Linear when those sinks
are enabled. An operator CLI (`eva teams-pipeline ...`) lists jobs, inspects stored runs, replays a
job, checks the Graph setup and maintains Graph subscriptions.

Part of the first-party [Akita Labs plugin market](https://github.com/AkitaLabsInc/eva-market).
Formerly bundled with Eva core as `teams_pipeline`.

> **Tested with stand-ins only.** No real Microsoft 365 tenant, Notion workspace or Linear team has
> been exercised. See [What the tests cover](#what-the-tests-cover).

## What changed in 0.3.0 (SDK port)

The plugin now uses Eva's Python plugin SDK (`hermes_sdk`) instead of the legacy `register(ctx)`
context:

- Graph, Notion, Linear and Teams webhook traffic goes through `services.http.request` (Eva's
  network policy applies); credentials are the declared `MSGRAPH_*` / `NOTION_API_KEY` /
  `LINEAR_API_KEY` / `TEAMS_*` secrets read with `services.secrets`.
- Summaries use `services.llm.acomplete` through the auxiliary task `meeting_summary` (pick the
  model under `auxiliary.meeting_summary`); recording transcription uses
  `services.media.transcribe`.
- Pipeline settings moved from `platforms.teams.extra.meeting_pipeline` to the plugin's own
  settings (`plugins.entries.teams-pipeline.settings`, see `config_schema` in `plugin.yaml`).
- The Teams outbound writer (incoming webhook or Graph chat/channel message) is part of the plugin;
  it no longer imports core's `plugins/platforms/teams`.
- The job store stays at `<profile home>/teams_pipeline_store.json` (or `MSGRAPH_WEBHOOK_STORE_PATH`
  / `--store-path`), so existing stores are reused.

> **Graph notification ingress is not bound automatically.** The pre-SDK plugin attached itself to
> the core `msgraph_webhook` platform adapter with `ctx.register_platform_handler("msgraph_webhook",
> ...)`, which only the legacy plugin context exposes. The Eva SDK (`hermes_sdk` 0.1.0-beta) has no
> seam for a plugin to bind to an existing core platform adapter — only whole `Platform` transports
> — and Eva core's `msgraph_webhook` adapter acknowledges and drops notifications while
> `teams-pipeline` is enabled but no scheduler is attached. `runtime.bind_adapter(adapter, services)`
> / `runtime.install_notification_scheduler(adapter, runtime)` hold the scheduler contract (claim the
> job, run it detached, drop-scheduler when the runtime cannot be built) for the host or a future
> SDK seam that can hand the adapter over. `eva teams-pipeline validate` reports this, and `fetch`,
> `run`, and the subscription commands work without it.

## Install

```bash
eva plugins install https://github.com/AkitaLabsInc/eva-market --ref <sha>   # or copy the dir into $HERMES_HOME/plugins/
eva plugins enable teams-pipeline
```

The `msgraph_webhook` platform still needs its own gateway setup (it requires `extra.client_state`,
and either a loopback bind behind a tunnel/reverse proxy or `extra.allowed_source_cidrs`).

## Credentials

The pipeline reads meeting artifacts with an Entra app registration (client-credentials flow):

```bash
MSGRAPH_TENANT_ID=...
MSGRAPH_CLIENT_ID=...
MSGRAPH_CLIENT_SECRET=...
```

Optional variables (all declared in `plugin.yaml`):

| Variable | Use |
|---|---|
| `MSGRAPH_SCOPE` | Graph scope for the token request (default `https://graph.microsoft.com/.default`) |
| `MSGRAPH_AUTHORITY_URL` | Identity authority (default `https://login.microsoftonline.com`) |
| `MSGRAPH_WEBHOOK_STORE_PATH` | Job store path (default `<profile home>/teams_pipeline_store.json`) |
| `MSGRAPH_WEBHOOK_CLIENT_STATE` | Shared secret that marks the subscriptions this pipeline maintains |
| `NOTION_API_KEY` | Notion sink |
| `LINEAR_API_KEY` | Linear sink |
| `TEAMS_DELIVERY_MODE`, `TEAMS_INCOMING_WEBHOOK_URL`, `TEAMS_GRAPH_ACCESS_TOKEN`, `TEAMS_TEAM_ID`, `TEAMS_CHANNEL_ID`, `TEAMS_CHAT_ID` | Teams delivery fallbacks when the `teams_delivery` setting names no target |

## Config

Pipeline settings live under the plugin's own settings (`plugins.entries.teams-pipeline.settings`),
described by `config_schema` in `plugin.yaml`. Edit them with `eva plugins config teams-pipeline`
or `eva config set`:

```yaml
plugins:
  entries:
    teams-pipeline:
      settings:
        transcript_min_chars: 80      # shorter transcripts may be replaced by the same call's recording
        transcription_fallback: true
        stt_model: ""                 # empty: the profile's transcription model
        notion: {enabled: true, database_id: "..."}     # NOTION_API_KEY
        linear: {enabled: true, team_id: "..."}         # LINEAR_API_KEY
        teams_delivery:               # enabled is derived from the target when omitted
          mode: incoming_webhook      # incoming_webhook or graph
          incoming_webhook_url: "https://..."

# migrating from the pre-SDK layout (platforms.teams.extra.meeting_pipeline):
#   eva config set --force plugins.entries.teams-pipeline.settings.notion '{"enabled": true, "database_id": "..."}'
```

`teams_delivery` accepts `mode`/`delivery_mode`, `incoming_webhook_url`, `incoming_webhook_urls`
(a list, or a map of organizer user ID → URL with `default` as fallback), `chat_id`,
`team_id` + `channel_id`, `access_token` and `force_resend`. Graph delivery without an
`access_token` uses the `MSGRAPH_*` app credentials.

The job store defaults to `teams_pipeline_store.json` in the profile home; `MSGRAPH_WEBHOOK_STORE_PATH`
or `--store-path` overrides it. `validate` warns when the store path is set explicitly (every
profile the gateway serves then shares that file).

## Operator CLI

```bash
eva teams-pipeline list                     # recent jobs (alias: ls)
eva teams-pipeline show <job_id>
eva teams-pipeline run <job_id>             # re-run a stored job with the plugin's config and sinks (alias: replay)
eva teams-pipeline fetch ...                # dry-run artifact resolution for a meeting (alias: test)
eva teams-pipeline subscribe ...            # create a Graph subscription
eva teams-pipeline subscriptions            # list Graph subscriptions, changes nothing (alias: subs)
eva teams-pipeline renew-subscription ...   # also adopts it for maintain-subscriptions
eva teams-pipeline delete-subscription <subscription_id>
eva teams-pipeline maintain-subscriptions   # renew near-expiry subscriptions (cron-friendly)
eva teams-pipeline token-health [--force-refresh]   # alias: token
eva teams-pipeline validate                 # configuration snapshot check
```

`eva teams-pipeline <command> --help` lists each command's options. Every command takes
`--store-path`.

## Limitations

- **No automatic webhook binding** (see above): Graph notifications are not turned into jobs until
  the adapter is wired to `runtime.bind_adapter`.
- **Download size**: `services.http.request` returns the whole body and Eva refuses a plain response
  larger than 10 MiB, so the recording fallback works for recordings up to that size; larger
  recordings schedule a retry with the refusal message. Transcript downloads are small.
- The Notion/Linear/Teams sinks fail the job (`status: failed`) with the HTTP status and message; a
  re-run (`eva teams-pipeline run <job_id>`) retries, updating an existing Notion page or Linear
  issue and skipping a Teams target that already delivered.

## What the tests cover

All tests run offline through `hermes_sdk.testing` (`TestHost` / `FakeServices`) with fake HTTP,
LLM and transcription services:

| Path | Test file |
|---|---|
| Graph credentials from declared secrets, token cache, token errors | `tests/test_graph_auth.py` |
| Graph client: bearer header, query encoding, 429 + `Retry-After`, 401 refresh, download + redirects, bad JSON | `tests/test_graph_client.py` |
| Meeting lookup, transcript download (`Accept: text/vtt`), transcript 404 fallback | `tests/test_teams_pipeline_meetings.py`, `tests/test_teams_transcript_404_fallback.py` |
| Transcript-first job, recording + transcription fallback, retry when nothing is available, duplicate notifications, VTT heuristic summary, model JSON summary | `tests/test_teams_pipeline_plugin.py`, `tests/test_teams_vtt_summary.py` |
| Recording 404 → retry vs 403 → failed | `tests/test_teams_recording_404_retry.py` |
| Notion / Linear sinks and Teams delivery targets through fake HTTP | `tests/test_teams_sinks_wiring.py`, `tests/test_teams_pipeline_plugin.py`, `tests/test_teams_multiple_webhooks.py` |
| Scheduler contract (`bind_adapter`, job claim) | `tests/test_teams_pipeline_plugin.py`, `tests/test_teams_duplicate_job_claim.py` |
| Operator CLI through `TestHost.run_command` | `tests/test_teams_pipeline_plugin_cli.py` |
| Store atomicity and locking | `tests/test_atomic_store.py` |

Not covered: a real tenant / Graph permissions / subscription validation, a real recording or STT
provider, real Notion/Linear/Teams posts, and a live gateway delivering Graph notifications.

## Development

```bash
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/teams-pipeline/tests -q
eva plugins manifest /srv/eva-market/plugins/teams-pipeline --check
eva plugins validate /srv/eva-market/plugins/teams-pipeline --require-sdk
```

## License

MIT
