"""Tests that a 404 on recording /content schedules a retry instead of failing the job."""

from __future__ import annotations

import asyncio

from hermes_sdk.testing import FakeServices, TestHost

from eva_teams_pipeline_plugin.graph_client import MicrosoftGraphAPIError
from eva_teams_pipeline_plugin.models import TeamsMeetingPipelineJob, TeamsMeetingRef
from eva_teams_pipeline_plugin.pipeline import TeamsMeetingPipeline
from eva_teams_pipeline_plugin.store import TeamsPipelineStore
from fakes import GRAPH_SECRETS


class _StubGraph:
    def __init__(self, *, download_status: int) -> None:
        self.download_status = download_status

    async def get_json(self, path: str, **kwargs):
        return {"id": "meeting-1"}

    async def collect_paginated(self, path: str, **kwargs):
        if path.endswith("/transcripts"):
            return []
        return [{"id": "rec-1", "displayName": "recording.mp4"}]

    async def download_to_file(self, path: str, *args, **kwargs):
        raise MicrosoftGraphAPIError(
            status_code=self.download_status,
            method="GET",
            url=path,
            message="not ready" if self.download_status == 404 else "forbidden",
        )


def _job(job_id: str, dedupe: str) -> TeamsMeetingPipelineJob:
    return TeamsMeetingPipelineJob(
        job_id=job_id,
        event_id="evt-1",
        source_event_type="meeting.ended",
        dedupe_key=dedupe,
        status="received",
        meeting_ref=TeamsMeetingRef("meeting-1", metadata={"notification": {}}),
    )


def test_listed_recording_content_404_schedules_retry(tmp_path, plugin):
    services = FakeServices(secrets=GRAPH_SECRETS)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=_StubGraph(download_status=404),
            store=TeamsPipelineStore(tmp_path / "store.json"),
            services=services.to_services(),
        )
        result = asyncio.run(pipeline.run_job(_job("job-rec-404", "dedupe-rec-404")))

    assert result.status == "retry_scheduled", result.error_info
    assert result.error_info is not None
    assert result.error_info.get("retryable") is True
    assert "rec-1" in result.error_info.get("message", "")


def test_listed_recording_content_403_still_fails(tmp_path, plugin):
    services = FakeServices(secrets=GRAPH_SECRETS)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        pipeline = TeamsMeetingPipeline(
            graph_client=_StubGraph(download_status=403),
            store=TeamsPipelineStore(tmp_path / "store.json"),
            services=services.to_services(),
        )
        result = asyncio.run(pipeline.run_job(_job("job-rec-403", "dedupe-rec-403")))

    assert result.status == "failed"
    assert result.error_info is not None
    assert result.error_info.get("type") == "TeamsMeetingPermissionError"
