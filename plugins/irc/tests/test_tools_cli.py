"""Toolset (irc_status/irc_channels/irc_send/irc_history/irc_join/irc_part) and CLI tests."""

from __future__ import annotations

import asyncio
import json
import unittest

import pytest

from hermes_sdk.platform import PlatformSettings
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError, ToolError

import eva_irc_plugin as irc_plugin
from eva_irc_plugin.irc_store import IrcStore
from conftest import collector, reporter
from fake_ircd import FakeIrcd


def _services(
    *,
    settings: dict | None = None,
    secrets: dict | None = None,
) -> FakeServices:
    base_settings = {"server": "irc.example.org", "nick": "eva", "channels": ["#a"]}
    base_settings.update(settings or {})
    base_secrets = {"EVA_IRC_ALLOWED_USERS": "alice,bob"}
    base_secrets.update(secrets or {})
    return FakeServices(settings=base_settings, secrets=base_secrets)


class TestToolDeclarations:
    def test_tool_names_toolset_and_emoji(self, irc_plugin):
        tools = {tool.name: tool for tool in irc_plugin.plugin.tools}
        assert set(tools) == {
            "irc_status",
            "irc_channels",
            "irc_send",
            "irc_history",
            "irc_join",
            "irc_part",
        }
        for name, tool in tools.items():
            assert tool.toolset == "irc", name
            assert tool.emoji, name
            assert tool.summary, name
            assert tool.available is None, f"{name} should work even when disconnected"

    def test_platform_declaration(self, irc_plugin):
        platforms = irc_plugin.plugin.platforms
        assert len(platforms) == 1
        platform = platforms[0]
        assert (platform.name, platform.label) == ("irc", "IRC")
        assert platform.home_channel_env == "EVA_IRC_HOME_CHANNEL"
        assert platform.allowed_users_env == "EVA_IRC_ALLOWED_USERS"
        assert platform.allowlist_suppresses_pairing is True
        assert platform.standalone_send is irc_plugin.standalone_send
        assert platform.parse_target("#general") == ("#general", None)
        assert platform.traits.max_message_length == 400
        assert platform.traits.splits_long_messages is True
        assert platform.traits.supports_message_editing is False
        assert platform.traits.supports_code_blocks is False
        assert platform.traits.emoji == "💬"
        assert "IRC" in platform.traits.platform_hint
        assert platform.dashboard is not None
        assert "EVA_IRC_ALLOWED_USERS" in platform.dashboard.env_vars
        assert platform.dashboard.docs_url.endswith("/plugins/irc#readme")


