"""Operator CLI handlers for the Teams meeting pipeline plugin (`eva teams-pipeline ...`).

Every handler receives the SDK ``CliContext`` (profile services included) and the parsed arguments,
and returns a ``CliResult``: JSON or bulleted text plus the exit status. Nothing here reads
``os.environ`` or Eva's config files; secrets, settings and storage come from ``ctx.services``.
"""

from __future__ import annotations

import asyncio
import json
from functools import wraps
from typing import Any, Callable

from hermes_sdk import CliContext, CliResult

from .graph_auth import MicrosoftGraphConfigError, MicrosoftGraphTokenProvider
from .meetings import (
    enrich_meeting_with_call_record, fetch_preferred_transcript_text, list_recording_artifacts, resolve_meeting_reference)
from .runtime import build_pipeline_config, build_pipeline_runtime, resolve_store_path
from .store import TeamsPipelineStore, TeamsPipelineStoreError
from .subscriptions import (
    build_graph_client, expected_client_state, maintain_graph_subscriptions, sync_graph_subscription_record, utc_timestamp)

# Order drives the usage line and the `--help` listing.
ACTIONS = (
    "list", "show", "run", "fetch", "subscriptions", "subscribe", "renew-subscription",
    "delete-subscription", "maintain-subscriptions", "token-health", "validate",
)


def _command(fn: Callable[[CliContext, Any], CliResult]) -> Callable[[CliContext, Any], CliResult]:
    """Map the shared CLI failures to the messages the old command printed, with status 1."""

    @wraps(fn)
    def run(ctx: CliContext, args: Any) -> CliResult:
        try:
            return fn(ctx, args)
        except MicrosoftGraphConfigError:
            return CliResult(_graph_setup_hint(ctx.services), 1)
        except TeamsPipelineStoreError as exc:
            return CliResult(str(exc), 1)

    return run


def _text(args: Any, name: str) -> str:
    """Stripped string form of an optional CLI arg ('' when absent/None)."""
    value = args.get(name) if hasattr(args, "get") else getattr(args, name, "")
    return str(value or "").strip()


def _int_arg(args: Any, name: str, default: int) -> int:
    value = args.get(name) if hasattr(args, "get") else getattr(args, name, default)
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def _open_store(ctx: CliContext, args: Any) -> TeamsPipelineStore:
    return TeamsPipelineStore(resolve_store_path(ctx.services, _text(args, "store_path") or None))


def _print_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=True)


def _print_records(noun: str, empty_message: str, records: list[tuple[Any, list[tuple[str, Any, bool]]]]) -> str:
    """Bulleted records; fields are (label, value, required) — optional fields skip falsy values."""
    if not records:
        return empty_message
    lines = [f"\n{len(records)} {noun}:\n"]
    for title, fields in records:
        lines.append(f"  ◆ {title}")
        for label, value, required in fields:
            if required or value:
                lines.append(f"    {label}: {value}")
        lines.append("")
    return "\n".join(lines)


def _graph_setup_hint(services: Any) -> str:
    try:
        location = services.secrets.location()
    except Exception:
        location = "<profile>/.env"
    return f"""
  Microsoft Graph is not configured. Add these to {location}:

    MSGRAPH_TENANT_ID=...
    MSGRAPH_CLIENT_ID=...
    MSGRAPH_CLIENT_SECRET=...

  Then restart the gateway or rerun this command.
"""


# Graph only emits "created" for the artifact/callRecord collection resources; meetings use "updated".
_CREATED_RESOURCE_PREFIXES = (
    "communications/onlinemeetings/getalltranscripts", "communications/onlinemeetings/getallrecordings", "communications/callrecords")


def _default_change_type_for_resource(resource: str) -> str:
    return "created" if str(resource or "").strip().lower().startswith(_CREATED_RESOURCE_PREFIXES) else "updated"


def _compact_job(job: dict) -> dict:
    payload = dict(job)
    summary = dict(payload.get("summary_payload") or {})
    if transcript := summary.pop("transcript_text", None):
        summary["transcript_preview"] = str(transcript)[:240]
    payload["summary_payload"] = summary or None
    return payload


