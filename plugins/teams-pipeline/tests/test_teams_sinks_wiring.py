"""Tests for the Notion/Linear sinks over services.http and skipped-sink recording."""

from __future__ import annotations

import asyncio

import pytest

from hermes_sdk.testing import FakeServices, TestHost

from eva_teams_pipeline_plugin.models import TeamsMeetingPipelineJob, TeamsMeetingRef, TeamsMeetingSummaryPayload
from eva_teams_pipeline_plugin.pipeline import (
    LinearWriter, NotionWriter, TeamsMeetingPipeline, TeamsPipelineSinkError)
from eva_teams_pipeline_plugin.store import TeamsPipelineStore
from fakes import FakeHttp, json_response


def _payload(summary: str = "ok") -> TeamsMeetingSummaryPayload:
    return TeamsMeetingSummaryPayload(
        meeting_ref=TeamsMeetingRef(organizer_user_id="org-1", meeting_id="mtg-1"), title="Weekly Sync",
        summary=summary, key_decisions=["Ship it"], action_items=["Update docs"], risks=[])


def _job() -> TeamsMeetingPipelineJob:
    return TeamsMeetingPipelineJob(job_id="job-1", event_id="ev-1", source_event_type="transcript",
                                   dedupe_key="dk-1", status="queued", meeting_ref=TeamsMeetingRef(meeting_id="mtg-1"))


def test_notion_writer_creates_a_page_and_updates_an_existing_one(tmp_path, plugin):
    http = FakeHttp([
        ("POST", "api.notion.com/v1/pages", json_response({"id": "page-new", "url": "https://notion.so/page-new"}, status=200)),
        ("PATCH", "api.notion.com/v1/pages/page-1", json_response({"id": "page-1", "url": "https://notion.so/page-1"})),
    ])
    services = FakeServices(secrets={"NOTION_API_KEY": "notion-key"}, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        bound = services.to_services()
        writer = NotionWriter(bound)
        created = asyncio.run(writer.write_summary(_payload(), {"enabled": True, "database_id": "db-1"}))
        updated = asyncio.run(writer.write_summary(_payload(), {"enabled": True, "database_id": "db-1"},
                                                   existing_record={"page_id": "page-1"}))

    assert created == {"page_id": "page-new", "url": "https://notion.so/page-new"}
    assert updated["page_id"] == "page-1"
    create, patch = http.requests
    assert create["headers"]["Authorization"] == "Bearer notion-key"
    assert create["headers"]["Notion-Version"] == NotionWriter.API_VERSION
    assert create["json"]["parent"] == {"database_id": "db-1"}
    assert create["json"]["properties"]["Name"]["title"][0]["text"]["content"] == "Weekly Sync"
    assert {block["type"] for block in create["json"]["children"]} == {"heading_2", "paragraph"}
    assert "children" not in patch["json"]
    assert patch["json"]["properties"]["Name"]["title"][0]["text"]["content"] == "Weekly Sync"


def test_notion_writer_requires_an_api_key(tmp_path, plugin):
    http = FakeHttp()
    services = FakeServices(secrets={}, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        writer = NotionWriter(services.to_services())
        with pytest.raises(TeamsPipelineSinkError, match="NOTION_API_KEY is not configured"):
            asyncio.run(writer.write_summary(_payload(), {"enabled": True, "database_id": "db-1"}))
    assert http.requests == []


def test_notion_writer_reports_the_http_error(tmp_path, plugin):
    http = FakeHttp([("POST", "api.notion.com/v1/pages", json_response({"message": "database not found"}, status=404))])
    services = FakeServices(secrets={"NOTION_API_KEY": "notion-key"}, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        writer = NotionWriter(services.to_services())
        with pytest.raises(TeamsPipelineSinkError, match="HTTP 404: database not found"):
            asyncio.run(writer.write_summary(_payload(), {"enabled": True, "database_id": "db-1"}))


def test_linear_writer_creates_and_updates_issues(tmp_path, plugin):
    def graphql(request):
        query = request["json"]["query"]
        variables = request["json"]["variables"]
        if "issueCreate" in query:
            assert variables["input"]["teamId"] == "team-1"
            return json_response({"data": {"issueCreate": {"success": True, "issue": {
                "id": "issue-1", "identifier": "ENG-1", "url": "https://linear.app/issue-1"}}}})
        assert variables["id"] == "issue-1"
        return json_response({"data": {"issueUpdate": {"success": True, "issue": {
            "id": "issue-1", "identifier": "ENG-1", "url": "https://linear.app/issue-1"}}}})

    http = FakeHttp([("POST", "api.linear.app/graphql", graphql)])
    services = FakeServices(secrets={"LINEAR_API_KEY": "linear-key"}, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        writer = LinearWriter(services.to_services())
        created = asyncio.run(writer.write_summary(_payload(), {"enabled": True, "team_id": "team-1"}))
        updated = asyncio.run(writer.write_summary(_payload(), {"enabled": True, "team_id": "team-1"},
                                                  existing_record={"issue_id": "issue-1"}))

    assert created == {"issue_id": "issue-1", "identifier": "ENG-1", "url": "https://linear.app/issue-1"}
    assert updated["issue_id"] == "issue-1"
    assert http.requests[0]["headers"]["Authorization"] == "linear-key"
    assert "## Key Decisions" in http.requests[0]["json"]["variables"]["input"]["description"]


def test_linear_writer_requires_a_team_when_creating(tmp_path, plugin):
    http = FakeHttp()
    services = FakeServices(secrets={"LINEAR_API_KEY": "linear-key"}, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        writer = LinearWriter(services.to_services())
        with pytest.raises(TeamsPipelineSinkError, match="team_id"):
            asyncio.run(writer.write_summary(_payload(), {"enabled": True}))


def test_write_sinks_records_nothing_when_enabled_sink_has_no_writer(tmp_path):
    store = TeamsPipelineStore(tmp_path / "store.json")
    pipeline = TeamsMeetingPipeline(
        graph_client=object(),
        store=store,
        config={"notion": {"enabled": True, "database_id": "db-1"}, "linear": {"enabled": True, "team_id": "team-1"}},
    )
    asyncio.run(pipeline._write_sinks(_job(), _payload()))
    # A skipped sink must not leave a record: a later run with a writer would treat it as delivered.
    assert store.get_sink_record("notion:mtg-1") is None
    assert store.get_sink_record("linear:mtg-1") is None


def test_real_writers_through_the_pipeline_record_sink_keys(tmp_path, plugin):
    http = FakeHttp([
        ("POST", "api.notion.com/v1/pages", json_response({"id": "page-1", "url": "https://notion.so/page-1"})),
    ])
    services = FakeServices(secrets={"NOTION_API_KEY": "notion-key"}, http=http)
    store = TeamsPipelineStore(tmp_path / "store.json")
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        bound = services.to_services()
        pipeline = TeamsMeetingPipeline(
            graph_client=object(), store=store, services=bound,
            config={"notion": {"enabled": True, "database_id": "db-1"}},
            notion_writer=NotionWriter(bound),
        )
        job = asyncio.run(pipeline._write_sinks(_job(), _payload()))
    assert job is None  # _write_sinks returns None; the sink record carries the result
    assert store.get_sink_record("notion:mtg-1")["page_id"] == "page-1"
