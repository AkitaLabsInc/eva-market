"""SDK wiring: the platform declaration and the four tools keep the migrated names and behaviour."""

from __future__ import annotations

import pytest

from hermes_sdk.platform import PlatformSettings
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import HA_URL, TOKEN

TOOL_NAMES = ["ha_list_entities", "ha_get_state", "ha_list_services", "ha_call_service"]


class TestToolDeclarations:
    def test_four_tools_in_the_homeassistant_toolset(self, ha_plugin):
        assert [t.name for t in ha_plugin.plugin.tools] == TOOL_NAMES
        assert {t.toolset for t in ha_plugin.plugin.tools} == {"homeassistant"}
        assert {t.emoji for t in ha_plugin.plugin.tools} == {"🏠"}
        assert all(t.description.strip() for t in ha_plugin.plugin.tools)

    def test_availability_follows_hass_token(self, ha_plugin):
        host = TestHost(ha_plugin.plugin, services=FakeServices(), plugin_id="homeassistant")
        try:
            with host:
                assert host.is_tool_available("ha_list_entities") is False
        finally:
            host.dispose()
        host = TestHost(
            ha_plugin.plugin,
            services=FakeServices(secrets={"HASS_TOKEN": TOKEN, "HASS_URL": HA_URL}),
            plugin_id="homeassistant",
        )
        with host:
            for name in TOOL_NAMES:
                assert host.is_tool_available(name) is True

    def test_required_arguments_are_enforced(self, ha_plugin):
        host = TestHost(
            ha_plugin.plugin,
            services=FakeServices(secrets={"HASS_TOKEN": TOKEN}),
            plugin_id="homeassistant",
        )
        with host:
            with pytest.raises(ArgumentError):
                host.call_tool("ha_get_state", {})
            with pytest.raises(ArgumentError):
                host.call_tool("ha_call_service", {"domain": "light"})

    def test_optional_arguments_default_and_failures_are_tool_errors(self, ha_plugin):
        from hermes_sdk import ToolError

        host = TestHost(
            ha_plugin.plugin,
            services=FakeServices(secrets={"HASS_TOKEN": TOKEN}),
            plugin_id="homeassistant",
        )
        with host:
            # No HTTP service is configured here, so the call fails as a ToolError, not an exception.
            result = host.call_tool("ha_list_entities", {})
            assert isinstance(result, ToolError)
            assert "Failed to list entities" in result.message
            blocked = host.call_tool("ha_call_service", {"domain": "shell_command", "service": "x"})
            assert isinstance(blocked, ToolError)
            assert "blocked for security" in blocked.message


class TestPlatformDeclaration:
    def _platform(self, ha_plugin):
        platforms = ha_plugin.plugin.platforms
        assert len(platforms) == 1
        return platforms[0]

    def test_name_label_and_kind(self, ha_plugin):
        platform = self._platform(ha_plugin)
        assert (platform.name, platform.label) == ("homeassistant", "Home Assistant")
        assert platform.required_env == ("HASS_TOKEN",)
        assert platform.home_channel_env == "HASS_HOME_CHANNEL"
        assert platform.shared_env_prefixes == ("HASS_",)
        assert platform.allowed_users_env == "HASS_ALLOWED_USERS"
        assert platform.allowlist_suppresses_pairing is True
        assert platform.install_hint == "pip install aiohttp"
        assert platform.traits.max_message_length == 4096
        assert platform.traits.emoji == "🏠"
        assert platform.traits.display_tier == "minimal"

    def test_available_reports_the_websocket_dependency(self, ha_plugin):
        platform = self._platform(ha_plugin)
        fake = FakeServices()
        try:
            # aiohttp is installed in the test runtime, so the transport is available.
            assert platform.available(fake.to_services()) is True
        finally:
            fake.dispose()

    def test_configured_reads_platform_token_or_env(self, ha_plugin):
        platform = self._platform(ha_plugin)
        fake = FakeServices(secrets={"HASS_TOKEN": TOKEN})
        try:
            services = fake.to_services()
            assert platform.configured(services, PlatformSettings()) is True
            assert platform.configured(services, PlatformSettings(token="cfg-token")) is True
        finally:
            fake.dispose()
        fake = FakeServices()
        try:
            services = fake.to_services()
            assert platform.configured(services, PlatformSettings()) is False
            assert platform.configured(services, PlatformSettings(token="cfg-token")) is True
        finally:
            fake.dispose()

    def test_seed_reads_url_and_home_channel_from_env(self, ha_plugin):
        platform = self._platform(ha_plugin)
        fake = FakeServices(secrets={"HASS_URL": HA_URL, "HASS_HOME_CHANNEL": "mobile_app_my_phone"})
        try:
            seeded = platform.seed(fake.to_services())
            assert seeded["url"] == HA_URL
            assert seeded["home_channel"]["chat_id"] == "mobile_app_my_phone"
        finally:
            fake.dispose()
        fake = FakeServices()
        try:
            assert platform.seed(fake.to_services()) == {}
        finally:
            fake.dispose()

    def test_parse_target_strips_the_notify_target(self, ha_plugin):
        platform = self._platform(ha_plugin)
        assert platform.parse_target("  mobile_app_my_phone  ") == ("mobile_app_my_phone", None)
        assert platform.parse_target("   ") is None

    def test_standalone_send_is_declared(self, ha_plugin):
        platform = self._platform(ha_plugin)
        assert platform.standalone_send is ha_plugin.standalone_send
        assert platform.dashboard is not None
        assert platform.dashboard.env_vars == ("HASS_TOKEN", "HASS_URL", "HASS_HOME_CHANNEL")

    def test_create_builds_a_transport(self, ha_plugin):
        platform = self._platform(ha_plugin)
        fake = FakeServices(secrets={"HASS_TOKEN": TOKEN, "HASS_URL": HA_URL})
        try:
            adapter = platform.create(fake.to_services(), PlatformSettings())
            assert isinstance(adapter, ha_plugin.HomeAssistantAdapter)
            assert adapter._hass_token == TOKEN
            assert adapter._hass_url == HA_URL
        finally:
            fake.dispose()
