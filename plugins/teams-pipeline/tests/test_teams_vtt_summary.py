"""Tests for WebVTT handling, the heuristic summary fallback and short-transcript replacement."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from hermes_sdk.testing import FakeLlm, FakeServices, TestHost

from eva_teams_pipeline_plugin import pipeline
from eva_teams_pipeline_plugin.meetings import TeamsMeetingPermissionError
from eva_teams_pipeline_plugin.models import MeetingArtifact, TeamsMeetingRef
from eva_teams_pipeline_plugin.store import TeamsPipelineStore
from fakes import GRAPH_SECRETS


def _unavailable(**_kwargs):
    raise RuntimeError("model unavailable")


def test_heuristic_summary_uses_spoken_webvtt_cues(tmp_path, plugin):
    vtt = (
        "\ufeffWEBVTT - Teams transcript\n\n"
        "NOTE 00:00:00.000 --> 00:00:01.000\nNot spoken\n\n"
        "cue-1\n00:00:01.000 --> 00:00:03.000 align:start\n"
        "<v Ada>We decided to ship &amp; document the update.</v>\n\n"
        "00:03.000 --> 00:04.000\n<v Ben><b>Action:</b> Update the changelog.</v>\n\n"
        "00:04.000 --> 00:05.000\n<v Ada>Risk: rollout may slip.</v>\n"
    )

    class FakeGraph:
        async def get_json(self, path):
            assert path == "/communications/onlineMeetings/meeting-1"
            return {"id": "meeting-1", "subject": "Release planning"}

        async def collect_paginated(self, path):
            assert path == "/communications/onlineMeetings/meeting-1/transcripts"
            return [{"id": "transcript-1"}]

        async def download_to_file(self, path, destination, *, headers):
            assert path == "/communications/onlineMeetings/meeting-1/transcripts/transcript-1/content"
            assert headers == {"Accept": "text/vtt"}
            Path(destination).write_text(vtt, encoding="utf-8")
            return {"content_type": "text/vtt"}

    services = FakeServices(secrets=GRAPH_SECRETS, llm=FakeLlm(responder=_unavailable))
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        runner = pipeline.TeamsMeetingPipeline(
            graph_client=FakeGraph(), store=TeamsPipelineStore(tmp_path / "store.json"),
            services=services.to_services(),
        )
        job = asyncio.run(runner.run_notification({"resourceData": {"meetingId": "meeting-1"}}))

    assert job.status == "completed", job.error_info
    assert job.selected_artifact_strategy == "transcript_first"
    assert job.summary_payload.transcript_text == vtt.strip()
    assert job.summary_payload.summary == (
        "We decided to ship & document the update. Action: Update the changelog. Risk: rollout may slip."
    )
    assert job.summary_payload.key_decisions == ["We decided to ship & document the update."]
    assert job.summary_payload.action_items == ["Action: Update the changelog."]
    assert job.summary_payload.risks == ["Risk: rollout may slip."]


def test_model_summary_parses_the_json_reply(tmp_path, plugin):
    reply = (
        'Here is the summary:\n```json\n{"summary": "Ship it", "key_decisions": ["Ship on Friday"], '
        '"action_items": ["Update docs"], "risks": ["None"], "confidence": "high", '
        '"confidence_notes": "Clear transcript."}\n```'
    )
    llm = FakeLlm(default_reply=reply)

    class FakeGraph:
        async def get_json(self, path):
            return {"id": "meeting-1", "subject": "Release planning"}

        async def collect_paginated(self, path):
            return [{"id": "transcript-1"}]

        async def download_to_file(self, path, destination, *, headers):
            Path(destination).write_text("Decision: ship on Friday.", encoding="utf-8")
            return {"content_type": "text/vtt"}

    services = FakeServices(secrets=GRAPH_SECRETS, llm=llm)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        runner = pipeline.TeamsMeetingPipeline(
            graph_client=FakeGraph(), store=TeamsPipelineStore(tmp_path / "store.json"),
            services=services.to_services(),
        )
        job = asyncio.run(runner.run_notification({"resourceData": {"meetingId": "meeting-1"}}))

    assert job.status == "completed", job.error_info
    assert job.summary_payload.summary == "Ship it"
    assert job.summary_payload.key_decisions == ["Ship on Friday"]
    [call] = llm.calls
    assert call["task"] == "meeting_summary"
    assert call["purpose"] == "teams_meeting_summary"
    assert call["temperature"] == 0.2
    assert call["max_tokens"] == 900


def _recording(call_id):
    return MeetingArtifact(artifact_type="recording", artifact_id=f"r-{call_id}", metadata={"callId": call_id})


@pytest.mark.parametrize("recordings, expected", [
    ({"return_value": []}, "Action: ship it."),
    ({"return_value": [_recording("last-week")]}, "Action: ship it."),
    ({"side_effect": TeamsMeetingPermissionError("403")}, "Action: ship it."),
    ({"return_value": [_recording("last-week"), _recording("this-week")]}, "Action: from r-this-week."),
], ids=["none", "another-occurrence", "no-permission", "same-call"])
def test_only_a_recording_of_the_same_call_replaces_a_brief_transcript(tmp_path, monkeypatch, plugin, recordings, expected):
    vtt = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n<v Ada>Action: ship it.</v>"
    transcript = MeetingArtifact(artifact_type="transcript", artifact_id="t-1", metadata={"callId": "this-week"})
    monkeypatch.setattr(pipeline, "resolve_meeting_reference", AsyncMock(return_value=TeamsMeetingRef(meeting_id="m-1")))
    monkeypatch.setattr(pipeline, "fetch_preferred_transcript_text", AsyncMock(return_value=(transcript, vtt)))
    monkeypatch.setattr(pipeline, "list_recording_artifacts", AsyncMock(**recordings))
    services = FakeServices(secrets=GRAPH_SECRETS, llm=FakeLlm(responder=_unavailable))
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        runner = pipeline.TeamsMeetingPipeline(
            graph_client=object(), store=TeamsPipelineStore(tmp_path / "store.json"),
            services=services.to_services(),
        )
        monkeypatch.setattr(runner, "_transcribe_recording", AsyncMock(
            side_effect=lambda job, meeting, recording: f"Action: from {recording.artifact_id}."))
        job = asyncio.run(runner.run_notification({"resourceData": {"meetingId": "m-1"}}))

    assert job.status == "completed", job.error_info
    assert job.summary_payload.action_items == [expected]


def test_empty_vtt_without_recording_schedules_retry(tmp_path, monkeypatch, plugin):
    meeting = TeamsMeetingRef(meeting_id="m-1")
    transcript = MeetingArtifact(artifact_type="transcript", artifact_id="t-1", metadata={"callId": "this-week"})
    monkeypatch.setattr(pipeline, "resolve_meeting_reference", AsyncMock(return_value=meeting))
    monkeypatch.setattr(pipeline, "fetch_preferred_transcript_text", AsyncMock(return_value=(transcript, "WEBVTT")))
    monkeypatch.setattr(pipeline, "list_recording_artifacts", AsyncMock(return_value=[]))
    services = FakeServices(secrets=GRAPH_SECRETS, llm=FakeLlm(responder=_unavailable))
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        runner = pipeline.TeamsMeetingPipeline(
            graph_client=object(), store=TeamsPipelineStore(tmp_path / "store.json"),
            services=services.to_services(),
        )
        job = asyncio.run(runner.run_notification({"resourceData": {"meetingId": "m-1"}}))

    assert job.status == "retry_scheduled"
    assert job.summary_payload is None