class TestToolsOffline:
    def test_status_unconfigured(self, irc_plugin):
        fake = FakeServices()
        with TestHost(irc_plugin.plugin, services=fake, plugin_id="irc") as host:
            info = host.call_tool("irc_status", {})
        assert info["connected"] is False
        assert info["configured"] is False
        assert info["server"] == ""
        assert info["allowlist"] == {"nicks": [], "enabled": False}
        assert info["database"].endswith("irc_state.sqlite3")

    def test_status_channels_and_history_from_store(self, irc_plugin):
        fake = _services(
            settings={"port": 6697, "tls": True, "default_channel": "#a"},
            secrets={"EVA_IRC_HOME_CHANNEL": "#home"},
        )
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            services = host.services.to_services()
            store = IrcStore(services.data_dir)
            store.set_channel("#a", joined=True, configured=True, topic="Topic A",
                              members=["eva", "alice"])
            store.set_channel("#b", topic="Seen once")
            store.add_message("#a", "alice", "message", "hello there",
                              increments={"seen": 1, "dispatched": 1})
            store.update_status(connected=False, last_error="boom")

            info = host.call_tool("irc_status", {})
            assert info["configured"] is True
            assert info["server"] == "irc.example.org" and info["port"] == 6697
            assert info["tls"] is True and info["nick"] == "eva"
            assert info["home_channel"] == "#home"
            assert info["allowlist"] == {"nicks": ["alice", "bob"], "enabled": True}
            assert info["counts"]["seen"] == 1
            assert info["counts"]["dispatched"] == 1
            assert info["last_error"] == "boom"
            assert info["configured_channels"] == ["#a"]

            listing = host.call_tool("irc_channels", {})
            assert listing["count"] == 2
            rows = {row["name"]: row for row in listing["channels"]}
            assert rows["#a"]["joined"] is True and rows["#a"]["configured"] is True
            assert rows["#a"]["topic"] == "Topic A"
            assert rows["#a"]["members"] == ["eva", "alice"]
            assert rows["#a"]["member_count"] == 2
            assert rows["#b"]["joined"] is False and rows["#b"]["configured"] is False

            history = host.call_tool("irc_history", {"channel": "#a", "limit": 5})
            assert history["channel"] == "#a" and history["count"] == 1
            assert history["messages"][0]["text"] == "hello there"
            assert history["messages"][0]["nick"] == "alice"

            # no channel given → the home channel (#home), which has no messages
            home_history = host.call_tool("irc_history", {})
            assert home_history["channel"] == "#home" and home_history["count"] == 0

    def test_history_without_home_or_default_returns_all_channels(self, irc_plugin):
        fake = _services(settings={"default_channel": ""}, secrets={"EVA_IRC_HOME_CHANNEL": ""})
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            store = IrcStore(host.services.to_services().data_dir)
            store.add_message("#a", "alice", "message", "from a")
            store.add_message("#b", "bob", "message", "from b")
            history = host.call_tool("irc_history", {"limit": 10})
        assert history["channel"] is None
        assert [row["text"] for row in history["messages"]] == ["from a", "from b"]

    def test_history_limit_is_clamped(self, irc_plugin):
        fake = _services()
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            store = IrcStore(host.services.to_services().data_dir)
            for index in range(5):
                store.add_message("#a", "alice", "message", f"m{index}")
            assert host.call_tool("irc_history", {"channel": "#a", "limit": 0})["count"] == 1
            assert host.call_tool("irc_history", {"channel": "#a", "limit": 2})["count"] == 2
            assert host.call_tool("irc_history", {"channel": "#a", "limit": 9999})["count"] == 5

    def test_send_argument_validation(self, irc_plugin):
        fake = _services()
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            with pytest.raises(ArgumentError):
                host.call_tool("irc_send", {"target": "#a"})
            with pytest.raises(ArgumentError):
                host.call_tool("irc_send", {"target": "#a", "message": 5})
            with pytest.raises(ArgumentError):
                host.call_tool("irc_join", {})

    def test_send_rejects_blank_and_bad_targets_as_toolerror(self, irc_plugin):
        fake = _services()
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            blank = host.call_tool("irc_send", {"target": "#a", "message": "   "})
            assert isinstance(blank, ToolError) and blank.details["reason"] == "message_required"
            missing = host.call_tool("irc_send", {"target": "", "message": "hi"})
            assert isinstance(missing, ToolError) and missing.details["reason"] == "target_required"
            bad = host.call_tool("irc_send", {"target": "bad:target", "message": "hi"})
            assert isinstance(bad, ToolError) and bad.details["reason"] == "bad_target"

    def test_send_without_server_is_a_toolerror(self, irc_plugin):
        fake = FakeServices()
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            result = host.call_tool("irc_send", {"target": "#a", "message": "hi"})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "send_failed"
        assert "not configured" in result.message

    def test_join_and_part_need_the_live_connection(self, irc_plugin):
        fake = _services()
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            join = host.call_tool("irc_join", {"channel": "#a"})
            assert isinstance(join, ToolError) and join.details["reason"] == "not_connected"
            part = host.call_tool("irc_part", {"channel": "#a"})
            assert isinstance(part, ToolError) and part.details["reason"] == "not_connected"
            bad = host.call_tool("irc_join", {"channel": "notachannel"})
            assert isinstance(bad, ToolError) and bad.details["reason"] == "bad_channel"

    def test_send_uses_one_shot_connection_over_loopback(self, irc_plugin):
        server = FakeIrcd()
        try:
            fake = FakeServices(
                settings={"server": "127.0.0.1", "port": server.port, "nick": "eva",
                          "connect_timeout": 3.0},
                secrets={"EVA_IRC_ALLOWED_USERS": "alice"},
            )
            host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
            with host:
                result = host.call_tool("irc_send", {"target": "#test", "message": "hello tool"})
                assert result["sent"] is True
                assert result["target"] == "#test" and result["parts"] == 1
                assert result["message_ids"] and result["message_ids"][0].startswith("irc-")
                action = host.call_tool(
                    "irc_send", {"target": "#test", "message": "waves", "action": True}
                )
                assert action["sent"] is True
            assert server.wait_for_message("#test", "hello tool") is not None
            assert server.wait_for_message("#test", "ACTION waves") is not None
            # history recorded in the plugin data dir, visible to irc_history
            assert server.wait_for(lambda: len(server.quits) >= 2)
        finally:
            server.stop()


