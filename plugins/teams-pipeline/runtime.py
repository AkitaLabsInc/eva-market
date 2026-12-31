"""Pipeline runtime wiring for the Teams pipeline plugin.

Everything is built from the activation's ``Services``: settings from
``plugins.entries.teams-pipeline.settings`` (see the manifest's ``config_schema``), declared
``MSGRAPH_*`` / ``NOTION_API_KEY`` / ``LINEAR_API_KEY`` / ``TEAMS_*`` secrets, ``services.http``
for Microsoft Graph, ``services.llm`` for summaries and ``services.media`` for transcription.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Callable

from .pipeline import LinearWriter, NotionWriter, TeamsMeetingPipeline
from .store import TeamsPipelineStore, resolve_teams_pipeline_store_path
from .subscriptions import build_graph_client
from .teams_delivery import TeamsSummaryWriter

logger = logging.getLogger(__name__)

# Settings keys under plugins.entries.teams-pipeline.settings that shape the pipeline.
_PIPELINE_SETTING_KEYS = (
    "transcript_preferred", "transcript_required", "transcription_fallback", "stt_model",
    "ffmpeg_extract_audio", "transcript_min_chars", "tmp_dir", "notion", "linear", "teams_delivery",
)


def _env_reader(services: Any) -> Callable[[str], str]:
    """Read one declared environment value (TEAMS_*) through the profile's secrets."""

    def read(name: str) -> str:
        if services is None:
            return ""
        return str(services.secrets.get(name) or "").strip()

    return read


def _teams_delivery_is_configured(delivery: dict[str, Any], env: Callable[[str], str]) -> bool:
    """Whether the Teams delivery block names a reachable target (directly or through TEAMS_* env)."""

    def pick(key: str, env_name: str) -> str:
        return str(delivery.get(key) or "").strip() or env(env_name)

    mode = (str(delivery.get("mode") or delivery.get("delivery_mode") or "").strip().lower()
            or env("TEAMS_DELIVERY_MODE").lower())
    if mode == "incoming_webhook":
        return bool(pick("incoming_webhook_url", "TEAMS_INCOMING_WEBHOOK_URL") or delivery.get("incoming_webhook_urls"))
    if mode == "graph":
        return bool(pick("chat_id", "TEAMS_CHAT_ID")
                    or (pick("team_id", "TEAMS_TEAM_ID") and pick("channel_id", "TEAMS_CHANNEL_ID")))
    return False


def build_pipeline_config(services: Any) -> dict[str, Any]:
    """The pipeline's config dict from the plugin's settings, with ``teams_delivery.enabled``
    derived from its targets when the setting leaves it unset."""
    config: dict[str, Any] = {}
    for key in _PIPELINE_SETTING_KEYS:
        value = services.settings.get(key)
        if value is not None:
            config[key] = value
    env = _env_reader(services)
    delivery = config.get("teams_delivery")
    delivery_config = dict(delivery) if isinstance(delivery, dict) else {}
    if delivery_config.get("enabled") is None:
        delivery_config["enabled"] = _teams_delivery_is_configured(delivery_config, env)
    if delivery_config.get("enabled") and not (delivery_config.get("mode") or delivery_config.get("delivery_mode")):
        if mode := env("TEAMS_DELIVERY_MODE"):
            delivery_config["mode"] = mode.lower()
    config["teams_delivery"] = delivery_config
    return config


def resolve_store_path(services: Any, explicit: str | Path | None = None) -> Path:
    """Store path: ``--store-path``, then declared ``MSGRAPH_WEBHOOK_STORE_PATH``, then the
    profile's ``teams_pipeline_store.json`` (the file existing installations already have)."""
    env_path = services.secrets.get("MSGRAPH_WEBHOOK_STORE_PATH") if services is not None else None
    return resolve_teams_pipeline_store_path(explicit, profile_home=services.profile_home, env_path=env_path)


def build_pipeline_runtime(services: Any, *, store: TeamsPipelineStore | None = None,
                           config: dict[str, Any] | None = None) -> TeamsMeetingPipeline:
    """Build the pipeline for the serving profile: Graph client, stores and enabled sinks."""
    pipeline_config = build_pipeline_config(services) if config is None else config
    notion_cfg = pipeline_config.get("notion")
    linear_cfg = pipeline_config.get("linear")
    delivery_cfg = pipeline_config.get("teams_delivery") or {}
    return TeamsMeetingPipeline(
        graph_client=build_graph_client(services),
        store=store or TeamsPipelineStore(resolve_store_path(services)),
        services=services,
        config=pipeline_config,
        notion_writer=NotionWriter(services) if isinstance(notion_cfg, dict) and notion_cfg.get("enabled") else None,
        linear_writer=LinearWriter(services) if isinstance(linear_cfg, dict) and linear_cfg.get("enabled") else None,
        teams_sender=TeamsSummaryWriter(services) if isinstance(delivery_cfg, dict) and delivery_cfg.get("enabled") else None,
    )


def install_notification_scheduler(adapter: Any, runtime: TeamsMeetingPipeline) -> None:
    """Give a ``msgraph_webhook`` adapter the pipeline's notification scheduler.

    Graph wants a prompt 202 once the work is durable: accept (persist the job) inside the request,
    run the fetch/transcript/summary pipeline detached. An accept failure still fails the request.
    A no-id duplicate in one Graph batch returns the same still-"received" job, so the job is claimed
    before its external effects are scheduled.
    """
    background = getattr(adapter, "_background_tasks", set())
    scheduled: set[str] = set()

    async def _schedule(notification: dict[str, Any], event: Any) -> None:
        job = runtime.create_job_from_notification(notification)
        if job.status != "received" or job.job_id in scheduled:  # duplicate of a running or finished job
            return
        scheduled.add(job.job_id)
        task = asyncio.create_task(runtime.run_job(job.job_id))
        background.add(task)
        task.add_done_callback(background.discard)
        task.add_done_callback(lambda _task: scheduled.discard(job.job_id))

    adapter.set_notification_scheduler(_schedule)


def bind_adapter(adapter: Any, services: Any) -> bool:
    """Attach the Teams pipeline runtime to a ``msgraph_webhook`` adapter object.

    The pre-SDK plugin reached the adapter with ``ctx.register_platform_handler("msgraph_webhook",
    ...)``, a callback only the legacy ``PluginContext`` exposes; the Eva SDK has no equivalent seam
    for binding to an existing core platform adapter, so the plugin does not call this itself. It
    stays here as the one implementation of the scheduler contract (job claim, detached run, drop
    scheduler when the runtime cannot be built) for a future SDK surface or a legacy build.
    """
    runtime = getattr(adapter, "_teams_pipeline_runtime", None)
    if runtime is not None:
        install_notification_scheduler(adapter, runtime)
        return True
    try:
        runtime = build_pipeline_runtime(services)
    except Exception as exc:
        # Without a runtime, notifications must still be acked (and dropped) so Graph does not retry-storm.
        adapter._teams_pipeline_runtime_error = str(exc)
        logger.warning(
            "Teams pipeline runtime unavailable: %s. Installing a drop-scheduler "
            "so Graph notifications ack cleanly without piling up unbound.", exc,
        )

        async def _drop(notification: dict[str, Any], event: Any) -> None:
            logger.debug("Dropping Graph notification because runtime is unavailable: id=%s resource=%s",
                         notification.get("id"), notification.get("resource"))

        adapter.set_notification_scheduler(_drop)
        return False
    install_notification_scheduler(adapter, runtime)
    adapter._teams_pipeline_runtime = runtime
    adapter._teams_pipeline_runtime_error = None
    return True