def _platform_snapshot(services: Any) -> dict[str, Any]:
    """Which platforms this profile registers and reports connected, as far as the SDK shows."""
    registered: set[str] = set()
    connected: set[str] = set()
    try:
        registered = {str(platform.name) for platform in services.inventory().platforms}
    except Exception:
        pass
    try:
        connected = {str(name) for name in services.policy.connected_platforms()}
    except Exception:
        pass
    return {
        "registered": sorted(registered),
        "connected": sorted(connected),
        "msgraph_webhook_registered": "msgraph_webhook" in registered,
        "msgraph_webhook_connected": "msgraph_webhook" in connected,
        "teams_registered": "teams" in registered,
        "teams_connected": "teams" in connected,
    }


@_command
def root(ctx: CliContext, args: Any) -> CliResult:
    """Show the `eva teams-pipeline` usage line."""
    return CliResult(f"Usage: eva teams-pipeline {{{'|'.join(ACTIONS)}}}", 2)


@_command
def cmd_list(ctx: CliContext, args: Any) -> CliResult:
    """List recent Teams pipeline jobs."""
    jobs = list(_open_store(ctx, args).list_jobs().values())
    if status := _text(args, "status").lower():
        jobs = [job for job in jobs if str(job.get("status") or "").lower() == status]
    jobs.sort(key=lambda item: str((item or {}).get("updated_at") or ""), reverse=True)
    jobs = jobs[: max(1, min(_int_arg(args, "limit", 20), 100))]
    return CliResult(_print_records("Teams pipeline job(s)", "No Teams meeting pipeline jobs found.", [
        (job.get("job_id"), [
            ("status", job.get("status"), True),
            ("meeting", (job.get("meeting_ref") or {}).get("meeting_id") or "unknown", True),
            ("strategy", job.get("selected_artifact_strategy"), False),
            ("updated", job.get("updated_at"), False),
            ("error", job.get("error_info"), False)])
        for job in jobs]))


@_command
def cmd_show(ctx: CliContext, args: Any) -> CliResult:
    """Show a stored Teams pipeline job as JSON."""
    job_id = _text(args, "job_id")
    if not job_id:
        return CliResult("job_id is required")
    job = _open_store(ctx, args).get_job(job_id)
    if not job:
        return CliResult(f"Unknown job: {job_id}")
    return CliResult(_print_json(_compact_job(job)))


@_command
def cmd_run(ctx: CliContext, args: Any) -> CliResult:
    """Replay a stored Teams pipeline job."""
    job_id = _text(args, "job_id")
    if not job_id:
        return CliResult("job_id is required")
    pipeline = build_pipeline_runtime(ctx.services, store=_open_store(ctx, args))
    job = asyncio.run(pipeline.run_job(job_id))
    return CliResult(_print_json(_compact_job(job.to_dict())))


@_command
def cmd_fetch(ctx: CliContext, args: Any) -> CliResult:
    """Dry-run meeting artifact resolution against Microsoft Graph."""
    meeting_id = _text(args, "meeting_id") or None
    join_web_url = _text(args, "join_web_url") or None
    if not meeting_id and not join_web_url:
        return CliResult("meeting_id or join_web_url is required")
    client = build_graph_client(ctx.services)
    meeting_ref = asyncio.run(resolve_meeting_reference(
        client, meeting_id=meeting_id, join_web_url=join_web_url,
        tenant_id=_text(args, "tenant_id") or None, organizer_user_id=_text(args, "organizer_user_id") or None))
    transcript_artifact, transcript_text = asyncio.run(fetch_preferred_transcript_text(client, meeting_ref))
    recordings = asyncio.run(list_recording_artifacts(client, meeting_ref))
    call_record = asyncio.run(enrich_meeting_with_call_record(client, meeting_ref, call_record_id=_text(args, "call_record_id") or None))
    return CliResult(_print_json({
        "meeting_ref": meeting_ref.to_dict(),
        "transcript_available": bool(transcript_artifact and transcript_text),
        "transcript_artifact": transcript_artifact.to_dict() if transcript_artifact else None,
        "transcript_preview": (transcript_text or "")[:240] or None,
        "recording_count": len(recordings),
        "recordings": [recording.to_dict() for recording in recordings[:5]],
        "call_record": call_record.to_dict() if call_record else None}))


