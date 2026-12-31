"""Gateway transport behaviour: settings parsing, event filtering, notification sends, standalone sends."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager

import pytest

from hermes_sdk import HttpError
from hermes_sdk.platform import Media, Outbound, PlatformSettings
from hermes_sdk.testing import FakePolicy, FakeServices

from conftest import HA_URL, SAMPLE_STATES, TOKEN, FakeHttp, json_response, text_response


@contextmanager
def _adapter(ha_plugin, http=None, *, extra=None, token=TOKEN, secrets=None, policy=None):
    values = {"HASS_TOKEN": TOKEN, "HASS_URL": HA_URL} if secrets is None else secrets
    fake = FakeServices(secrets=values, http=http, policy=policy or FakePolicy())
    try:
        yield ha_plugin.HomeAssistantAdapter(
            fake.to_services(), PlatformSettings(token=token, extra=extra or {}))
    finally:
        fake.dispose()


def _event(entity_id: str, old: str | None, new: str | None, *, time_fired: str | None = None,
           old_attrs: dict | None = None, new_attrs: dict | None = None) -> dict:
    return {
        "time_fired": time_fired or "2026-03-01T12:00:00.000001+00:00",
        "data": {
            "entity_id": entity_id,
            "old_state": None if old is None else {"state": old, "attributes": old_attrs or {}},
            "new_state": None if new is None else {"state": new, "attributes": new_attrs or {}},
        },
    }


def _collect():
    messages = []

    async def dispatch(message):
        messages.append(message)

    return messages, dispatch


class TestSettings:
    def test_platform_settings_win_over_environment(self, ha_plugin):
        with _adapter(
            ha_plugin, extra={"url": "https://ha.example.com", "cooldown_seconds": "5",
                              "ws_heartbeat_seconds": 0, "notification_id": "my_note",
                              "watch_entities": ["light.kitchen"], "watch_all": "false",
                              "ignore_entities": ["sensor.noise"]},
            token="settings-token",
        ) as adapter:
            assert adapter._hass_url == "https://ha.example.com"
            assert adapter._hass_token == "settings-token"
            assert adapter._cooldown_seconds == 5
            assert adapter._ws_heartbeat is None
            assert adapter._notification_id == "my_note"
            assert adapter._watch_entities == {"light.kitchen"}
            assert adapter._watch_all is False
            assert adapter._ignore_entities == {"sensor.noise"}

    def test_environment_defaults(self, ha_plugin):
        with _adapter(ha_plugin) as adapter:
            assert adapter._hass_url == HA_URL
            assert adapter._hass_token == TOKEN
            assert adapter._cooldown_seconds == 30
            assert adapter._ws_heartbeat == 30.0
            assert adapter._notification_id == "eva_agent"
            assert adapter._default_report_unavailable is True

    @pytest.mark.parametrize("raw,expected", [
        (None, 30), ("", 30), ("abc", 30), (-5, 0), ("2.7", 2), (10, 10),
    ])
    def test_read_cooldown(self, ha_plugin, raw, expected):
        assert ha_plugin.HomeAssistantAdapter._read_cooldown(raw) == expected

    @pytest.mark.parametrize("raw,expected", [
        (None, 30.0), ("", 30.0), ("abc", 30.0), (0, None), ("0", None), (15, 15.0), ("12.5", 12.5),
    ])
    def test_read_heartbeat(self, ha_plugin, raw, expected):
        assert ha_plugin.HomeAssistantAdapter._read_heartbeat(raw) == expected

    def test_dict_watch_entries_and_unavailable_overrides(self, ha_plugin, caplog):
        with _adapter(ha_plugin, extra={
            "watch_entities": [
                "light.kitchen",
                {"sensor.temp": {"report_unavailable": False, "deliver": "telegram"}},
                {"bad": {"x": 1}, "extra": {}},
                {"sensor.cfg": "not-a-dict"},
            ],
            "watch_domains": [{"climate": {"report_unavailable": True}}, 42],
        }) as adapter:
            assert adapter._watch_entities == {"light.kitchen", "sensor.temp", "sensor.cfg"}
            assert adapter._watch_domains == {"climate"}
            assert adapter._unavailable_overrides == {"sensor.temp": False, "climate": True}
            assert adapter._ignored_delivery_keys == ["deliver"]

    def test_delivery_keys_are_reported_as_ignored(self, ha_plugin):
        with _adapter(ha_plugin, extra={
            "deliver": "telegram", "deliver_mode": "session",
            "watch_domains": [{"light": {"deliver_mode": "session"}}],
        }) as adapter:
            assert adapter._ignored_delivery_keys == ["deliver", "deliver_mode"]

    def test_watch_filters(self, ha_plugin):
        with _adapter(ha_plugin, extra={
            "watch_entities": ["light.kitchen"],
            "watch_domains": ["climate"],
            "ignore_entities": ["sensor.noise"],
        }) as adapter:
            assert adapter._passes_filters("light.kitchen") is True
            assert adapter._passes_filters("climate.office") is True
            assert adapter._passes_filters("sensor.noise") is False
            assert adapter._passes_filters("light.bedroom") is False
        with _adapter(ha_plugin, extra={"watch_all": "yes"}) as adapter:
            assert adapter._passes_filters("anything.at_all") is True
        with _adapter(ha_plugin) as adapter:
            assert adapter._passes_filters("light.kitchen") is False  # closed by default


class TestFormatting:
    def test_switch_turned_on(self, ha_plugin):
        message = ha_plugin.HomeAssistantAdapter._format_state_change(
            "switch.fan", {"state": "off"}, {"state": "on", "attributes": {"friendly_name": "Living Room Fan"}})
        assert message == "[Home Assistant] Living Room Fan: turned on"

    def test_sensor_units(self, ha_plugin):
        message = ha_plugin.HomeAssistantAdapter._format_state_change(
            "sensor.temp",
            {"state": "22", "attributes": {"unit_of_measurement": "C"}},
            {"state": "22.5", "attributes": {"friendly_name": "Kitchen Temperature",
                                             "unit_of_measurement": "C"}})
        assert message == "[Home Assistant] Kitchen Temperature: changed from 22C to 22.5C"

    def test_binary_sensor_trigger_wording(self, ha_plugin):
        message = ha_plugin.HomeAssistantAdapter._format_state_change(
            "binary_sensor.motion", {"state": "off"}, {"state": "on", "attributes": {"friendly_name": "Motion"}})
        assert message == "[Home Assistant] Motion: triggered (was cleared)"

    def test_climate_setpoint_change_without_state_change(self, ha_plugin):
        message = ha_plugin.HomeAssistantAdapter._format_state_change(
            "climate.thermostat",
            {"state": "heat", "attributes": {"temperature": 20}},
            {"state": "heat", "attributes": {"friendly_name": "Thermostat", "temperature": 22}})
        assert message == (
            "[Home Assistant] Thermostat: temperature changed (temperature: 20 -> 22; HVAC mode: 'heat')")

    def test_unrelated_attribute_change_is_not_an_event(self, ha_plugin):
        assert ha_plugin.HomeAssistantAdapter._format_state_change(
            "climate.thermostat",
            {"state": "heat", "attributes": {"current_temperature": 20}},
            {"state": "heat", "attributes": {"current_temperature": 21}}) is None

    def test_unknown_state_uses_the_default_template(self, ha_plugin):
        message = ha_plugin.HomeAssistantAdapter._format_state_change(
            "light.kitchen", {"state": "on"}, {"state": "unavailable", "attributes": {"friendly_name": "Kitchen Light"}})
        assert message == "[Home Assistant] Kitchen Light (light.kitchen): changed from 'on' to 'unavailable'"

    def test_no_new_state_is_not_an_event(self, ha_plugin):
        assert ha_plugin.HomeAssistantAdapter._format_state_change("light.kitchen", {"state": "on"}, {}) is None


class TestInboundEvents:
    def test_event_becomes_an_inbound_message(self, ha_plugin):
        with _adapter(ha_plugin, extra={"watch_all": True, "cooldown_seconds": 0}) as adapter:
            messages, adapter._dispatch = _collect()
            asyncio.run(adapter._handle_ha_event(
                _event("light.kitchen", "off", "on", new_attrs={"friendly_name": "Kitchen Light"})))
        assert len(messages) == 1
        inbound = messages[0]
        assert inbound.chat_id == "ha_events"
        assert inbound.user_id == "homeassistant"
        assert inbound.user_name == "Home Assistant"
        assert inbound.chat_type == "channel"
        assert inbound.text == "[Home Assistant] Kitchen Light: turned on"
        assert inbound.message_id == "ha_light.kitchen_2026-03-01T12:00:00.000001+00:00"

    def test_unwatched_entity_is_dropped(self, ha_plugin):
        with _adapter(ha_plugin, extra={"watch_entities": ["light.kitchen"]}) as adapter:
            messages, adapter._dispatch = _collect()
            asyncio.run(adapter._handle_ha_event(_event("light.bedroom", "off", "on")))
        assert messages == []

    def test_cooldown_suppresses_repeats(self, ha_plugin):
        with _adapter(ha_plugin, extra={"watch_all": True, "cooldown_seconds": 30}) as adapter:
            messages, adapter._dispatch = _collect()
            asyncio.run(adapter._handle_ha_event(_event("light.kitchen", "off", "on")))
            asyncio.run(adapter._handle_ha_event(_event("light.kitchen", "on", "off")))
            assert len(messages) == 1
            adapter._last_event_time["light.kitchen"] -= 31
            asyncio.run(adapter._handle_ha_event(_event("light.kitchen", "on", "off")))
            assert len(messages) == 2

    def test_unavailable_is_reported_by_default(self, ha_plugin):
        with _adapter(ha_plugin, extra={"watch_all": True, "cooldown_seconds": 0}) as adapter:
            messages, adapter._dispatch = _collect()
            asyncio.run(adapter._handle_ha_event(
                _event("light.kitchen", "on", "unavailable", new_attrs={"friendly_name": "Kitchen Light"})))
        assert [m.text for m in messages] == [
            "[Home Assistant] Kitchen Light (light.kitchen): changed from 'on' to 'unavailable'"]

    def test_unavailable_and_return_dropped_when_report_unavailable_is_off(self, ha_plugin):
        with _adapter(ha_plugin, extra={
            "watch_all": True, "cooldown_seconds": 0, "report_unavailable": False}) as adapter:
            messages, adapter._dispatch = _collect()
            asyncio.run(adapter._handle_ha_event(_event("light.kitchen", "on", "on")))  # records the reading
            asyncio.run(adapter._handle_ha_event(_event("light.kitchen", "on", "unavailable")))
            asyncio.run(adapter._handle_ha_event(_event("light.kitchen", "unavailable", "on")))
        assert messages == []

    def test_zone_created_on_start_is_dropped(self, ha_plugin):
        with _adapter(ha_plugin, extra={"watch_all": True, "cooldown_seconds": 0}) as adapter:
            messages, adapter._dispatch = _collect()
            asyncio.run(adapter._handle_ha_event(
                _event("zone.home", None, "0", new_attrs={"friendly_name": "Home"})))
        assert messages == []

    def test_closed_connection_drops_the_event_without_raising(self, ha_plugin):
        async def dispatch(_message):
            raise RuntimeError("This platform connection has closed")

        with _adapter(ha_plugin, extra={"watch_all": True, "cooldown_seconds": 0}) as adapter:
            adapter._dispatch = dispatch
            asyncio.run(adapter._handle_ha_event(_event("light.kitchen", "off", "on")))

    def test_previous_state_remembers_readings_across_unavailable(self, ha_plugin):
        reading = {"state": "22", "attributes": {}}
        # With report_unavailable off, a restart's unavailable state is not compared, so the
        # reading from before the gap decides whether the new state is an event.
        with _adapter(ha_plugin, extra={"watch_all": True, "report_unavailable": False}) as adapter:
            adapter._last_reading["sensor.temp"] = reading
            result = adapter._previous_state("sensor.temp", {"state": "unavailable"}, reading)
        assert result == reading
        # By default the unavailable state itself is reported.
        with _adapter(ha_plugin, extra={"watch_all": True}) as adapter:
            result = adapter._previous_state("sensor.temp", {"state": "unavailable"}, reading)
        assert result == {"state": "unavailable"}


class TestSend:
    ROUTE = ("POST", "/api/services/persistent_notification/create", json_response([]))

    def test_send_posts_a_persistent_notification(self, ha_plugin):
        http = FakeHttp([self.ROUTE])
        with _adapter(ha_plugin, http) as adapter:
            receipt = asyncio.run(adapter.send(Outbound("ha_events", "Hello from Eva")))
        assert receipt.success is True and len(receipt.message_id or "") == 12
        request = http.requests[0]
        assert request["path"] == "/api/services/persistent_notification/create"
        assert request["headers"]["Authorization"] == f"Bearer {TOKEN}"
        assert request["json"] == {
            "title": "Eva", "message": "Hello from Eva", "notification_id": "eva_agent"}

    def test_send_truncates_to_max_message_length(self, ha_plugin):
        http = FakeHttp([self.ROUTE])
        with _adapter(ha_plugin, http) as adapter:
            asyncio.run(adapter.send(Outbound("ha_events", "x" * 5000)))
        assert len(http.requests[0]["json"]["message"]) == 4096

    def test_empty_notification_id_omits_the_key(self, ha_plugin):
        http = FakeHttp([self.ROUTE])
        with _adapter(ha_plugin, http, extra={"notification_id": ""}) as adapter:
            asyncio.run(adapter.send(Outbound("ha_events", "hi")))
        assert "notification_id" not in http.requests[0]["json"]

    def test_send_refuses_attachments(self, ha_plugin):
        http = FakeHttp([])
        with _adapter(ha_plugin, http) as adapter:
            receipt = asyncio.run(adapter.send(
                Outbound("ha_events", "caption", payload=Media("image", "/tmp/picture.png"))))
        assert receipt.success is False
        assert "text only" in (receipt.error or "")
        assert http.requests == []

    def test_send_reports_http_failure(self, ha_plugin):
        http = FakeHttp([("POST", "/api/services/persistent_notification/create", text_response("boom", status=500))])
        with _adapter(ha_plugin, http) as adapter:
            receipt = asyncio.run(adapter.send(Outbound("ha_events", "hi")))
        assert receipt.success is False
        assert receipt.error == "HTTP 500: boom"

    def test_send_reports_a_refused_request(self, ha_plugin):
        http = FakeHttp([("POST", "/api/services/persistent_notification/create",
                          HttpError("Blocked: URL is not public http(s), or resolves to a private or internal address",
                                    "refused"))])
        with _adapter(ha_plugin, http) as adapter:
            receipt = asyncio.run(adapter.send(Outbound("ha_events", "hi")))
        assert receipt.success is False
        assert "security.allow_private_urls" in (receipt.error or "")

    def test_get_chat_info(self, ha_plugin):
        with _adapter(ha_plugin) as adapter:
            info = asyncio.run(adapter.get_chat_info("ha_events"))
        assert (info.name, info.kind) == ("Home Assistant Events", "channel")


class TestStandaloneSend:
    def test_named_notify_service(self, ha_plugin):
        http = FakeHttp([("POST", "/api/services/notify/mobile_app_my_phone", json_response([]))])
        with _adapter(ha_plugin, http) as adapter:
            receipt = ha_plugin.standalone_send(
                adapter.services, Outbound("mobile_app_my_phone", "alert"),
                PlatformSettings(token=TOKEN, extra={"url": HA_URL}))
        assert receipt.success is True
        assert receipt.message_id == "notify:mobile_app_my_phone"
        assert http.requests[0]["json"] == {"message": "alert"}

    def test_notify_prefix_is_accepted(self, ha_plugin):
        http = FakeHttp([("POST", "/api/services/notify/mobile_app_my_phone", json_response([]))])
        with _adapter(ha_plugin, http) as adapter:
            receipt = ha_plugin.standalone_send(
                adapter.services, Outbound("notify.mobile_app_my_phone", "alert"),
                PlatformSettings(token=TOKEN, extra={"url": HA_URL}))
        assert receipt.success is True
        assert http.requests[0]["path"] == "/api/services/notify/mobile_app_my_phone"

    def test_grouped_notify_fallback_on_400(self, ha_plugin):
        http = FakeHttp([
            ("POST", "/api/services/notify/notify", json_response([])),
            ("POST", "/api/services/notify/my_phone", text_response("not found", status=400)),
        ])
        with _adapter(ha_plugin, http) as adapter:
            receipt = ha_plugin.standalone_send(
                adapter.services, Outbound("my_phone", "alert"),
                PlatformSettings(token=TOKEN, extra={"url": HA_URL}))
        assert receipt.success is True
        assert [r["path"] for r in http.requests] == [
            "/api/services/notify/my_phone", "/api/services/notify/notify"]
        assert http.requests[1]["json"] == {"message": "alert", "target": "my_phone"}

    def test_other_errors_are_final(self, ha_plugin):
        http = FakeHttp([("POST", "/api/services/notify/my_phone", text_response("server error", status=500))])
        with _adapter(ha_plugin, http) as adapter:
            receipt = ha_plugin.standalone_send(
                adapter.services, Outbound("my_phone", "alert"),
                PlatformSettings(token=TOKEN, extra={"url": HA_URL}))
        assert receipt.success is False
        assert "Home Assistant API error (500)" in (receipt.error or "")
        assert len(http.requests) == 1

    def test_requires_url_and_token(self, ha_plugin):
        http = FakeHttp([])
        with _adapter(ha_plugin, http, secrets={}, token="") as adapter:
            receipt = ha_plugin.standalone_send(adapter.services, Outbound("my_phone", "alert"), PlatformSettings())
        assert receipt.success is False
        assert "HASS_URL and HASS_TOKEN must both be set" in (receipt.error or "")

    def test_rejects_url_without_scheme(self, ha_plugin):
        http = FakeHttp([])
        with _adapter(ha_plugin, http) as adapter:
            receipt = ha_plugin.standalone_send(
                adapter.services, Outbound("my_phone", "alert"),
                PlatformSettings(token=TOKEN, extra={"url": "ha.local:8123"}))
        assert receipt.success is False
        assert "no http:// or https:// scheme" in (receipt.error or "")


class TestConnect:
    def test_requires_a_token(self, ha_plugin):
        failures = []

        async def report_failure(reason, *, retryable):
            failures.append((reason, retryable))

        with _adapter(ha_plugin, secrets={}, token="") as adapter:
            assert asyncio.run(adapter.connect(_noop, report_failure=report_failure)) is False
        assert failures == []

    def test_url_without_scheme_is_not_retryable(self, ha_plugin):
        failures = []

        async def report_failure(reason, *, retryable):
            failures.append((reason, retryable))

        with _adapter(ha_plugin, extra={"url": "ha.local:8123"}) as adapter:
            assert asyncio.run(adapter.connect(_noop, report_failure=report_failure)) is False
        assert len(failures) == 1
        assert failures[0][1] is False
        assert "no http:// or https:// scheme" in failures[0][0]

    def test_policy_refusal_explains_private_addresses(self, ha_plugin):
        failures = []

        class PrivatePolicy(FakePolicy):
            def check_fetch(self, url):
                self._check()
                return "Blocked: URL is not public http(s), or resolves to a private or internal address"

        async def report_failure(reason, *, retryable):
            failures.append((reason, retryable))

        with _adapter(ha_plugin, policy=PrivatePolicy()) as adapter:
            assert asyncio.run(adapter.connect(_noop, report_failure=report_failure)) is False
        assert len(failures) == 1
        assert failures[0][1] is True
        assert "security.allow_private_urls" in failures[0][0]

    def test_connect_starts_the_listener_and_disconnect_stops_it(self, ha_plugin, monkeypatch):
        http = FakeHttp([("GET", "/api/states", json_response(SAMPLE_STATES))])
        with _adapter(ha_plugin, http, extra={"watch_all": True}) as adapter:
            connected = []

            async def fake_ws_connect():
                connected.append(True)
                return True

            async def report_failure(reason, *, retryable):
                raise AssertionError("connect should not report a failure")

            monkeypatch.setattr(adapter, "_ws_connect", fake_ws_connect)

            async def exercise():
                ok = await adapter.connect(_noop, report_failure=report_failure)
                assert ok is True and adapter._connected is True
                assert connected == [True]
                assert adapter._listen_task is not None
                # The watched states were read once as the comparison baseline.
                assert adapter._last_reading["light.bedroom"]["state"] == "on"
                await asyncio.sleep(0)
                await adapter.disconnect()
                assert adapter._connected is False
                assert adapter._listen_task is None

            asyncio.run(exercise())

    def test_connect_warns_when_no_filters_are_configured(self, ha_plugin, monkeypatch, caplog):
        with _adapter(ha_plugin) as adapter:
            async def fake_ws_connect():
                return True

            async def report_failure(reason, *, retryable):
                raise AssertionError("unexpected failure")

            monkeypatch.setattr(adapter, "_ws_connect", fake_ws_connect)

            async def exercise():
                with caplog.at_level("WARNING"):
                    assert await adapter.connect(_noop, report_failure=report_failure) is True
                await adapter.disconnect()

            asyncio.run(exercise())
        assert any("No watch_domains, watch_entities, or watch_all configured" in r.getMessage()
                   for r in caplog.records)

    def test_connect_warns_about_unsupported_delivery_keys(self, ha_plugin, monkeypatch, caplog):
        http = FakeHttp([("GET", "/api/states", json_response([]))])
        with _adapter(ha_plugin, http, extra={"deliver": "telegram", "watch_all": True}) as adapter:
            async def fake_ws_connect():
                return True

            async def report_failure(reason, *, retryable):
                raise AssertionError("unexpected failure")

            monkeypatch.setattr(adapter, "_ws_connect", fake_ws_connect)

            async def exercise():
                with caplog.at_level("WARNING"):
                    assert await adapter.connect(_noop, report_failure=report_failure) is True
                await adapter.disconnect()

            asyncio.run(exercise())
        assert any("deliver is not supported by this Eva plugin" in r.getMessage() for r in caplog.records)


async def _noop(_message):
    return None
