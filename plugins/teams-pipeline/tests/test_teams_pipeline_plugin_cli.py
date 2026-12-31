"""Tests for the `eva teams-pipeline` CLI through the SDK TestHost."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from hermes_sdk.services import PluginInventory, RegisteredPlatform
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

from eva_teams_pipeline_plugin import cli, subscriptions
from eva_teams_pipeline_plugin.models import TeamsMeetingPipelineJob, TeamsMeetingRef
from eva_teams_pipeline_plugin.store import TeamsPipelineStore
from fakes import GRAPH_SECRETS, GraphHttp, json_response

COMMANDS = {
    "teams-pipeline", "teams-pipeline list", "teams-pipeline show", "teams-pipeline run",
    "teams-pipeline fetch", "teams-pipeline subscriptions", "teams-pipeline subscribe",
    "teams-pipeline renew-subscription", "teams-pipeline delete-subscription",
    "teams-pipeline maintain-subscriptions", "teams-pipeline token-health", "teams-pipeline validate",
}


def _platforms(*names: str):
    return lambda: PluginInventory(plugins=(), tools=(), platforms=tuple(RegisteredPlatform(name) for name in names))


def _services(tmp_path, *, secrets=None, settings=None, http=None, connected=("msgraph_webhook", "teams"),
              inventory_platforms=("msgraph_webhook", "teams")):
    return FakeServices(
        profile_home=tmp_path, profile="default",
        secrets=secrets if secrets is not None else GRAPH_SECRETS,
        settings=settings or {}, http=http or GraphHttp(),
        policy=FakePolicy(connected_platforms=connected),
        inventory=_platforms(*inventory_platforms),
    )


def _seed_job(store_path, **fields):
    store = TeamsPipelineStore(store_path)
    store.upsert_job("job-1", {
        "event_id": "evt-1", "source_event_type": "updated", "dedupe_key": "evt-1",
        "status": "completed", "meeting_ref": {"meeting_id": "meeting-1"}, **fields})
    return store


def test_declares_the_teams_pipeline_commands(plugin):
    from hermes_sdk.commands import CliCommand

    names = {ext.name for ext in plugin.plugin.extensions if isinstance(ext, CliCommand)}
    assert names == COMMANDS
    aliases = {ext.name: ext.aliases for ext in plugin.plugin.extensions if isinstance(ext, CliCommand)}
    assert aliases["teams-pipeline list"] == ("ls",)
    assert aliases["teams-pipeline run"] == ("replay",)
    assert aliases["teams-pipeline fetch"] == ("test",)
    assert aliases["teams-pipeline subscriptions"] == ("subs",)
    assert aliases["teams-pipeline token-health"] == ("token",)
    aux = [ext.name for ext in plugin.plugin.extensions if type(ext).__name__ == "AuxiliaryTask"]
    assert aux == ["meeting_summary"]
    assert plugin.plugin.tools == ()


def test_root_prints_usage(tmp_path, plugin):
    with TestHost(plugin.plugin, services=_services(tmp_path), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline", [])
    assert result.status == 2
    assert result.text.startswith("Usage: eva teams-pipeline {")


def test_show_prints_job_json(tmp_path, plugin):
    store_path = tmp_path / "teams_pipeline_store.json"
    _seed_job(store_path)
    with TestHost(plugin.plugin, services=_services(tmp_path), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline show", ["job-1", "--store-path", str(store_path)])
    payload = json.loads(result.text)
    assert result.status == 0
    assert payload["job_id"] == "job-1"
    assert payload["meeting_ref"]["meeting_id"] == "meeting-1"


def test_show_unknown_job_reports_it(tmp_path, plugin):
    with TestHost(plugin.plugin, services=_services(tmp_path), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline show", ["nope"])
    assert result.status == 0
    assert result.text == "Unknown job: nope"


def test_list_filters_by_status_and_limit(tmp_path, plugin):
    store_path = tmp_path / "teams_pipeline_store.json"
    _seed_job(store_path)
    with TestHost(plugin.plugin, services=_services(tmp_path), plugin_id="teams-pipeline") as host:
        listed = host.run_command("teams-pipeline list", ["--limit", "1", "--status", "completed", "--store-path", str(store_path)])
        empty = host.run_command("teams-pipeline list", ["--status", "failed"])
    assert "1 Teams pipeline job(s):" in listed.text
    assert "◆ job-1" in listed.text
    assert empty.text == "No Teams meeting pipeline jobs found."


def test_validate_accepts_msgraph_credentials_for_graph_delivery(tmp_path, plugin):
    store_path = tmp_path / "store.json"
    services = _services(tmp_path, settings={
        "teams_delivery": {"mode": "graph", "team_id": "team-1", "channel_id": "channel-1"}})
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline validate", ["--store-path", str(store_path)])
    payload = json.loads(result.text)
    assert payload["ok"] is True, payload["issues"]
    assert payload["issues"] == []
    assert payload["graph_config"] == {"tenant_id": True, "client_id": True, "client_secret": True}
    assert payload["teams_enabled"] is True
    assert payload["teams_delivery_mode"] == "graph"
    assert payload["webhook_enabled"] is True
    assert payload["platforms"]["msgraph_webhook_registered"] is True
    assert payload["store_path"] == str(store_path)


def test_validate_reports_missing_credentials_and_webhook_platform(tmp_path, plugin):
    services = _services(tmp_path, secrets={}, connected=(), inventory_platforms=())
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline validate", [])
    payload = json.loads(result.text)
    assert payload["ok"] is False
    assert "Microsoft Graph app-only credentials are incomplete." in payload["issues"]
    assert "The msgraph_webhook platform is not registered." in payload["issues"]
    assert "Teams outbound delivery is disabled." in payload["warnings"]


def test_validate_names_an_explicit_store_path_as_shared(tmp_path, plugin):
    store_path = tmp_path / "shared.json"
    services = _services(tmp_path, secrets={"MSGRAPH_WEBHOOK_STORE_PATH": str(store_path)})
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline validate", [])
    warnings = json.loads(result.text)["warnings"]
    assert any("every profile this gateway serves shares it" in warning for warning in warnings)


@pytest.mark.parametrize("content", ['{"jobs": {"job-1": {"status": "comp', '[]', '{"jobs": ["job-1"]}'])
def test_an_unreadable_store_is_reported_and_left_alone(tmp_path, plugin, content):
    path = tmp_path / "store.json"
    path.write_text(content, encoding="utf-8")
    with TestHost(plugin.plugin, services=_services(tmp_path), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline list", ["--store-path", str(path)])
    assert result.status == 1
    assert str(path) in result.text
    assert path.read_text(encoding="utf-8") == content


def test_missing_graph_credentials_print_the_setup_hint(tmp_path, plugin):
    services = FakeServices(profile_home=tmp_path, secrets={}, http=GraphHttp())
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline subscriptions", [])
    assert result.status == 1
    assert "MSGRAPH_TENANT_ID" in result.text
    assert "<test-secrets>" in result.text


def test_subscribe_creates_and_records_a_subscription(tmp_path, plugin):
    expires = "2027-01-01T00:00:00Z"
    created = {"id": "sub-new", "resource": "communications/onlineMeetings/getAllTranscripts",
               "changeType": "created", "notificationUrl": "https://example.org/hook",
               "expirationDateTime": expires, "clientState": "state-1"}
    http = GraphHttp([("POST", "/v1.0/subscriptions", json_response(created))])
    store_path = tmp_path / "store.json"
    services = _services(tmp_path, http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline subscribe", [
            "--resource", "communications/onlineMeetings/getAllTranscripts",
            "--notification-url", "https://example.org/hook", "--client-state", "state-1",
            "--expiration", expires, "--store-path", str(store_path)])
    assert result.status == 0
    assert json.loads(result.text) == created
    request = http.graph_requests()[0]
    assert request["json"] == {
        "changeType": "created", "notificationUrl": "https://example.org/hook",
        "resource": "communications/onlineMeetings/getAllTranscripts",
        "expirationDateTime": expires, "latestSupportedTlsVersion": "v1_2", "clientState": "state-1"}
    record = TeamsPipelineStore(store_path).get_subscription("sub-new")
    assert record is not None and record["status"] == "active"


def test_maintenance_skips_just_expired_subscription(tmp_path, plugin, monkeypatch):
    expiry = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(subscriptions, "_utc_now", lambda: expiry + timedelta(microseconds=500_000))
    store_path = tmp_path / "store.json"
    store = TeamsPipelineStore(store_path)
    store.upsert_subscription("sub-1", {"status": "active"})

    listed = {"id": "sub-1", "resource": "communications/callRecords", "changeType": "created",
              "notificationUrl": "https://example.org/hook", "expirationDateTime": expiry.isoformat()}
    http = GraphHttp([("GET", "/v1.0/subscriptions", json_response({"value": [listed]}))])
    status = None
    with TestHost(plugin.plugin, services=_services(tmp_path, http=http), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline maintain-subscriptions", ["--store-path", str(store_path)])
        status = result.status
    assert status == 0
    assert store.list_subscriptions()["sub-1"]["status"] == "expired"


def test_only_an_explicit_renewal_puts_a_listed_subscription_under_maintenance(tmp_path, plugin):
    """Listing used to store every subscription it saw, so maintenance then renewed ones Eva never created."""
    expires = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    # Graph never returns the clientState in a listing.
    listed = {"id": "sub-1", "resource": "communications/callRecords", "changeType": "created",
              "notificationUrl": "https://elsewhere.example/hook", "clientState": None, "expirationDateTime": expires}
    renewed: list[str] = []

    def patch(request):
        renewed.append(request["url"])
        return json_response({**listed, **request["json"]})

    http = GraphHttp([
        ("GET", "/v1.0/subscriptions", json_response({"value": [listed]})),
        ("PATCH", "/v1.0/subscriptions/sub-1", patch),
    ])
    store_path = tmp_path / "store.json"
    with TestHost(plugin.plugin, services=_services(tmp_path, http=http), plugin_id="teams-pipeline") as host:
        for argv in (
            ["subscriptions", "--store-path", str(store_path)],
            ["maintain-subscriptions", "--client-state", "ours", "--store-path", str(store_path)],
        ):
            assert host.run_command(f"teams-pipeline {argv[0]}", argv[1:]).status == 0
        assert renewed == []
        assert host.run_command("teams-pipeline renew-subscription", [
            "sub-1", "--expiration", expires, "--store-path", str(store_path)]).status == 0
        assert host.run_command("teams-pipeline maintain-subscriptions", [
            "--client-state", "ours", "--store-path", str(store_path)]).status == 0

    assert renewed == ["https://graph.microsoft.com/v1.0/subscriptions/sub-1"] * 2
    assert all("expirationDateTime" in request["json"]
               for request in http.graph_requests() if request["method"] == "PATCH")


def test_delete_subscription_removes_the_local_record(tmp_path, plugin):
    store_path = tmp_path / "store.json"
    store = TeamsPipelineStore(store_path)
    store.upsert_subscription("sub-1", {"status": "active"})
    http = GraphHttp([("DELETE", "/v1.0/subscriptions/sub-1", json_response({}, status=204))])
    with TestHost(plugin.plugin, services=_services(tmp_path, http=http), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline delete-subscription", ["sub-1", "--store-path", str(store_path)])
    assert result.status == 0
    assert json.loads(result.text)["subscription_id"] == "sub-1"
    assert store.get_subscription("sub-1") is None


def test_token_health_reports_configuration(tmp_path, plugin):
    with TestHost(plugin.plugin, services=_services(tmp_path), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline token-health", [])
        forced = host.run_command("teams-pipeline token-health", ["--force-refresh"])
    payload = json.loads(result.text)
    assert payload["configured"] is True
    assert payload["tenant_id"] == "tenant"
    assert payload["token_url"].endswith("/tenant/oauth2/v2.0/token")
    refreshed = json.loads(forced.text)
    assert refreshed["last_refresh_succeeded"] is True
    assert refreshed["access_token_length"] == len("graph-token")


def test_fetch_requires_a_meeting_or_join_url(tmp_path, plugin):
    with TestHost(plugin.plugin, services=_services(tmp_path), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline fetch", [])
    assert result.text == "meeting_id or join_web_url is required"


def test_fetch_dry_runs_artifact_resolution(tmp_path, plugin):
    http = GraphHttp([
        ("GET", "/transcripts/tx-1/content", lambda request: _text_vtt()),
        ("GET", "/transcripts", json_response({"value": [{"id": "tx-1", "displayName": "transcript.vtt"}]})),
        ("GET", "/recordings", json_response({"value": [{"id": "rec-1", "displayName": "recording.mp4"}]})),
        ("GET", "/v1.0/users/org-1/onlineMeetings/MSo-1", json_response({"id": "MSo-1", "subject": "Standup"})),
    ])
    with TestHost(plugin.plugin, services=_services(tmp_path, http=http), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline fetch", [
            "--meeting-id", "MSo-1", "--organizer-user-id", "org-1"])
    payload = json.loads(result.text)
    assert result.status == 0
    assert payload["meeting_ref"]["meeting_id"] == "MSo-1"
    assert payload["transcript_available"] is True
    assert payload["recording_count"] == 1
    assert payload["transcript_preview"].startswith("WEBVTT")


def _text_vtt():
    from hermes_sdk import HttpResponse
    body = b"WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n<v Ada>Hello</v>\n"
    return HttpResponse(200, {"Content-Type": "text/vtt"}, body)


def test_run_replays_a_job_through_the_runtime(monkeypatch, tmp_path, plugin):
    captured = {}

    class StubPipeline:
        notion_writer = "notion-writer"

        def __init__(self, services, store):
            captured["services"] = services
            captured["store"] = store

        async def run_job(self, job_id):
            captured["job_id"] = job_id
            return TeamsMeetingPipelineJob(
                job_id=job_id, event_id="ev-1", source_event_type="transcript", dedupe_key="dk-1",
                status="completed", meeting_ref=TeamsMeetingRef(meeting_id="mtg-1"),
            )

    monkeypatch.setattr(cli, "build_pipeline_runtime", lambda services, store=None, config=None: StubPipeline(services, store))
    store_path = tmp_path / "store.json"
    with TestHost(plugin.plugin, services=_services(tmp_path), plugin_id="teams-pipeline") as host:
        result = host.run_command("teams-pipeline run", ["job-1", "--store-path", str(store_path)])

    assert result.status == 0
    assert json.loads(result.text)["job_id"] == "job-1"
    assert captured["job_id"] == "job-1"
    assert captured["store"].path == store_path