class TestCli:
    def test_root_command_prints_usage(self, irc_plugin):
        fake = FakeServices()
        with TestHost(irc_plugin.plugin, services=fake, plugin_id="irc") as host:
            result = host.run_command("irc", [])
        assert result.status == 0
        assert "eva irc status" in result.text

    def test_status_unconfigured_exits_nonzero(self, irc_plugin):
        fake = FakeServices()
        with TestHost(irc_plugin.plugin, services=fake, plugin_id="irc") as host:
            result = host.run_command("irc status", [])
        assert result.status == 1
        assert "not configured" in result.text

    def test_status_text_and_json(self, irc_plugin):
        fake = _services(
            settings={"port": 6697, "tls": True, "default_channel": "#a",
                      "mention_required": True},
            secrets={"EVA_IRC_HOME_CHANNEL": "#home"},
        )
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            store = IrcStore(host.services.to_services().data_dir)
            store.set_channel("#a", joined=True, configured=True, topic="Topic A")
            store.add_message("#a", "alice", "message", "hi",
                              increments={"seen": 1, "dispatched": 1, "sent": 2})
            store.update_status(connected=True, nick="eva", joined_channels=["#a"],
                                connected_since="2027-01-01T00:00:00Z", last_error="")
            result = host.run_command("irc status", [])
            as_json = host.run_command("irc status", ["--json"])
        assert result.status == 0
        text = result.text
        assert "irc.example.org:6697 (TLS)" in text
        assert "connected since 2027-01-01T00:00:00Z" in text
        assert "#a" in text and "alice, bob" in text
        assert "seen 1, dispatched 1, sent 2" in text
        assert "Home:       #home" in text
        info = json.loads(as_json.text)
        assert info["connected"] is True and info["tls"] is True
        assert info["allowlist"]["nicks"] == ["alice", "bob"]

    def test_channels_text_and_json(self, irc_plugin):
        fake = _services()
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            store = IrcStore(host.services.to_services().data_dir)
            store.set_channel("#a", joined=True, configured=True, topic="Topic A",
                              members=["eva", "alice"])
            store.set_channel("#b", topic="B topic")
            result = host.run_command("irc channels", [])
            as_json = host.run_command("irc channels", ["--json"])
        assert result.status == 0
        assert "#a  [joined, configured]  2 members  — Topic A" in result.text
        assert "#b  [seen]  — B topic" in result.text
        data = json.loads(as_json.text)
        assert data["count"] == 2

    def test_channels_empty_message(self, irc_plugin):
        fake = _services(settings={"channels": []})
        with TestHost(irc_plugin.plugin, services=fake, plugin_id="irc") as host:
            result = host.run_command("irc channels", [])
        assert result.status == 0
        assert "No IRC channels" in result.text

    def test_history_text_and_json(self, irc_plugin):
        fake = _services(settings={"default_channel": "#test"})
        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            store = IrcStore(host.services.to_services().data_dir)
            store.add_message("#test", "alice", "message", "hello world")
            store.add_message("#test", "eva", "action", "waves")
            store.add_message("#test", "bob", "join", "")
            store.add_message("#test", "NickServ", "notice", "identified")
            store.add_message("#other", "carol", "message", "elsewhere")
            result = host.run_command("irc history", [])
            as_json = host.run_command("irc history", ["#test", "--json", "--limit", "3"])
            other = host.run_command("irc history", ["#other"])
        assert result.status == 0
        assert "<alice> hello world" in result.text
        assert "* eva waves" in result.text
        assert "— bob join" in result.text
        assert "-NickServ- identified" in result.text
        assert "elsewhere" not in result.text
        data = json.loads(as_json.text)
        assert data["channel"] == "#test" and data["count"] == 3
        assert [m["text"] for m in data["messages"]] == ["waves", "", "identified"]
        assert other.status == 0 and "<carol> elsewhere" in other.text

    def test_history_empty(self, irc_plugin):
        fake = _services(settings={"default_channel": "#test"})
        with TestHost(irc_plugin.plugin, services=fake, plugin_id="irc") as host:
            result = host.run_command("irc history", [])
        assert result.status == 0
        assert "No IRC messages recorded for #test" in result.text

    def test_send_over_loopback_from_the_cli(self, irc_plugin):
        server = FakeIrcd()
        try:
            fake = FakeServices(
                settings={"server": "127.0.0.1", "port": server.port, "nick": "eva",
                          "connect_timeout": 3.0},
                secrets={"EVA_IRC_ALLOWED_USERS": "alice"},
            )
            with TestHost(irc_plugin.plugin, services=fake, plugin_id="irc") as host:
                result = host.run_command("irc send", ["#test", "hello from cli"])
                action = host.run_command("irc send", ["#test", "waves", "--action"])
                bad = host.run_command("irc send", ["bad:target", "hi"])
            assert result.status == 0
            assert result.text.startswith("✓ sent 1 message part(s) to #test")
            assert server.wait_for_message("#test", "hello from cli") is not None
            assert action.status == 0 and "action part(s)" in action.text
            assert server.wait_for_message("#test", "ACTION waves") is not None
            assert bad.status == 1 and bad.text.startswith("✗")
        finally:
            server.stop()

    def test_send_without_config_fails_cleanly(self, irc_plugin):
        fake = FakeServices()
        with TestHost(irc_plugin.plugin, services=fake, plugin_id="irc") as host:
            result = host.run_command("irc send", ["#test", "hello"])
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "not configured" in result.text


