"""Smart-home tool behaviour through the SDK TestHost and a fake Home Assistant HTTP service."""

from __future__ import annotations

import pytest

from hermes_sdk import HttpError, ToolError
from hermes_sdk.testing import FakeServices, TestHost

from conftest import HA_URL, SAMPLE_STATES, TOKEN, FakeHttp, json_response, text_response

STATES_ROUTE = ("GET", "/api/states", json_response(SAMPLE_STATES))


def _host(ha_plugin, http, **secrets):
    values = {"HASS_TOKEN": TOKEN, "HASS_URL": HA_URL}
    values.update(secrets)
    values = {k: v for k, v in values.items() if v is not None}
    return TestHost(
        ha_plugin.plugin,
        services=FakeServices(secrets=values, http=http),
        plugin_id="homeassistant",
    )


# ── ha_list_entities ─────────────────────────────────────────────────────────


class TestListEntities:
    def test_bare_call_returns_compact_entities(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_list_entities", {})
        assert result["count"] == len(SAMPLE_STATES)
        first = result["entities"][0]
        assert first == {"entity_id": "light.bedroom", "state": "on", "friendly_name": "Bedroom Light"}
        assert "truncated" not in result
        assert http.requests[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"

    def test_domain_filter(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_list_entities", {"domain": "light"})
        assert [e["entity_id"] for e in result["entities"]] == ["light.bedroom", "light.kitchen"]

    def test_name_matches_friendly_name_or_entity_id(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_list_entities", {"name": "kitchen"})
        assert [e["entity_id"] for e in result["entities"]] == ["light.kitchen", "sensor.temperature"]

    def test_explicit_entity_ids_supersede_other_filters(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http) as host:
            result = host.call_tool(
                "ha_list_entities", {"domain": "switch", "entity_ids": ["light.kitchen"]})
        assert [e["entity_id"] for e in result["entities"]] == ["light.kitchen"]

    def test_area_uses_the_websocket_registry(self, ha_plugin, tools, monkeypatch):
        states = [
            {"entity_id": "light.desk", "state": "on", "attributes": {"friendly_name": "Desk Lamp"}},
            {"entity_id": "sensor.temp", "state": "21", "attributes": {"friendly_name": "Hall Temp"}},
        ]
        http = FakeHttp([("GET", "/api/states", json_response(states))])
        seen = {}

        async def fake_pull(url, token, trust_env=False):
            seen.update(url=url, token=token)
            return {"light.desk": "Office"}, {"light.desk": "Desk Lamp"}

        monkeypatch.setattr(tools, "_pull_registry", fake_pull)
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_list_entities", {"area": "office"})
        assert seen == {"url": HA_URL, "token": TOKEN}
        assert result["count"] == 1
        assert result["entities"][0] == {
            "entity_id": "light.desk", "state": "on", "friendly_name": "Desk Lamp",
            "area": "Office", "device": "Desk Lamp",
        }

    def test_area_fallback_matches_names_and_caches_the_failure(self, ha_plugin, tools, monkeypatch):
        calls = []

        async def broken_pull(url, token, trust_env=False):
            calls.append(url)
            raise RuntimeError("registry down")

        monkeypatch.setattr(tools, "_pull_registry", broken_pull)
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http) as host:
            first = host.call_tool("ha_list_entities", {"area": "bedroom"})
            second = host.call_tool("ha_list_entities", {"area": "kitchen"})
        # "Bedroom Humidity" carries attributes.area; "Bedroom Light" names the room.
        assert [e["entity_id"] for e in first["entities"]] == ["light.bedroom", "sensor.humidity"]
        assert [e["entity_id"] for e in second["entities"]] == ["light.kitchen", "sensor.temperature"]
        assert len(calls) == 1  # the failure is remembered for _REGISTRY_FAILURE_TTL

    def test_max_caps_results_and_marks_truncation(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_list_entities", {"max": 2})
        assert result["count"] == 2
        assert result["truncated"] is True
        assert "Showing first 2 of 7" in result["truncated_note"]

    def test_numeric_string_max_is_accepted(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_list_entities", {"max": "3"})
        assert result["count"] == 3 and result["truncated"] is True

    def test_invalid_max_string_is_a_tool_error(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_list_entities", {"max": "lots"})
        assert isinstance(result, ToolError)
        assert "Invalid 'max' value" in result.message

    def test_operator_max_entities_cap(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http, HASS_MAX_ENTITIES="4") as host:
            capped = host.call_tool("ha_list_entities", {})
            explicit = host.call_tool("ha_list_entities", {"max": 6})
        assert capped["count"] == 4 and capped["truncated"] is True
        assert explicit["count"] == 6 and explicit["truncated"] is True

    def test_operator_allowlist_and_denylist(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(
            ha_plugin, http,
            HASS_ENTITY_ALLOWLIST="light.*, sensor.temperature",
            HASS_ENTITY_DENYLIST="light.kitchen",
        ) as host:
            result = host.call_tool("ha_list_entities", {})
        assert [e["entity_id"] for e in result["entities"]] == ["light.bedroom", "sensor.temperature"]

    def test_url_without_scheme_is_reported(self, ha_plugin):
        http = FakeHttp([STATES_ROUTE])
        with _host(ha_plugin, http, HASS_URL="homeassistant.local:8123") as host:
            result = host.call_tool("ha_list_entities", {})
        assert isinstance(result, ToolError)
        assert "has no http:// or https:// scheme" in result.message
        assert http.requests == []

    def test_policy_refusal_explains_private_addresses(self, ha_plugin):
        http = FakeHttp([
            ("GET", "/api/states", HttpError(
                "Blocked: URL is not public http(s), or resolves to a private or internal address",
                "refused")),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_list_entities", {})
        assert isinstance(result, ToolError)
        assert "security.allow_private_urls" in result.message


# ── ha_get_state ─────────────────────────────────────────────────────────────


def _state_route(entity_id: str = "sensor.temperature"):
    payload = {
        "entity_id": entity_id,
        "state": "22.5",
        "attributes": {"friendly_name": "Kitchen Temperature", "unit_of_measurement": "C",
                       "last_triggered": "2026-03-01T11:30:00+00:00"},
        "last_changed": "2026-03-01T12:00:00+00:00",
        "last_updated": "2026-03-01T12:00:00.123456+00:00",
    }
    return ("GET", f"/api/states/{entity_id}", json_response(payload))


class TestGetState:
    def test_returns_attributes_with_local_time_twins(self, ha_plugin):
        http = FakeHttp([
            _state_route(),
            ("GET", "/api/config", json_response({"time_zone": "Europe/Berlin"})),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_get_state", {"entity_id": "sensor.temperature"})
        assert result["entity_id"] == "sensor.temperature"
        assert result["state"] == "22.5"
        assert result["attributes"]["unit_of_measurement"] == "C"
        assert result["last_changed_local"] == "2026-03-01T13:00:00+01:00"
        assert result["last_updated_local"] == "2026-03-01T13:00:00.123456+01:00"
        assert result["attributes"]["last_triggered_local"] == "2026-03-01T12:30:00+01:00"
        assert result["last_changed"] == "2026-03-01T12:00:00+00:00"

    def test_config_failure_falls_back_to_machine_local_time(self, ha_plugin):
        from datetime import datetime

        http = FakeHttp([
            _state_route(),
            ("GET", "/api/config", text_response("boom", status=500)),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_get_state", {"entity_id": "sensor.temperature"})
        assert result["state"] == "22.5"
        # The instance zone could not be read, so the twin carries the machine's own offset,
        # never the Berlin (+01:00) offset the instance would have supplied.
        local = datetime.fromisoformat(result["last_changed_local"])
        assert local.utcoffset() == datetime.now().astimezone().utcoffset()
        assert result["attributes"]["last_triggered_local"].endswith(
            result["last_changed_local"][-6:])

    def test_platform_timezone_setting_skips_the_config_call(self, ha_plugin):
        from hermes_sdk.platform import PlatformSettings
        from hermes_sdk.testing import FakeSettings

        http = FakeHttp([_state_route()])
        settings = FakeSettings(platforms={"homeassistant": PlatformSettings(extra={"timezone": "UTC"})})
        host = TestHost(
            ha_plugin.plugin,
            services=FakeServices(
                secrets={"HASS_TOKEN": TOKEN, "HASS_URL": HA_URL}, http=http, settings=settings),
            plugin_id="homeassistant",
        )
        with host:
            result = host.call_tool("ha_get_state", {"entity_id": "sensor.temperature"})
        assert result["last_changed_local"] == "2026-03-01T12:00:00+00:00"
        assert [r["path"] for r in http.requests] == ["/api/states/sensor.temperature"]

    def test_missing_entity_id_is_refused(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_get_state", {"entity_id": ""})
        assert isinstance(result, ToolError)
        assert "Missing required parameter: entity_id" in result.message

    @pytest.mark.parametrize("entity_id", ["light.A", "light", "light.kitchen\n", "../api/config"])
    def test_invalid_entity_id_format(self, ha_plugin, entity_id):
        http = FakeHttp([])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_get_state", {"entity_id": entity_id})
        assert isinstance(result, ToolError)
        assert "Invalid entity_id format" in result.message

    def test_operator_denylist_refuses_before_any_request(self, ha_plugin):
        http = FakeHttp([_state_route()])
        with _host(ha_plugin, http, HASS_ENTITY_DENYLIST="office_thermostat_*") as host:
            result = host.call_tool("ha_get_state", {"entity_id": "office_thermostat.0_x"})
        assert isinstance(result, ToolError)
        assert "excluded by operator config (excluded by HASS_ENTITY_DENYLIST)" in result.message
        assert http.requests == []

    def test_allowlist_miss_is_refused(self, ha_plugin):
        http = FakeHttp([_state_route()])
        with _host(ha_plugin, http, HASS_ENTITY_ALLOWLIST="climate.*") as host:
            result = host.call_tool("ha_get_state", {"entity_id": "sensor.temperature"})
        assert isinstance(result, ToolError)
        assert "not in HASS_ENTITY_ALLOWLIST" in result.message
        assert http.requests == []

    def test_404_is_reported(self, ha_plugin):
        http = FakeHttp([
            ("GET", "/api/states/light.ghost", text_response("Entity not found.", status=404)),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_get_state", {"entity_id": "light.ghost"})
        assert isinstance(result, ToolError)
        assert "Failed to get state for light.ghost: HTTP 404: Entity not found." in result.message


# ── ha_list_services ─────────────────────────────────────────────────────────


class TestListServices:
    NOTE_HTTP = [("GET", "/api/services", json_response([
        {"domain": "light", "services": {
            "turn_on": {"description": "Turn on", "fields": {"brightness": {"description": "0-255"}}},
            "turn_off": {"description": "Turn off"},
        }},
        {"domain": "notify", "services": {"notify": {"description": "Send"}}},
    ]))]

    def test_compacts_fields_and_domain_filter(self, ha_plugin):
        http = FakeHttp(self.NOTE_HTTP)
        with _host(ha_plugin, http) as host:
            everything = host.call_tool("ha_list_services", {})
            lights = host.call_tool("ha_list_services", {"domain": "light"})
        assert everything["count"] == 2
        assert everything["domains"][0]["services"]["turn_on"] == {
            "description": "Turn on", "fields": {"brightness": "0-255"}}
        assert everything["domains"][0]["services"]["turn_off"] == {"description": "Turn off"}
        assert lights["count"] == 1 and lights["domains"][0]["domain"] == "light"


# ── ha_call_service ──────────────────────────────────────────────────────────


class TestCallServiceValidation:
    @pytest.mark.parametrize("domain", ["shell_command", "command_line", "python_script", "pyscript",
                                        "hassio", "rest_command"])
    def test_blocked_domains(self, ha_plugin, domain):
        http = FakeHttp([])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {"domain": domain, "service": "turn_on"})
        assert isinstance(result, ToolError)
        assert "is blocked for security" in result.message
        assert http.requests == []

    @pytest.mark.parametrize("domain,service", [
        ("Light", "turn_on"), ("../api/config", "turn_on"), ("light", "turn_on\n"),
        ("light/../switch", "turn_on"),
    ])
    def test_invalid_domain_or_service(self, ha_plugin, domain, service):
        http = FakeHttp([])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {"domain": domain, "service": service})
        assert isinstance(result, ToolError)
        assert "Invalid domain format" in result.message or "Invalid service format" in result.message
        assert http.requests == []

    def test_invalid_entity_id(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http) as host:
            result = host.call_tool(
                "ha_call_service", {"domain": "light", "service": "turn_on", "entity_id": "Light.One"})
        assert isinstance(result, ToolError)
        assert "Invalid entity_id format" in result.message

    def test_data_json_string_is_parsed(self, ha_plugin):
        http = FakeHttp([
            ("POST", "/api/services/light/turn_on", json_response([{"entity_id": "light.kitchen", "state": "on"}])),
            ("GET", "/api/states/light.kitchen", json_response({"entity_id": "light.kitchen", "state": "off"})),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {
                "domain": "light", "service": "turn_on", "entity_id": "light.kitchen",
                "data": '{"brightness": 255}',
            })
        assert result["success"] is True
        post = next(r for r in http.requests if r["method"] == "POST")
        assert post["json"] == {"brightness": 255, "entity_id": "light.kitchen"}

    def test_invalid_data_json_string(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {
                "domain": "light", "service": "turn_on", "data": "{bad json"})
        assert isinstance(result, ToolError)
        assert "Invalid JSON string in 'data' parameter" in result.message

    def test_non_object_data_is_refused(self, ha_plugin, tools):
        from hermes_sdk.tools import ArgumentError

        http = FakeHttp([])
        with _host(ha_plugin, http) as host:
            with pytest.raises(ArgumentError):
                host.call_tool("ha_call_service", {
                    "domain": "light", "service": "turn_on", "data": [1, 2]})
        # A direct call with a non-object data value is refused by the handler as well.
        fake = FakeServices(secrets={"HASS_TOKEN": TOKEN, "HASS_URL": HA_URL}, http=http)
        try:
            outcome = tools.handle_call_service(
                fake.to_services(),
                {"domain": "light", "service": "turn_on", "data": [1, 2]})
            assert isinstance(outcome, ToolError)
            assert "expected a JSON object" in outcome.message
        finally:
            fake.dispose()


class TestCallServiceBehaviour:
    def test_reports_affected_entities(self, ha_plugin):
        http = FakeHttp([
            ("POST", "/api/services/light/turn_on",
             json_response([{"entity_id": "light.kitchen", "state": "on"}])),
            ("GET", "/api/states/light.kitchen", json_response({"entity_id": "light.kitchen", "state": "off"})),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {
                "domain": "light", "service": "turn_on", "entity_id": "light.kitchen"})
        assert result == {
            "success": True, "service": "light.turn_on",
            "affected_entities": [{"entity_id": "light.kitchen", "state": "on"}],
        }

    def test_retries_with_return_response_when_required(self, ha_plugin):
        http = FakeHttp([
            ("POST", "/api/services/weather/get_forecasts?return_response",
             json_response({"changed_states": [], "service_response": {"forecast": []}})),
            ("POST", "/api/services/weather/get_forecasts", text_response(
                "Service call requires responses but caller did not ask for responses.", status=400)),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {
                "domain": "weather", "service": "get_forecasts",
                "entity_id": "weather.home", "data": {"type": "daily"}})
        assert result["success"] is True
        assert result["service_response"] == {"forecast": []}
        posts = [r for r in http.requests if r["method"] == "POST"]
        assert [r["query"] for r in posts] == ["", "return_response"]

    def test_wrong_domain_error_names_the_right_one(self, ha_plugin):
        http = FakeHttp([
            ("POST", "/api/services/light/turn_on", json_response([])),
            ("GET", "/api/states/light.kitchen", json_response({"entity_id": "switch.kitchen", "state": "off"})),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {
                "domain": "light", "service": "turn_on", "entity_id": "light.kitchen"})
        assert result["success"] is False
        assert result["error"] == (
            "light.turn_on cannot target light.kitchen in the 'switch' domain. "
            "Call switch.turn_on instead.")

    def test_missing_entity_is_reported_as_404(self, ha_plugin):
        http = FakeHttp([
            ("POST", "/api/services/light/turn_on", json_response([])),
            ("GET", "/api/states/light.ghost", text_response("not found", status=404)),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {
                "domain": "light", "service": "turn_on", "entity_id": "light.ghost"})
        assert result["success"] is False
        assert "light.ghost does not exist in Home Assistant" in result["error"]

    def test_device_that_confirms_after_the_call_returns(self, ha_plugin, tools):
        tools._STATE_CONFIRM_DELAYS = (0,)
        try:
            # baseline read, the read triggered by the empty service response, then the recheck
            readings = iter(["off", "off", "on"])

            def next_state():
                return json_response({"entity_id": "light.kitchen", "state": next(readings)})

            http = FakeHttp([
                ("POST", "/api/services/light/turn_on", json_response([])),
                ("GET", "/api/states/light.kitchen", next_state),
            ])
            with _host(ha_plugin, http) as host:
                result = host.call_tool("ha_call_service", {
                    "domain": "light", "service": "turn_on", "entity_id": "light.kitchen"})
        finally:
            tools._STATE_CONFIRM_DELAYS = (0.25, 0.5, 0.75)
        assert result["success"] is True
        assert result["affected_entities"] == [{"entity_id": "light.kitchen", "state": "on"}]
        assert "is now 'on' (the device confirmed after the call returned)" in result["note"]

    def test_unconfirmed_device_is_reported(self, ha_plugin, tools):
        tools._STATE_CONFIRM_DELAYS = (0,)
        try:
            http = FakeHttp([
                ("POST", "/api/services/light/turn_on", json_response([])),
                ("GET", "/api/states/light.kitchen",
                 lambda: json_response({"entity_id": "light.kitchen", "state": "off"})),
            ])
            with _host(ha_plugin, http) as host:
                result = host.call_tool("ha_call_service", {
                    "domain": "light", "service": "turn_on", "entity_id": "light.kitchen"})
        finally:
            tools._STATE_CONFIRM_DELAYS = (0.25, 0.5, 0.75)
        assert result["success"] is False
        assert "was accepted but light.kitchen is still 'off'" in result["error"]

    def test_already_satisfied_state_is_success_with_a_note(self, ha_plugin, tools):
        tools._STATE_CONFIRM_DELAYS = ()
        try:
            http = FakeHttp([
                ("POST", "/api/services/light/turn_off", json_response([])),
                ("GET", "/api/states/light.kitchen", json_response({"entity_id": "light.kitchen", "state": "off"})),
            ])
            with _host(ha_plugin, http) as host:
                result = host.call_tool("ha_call_service", {
                    "domain": "light", "service": "turn_off", "entity_id": "light.kitchen"})
        finally:
            tools._STATE_CONFIRM_DELAYS = (0.25, 0.5, 0.75)
        assert result["success"] is True
        assert "was already in state 'off'" in result["note"]

    def test_entity_id_in_data_is_used_for_verification(self, ha_plugin):
        http = FakeHttp([
            ("POST", "/api/services/homeassistant/turn_off",
             json_response([{"entity_id": "light.kitchen", "state": "off"}])),
            ("GET", "/api/states/light.kitchen", json_response({"entity_id": "light.kitchen", "state": "on"})),
        ])
        with _host(ha_plugin, http) as host:
            result = host.call_tool("ha_call_service", {
                "domain": "homeassistant", "service": "turn_off",
                "data": {"entity_id": "light.kitchen"}})
        assert result["success"] is True
        assert result["affected_entities"] == [{"entity_id": "light.kitchen", "state": "off"}]


class TestCallServiceOperatorPolicy:
    def test_entity_all_is_refused(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http, HASS_ENTITY_ALLOWLIST="light.*") as host:
            result = host.call_tool("ha_call_service", {
                "domain": "light", "service": "turn_off", "data": {"entity_id": "all"}})
        assert isinstance(result, ToolError)
        assert "Refused by operator config" in result.message
        assert "would act on every entity" in result.message

    def test_entity_all_as_entity_id_is_invalid(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http, HASS_ENTITY_ALLOWLIST="light.*") as host:
            result = host.call_tool("ha_call_service", {
                "domain": "light", "service": "turn_off", "entity_id": "all"})
        assert isinstance(result, ToolError)
        assert "Invalid entity_id format: 'all'" in result.message

    def test_indirect_area_target_is_refused(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http, HASS_ENTITY_ALLOWLIST="light.*") as host:
            result = host.call_tool("ha_call_service", {
                "domain": "light", "service": "turn_off", "data": {"area_id": "office"}})
        assert isinstance(result, ToolError)
        assert "targets by area_id" in result.message

    def test_domain_without_entity_is_refused(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http, HASS_ENTITY_ALLOWLIST="light.*") as host:
            result = host.call_tool("ha_call_service", {"domain": "light", "service": "turn_on"})
        assert isinstance(result, ToolError)
        assert "names no entity" in result.message

    def test_notify_needs_no_entity(self, ha_plugin):
        http = FakeHttp([
            ("POST", "/api/services/notify/notify", json_response([])),
        ])
        with _host(ha_plugin, http, HASS_ENTITY_ALLOWLIST="light.*") as host:
            result = host.call_tool("ha_call_service", {
                "domain": "notify", "service": "notify", "data": {"message": "hi"}})
        assert result["success"] is True

    def test_script_service_is_checked_as_its_entity(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http, HASS_ENTITY_ALLOWLIST="light.*") as host:
            result = host.call_tool("ha_call_service", {
                "domain": "script", "service": "movie_time", "entity_id": "light.kitchen"})
        assert isinstance(result, ToolError)
        assert "script.movie_time is not in HASS_ENTITY_ALLOWLIST" in result.message

    def test_denylisted_target_is_refused(self, ha_plugin):
        http = FakeHttp([])
        with _host(ha_plugin, http, HASS_ENTITY_DENYLIST="office_thermostat_*") as host:
            result = host.call_tool("ha_call_service", {
                "domain": "climate", "service": "turn_off", "entity_id": "office_thermostat.0"})
        assert isinstance(result, ToolError)
        assert "office_thermostat.0 is excluded by HASS_ENTITY_DENYLIST" in result.message


# ── pure helpers ─────────────────────────────────────────────────────────────


class TestHelpers:
    def test_entity_matches_family_prefix_with_dot_or_underscore(self, tools):
        assert tools._entity_matches("office_thermostat.0_x", ["office_thermostat_*"])
        assert tools._entity_matches("office_thermostat", ["office_thermostat_*"])
        assert not tools._entity_matches("climate.office_zombie", ["climate.office"])
        assert tools._entity_matches("climate.office", ["climate.office"])
        assert tools._entity_matches("sensor.office_temp", ["sensor.office_*"])

    def test_recorded_state_service_always_refused_with_filters(self, tools):
        reason = tools._service_call_violation(
            "bang_olufsen", "beolink_allstandby", {}, ["light.*"], [])
        assert "acts on server-resolved devices" in reason

    def test_parse_service_response_shapes(self, tools):
        bare = tools._parse_service_response(
            "light", "turn_on", [{"entity_id": "light.kitchen", "state": "on"}], "light.kitchen")
        assert bare == {"success": True, "service": "light.turn_on",
                        "affected_entities": [{"entity_id": "light.kitchen", "state": "on"}]}
        wrapped = tools._parse_service_response(
            "weather", "get_forecasts", {"changed_states": [], "service_response": {"forecast": [1]}})
        assert wrapped["service_response"] == {"forecast": [1]}

    def test_requested_state_reached(self, tools):
        assert tools._requested_state_reached("turn_off", "off") is True
        assert tools._requested_state_reached("turn_off", "on") is False
        assert tools._requested_state_reached("turn_on", "playing") is True
        assert tools._requested_state_reached("toggle", "on") is False
        assert tools._requested_state_reached("set_temperature", "heat") is None

    def test_local_timestamp_handles_missing_and_naive_values(self, tools):
        assert tools._local_timestamp(None) is None
        assert tools._local_timestamp("not a date") is None
        assert tools._local_timestamp("2026-03-01T12:00:00", "UTC") == "2026-03-01T12:00:00+00:00"
        # An unknown zone falls back to the machine's local time without raising.
        assert tools._local_timestamp("2026-03-01T12:00:00+00:00", "Not/AZone") is not None