@_command
def cmd_subscriptions(ctx: CliContext, args: Any) -> CliResult:
    """List Microsoft Graph subscriptions."""
    subscriptions = asyncio.run(build_graph_client(ctx.services).collect_paginated("/subscriptions"))
    return CliResult(_print_records("Microsoft Graph subscription(s)", "No Microsoft Graph subscriptions found.", [
        (sub.get("id") or "unknown", [
            ("resource", sub.get("resource") or "unknown", True),
            ("changeType", sub.get("changeType") or "unknown", True),
            ("expires", sub.get("expirationDateTime"), False),
            ("notify", sub.get("notificationUrl"), False)])
        for sub in subscriptions]))


@_command
def cmd_subscribe(ctx: CliContext, args: Any) -> CliResult:
    """Create a Microsoft Graph subscription and record it in the store."""
    store = _open_store(ctx, args)
    resource = _text(args, "resource")
    payload = {
        "changeType": _text(args, "change_type") or _default_change_type_for_resource(resource),
        "notificationUrl": _text(args, "notification_url"),
        "resource": resource,
        "expirationDateTime": _text(args, "expiration") or utc_timestamp(1),
        "latestSupportedTlsVersion": _text(args, "latest_supported_tls_version") or "v1_2"}
    if client_state := _text(args, "client_state"):
        payload["clientState"] = client_state
    if lifecycle_url := _text(args, "lifecycle_notification_url"):
        payload["lifecycleNotificationUrl"] = lifecycle_url
    result = asyncio.run(build_graph_client(ctx.services).post_json("/subscriptions", json_body=payload))
    sync_graph_subscription_record(store, result, status="active")
    return CliResult(_print_json(result))


@_command
def cmd_renew_subscription(ctx: CliContext, args: Any) -> CliResult:
    """Renew a Microsoft Graph subscription and adopt it for maintain-subscriptions."""
    subscription_id = _text(args, "subscription_id")
    expiration = _text(args, "expiration")
    if not subscription_id or not expiration:
        return CliResult("subscription_id and --expiration are required")
    store = _open_store(ctx, args)
    result = asyncio.run(build_graph_client(ctx.services).patch_json(
        f"/subscriptions/{subscription_id}", json_body={"expirationDateTime": expiration}))
    merged = {"id": subscription_id, **(result or {}), "expirationDateTime": expiration}
    sync_graph_subscription_record(store, merged, status="active", renewed=True)
    return CliResult(_print_json(merged))


@_command
def cmd_delete_subscription(ctx: CliContext, args: Any) -> CliResult:
    """Delete a Microsoft Graph subscription."""
    subscription_id = _text(args, "subscription_id")
    if not subscription_id:
        return CliResult("subscription_id is required")
    store = _open_store(ctx, args)
    result = asyncio.run(build_graph_client(ctx.services).delete(f"/subscriptions/{subscription_id}"))
    store.delete_subscription(subscription_id)
    return CliResult(_print_json({"subscription_id": subscription_id, "result": result}))


@_command
def cmd_maintain_subscriptions(ctx: CliContext, args: Any) -> CliResult:
    """Renew near-expiry managed subscriptions."""
    return CliResult(_print_json(asyncio.run(maintain_graph_subscriptions(
        client=build_graph_client(ctx.services), store=_open_store(ctx, args),
        renew_within_hours=_int_arg(args, "renew_within_hours", 24), extend_hours=_int_arg(args, "extend_hours", 24),
        dry_run=bool(args.get("dry_run")),
        client_state=_text(args, "client_state") or expected_client_state(services=ctx.services)))))