class TestToolsLive(unittest.IsolatedAsyncioTestCase):
    async def test_tools_use_the_live_gateway_connection(self):
        server = FakeIrcd(topics={"#test": "Live topic"})
        self.addCleanup(server.stop)
        fake = FakeServices(
            settings={
                "server": "127.0.0.1", "port": server.port, "nick": "eva",
                "channels": ["#test"], "connect_timeout": 3.0, "ping_interval": 0.0,
            },
            secrets={"EVA_IRC_ALLOWED_USERS": "alice,bob"},
        )
        self.addCleanup(fake.dispose)
        adapter = irc_plugin.IrcAdapter(fake.to_services(), PlatformSettings())
        messages, dispatch = collector()
        failures, statuses, callbacks = reporter()
        ok = await adapter.connect(
            dispatch,
            report_failure=callbacks["report_failure"],
            report_status=callbacks["report_status"],
        )
        self.assertTrue(ok, failures)
        self.addAsyncCleanup(adapter.disconnect)
        self.assertTrue(server.wait_for(lambda: "#test" in adapter._client.joined_channels))

        host = TestHost(irc_plugin.plugin, services=fake, plugin_id="irc")
        with host:
            info = host.call_tool("irc_status", {})
            self.assertTrue(info["connected"])
            self.assertEqual(info["joined_channels"], ["#test"])
            self.assertEqual(info["allowlist"]["nicks"], ["alice", "bob"])

            listing = host.call_tool("irc_channels", {})
            rows = {row["name"]: row for row in listing["channels"]}
            self.assertTrue(rows["#test"]["joined"] and rows["#test"]["configured"])

            result = host.call_tool("irc_send", {"target": "#test", "message": "live hello"})
            self.assertTrue(result["sent"])
            self.assertIsNotNone(server.wait_for_message("#test", "live hello"))
            self.assertEqual(server.connections, 1, "irc_send must reuse the live connection")

            joined = host.call_tool("irc_join", {"channel": "#other"})
            self.assertTrue(joined["sent"] and joined["channel"] == "#other")
            self.assertTrue(server.wait_for(lambda: ("eva", "#other") in server.joins))
            self.assertTrue(
                await _wait_for(lambda: "#other" in adapter._client.joined_channels)
            )
            left = host.call_tool("irc_part", {"channel": "#other", "reason": "done"})
            self.assertTrue(left["sent"])
            self.assertTrue(server.wait_for(lambda: ("eva", "#other", "done") in server.parts))

            server.push_privmsg("alice", "#test", "eva: hi live")
            self.assertTrue(await _wait_for(lambda: len(messages) == 1))
            self.assertTrue(await _wait_for(lambda: adapter._store.status()["counts"]["dispatched"] == 1))
            history = host.call_tool("irc_history", {"channel": "#test", "limit": 10})
            texts = [row["text"] for row in history["messages"]]
            self.assertIn("live hello", texts)
            self.assertIn("eva: hi live", texts)

            await adapter.disconnect()
        self.assertFalse(adapter.is_connected)


async def _wait_for(predicate, timeout: float = 5.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return bool(predicate())
