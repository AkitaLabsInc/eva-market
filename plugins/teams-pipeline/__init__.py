"""Teams meeting pipeline for Eva — operator CLI over a durable meeting-summary pipeline.

The plugin declares the `eva teams-pipeline ...` CLI (jobs, re-runs, Graph setup checks and
subscriptions), the `meeting_summary` auxiliary model task and nothing model-callable: the agent runs
the pipeline through its terminal tool. Microsoft Graph, the profile's model and its transcription
provider are reached through the profile's ``Services`` (``services.http``, ``services.llm``,
``services.media``); credentials are the declared ``MSGRAPH_*`` secrets in plugin.yaml.

This plugin does not attach to the core ``msgraph_webhook`` platform adapter: the Eva SDK exposes no
seam for binding a plugin to an existing platform adapter (the pre-SDK plugin used
``ctx.register_platform_handler("msgraph_webhook", ...)``). Graph notifications therefore still need
an adapter that schedules jobs into the store (see ``runtime.bind_adapter``); ``eva teams-pipeline
fetch|run`` and the subscriptions commands work without it.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin

from . import cli as _cli
from .pipeline import AUXILIARY_TASK

plugin = Plugin()

# The summary call routes through the profile's auxiliary model task picker.
plugin.auxiliary_task(
    AUXILIARY_TASK,
    display_name="Teams meeting summary",
    description="Summarize a Microsoft Teams meeting transcript into JSON (summary, key decisions, "
                "action items, risks, confidence).",
    defaults={"temperature": 0.2, "max_tokens": 900},
)

_STORE_PATH = CliArgument(
    "--store-path",
    help="Path of the Teams pipeline job store (default: <profile home>/teams_pipeline_store.json)",
)


@plugin.cli_command(
    "teams-pipeline",
    "Operate the Microsoft Teams meeting pipeline (list, show, run, fetch, subscriptions, validate)",
)
def teams_pipeline(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "teams-pipeline list",
    "List recent Teams pipeline jobs",
    aliases=("ls",),
    arguments=(
        CliArgument("--limit", kind=int, default=20, help="Maximum number of jobs to show (1-100)"),
        CliArgument("--status", help="Only jobs in this status"),
        _STORE_PATH,
    ),
)
def teams_pipeline_list(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_list(ctx, args)


@plugin.cli_command(
    "teams-pipeline show",
    "Show a stored Teams pipeline job",
    arguments=(CliArgument("job_id", help="Teams pipeline job ID"), _STORE_PATH),
)
def teams_pipeline_show(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_show(ctx, args)


@plugin.cli_command(
    "teams-pipeline run",
    "Replay a stored Teams pipeline job",
    aliases=("replay",),
    arguments=(CliArgument("job_id", help="Teams pipeline job ID"), _STORE_PATH),
)
def teams_pipeline_run(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_run(ctx, args)


@plugin.cli_command(
    "teams-pipeline fetch",
    "Dry-run meeting artifact resolution (transcript, recordings, call record)",
    aliases=("test",),
    arguments=(
        CliArgument("--meeting-id", help="Microsoft Graph online meeting ID"),
        CliArgument("--join-web-url", help="Teams join URL of the meeting"),
        CliArgument("--organizer-user-id", help="Microsoft Entra user ID for organizer-scoped online meeting lookup"),
        CliArgument("--tenant-id", help="Tenant ID for the resolved meeting"),
        CliArgument("--call-record-id", help="Call record ID to fetch as enrichment"),
    ),
)
def teams_pipeline_fetch(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_fetch(ctx, args)


@plugin.cli_command(
    "teams-pipeline subscriptions",
    "List Microsoft Graph subscriptions",
    aliases=("subs",),
    arguments=(_STORE_PATH,),
)
def teams_pipeline_subscriptions(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_subscriptions(ctx, args)


@plugin.cli_command(
    "teams-pipeline subscribe",
    "Create a Microsoft Graph subscription",
    arguments=(
        CliArgument("--resource", help="Graph resource, e.g. communications/onlineMeetings/getAllTranscripts"),
        CliArgument("--notification-url", help="Public notification URL (the msgraph_webhook endpoint)"),
        CliArgument("--change-type", help="created or updated (default from the resource)"),
        CliArgument("--expiration", help="Expiration timestamp (default: one hour from now)"),
        CliArgument("--client-state", help="Shared secret Graph echoes back (default: configured MSGRAPH_WEBHOOK_CLIENT_STATE)"),
        CliArgument("--lifecycle-notification-url", help="Lifecycle notification URL"),
        CliArgument("--latest-supported-tls-version", default="v1_2", help="latestSupportedTlsVersion (default v1_2)"),
        _STORE_PATH,
    ),
)
def teams_pipeline_subscribe(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_subscribe(ctx, args)


@plugin.cli_command(
    "teams-pipeline renew-subscription",
    "Renew a Microsoft Graph subscription and adopt it for maintain-subscriptions",
    arguments=(
        CliArgument("subscription_id", help="Graph subscription ID"),
        CliArgument("--expiration", help="New expiration timestamp"),
        _STORE_PATH,
    ),
)
def teams_pipeline_renew_subscription(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_renew_subscription(ctx, args)


@plugin.cli_command(
    "teams-pipeline delete-subscription",
    "Delete a Microsoft Graph subscription",
    arguments=(CliArgument("subscription_id", help="Graph subscription ID"), _STORE_PATH),
)
def teams_pipeline_delete_subscription(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_delete_subscription(ctx, args)


@plugin.cli_command(
    "teams-pipeline maintain-subscriptions",
    "Renew near-expiry managed subscriptions",
    arguments=(
        CliArgument("--renew-within-hours", kind=int, default=24, help="Renew subscriptions expiring within this many hours"),
        CliArgument("--extend-hours", kind=int, default=24, help="Hours to add when renewing"),
        CliArgument("--dry-run", flag=True, help="Report candidates without renewing"),
        CliArgument("--client-state", help="Shared secret that marks managed subscriptions"),
        _STORE_PATH,
    ),
)
def teams_pipeline_maintain_subscriptions(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_maintain_subscriptions(ctx, args)


@plugin.cli_command(
    "teams-pipeline token-health",
    "Inspect Microsoft Graph token health",
    aliases=("token",),
    arguments=(CliArgument("--force-refresh", flag=True, help="Fetch a token now and report the result"),),
)
def teams_pipeline_token_health(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_token_health(ctx, args)


@plugin.cli_command(
    "teams-pipeline validate",
    "Validate the Teams pipeline configuration snapshot",
    arguments=(_STORE_PATH,),
)
def teams_pipeline_validate(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_validate(ctx, args)