@_command
def cmd_token_health(ctx: CliContext, args: Any) -> CliResult:
    """Inspect Graph token health."""
    provider = MicrosoftGraphTokenProvider.from_services(ctx.services)
    payload = dict(provider.inspect_token_health())
    if args.get("force_refresh"):
        try:
            token = asyncio.run(provider.get_access_token(force_refresh=True))
            payload["last_refresh_succeeded"] = True
            payload["access_token_length"] = len(token or "")
        except Exception as exc:
            payload["last_refresh_succeeded"] = False
            payload["refresh_error"] = str(exc)
    return CliResult(_print_json(payload))


@_command
def cmd_validate(ctx: CliContext, args: Any) -> CliResult:
    """Validate the Teams pipeline configuration snapshot."""
    services = ctx.services
    store = _open_store(ctx, args)
    issues: list[str] = []
    warnings: list[str] = []
    graph = {key: bool(services.secrets.get(f"MSGRAPH_{key.upper()}")) for key in ("tenant_id", "client_id", "client_secret")}
    if not all(graph.values()):
        issues.append("Microsoft Graph app-only credentials are incomplete.")
    platforms = _platform_snapshot(services)
    if not platforms["msgraph_webhook_registered"]:
        issues.append("The msgraph_webhook platform is not registered.")
    elif not platforms["msgraph_webhook_connected"]:
        warnings.append("The msgraph_webhook platform is not connected; Graph notifications are not arriving.")

    def pick(delivery: dict[str, Any], key: str, env: str) -> str:
        return str(delivery.get(key) or "").strip() or str(services.secrets.get(env) or "").strip()

    delivery = build_pipeline_config(services).get("teams_delivery") or {}
    teams_enabled = bool(delivery.get("enabled"))
    teams_mode = (str(delivery.get("mode") or delivery.get("delivery_mode") or "").strip()
                  or str(services.secrets.get("TEAMS_DELIVERY_MODE") or "").strip()) or None
    if not teams_enabled:
        warnings.append("Teams outbound delivery is disabled.")
    elif teams_mode == "incoming_webhook":
        if not (pick(delivery, "incoming_webhook_url", "TEAMS_INCOMING_WEBHOOK_URL") or delivery.get("incoming_webhook_urls")):
            issues.append("TEAMS_INCOMING_WEBHOOK_URL is required for incoming_webhook mode.")
    elif teams_mode == "graph":
        # Graph delivery can authenticate with either a dedicated delivery token or the app-only creds.
        if not (pick(delivery, "access_token", "TEAMS_GRAPH_ACCESS_TOKEN")) and not all(graph.values()):
            issues.append("TEAMS_GRAPH_ACCESS_TOKEN or complete MSGRAPH_* app credentials is required for graph delivery mode.")
        if not (pick(delivery, "chat_id", "TEAMS_CHAT_ID") or (pick(delivery, "team_id", "TEAMS_TEAM_ID") and pick(delivery, "channel_id", "TEAMS_CHANNEL_ID"))):
            issues.append("Graph delivery mode requires chat_id, or both team_id and channel_id (TEAMS_CHAT_ID, or TEAMS_TEAM_ID and TEAMS_CHANNEL_ID).")
    else:
        warnings.append("TEAMS_DELIVERY_MODE is not set.")
    if services.secrets.get("MSGRAPH_WEBHOOK_STORE_PATH"):
        warnings.append("The job store path is set explicitly (MSGRAPH_WEBHOOK_STORE_PATH); every profile this gateway "
                        "serves shares it. Give each profile its own store.")
    warnings.append("Graph notifications are not bound automatically: the Eva SDK has no seam to attach the pipeline to "
                    "the msgraph_webhook adapter, so notifications are not processed until the adapter schedules jobs "
                    "(`eva teams-pipeline fetch|run` works now).")
    return CliResult(_print_json({
        "ok": not issues, "issues": issues, "warnings": warnings, "graph_config": graph,
        "webhook_enabled": platforms["msgraph_webhook_connected"], "teams_enabled": teams_enabled,
        "teams_delivery_mode": teams_mode, "platforms": platforms, "profile": services.profile,
        "profiles": sorted(services.profiles.names),
        "store_path": str(store.path), "store_stats": store.stats()}))
