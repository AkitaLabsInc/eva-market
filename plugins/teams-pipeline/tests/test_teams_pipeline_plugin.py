"""Tests for the Teams pipeline plugin package (SDK services, fakes for HTTP/LLM/transcription)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_sdk.testing import FakeServices, TestHost

from eva_teams_pipeline_plugin import pipeline as pipeline_module
from eva_teams_pipeline_plugin import runtime as runtime_module
from eva_teams_pipeline_plugin.meetings import (
    TeamsMeetingError,
    looks_like_transcript_id,
    parse_graph_meeting_resource,
    resolve_meeting_reference,
)
from eva_teams_pipeline_plugin.models import (
    MeetingArtifact, TeamsMeetingPipelineJob, TeamsMeetingRef, TeamsMeetingSummaryPayload)
from eva_teams_pipeline_plugin.pipeline import NotionWriter, TeamsMeetingPipeline
from eva_teams_pipeline_plugin.store import TeamsPipelineStore
from eva_teams_pipeline_plugin.teams_delivery import TeamsSummaryWriter
from fakes import GRAPH_SECRETS, FakeHttp, FakeMedia, GraphHttp, json_response


class FakeGraphClient:
    def __init__(self) -> None:
        self.downloaded = False


async def _transcript_meeting_resolver(
    client, *, meeting_id=None, join_web_url=None, tenant_id=None, organizer_user_id=None
):
    return TeamsMeetingRef(
        meeting_id=str(meeting_id),
        organizer_user_id=organizer_user_id,
        tenant_id=tenant_id,
        metadata={"subject": "Weekly Sync", "participants": [{"displayName": "Ada"}]},
    )


async def _no_call_record(*args, **kwargs):
    return None


# ── configuration from plugin settings ────────────────────────────────────────

def test_build_pipeline_config_reads_existing_plugin_settings(tmp_path, plugin):
    services = FakeServices(secrets=GRAPH_SECRETS, settings={
        "transcript_min_chars": 120,
        "notion": {"enabled": True, "database_id": "db-1"},
        "teams_delivery": {"mode": "graph", "team_id": "team-1", "channel_id": "channel-1"},
    })
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        config = runtime_module.build_pipeline_config(services.to_services())

    assert config["transcript_min_chars"] == 120
    assert config["notion"]["database_id"] == "db-1"
    assert config["teams_delivery"] == {
        "enabled": True,
        "mode": "graph",
        "team_id": "team-1",
        "channel_id": "channel-1",
    }


def test_build_pipeline_config_keeps_delivery_overrides(tmp_path, plugin):
    services = FakeServices(
        secrets={**GRAPH_SECRETS, "TEAMS_TEAM_ID": "env-team", "TEAMS_CHANNEL_ID": "env-channel",
                 "TEAMS_DELIVERY_MODE": "graph"},
        settings={"teams_delivery": {
            "mode": "incoming_webhook",
            "incoming_webhook_url": "https://hook.example/pipeline",
            "chat_id": "summary-chat",
        }})
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        teams_delivery = runtime_module.build_pipeline_config(services.to_services())["teams_delivery"]

    assert teams_delivery["mode"] == "incoming_webhook"
    assert teams_delivery["incoming_webhook_url"] == "https://hook.example/pipeline"
    assert teams_delivery["chat_id"] == "summary-chat"
    assert teams_delivery["enabled"] is True


@pytest.mark.parametrize(("secrets", "enabled"), [
    ({"TEAMS_DELIVERY_MODE": "incoming_webhook", "TEAMS_INCOMING_WEBHOOK_URL": "https://env.example/hook"}, True),
    ({"TEAMS_DELIVERY_MODE": "graph", "TEAMS_CHAT_ID": "env-chat"}, True),
    ({"TEAMS_DELIVERY_MODE": "graph", "TEAMS_TEAM_ID": "env-team"}, False),
    ({}, False),
])
def test_build_pipeline_config_derives_delivery_enablement_from_env_targets(tmp_path, plugin, secrets, enabled):
    services = FakeServices(secrets={**GRAPH_SECRETS, **secrets})
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        config = runtime_module.build_pipeline_config(services.to_services())
    assert config["teams_delivery"]["enabled"] is enabled


def test_store_path_prefers_cli_then_env_then_profile_home(tmp_path, plugin):
    with TestHost(plugin.plugin, services=FakeServices(secrets=GRAPH_SECRETS)) as host:
        services = host.services.to_services()
        assert runtime_module.resolve_store_path(services) == host.services.profile_home / "teams_pipeline_store.json"
        assert runtime_module.resolve_store_path(services, "/tmp/cli.json") == Path("/tmp/cli.json")
    services = FakeServices(secrets={**GRAPH_SECRETS, "MSGRAPH_WEBHOOK_STORE_PATH": "/tmp/env.json"})
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        bound = services.to_services()
        assert runtime_module.resolve_store_path(bound) == Path("/tmp/env.json")
        assert runtime_module.resolve_store_path(bound, "/tmp/cli.json") == Path("/tmp/cli.json")


# ── Teams outbound delivery (replaces core's TeamsSummaryWriter) ──────────────

@pytest.mark.parametrize(("override", "expected_url"), [
    ({"mode": "incoming_webhook", "incoming_webhook_url": "https://hook.example/pipeline"},
     "https://hook.example/pipeline"),
    ({"team_id": "team-2", "channel_id": "channel-2"},
     "https://graph.microsoft.com/v1.0/teams/team-2/channels/channel-2/messages"),
    ({"chat_id": "summary-chat"},
     "https://graph.microsoft.com/v1.0/chats/summary-chat/messages"),
])
def test_summary_is_posted_to_the_pipeline_target(tmp_path, plugin, override, expected_url):
    """The writer merges the TEAMS_* env fallbacks in, and the configured target wins over them."""
    posted: list[tuple[str, str]] = []

    def capture(request):
        posted.append((request["method"], request["url"]))
        return json_response({"id": "message-1", "webUrl": "https://teams.example/message-1"})

    http = GraphHttp([("POST", "messages", capture), ("POST", "hook.example", capture)])
    services = FakeServices(
        secrets={**GRAPH_SECRETS, "TEAMS_DELIVERY_MODE": "graph", "TEAMS_CHAT_ID": "env-chat",
                 "TEAMS_TEAM_ID": "env-team", "TEAMS_CHANNEL_ID": "env-channel",
                 "TEAMS_INCOMING_WEBHOOK_URL": "https://hook.example/env"},
        settings={"teams_delivery": override}, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        bound = services.to_services()
        config = runtime_module.build_pipeline_config(bound)
        pipeline = TeamsMeetingPipeline(
            graph_client=None, store=TeamsPipelineStore(tmp_path / "store.json"), services=bound,
            config=config, teams_sender=TeamsSummaryWriter(bound))
        ref = TeamsMeetingRef(meeting_id="meeting-1")
        job = TeamsMeetingPipelineJob(job_id="job-1", event_id="e", source_event_type="updated", dedupe_key="e",
                                      status="received", meeting_ref=ref)
        asyncio.run(pipeline._write_sinks(job, TeamsMeetingSummaryPayload(meeting_ref=ref, summary="ok")))

    assert posted == [("POST", expected_url)]
    if expected_url.startswith("https://graph.microsoft.com/"):
        assert http.graph_requests()[0]["headers"]["Authorization"] == "Bearer graph-token"
        assert http.graph_requests()[0]["json"]["body"]["contentType"] == "html"


def test_incoming_webhook_failure_raises_sink_error(tmp_path, plugin):
    http = FakeHttp([("POST", "hook.example", json_response({"error": "bad webhook"}, status=400))])
    services = FakeServices(secrets={**GRAPH_SECRETS, "TEAMS_INCOMING_WEBHOOK_URL": "https://hook.example/hook"}, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        bound = services.to_services()
        writer = TeamsSummaryWriter(bound)
        ref = TeamsMeetingRef(meeting_id="meeting-1")
        payload = TeamsMeetingSummaryPayload(meeting_ref=ref, summary="ok")
        with pytest.raises(pipeline_module.TeamsPipelineSinkError, match="HTTP 400"):
            asyncio.run(writer.write_summary(payload, {"enabled": True, "incoming_webhook_url": "https://hook.example/hook"}))


# ── msgraph webhook scheduler contract (runtime helper; SDK plugin cannot bind it) ──

class FakeAdapter:
    def __init__(self) -> None:
        self.scheduler = None
        self._background_tasks: set = set()

    def set_notification_scheduler(self, scheduler) -> None:
        self.scheduler = scheduler


def test_bind_adapter_attaches_scheduler(monkeypatch, plugin):
    class FakePipeline:
        """Accept persists the job; processing (Graph fetch, transcript, summary) blocks until released."""

        def __init__(self) -> None:
            self.notifications = []
            self.release = asyncio.Event()

        def create_job_from_notification(self, notification):
            return SimpleNamespace(job_id=f"job-{notification['id']}", status="received")

        async def run_job(self, job_id):
            await self.release.wait()
            self.notifications.append({"id": job_id.removeprefix("job-")})

    adapter = FakeAdapter()
    pipeline = FakePipeline()
    monkeypatch.setattr(runtime_module, "build_pipeline_runtime", lambda services: pipeline)
    services = FakeServices(secrets=GRAPH_SECRETS)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        bound = runtime_module.bind_adapter(adapter, services.to_services())

        assert bound is True
        assert adapter._teams_pipeline_runtime is pipeline
        assert callable(adapter.scheduler)

        async def drive():
            notification = {"id": "notif-1"}
            # The webhook's 202 waits only for the durable accept, never for the processing pipeline.
            await asyncio.wait_for(adapter.scheduler(notification, object()), timeout=1)
            assert pipeline.notifications == []
            pipeline.release.set()
            await asyncio.gather(*adapter._background_tasks)
            return pipeline.notifications

        assert asyncio.run(drive()) == [{"id": "notif-1"}]


def test_bind_adapter_installs_a_drop_scheduler_when_the_runtime_cannot_be_built(monkeypatch, plugin):
    def _boom(services):
        raise RuntimeError("no graph creds")

    monkeypatch.setattr(runtime_module, "build_pipeline_runtime", _boom)
    adapter = FakeAdapter()
    services = FakeServices(secrets=GRAPH_SECRETS)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        assert runtime_module.bind_adapter(adapter, services.to_services()) is False
        assert adapter._teams_pipeline_runtime_error == "no graph creds"
        asyncio.run(adapter.scheduler({"id": "n1"}, object()))  # acks without raising


def test_rebinding_on_reconnect_reuses_the_runtime(monkeypatch, plugin):
    """A reconnect re-runs the factory: same runtime, fresh scheduler."""
    built = []
    monkeypatch.setattr(runtime_module, "build_pipeline_runtime", lambda services: built.append(services) or object())
    adapter = FakeAdapter()
    services = FakeServices(secrets=GRAPH_SECRETS)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        assert runtime_module.bind_adapter(adapter, services.to_services()) is True
        first_runtime, first_scheduler = adapter._teams_pipeline_runtime, adapter.scheduler
        assert runtime_module.bind_adapter(adapter, services.to_services()) is True
    assert len(built) == 1
    assert adapter._teams_pipeline_runtime is first_runtime
    assert callable(adapter.scheduler) and adapter.scheduler is not first_scheduler


def test_build_pipeline_runtime_wires_enabled_writers(tmp_path, plugin):
    http = GraphHttp()
    services = FakeServices(secrets={**GRAPH_SECRETS, "NOTION_API_KEY": "notion-key", "LINEAR_API_KEY": "linear-key"}, settings={
        "notion": {"enabled": True, "database_id": "db-1"},
        "linear": {"enabled": True, "team_id": "team-1"},
        "teams_delivery": {"enabled": True, "mode": "incoming_webhook", "incoming_webhook_url": "https://hook.example/hook"},
    }, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = runtime_module.build_pipeline_runtime(services.to_services())

    assert isinstance(pipeline.notion_writer, NotionWriter)
    assert isinstance(pipeline.linear_writer, pipeline_module.LinearWriter)
    assert isinstance(pipeline.teams_sender, TeamsSummaryWriter)
    assert pipeline.config.notion == {"enabled": True, "database_id": "db-1"}


# ── store ─────────────────────────────────────────────────────────────────────

def test_store_persists_subscription_event_and_job_state(tmp_path):
    store_path = tmp_path / "teams-store.json"
    store = TeamsPipelineStore(store_path)
    store.upsert_subscription(
        "sub-1",
        {"client_state": "abc", "resource": "communications/onlineMeetings"},
    )
    store.upsert_job("job-1", {"status": "received", "event_id": "evt-1"})
    store.upsert_sink_record("notion:meeting-1", {"page_id": "page-1"})

    reloaded = TeamsPipelineStore(store_path)
    subscription = reloaded.get_subscription("sub-1")
    job = reloaded.get_job("job-1")
    sink = reloaded.get_sink_record("notion:meeting-1")

    assert subscription is not None
    assert subscription["subscription_id"] == "sub-1"
    assert subscription["client_state"] == "abc"
    assert job is not None
    assert job["status"] == "received"
    assert sink is not None
    assert sink["page_id"] == "page-1"


# ── pipeline lifecycle ───────────────────────────────────────────────────────

def _services(**kwargs):
    return FakeServices(secrets=GRAPH_SECRETS, **kwargs)


def test_transcript_first_path_persists_state_and_skips_recording(tmp_path, monkeypatch, plugin):
    monkeypatch.setattr(pipeline_module, "resolve_meeting_reference", _transcript_meeting_resolver)

    async def _fetch_transcript(client, meeting_ref):
        return (
            MeetingArtifact(artifact_type="transcript", artifact_id="tx-1", display_name="meeting.vtt"),
            "Action: Send draft by Friday.\nDecision: Ship the transcript-first path.\nDetailed transcript content.",
        )

    async def _call_record(client, meeting_ref, *, call_record_id=None, allow_permission_errors=True):
        return MeetingArtifact(
            artifact_type="call_record",
            artifact_id="call-1",
            metadata={"metrics": {"participant_count": 4}},
        )

    async def _summarize(**kwargs):
        return TeamsMeetingSummaryPayload(
            meeting_ref=kwargs["resolved_meeting"],
            title="Weekly Sync",
            transcript_text=kwargs["transcript_text"],
            summary="Short summary",
            key_decisions=["Ship the transcript-first path."],
            action_items=["Send draft by Friday."],
            risks=["Timeline risk."],
            confidence="high",
            confidence_notes="Transcript available.",
            source_artifacts=kwargs["artifacts"],
        )

    monkeypatch.setattr(pipeline_module, "fetch_preferred_transcript_text", _fetch_transcript)
    monkeypatch.setattr(pipeline_module, "enrich_meeting_with_call_record", _call_record)

    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    services = _services()
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=FakeGraphClient(),
            store=store,
            services=services.to_services(),
            config={"transcript_min_chars": 20},
            summarize_fn=_summarize,
        )
        job = asyncio.run(pipeline.run_notification({
            "id": "notif-1",
            "changeType": "updated",
            "resource": "communications/onlineMeetings/meeting-123",
            "resourceData": {"id": "meeting-123"},
        }))

    assert job.status == "completed"
    assert job.selected_artifact_strategy == "transcript_first"
    assert job.summary_payload is not None
    assert job.summary_payload.summary == "Short summary"
    stored = store.get_job(job.job_id)
    assert stored is not None
    assert stored["status"] == "completed"


def test_recording_fallback_uses_transcription_service_and_updates_sink_records(tmp_path, monkeypatch, plugin):
    monkeypatch.setattr(pipeline_module, "resolve_meeting_reference", _transcript_meeting_resolver)

    async def _no_transcript(client, meeting_ref):
        return None, None

    async def _recordings(client, meeting_ref):
        return [
            MeetingArtifact(
                artifact_type="recording",
                artifact_id="rec-1",
                display_name="../../nested/recording.mp4",
                download_url="https://files.example/recording.mp4",
            )
        ]

    downloaded_targets = []

    async def _download(client, meeting_ref, recording, destination):
        target = Path(destination)
        downloaded_targets.append(target)
        target.write_bytes(b"video-bytes")
        return {"path": str(target), "size_bytes": 11, "content_type": "video/mp4"}

    async def _prepare_audio(self, recording_path):
        audio_path = recording_path.with_suffix(".wav")
        audio_path.write_bytes(b"audio-bytes")
        return audio_path

    async def _summarize(**kwargs):
        return TeamsMeetingSummaryPayload(
            meeting_ref=kwargs["resolved_meeting"],
            title="Weekly Sync",
            transcript_text=kwargs["transcript_text"],
            summary="Fallback summary",
            key_decisions=[],
            action_items=["Follow up with Legal."],
            risks=["Budget approval pending."],
            confidence="medium",
            confidence_notes="Generated from STT fallback.",
            source_artifacts=kwargs["artifacts"],
        )

    class FakeNotionWriter:
        async def write_summary(self, payload, config, existing_record=None):
            return {"page_id": existing_record.get("page_id") if existing_record else "page-1", "url": "https://notion.so/page-1"}

    async def _teams_sender(payload, config, existing_record=None):
        return {"message_id": existing_record.get("message_id") if existing_record else "msg-1"}

    monkeypatch.setattr(pipeline_module, "fetch_preferred_transcript_text", _no_transcript)
    monkeypatch.setattr(pipeline_module, "list_recording_artifacts", _recordings)
    monkeypatch.setattr(pipeline_module, "download_recording_artifact", _download)
    monkeypatch.setattr(pipeline_module.TeamsMeetingPipeline, "_prepare_audio_path", _prepare_audio)
    monkeypatch.setattr(pipeline_module, "enrich_meeting_with_call_record", _no_call_record)

    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    media = FakeMedia(text="Action: Follow up with Legal.\nRisk: Budget approval pending.")
    services = _services(media=media)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=FakeGraphClient(),
            store=store,
            services=services.to_services(),
            config={
                "notion": {"enabled": True, "database_id": "db-1"},
                "teams_delivery": {"enabled": True, "channel_id": "channel-1"},
            },
            summarize_fn=_summarize,
            notion_writer=FakeNotionWriter(),
            teams_sender=_teams_sender,
        )
        job = asyncio.run(pipeline.run_notification({
            "id": "notif-2",
            "changeType": "updated",
            "resource": "communications/onlineMeetings/meeting-456",
            "resourceData": {"id": "meeting-456"},
        }))

    assert job.status == "completed"
    assert job.selected_artifact_strategy == "recording_stt_fallback"
    assert job.summary_payload is not None
    assert job.summary_payload.summary == "Fallback summary"
    assert downloaded_targets
    assert downloaded_targets[0].name == "recording.mp4"
    assert "nested" not in str(downloaded_targets[0])
    assert media.calls and media.calls[0]["path"].endswith(".wav")
    notion_record = store.get_sink_record("notion:meeting-456")
    teams_record = store.get_sink_record("teams:meeting-456")
    assert notion_record is not None
    assert notion_record["page_id"] == "page-1"
    assert teams_record is not None
    assert teams_record["message_id"] == "msg-1"


def test_transcription_failure_schedules_retry(tmp_path, monkeypatch, plugin):
    monkeypatch.setattr(pipeline_module, "resolve_meeting_reference", _transcript_meeting_resolver)

    async def _no_transcript(client, meeting_ref):
        return None, None

    async def _recordings(client, meeting_ref):
        return [MeetingArtifact(artifact_type="recording", artifact_id="rec-1", display_name="recording.wav",
                                download_url="https://files.example/recording.wav")]

    async def _download(client, meeting_ref, recording, destination):
        Path(destination).write_bytes(b"audio-bytes")
        return {"path": str(destination), "size_bytes": 11, "content_type": "audio/wav"}

    monkeypatch.setattr(pipeline_module, "fetch_preferred_transcript_text", _no_transcript)
    monkeypatch.setattr(pipeline_module, "list_recording_artifacts", _recordings)
    monkeypatch.setattr(pipeline_module, "download_recording_artifact", _download)
    monkeypatch.setattr(pipeline_module, "enrich_meeting_with_call_record", _no_call_record)

    services = _services(media=FakeMedia(error=RuntimeError("stt provider rejected the upload")))
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=FakeGraphClient(), store=TeamsPipelineStore(tmp_path / "teams-store.json"),
            services=services.to_services())
        job = asyncio.run(pipeline.run_notification({
            "id": "notif-stt", "changeType": "updated",
            "resource": "communications/onlineMeetings/meeting-789", "resourceData": {"id": "meeting-789"},
        }))

    assert job.status == "retry_scheduled"
    assert job.error_info["retryable"] is True
    assert "stt provider rejected" in job.error_info["message"]


def test_missing_transcript_and_recording_schedules_retry(tmp_path, monkeypatch, plugin):
    monkeypatch.setattr(pipeline_module, "resolve_meeting_reference", _transcript_meeting_resolver)
    monkeypatch.setattr(pipeline_module, "fetch_preferred_transcript_text", lambda *a, **kw: asyncio.sleep(0, result=(None, None)))
    monkeypatch.setattr(pipeline_module, "list_recording_artifacts", lambda *a, **kw: asyncio.sleep(0, result=[]))

    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    services = _services()
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=FakeGraphClient(),
            store=store,
            services=services.to_services(),
            config={},
            summarize_fn=lambda **kwargs: asyncio.sleep(0, result=None),
        )
        job = asyncio.run(pipeline.run_notification({
            "id": "notif-3",
            "changeType": "updated",
            "resource": "communications/onlineMeetings/meeting-789",
            "resourceData": {"id": "meeting-789"},
        }))

    assert job.status == "retry_scheduled"
    assert job.error_info["retryable"] is True
    assert "Recording unavailable" in job.error_info["message"]


def test_successful_rerun_clears_retry_error(tmp_path, monkeypatch, plugin):
    async def fetch_transcript(client, meeting_ref):
        return MeetingArtifact(artifact_type="transcript", artifact_id="tx-1"), "Decision: Ship today."

    async def summarize(**kwargs):
        return TeamsMeetingSummaryPayload(
            meeting_ref=kwargs["resolved_meeting"], title="Sync",
            transcript_text=kwargs["transcript_text"], summary="Ship today.",
        )

    monkeypatch.setattr(pipeline_module, "resolve_meeting_reference", _transcript_meeting_resolver)
    monkeypatch.setattr(pipeline_module, "fetch_preferred_transcript_text", fetch_transcript)
    monkeypatch.setattr(pipeline_module, "enrich_meeting_with_call_record", _no_call_record)
    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    services = _services()
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=FakeGraphClient(), store=store, services=services.to_services(),
            config={"transcript_min_chars": 10}, summarize_fn=summarize,
        )
        job = pipeline.create_job_from_notification({
            "id": "notif-retry", "resource": "communications/onlineMeetings/meeting-123",
            "resourceData": {"id": "meeting-123"},
        })
        store.upsert_job(job.job_id, {
            "status": "retry_scheduled", "error_info": {"message": "Transcript unavailable", "retryable": True},
        })
        completed = asyncio.run(pipeline.run_job(job.job_id))

    assert completed.status == "completed", completed.error_info
    assert completed.error_info == {}
    assert not store.get_job(job.job_id).get("error_info")


def test_duplicate_notification_reuses_completed_job(tmp_path, monkeypatch, plugin):
    monkeypatch.setattr(pipeline_module, "resolve_meeting_reference", _transcript_meeting_resolver)

    async def _fetch_transcript(client, meeting_ref):
        return (
            MeetingArtifact(artifact_type="transcript", artifact_id="tx-dup", display_name="meeting.vtt"),
            "Decision: Keep duplicate notifications idempotent.\nAction: Verify the cached job is reused.",
        )

    summarize_calls = 0

    async def _summarize(**kwargs):
        nonlocal summarize_calls
        summarize_calls += 1
        return TeamsMeetingSummaryPayload(
            meeting_ref=kwargs["resolved_meeting"], title="Weekly Sync",
            transcript_text=kwargs["transcript_text"], summary="Duplicate-safe summary",
            key_decisions=["Keep duplicate notifications idempotent."],
            action_items=["Verify the cached job is reused."],
            confidence="high", confidence_notes="Transcript available.",
            source_artifacts=kwargs["artifacts"],
        )

    monkeypatch.setattr(pipeline_module, "fetch_preferred_transcript_text", _fetch_transcript)
    monkeypatch.setattr(pipeline_module, "enrich_meeting_with_call_record", _no_call_record)

    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    services = _services()
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=FakeGraphClient(), store=store, services=services.to_services(),
            config={"transcript_min_chars": 20}, summarize_fn=_summarize,
        )
        notification = {
            "id": "notif-dup",
            "changeType": "updated",
            "resource": "communications/onlineMeetings/meeting-dup",
            "resourceData": {"id": "meeting-dup"},
        }
        first_job = asyncio.run(pipeline.run_notification(notification))
        second_job = asyncio.run(pipeline.run_notification(notification))

    assert first_job.status == "completed"
    assert second_job.status == "completed"
    assert second_job.job_id == first_job.job_id
    assert summarize_calls == 1
    assert len(store.list_jobs()) == 1
    receipt_key = TeamsPipelineStore.build_notification_receipt_key(notification)
    assert store.record_notification_receipt(receipt_key) is False


# ── Graph resource parsing and notification ids ──────────────────────────────

def test_parse_graph_meeting_resource_reads_quoted_users_transcript_path():
    parsed = parse_graph_meeting_resource(
        "users/org-1/onlineMeetings('MSo-meeting')/transcripts('ktViz-transcript-TranscriptV2=')"
    )

    assert parsed["organizer_user_id"] == "org-1"
    assert parsed["meeting_id"] == "MSo-meeting"
    assert parsed["transcript_id"] == "ktViz-transcript-TranscriptV2="
    assert parsed["recording_id"] is None


def test_parse_graph_meeting_resource_reads_quoted_user_key_odata_id():
    parsed = parse_graph_meeting_resource(
        "users('org-1')/onlineMeetings('MSo-meeting')/transcripts('ktViz-transcript-TranscriptV2=')"
    )

    assert parsed["organizer_user_id"] == "org-1"
    assert parsed["meeting_id"] == "MSo-meeting"
    assert parsed["transcript_id"] == "ktViz-transcript-TranscriptV2="
    assert parsed["recording_id"] is None


def test_parse_graph_meeting_resource_reads_graph_url_quoted_user_key():
    parsed = parse_graph_meeting_resource(
        "https://graph.microsoft.com/v1.0/users('org-1')/onlineMeetings('MSo-meeting')"
        "/transcripts('tx-1')"
    )

    assert parsed["organizer_user_id"] == "org-1"
    assert parsed["meeting_id"] == "MSo-meeting"
    assert parsed["transcript_id"] == "tx-1"


def test_parse_graph_meeting_resource_ignores_get_all_transcripts_sentinel():
    parsed = parse_graph_meeting_resource("communications/onlineMeetings/getAllTranscripts")

    assert parsed["meeting_id"] is None
    assert parsed["organizer_user_id"] is None
    assert parsed["transcript_id"] is None


def test_looks_like_transcript_id_detects_graph_call_transcripts():
    assert looks_like_transcript_id(
        "ktVizInGAAAA-TranscriptV2=",
        odata_type="#Microsoft.Graph.callTranscript",
    )
    assert looks_like_transcript_id("abcTranscriptV2=")
    assert not looks_like_transcript_id("MSo-meeting")


def test_looks_like_transcript_id_detects_base64_encoded_marker():
    # Real-world getAllTranscripts resourceData.id shape: base64url blob whose
    # DECODED payload ends in "-TranscriptV2" while the encoded form has no
    # readable marker (from a field report, Aug 2026).
    import base64

    encoded = base64.urlsafe_b64encode(
        b"...meeting_ABC@thread.v2#55d6e479-2db7-4297-8590-98f6011a9613-1787004872-TranscriptV2"
    ).decode().rstrip("=") + "="
    assert "transcript" not in encoded.lower()
    assert looks_like_transcript_id(encoded)
    # Meeting ids (base64 of "0#...#0**19:meeting_...@thread.v2") must NOT match.
    meeting_encoded = base64.b64encode(
        b"0#af8b854e-e592-4d5a-b04c-6e63a3b502e7#0**19:meeting_ABC@thread.v2"
    ).decode()
    assert not looks_like_transcript_id(meeting_encoded)


def test_create_job_from_get_all_transcripts_uses_meeting_id_not_transcript_id(tmp_path):
    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    pipeline = TeamsMeetingPipeline(graph_client=FakeGraphClient(), store=store)
    transcript_id = "ktVizInGAAAAi_B6lATZRTE5Om1lZXRpbmdfTranscriptV2="

    job = pipeline.create_job_from_notification({
        "id": "notif-tx",
        "changeType": "created",
        "resource": "communications/onlineMeetings/getAllTranscripts",
        "resourceData": {
            "id": transcript_id,
            "@odata.type": "#Microsoft.Graph.callTranscript",
            "@odata.id": (
                "users/976f4b31-fd01-4e0b-9178-29cc40c14438/"
                f"onlineMeetings('MSo-meeting-id')/transcripts('{transcript_id}')"
            ),
        },
        "tenantId": "tenant-1",
    })

    assert job.meeting_ref is not None
    assert job.meeting_ref.meeting_id == "MSo-meeting-id"
    assert job.meeting_ref.organizer_user_id == "976f4b31-fd01-4e0b-9178-29cc40c14438"
    assert job.meeting_ref.meeting_id != transcript_id
    assert job.meeting_ref.metadata.get("transcript_id") == transcript_id


def test_create_job_from_quoted_user_odata_id_uses_meeting_id_not_transcript_id(tmp_path):
    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    pipeline = TeamsMeetingPipeline(graph_client=FakeGraphClient(), store=store)
    transcript_id = "ktVizInGAAAAi_B6lATZRTE5Om1lZXRpbmdfTranscriptV2="

    job = pipeline.create_job_from_notification({
        "id": "notif-quoted-user",
        "changeType": "created",
        "resource": "communications/onlineMeetings/getAllTranscripts",
        "resourceData": {
            "id": transcript_id,
            "@odata.type": "#Microsoft.Graph.callTranscript",
            "@odata.id": (
                "users('976f4b31-fd01-4e0b-9178-29cc40c14438')"
                f"/onlineMeetings('MSo-meeting-id')/transcripts('{transcript_id}')"
            ),
        },
        "tenantId": "tenant-1",
    })

    assert job.meeting_ref is not None
    assert job.meeting_ref.meeting_id == "MSo-meeting-id"
    assert job.meeting_ref.organizer_user_id == "976f4b31-fd01-4e0b-9178-29cc40c14438"
    assert job.meeting_ref.meeting_id != transcript_id
    assert job.meeting_ref.metadata.get("transcript_id") == transcript_id


def test_run_job_reparses_quoted_user_odata_id_when_stored_meeting_id_is_transcript(tmp_path, monkeypatch, plugin):
    captured: dict[str, str | None] = {}

    async def _resolve(client, *, meeting_id=None, join_web_url=None, tenant_id=None, organizer_user_id=None):
        captured["meeting_id"] = meeting_id
        captured["organizer_user_id"] = organizer_user_id
        return TeamsMeetingRef(
            meeting_id=str(meeting_id),
            organizer_user_id=organizer_user_id,
            tenant_id=tenant_id,
            metadata={"subject": "Standup"},
        )

    async def _fetch_transcript(client, meeting_ref):
        return (
            MeetingArtifact(artifact_type="transcript", artifact_id="tx-1", display_name="meeting.vtt"),
            "Decision: Re-parse stored Graph notifications on replay.\nAction: Confirm the meeting id is used.",
        )

    async def _summarize(**kwargs):
        return TeamsMeetingSummaryPayload(
            meeting_ref=kwargs["resolved_meeting"], title="Standup",
            transcript_text=kwargs["transcript_text"], summary="Reparsed",
            source_artifacts=kwargs["artifacts"],
        )

    monkeypatch.setattr(pipeline_module, "resolve_meeting_reference", _resolve)
    monkeypatch.setattr(pipeline_module, "fetch_preferred_transcript_text", _fetch_transcript)
    monkeypatch.setattr(pipeline_module, "enrich_meeting_with_call_record", _no_call_record)

    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    services = _services()
    transcript_id = "ktVizInGAAAAi_B6lATZRTE5Om1lZXRpbmdfTranscriptV2="
    notification = {
        "id": "notif-replay",
        "changeType": "created",
        "resource": "communications/onlineMeetings/getAllTranscripts",
        "resourceData": {
            "id": transcript_id,
            "@odata.type": "#Microsoft.Graph.callTranscript",
            "@odata.id": (
                "users('org-1')/onlineMeetings('MSo-from-odata')/transcripts("
                f"'{transcript_id}')"
            ),
        },
    }
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=FakeGraphClient(), store=store, services=services.to_services(),
            config={"transcript_min_chars": 20}, summarize_fn=_summarize,
        )
        job = pipeline.create_job_from_notification(notification)
        assert job.meeting_ref is not None
        job.meeting_ref.meeting_id = transcript_id
        store.upsert_job(job.job_id, job.to_dict())
        ran = asyncio.run(pipeline.run_job(job.job_id))

    assert captured["meeting_id"] == "MSo-from-odata"
    assert captured["organizer_user_id"] == "org-1"
    assert ran.status == "completed"


def test_create_job_from_users_resource_path_without_odata_id(tmp_path):
    store = TeamsPipelineStore(tmp_path / "teams-store.json")
    pipeline = TeamsMeetingPipeline(graph_client=FakeGraphClient(), store=store)

    job = pipeline.create_job_from_notification({
        "id": "notif-resource-path",
        "changeType": "created",
        "resource": "users/org-2/onlineMeetings('MSo-from-resource')/transcripts('tx-99')",
        "resourceData": {
            "id": "tx-99",
            "@odata.type": "#Microsoft.Graph.callTranscript",
        },
    })

    assert job.meeting_ref is not None
    assert job.meeting_ref.meeting_id == "MSo-from-resource"
    assert job.meeting_ref.organizer_user_id == "org-2"
    assert job.meeting_ref.metadata.get("transcript_id") == "tx-99"


def test_resolve_meeting_reference_uses_organizer_scoped_graph_path():
    class RecordingGraphClient:
        def __init__(self) -> None:
            self.paths: list[str] = []

        async def get_json(self, path, *, params=None, headers=None):
            self.paths.append(path)
            return {
                "id": "MSo-meeting-id",
                "subject": "Standup",
                "organizer": {"identity": {"user": {"id": "org-1"}}},
            }

    client = RecordingGraphClient()
    meeting_ref = asyncio.run(resolve_meeting_reference(
        client,
        meeting_id="MSo-meeting-id",
        organizer_user_id="org-1",
        tenant_id="tenant-1",
    ))

    assert client.paths == ["/users/org-1/onlineMeetings/MSo-meeting-id"]
    assert meeting_ref.meeting_id == "MSo-meeting-id"
    assert meeting_ref.organizer_user_id == "org-1"


def test_resolve_meeting_reference_refuses_transcript_id_without_join_url():
    class BoomGraphClient:
        async def get_json(self, path, *, params=None, headers=None):
            raise AssertionError(f"Graph should not be called, got {path}")

    with pytest.raises(TeamsMeetingError, match="transcript id"):
        asyncio.run(resolve_meeting_reference(
            BoomGraphClient(),
            meeting_id="ktVizInGAAAA-TranscriptV2=",
        ))
