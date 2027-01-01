"""Adapter tests: config resolution, allowlist/mention gating, dispatch, send, reconnect."""

from __future__ import annotations

import asyncio
import unittest

from hermes_sdk.platform import HomeChat, Media, Outbound, PlatformSettings
from hermes_sdk.testing import FakeServices

import eva_irc_plugin as irc_plugin
from eva_irc_plugin.irc_client import IrcError
from conftest import collector, reporter
from fake_ircd import FakeIrcd


def build_adapter(server=None, *, settings=None, secrets=None, extra=None, token=None):
    merged = {
        "server": "127.0.0.1",
        "port": server.port if server is not None else 6667,
        "nick": "eva",
        "channels": ["#test"],
        "connect_timeout": 3.0,
        "ping_interval": 0.0,
        "reconnect_seconds": 0.05,
        "reconnect_max_seconds": 0.2,
    }
    merged.update(settings or {})
    secret_values = {"EVA_IRC_ALLOWED_USERS": "alice,bob"}
    if secrets is not None:
        secret_values.update(secrets)
    fake = FakeServices(settings=merged, secrets=secret_values)
    adapter = irc_plugin.IrcAdapter(
        fake.to_services(), PlatformSettings(token=token, extra=extra or {})
    )
    adapter._fake_services = fake
    return adapter


class TestConfigResolution:
    def _config(self, **kwargs):
        fake = FakeServices(
            settings=kwargs.pop("settings", {}), secrets=kwargs.pop("secrets", {})
        )
        try:
            settings = PlatformSettings(token=kwargs.pop("token", None), extra=kwargs.pop("extra", {}))
            return irc_plugin.adapter.resolve_config(fake.to_services(), settings)
        finally:
            fake.dispose()

    def test_defaults(self):
        config = self._config()
        assert config.server == ""
        assert config.nick == "eva"
        assert config.username == "eva"
        assert config.realname == "Eva"
        assert config.tls is False and config.tls_verify is True
        assert config.effective_port == 6667
        assert config.channels == () and config.default_channel == ""
        assert config.mention_required is True
        assert config.reconnect_seconds == 2.0
        assert config.message_limit == 400
        assert config.history_limit == 200
        assert irc_plugin.adapter.validate_config(config) is False

    def test_tls_defaults_to_6697_and_explicit_port_wins(self):
        assert self._config(settings={"server": "irc.example.org", "tls": True}).effective_port == 6697
        assert self._config(settings={"server": "irc.example.org", "tls": True, "port": 7000}).effective_port == 7000
        assert self._config(settings={"server": "irc.example.org", "port": "6668"}).effective_port == 6668

    def test_plugin_settings_drive_every_field(self):
        config = self._config(
            settings={
                "server": "irc.example.org",
                "port": 6668,
                "tls": True,
                "use_tls_verify": False,
                "tls_ca_file": "/etc/eva/irc-ca.pem",
                "nick": "evabot",
                "username": "ident",
                "realname": "Eva Bot",
                "channels": ["#a", "#b"],
                "default_channel": "#a",
                "sasl_username": "acct",
                "mention_required": False,
                "reconnect_seconds": 5,
                "reconnect_max_seconds": 90,
                "message_limit": 200,
                "history_limit": 50,
                "ping_interval": 60,
                "connect_timeout": 7,
                "dedupe_seconds": 0,
            },
            secrets={"EVA_IRC_SASL_PASSWORD": "sasl-secret"},
        )
        assert config.server == "irc.example.org" and config.port == 6668
        assert config.tls is True and config.tls_verify is False
        assert config.tls_ca_file == "/etc/eva/irc-ca.pem"
        assert (config.nick, config.username, config.realname) == ("evabot", "ident", "Eva Bot")
        assert config.channels == ("#a", "#b") and config.default_channel == "#a"
        assert config.sasl_username == "acct" and config.sasl_password == "sasl-secret"
        assert config.mention_required is False
        assert config.reconnect_seconds == 5.0 and config.reconnect_max_seconds == 90.0
        assert config.message_limit == 200 and config.history_limit == 50
        assert config.ping_interval == 60.0 and config.connect_timeout == 7.0
        assert config.dedupe_seconds == 0.0
        assert irc_plugin.adapter.validate_config(config) is True

    def test_precedence_extra_over_settings_over_env(self):
        fake = FakeServices(
            settings={"server": "settings-host", "port": 6667},
            secrets={"EVA_IRC_SERVER": "env-host", "EVA_IRC_PORT": "6699"},
        )
        try:
            services = fake.to_services()
            config = irc_plugin.adapter.resolve_config(
                services, PlatformSettings(extra={"server": "extra-host", "port": 6668})
            )
            assert config.server == "extra-host" and config.port == 6668
            config = irc_plugin.adapter.resolve_config(services, PlatformSettings())
            assert config.server == "settings-host" and config.port == 6667
        finally:
            fake.dispose()
        fake = FakeServices(secrets={"EVA_IRC_SERVER": "env-host", "EVA_IRC_PORT": "6699"})
        try:
            config = irc_plugin.adapter.resolve_config(fake.to_services(), PlatformSettings())
            assert config.server == "env-host" and config.port == 6699
        finally:
            fake.dispose()

    def test_password_sources(self):
        config = self._config(
            settings={"server": "h"}, token="cfg-token", secrets={"EVA_IRC_SERVER_PASSWORD": "env-pw"}
        )
        assert config.server_password == "cfg-token"
        config = self._config(settings={"server": "h"}, secrets={"EVA_IRC_SERVER_PASSWORD": "env-pw"})
        assert config.server_password == "env-pw"
        config = self._config(
            settings={"server": "h", "sasl_username": "acct"},
            secrets={"EVA_IRC_SASL_PASSWORD": "sasl-pw"},
        )
        assert config.sasl_password == "sasl-pw"

    def test_channels_accept_strings_lists_and_drop_invalid_names(self):
        config = self._config(settings={"server": "h", "channels": "#a, #b,#a"})
        assert config.channels == ("#a", "#b")
        config = self._config(settings={"server": "h", "channels": ["#a", "#B", "#b", "notachannel", "#"]})
        assert config.channels == ("#a", "#B")
        config = self._config(secrets={"EVA_IRC_CHANNELS": "#x,#y"}, settings={"server": "h"})
        assert config.channels == ("#x", "#y")

    def test_allowlist_parsing(self):
        config = self._config(
            settings={"server": "h"}, secrets={"EVA_IRC_ALLOWED_USERS": "Alice, bob , alice ,*"}
        )
        assert config.allowlist == ("Alice", "bob", "*")
        parsed = irc_plugin.adapter.parse_allowlist(["Eva", "eva", "  ", "Bob"])
        assert parsed == ("Eva", "Bob")
        assert irc_plugin.adapter.parse_allowlist("") == ()

    def test_invalid_nick_is_a_config_error(self):
        config = self._config(settings={"server": "h", "nick": "9bad"})
        assert "nick" in config.config_error
        assert irc_plugin.adapter.validate_config(config) is False

    def test_invalid_use_tls_verify_fails_safe(self):
        config = self._config(settings={"server": "h", "use_tls_verify": "flase"})
        assert config.tls_verify is True, "a typo must never disable certificate verification"
        assert "use_tls_verify" in config.config_error
        assert irc_plugin.adapter.validate_config(config) is False

    def test_sasl_halves_must_be_configured_together(self):
        config = self._config(settings={"server": "h", "sasl_username": "acct"})
        assert "EVA_IRC_SASL_PASSWORD" in config.config_error
        assert irc_plugin.adapter.validate_config(config) is False
        config = self._config(settings={"server": "h"}, secrets={"EVA_IRC_SASL_PASSWORD": "pw"})
        assert "sasl_username" in config.config_error
        assert irc_plugin.adapter.validate_config(config) is False

    def test_bad_port_default_channel_and_server(self):
        assert "port" in self._config(settings={"server": "h", "port": 70000}).config_error
        assert "default_channel" in self._config(settings={"server": "h", "default_channel": "nope"}).config_error
        assert irc_plugin.adapter.validate_config(self._config(settings={"server": "bad host"})) is False

    def test_limits_are_clamped(self):
        config = self._config(
            settings={"server": "h", "message_limit": 9999, "history_limit": 99999,
                      "connect_timeout": 0.1, "reconnect_seconds": 0}
        )
        assert config.message_limit == 512
        assert config.history_limit == 2000
        assert config.connect_timeout == 1.0
        assert config.reconnect_seconds == 0.05
        config = self._config(settings={"server": "h", "message_limit": 0})
        assert config.message_limit == 0  # automatic line budget

    def test_seed_env_reads_non_secret_names_only(self):
        fake = FakeServices(secrets={
            "EVA_IRC_SERVER": "irc.example.org",
            "EVA_IRC_PORT": "6697",
            "EVA_IRC_TLS": "true",
            "EVA_IRC_NICK": "eva2",
            "EVA_IRC_CHANNELS": "#a,#b",
            "EVA_IRC_DEFAULT_CHANNEL": "#a",
            "EVA_IRC_SASL_USERNAME": "acct",
            "EVA_IRC_SERVER_PASSWORD": "server-pw",
            "EVA_IRC_SASL_PASSWORD": "sasl-pw",
            "EVA_IRC_ALLOWED_USERS": "alice",
        })
        try:
            seeded = irc_plugin.adapter.seed_env(fake.to_services())
        finally:
            fake.dispose()
        assert seeded == {
            "server": "irc.example.org",
            "port": "6697",
            "tls": "true",
            "nick": "eva2",
            "channels": "#a,#b",
            "default_channel": "#a",
            "sasl_username": "acct",
        }
        fake = FakeServices()
        try:
            assert irc_plugin.adapter.seed_env(fake.to_services()) is None
        finally:
            fake.dispose()

    def test_parse_send_target(self):
        assert irc_plugin.adapter._parse_send_target("  #general ") == ("#general", None)
        assert irc_plugin.adapter._parse_send_target("irc:#ops") == ("#ops", None)
        assert irc_plugin.adapter._parse_send_target("   ") is None

    def test_is_configured_needs_only_a_server(self):
        for settings, secrets, extra in (
            ({}, {}, {}),
            ({"server": "irc.example.org"}, {}, {}),
            ({}, {"EVA_IRC_SERVER": "irc.example.org"}, {}),
            ({}, {}, {"server": "irc.example.org"}),
        ):
            fake = FakeServices(settings=settings, secrets=secrets)
            try:
                expected = bool(settings or secrets or extra)
                assert irc_plugin.adapter.is_configured(
                    fake.to_services(), PlatformSettings(extra=extra)
                ) is expected
            finally:
                fake.dispose()


class AdapterAsyncTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = FakeIrcd()
        self.addCleanup(self.server.stop)

    async def start(self, *, settings=None, secrets=None, extra=None, token=None, server=None):
        server = server or self.server
        adapter = build_adapter(server, settings=settings, secrets=secrets, extra=extra, token=token)
        self.addCleanup(adapter._fake_services.dispose)
        messages, dispatch = collector()
        failures, statuses, callbacks = reporter()
        ok = await adapter.connect(
            dispatch,
            report_failure=callbacks["report_failure"],
            report_status=callbacks["report_status"],
        )
        self.addAsyncCleanup(adapter.disconnect)
        self.assertTrue(ok, f"connect failed: {failures}")
        self.assertTrue(
            await self.wait_for(
                lambda: adapter._client is not None and adapter._client.is_connected
            )
        )
        self.assertTrue(
            await self.wait_for(
                lambda: "#test" in (adapter._client.joined_channels if adapter._client else ())
            )
        )
        return adapter, messages, failures, statuses

    async def wait_for(self, predicate, timeout: float = 5.0) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if predicate():
                return True
            await asyncio.sleep(0.02)
        return bool(predicate())


class TestAdapterConnection(AdapterAsyncTest):
    async def test_connect_registers_joins_and_persists_state(self):
        server = FakeIrcd(topics={"#test": "Welcome topic"}, members={"#test": ["alice"]})
        self.addCleanup(server.stop)
        adapter, messages, failures, statuses = await self.start(server=server)
        self.assertTrue(await self.wait_for(lambda: adapter._store.channels()[0]["topic"] == "Welcome topic"))
        self.assertTrue(
            await self.wait_for(lambda: "alice" in adapter._store.channels()[0]["members"])
        )
        row = adapter._store.channels()[0]
        self.assertTrue(row["joined"] and row["configured"])
        self.assertIn("alice", row["members"])
        status = adapter._store.status()
        self.assertTrue(status["connected"])
        self.assertEqual(status["nick"], "eva")
        self.assertEqual(status["server"], "127.0.0.1")
        self.assertEqual(status["port"], server.port)
        self.assertEqual(status["joined_channels"], ["#test"])
        self.assertEqual(statuses, [("connected", None)])
        self.assertEqual(failures, [])
        self.assertEqual(server.registrations, ["eva"])
        self.assertTrue(server.wait_for_command("JOIN", lambda line: line == "JOIN #test"))

    async def test_connect_without_server_fails_and_reports_not_retryable(self):
        fake = FakeServices(settings={"nick": "eva"}, secrets={})
        self.addCleanup(fake.dispose)
        adapter = irc_plugin.IrcAdapter(fake.to_services(), PlatformSettings())
        messages, dispatch = collector()
        failures, statuses, callbacks = reporter()
        ok = await adapter.connect(dispatch, report_failure=callbacks["report_failure"])
        self.assertFalse(ok)
        self.assertEqual(len(failures), 1)
        self.assertIn("no server", failures[0][0])
        self.assertFalse(failures[0][1])
        self.assertEqual(adapter._fatal_error_code, "irc_bad_config")
        self.assertFalse(adapter._store.status()["connected"])

    async def test_connect_with_invalid_config_reports_config_error(self):
        fake = FakeServices(settings={"server": "irc.example.org", "nick": "9bad"}, secrets={})
        self.addCleanup(fake.dispose)
        adapter = irc_plugin.IrcAdapter(fake.to_services(), PlatformSettings())
        messages, dispatch = collector()
        failures, statuses, callbacks = reporter()
        ok = await adapter.connect(dispatch, report_failure=callbacks["report_failure"])
        self.assertFalse(ok)
        self.assertIn("nick", failures[0][0])
        self.assertFalse(failures[0][1])

    async def test_password_failure_is_fatal_and_not_retryable_on_first_connect(self):
        server = FakeIrcd(require_password="right")
        self.addCleanup(server.stop)
        adapter = build_adapter(server, token="wrong")
        self.addCleanup(adapter._fake_services.dispose)
        messages, dispatch = collector()
        failures, statuses, callbacks = reporter()
        ok = await adapter.connect(dispatch, report_failure=callbacks["report_failure"])
        self.addAsyncCleanup(adapter.disconnect)
        self.assertFalse(ok)
        self.assertEqual(len(failures), 1)
        self.assertIn("password", failures[0][0].lower())
        self.assertFalse(failures[0][1])
        self.assertEqual(adapter._fatal_error_code, "irc_auth_failed")

    async def test_auth_failure_on_reconnect_stays_retryable(self):
        server = FakeIrcd(require_password="right")
        self.addCleanup(server.stop)
        adapter = build_adapter(server, token="wrong")
        self.addCleanup(adapter._fake_services.dispose)
        messages, dispatch = collector()
        failures, statuses, callbacks = reporter()
        ok = await adapter.connect(
            dispatch, report_failure=callbacks["report_failure"], is_reconnect=True
        )
        self.assertFalse(ok)
        self.assertTrue(failures and failures[0][1] is True)

    async def test_connect_with_server_password_and_sasl(self):
        server = FakeIrcd(require_password="letmein", sasl=("acct", "saslpw"))
        self.addCleanup(server.stop)
        adapter, messages, failures, statuses = await self.start(
            server=server,
            token="letmein",
            settings={"sasl_username": "acct"},
            secrets={"EVA_IRC_SASL_PASSWORD": "saslpw"},
        )
        self.assertEqual(server.registrations, ["eva"])
        self.assertEqual(server.received[0], "PASS letmein")

    async def test_reconnect_after_server_drop_reports_status_and_rejoins(self):
        adapter, messages, failures, statuses = await self.start(
            settings={"reconnect_seconds": 0.05, "reconnect_max_seconds": 0.1}
        )
        self.server.close_clients()
        self.assertTrue(await self.wait_for(lambda: len(self.server.registrations) >= 2))
        self.assertTrue(
            await self.wait_for(
                lambda: adapter.is_connected
                and adapter._client is not None
                and "#test" in adapter._client.joined_channels
            )
        )
        names = [status for status, _ in statuses]
        self.assertIn("retrying", names)
        self.assertEqual(names.count("connected"), 2)
        self.assertTrue(await self.wait_for(lambda: adapter._store.status()["counts"]["reconnects"] == 1))

        self.server.push_privmsg("alice", "#test", "eva: after reconnect")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        self.assertEqual(messages[0].text, "after reconnect")

    async def test_disconnect_sends_quit_and_marks_state(self):
        adapter, messages, failures, statuses = await self.start()
        await adapter.disconnect()
        self.assertFalse(adapter.is_connected)
        self.assertTrue(self.server.wait_for(lambda: any(nick == "eva" for nick, _ in self.server.quits)))
        status = adapter._store.status()
        self.assertFalse(status["connected"])
        self.assertEqual(status["joined_channels"], [])
        self.assertFalse(adapter._store.channels()[0]["joined"])
        self.assertIsNone(irc_plugin.adapter.live_adapter(adapter.services))


class TestInboundGating(AdapterAsyncTest):
    async def test_channel_mention_dispatches_with_stripped_mention(self):
        adapter, messages, failures, statuses = await self.start()
        self.server.push_privmsg("alice", "#test", "eva: hello there")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        inbound = messages[0]
        self.assertEqual(inbound.chat_id, "#test")
        self.assertEqual(inbound.user_id, "alice")
        self.assertEqual(inbound.user_name, "alice")
        self.assertEqual(inbound.text, "hello there")
        self.assertEqual(inbound.chat_type, "channel")
        self.assertEqual(inbound.chat_name, "#test")
        self.assertTrue(inbound.message_id.startswith("irc-"))
        self.assertEqual(adapter._store.status()["counts"]["dispatched"], 1)
        history = adapter._store.recent("#test", 10)
        self.assertTrue(any(row["text"] == "eva: hello there" and row["nick"] == "alice" for row in history))

    async def test_channel_message_without_mention_is_dropped_but_logged(self):
        adapter, messages, failures, statuses = await self.start()
        self.server.push_privmsg("alice", "#test", "just chatting")
        self.assertTrue(
            await self.wait_for(lambda: adapter._store.status()["counts"]["dropped_unmentioned"] == 1)
        )
        self.assertEqual(messages, [])
        history = adapter._store.recent("#test", 10)
        self.assertTrue(any(row["text"] == "just chatting" for row in history))
        self.assertEqual(adapter._store.status()["counts"]["seen"], 1)

    async def test_mention_required_false_lets_channel_messages_through(self):
        adapter, messages, failures, statuses = await self.start(
            settings={"mention_required": False}
        )
        self.server.push_privmsg("alice", "#test", "no mention needed")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        self.assertEqual(messages[0].text, "no mention needed")

    async def test_mention_in_the_middle_keeps_whole_text(self):
        adapter, messages, failures, statuses = await self.start()
        self.server.push_privmsg("alice", "#test", "hey eva what's up")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        self.assertEqual(messages[0].text, "hey eva what's up")

    async def test_private_message_dispatches_without_mention(self):
        adapter, messages, failures, statuses = await self.start()
        self.server.push_privmsg("alice", "eva", "hello privately")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        inbound = messages[0]
        self.assertEqual(inbound.chat_id, "alice")
        self.assertEqual(inbound.chat_type, "dm")
        self.assertEqual(inbound.user_id, "alice")
        self.assertEqual(inbound.text, "hello privately")

    async def test_empty_allowlist_refuses_every_sender(self):
        adapter, messages, failures, statuses = await self.start(
            secrets={"EVA_IRC_ALLOWED_USERS": ""}
        )
        self.server.push_privmsg("alice", "#test", "eva: hi")
        self.server.push_privmsg("alice", "eva", "private hi")
        self.assertTrue(
            await self.wait_for(lambda: adapter._store.status()["counts"]["dropped_allowlist"] == 2)
        )
        self.assertEqual(messages, [])
        history = adapter._store.recent("#test", 10)
        self.assertTrue(any(row["text"] == "eva: hi" for row in history))
        # a refused DM is not logged at all (no drive-by nick channels)
        self.assertEqual(adapter._store.recent("alice", 10), [])

    async def test_allowlist_is_case_insensitive_and_supports_wildcard(self):
        adapter, messages, failures, statuses = await self.start(
            secrets={"EVA_IRC_ALLOWED_USERS": "ALICE"}
        )
        self.server.push_privmsg("alice", "eva", "one")
        self.server.push_privmsg("mallory", "eva", "two")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        await asyncio.sleep(0.2)
        self.assertEqual([m.text for m in messages], ["one"])
        self.assertEqual(adapter._store.status()["counts"]["dropped_allowlist"], 1)

        server = FakeIrcd()
        self.addCleanup(server.stop)
        adapter2, messages2, failures2, statuses2 = await self.start(
            server=server, secrets={"EVA_IRC_ALLOWED_USERS": "*"}
        )
        server.push_privmsg("mallory", "eva", "three")
        self.assertTrue(await self.wait_for(lambda: len(messages2) == 1))
        self.assertEqual(messages2[0].text, "three")

    async def test_own_messages_are_ignored(self):
        adapter, messages, failures, statuses = await self.start()
        self.server.push(":eva!eva@fakehost PRIVMSG #test :eva: echo of myself")
        self.assertTrue(
            await self.wait_for(lambda: adapter._store.status()["counts"]["dropped_own"] == 1)
        )
        self.assertEqual(messages, [])

    async def test_ctcp_action_is_dispatched_as_text_and_logged_as_action(self):
        adapter, messages, failures, statuses = await self.start()
        self.server.push_action("alice", "#test", "eva waves hello")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        self.assertEqual(messages[0].text, "waves hello")
        history = adapter._store.recent("#test", 10)
        self.assertTrue(any(row["kind"] == "action" and row["text"] == "eva waves hello" for row in history))

    async def test_duplicate_message_in_window_counts_once(self):
        adapter, messages, failures, statuses = await self.start(
            settings={"dedupe_seconds": 5.0}
        )
        self.server.push_privmsg("alice", "eva", "ping")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        self.server.push_privmsg("alice", "eva", "ping")
        self.assertTrue(
            await self.wait_for(lambda: adapter._store.status()["counts"]["dropped_duplicate"] == 1)
        )
        await asyncio.sleep(0.2)
        self.assertEqual(len(messages), 1)
        # a different sender saying the same thing is not a duplicate
        self.server.push_privmsg("bob", "eva", "ping")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 2))

    async def test_dedupe_can_be_disabled(self):
        adapter, messages, failures, statuses = await self.start(settings={"dedupe_seconds": 0})
        self.server.push_privmsg("alice", "eva", "ping")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 1))
        self.server.push_privmsg("alice", "eva", "ping")
        self.assertTrue(await self.wait_for(lambda: len(messages) == 2))

    async def test_notice_is_logged_but_never_dispatched(self):
        adapter, messages, failures, statuses = await self.start()
        self.server.push_notice("alice", "#test", "a notice")
        self.assertTrue(await self.wait_for(lambda: adapter._store.status()["counts"]["notices"] == 1))
        await asyncio.sleep(0.2)
        self.assertEqual(messages, [])
        history = adapter._store.recent("#test", 10)
        self.assertTrue(any(row["kind"] == "notice" and row["text"] == "a notice" for row in history))

    async def test_join_part_topic_nick_quit_update_channel_directory(self):
        adapter, messages, failures, statuses = await self.start()
        self.server.push_join("bob", "#test")
        self.assertTrue(
            await self.wait_for(
                lambda: "bob" in (adapter._store.channels()[0]["members"] if adapter._store.channels() else [])
            )
        )
        self.server.push_topic("bob", "#test", "Fresh topic")
        self.assertTrue(await self.wait_for(lambda: adapter._store.channels()[0]["topic"] == "Fresh topic"))
        self.server.push_nick("bob", "bobby")
        self.assertTrue(
            await self.wait_for(lambda: "bobby" in adapter._store.channels()[0]["members"])
        )
        self.server.push_quit("bobby", "leaving")
        self.assertTrue(await self.wait_for(lambda: "bobby" not in adapter._store.channels()[0]["members"]))
        self.server.push_join("carol", "#test")
        self.assertTrue(await self.wait_for(lambda: "carol" in adapter._store.channels()[0]["members"]))
        self.server.push_part("carol", "#test", "bye")
        self.assertTrue(await self.wait_for(lambda: "carol" not in adapter._store.channels()[0]["members"]))

    async def test_dispatch_failure_does_not_kill_the_listener(self):
        adapter, messages, failures, statuses = await self.start()
        calls = []

        async def failing_dispatch(message):
            calls.append(message)
            raise RuntimeError("gateway connection closed")

        adapter._dispatch = failing_dispatch
        self.server.push_privmsg("alice", "eva", "first")
        self.assertTrue(await self.wait_for(lambda: len(calls) == 1))
        self.server.push_privmsg("alice", "eva", "second")
        self.assertTrue(await self.wait_for(lambda: len(calls) == 2))
        self.assertTrue(adapter.is_connected)


class TestAdapterSend(AdapterAsyncTest):
    async def test_send_to_channel_and_nick(self):
        adapter, messages, failures, statuses = await self.start()
        receipt = await adapter.send(Outbound("#test", "hello channel"))
        self.assertTrue(receipt.success)
        self.assertEqual(len(receipt.delivered_ids), 1)
        self.assertEqual(receipt.message_id, receipt.delivered_ids[0])
        got = self.server.wait_for_message("#test", "hello channel")
        self.assertIsNotNone(got)
        receipt = await adapter.send(Outbound("alice", "hello alice"))
        self.assertTrue(receipt.success)
        got = self.server.wait_for_message("alice", "hello alice")
        self.assertIsNotNone(got)
        history = adapter._store.recent("#test", 10)
        self.assertTrue(any(row["nick"] == "eva" and row["text"] == "hello channel" for row in history))
        self.assertTrue(await self.wait_for(lambda: adapter._store.status()["counts"]["sent"] == 2))

    async def test_send_splits_long_text_under_512_bytes(self):
        adapter, messages, failures, statuses = await self.start()
        text = "word " * 300
        receipt = await adapter.send(Outbound("#test", text))
        self.assertTrue(receipt.success)
        self.assertGreater(len(receipt.delivered_ids), 1)
        self.assertEqual(receipt.message_id, receipt.delivered_ids[-1])
        self.assertTrue(
            await self.wait_for(lambda: len(self.server.messages_to("#test")) == len(receipt.delivered_ids))
        )
        for line in self.server.received:
            if line.startswith("PRIVMSG #test :"):
                relayed = f":eva!eva@fakehost {line}"
                self.assertLessEqual(len(relayed.encode("utf-8")) + 2, 512)
        self.assertEqual(
            " ".join(m["text"] for m in self.server.messages_to("#test")), " ".join(text.split())
        )

    async def test_send_refuses_media_empty_and_invalid_targets(self):
        adapter, messages, failures, statuses = await self.start()
        receipt = await adapter.send(
            Outbound("#test", "caption", payload=Media("image", "/tmp/x.png"))
        )
        self.assertFalse(receipt.success)
        self.assertTrue(receipt.permanent)
        self.assertIn("text only", receipt.error)
        receipt = await adapter.send(Outbound("#test", "   "))
        self.assertFalse(receipt.success)
        self.assertIn("empty", receipt.error)
        receipt = await adapter.send(Outbound("#bad target", "hi"))
        self.assertFalse(receipt.success)
        self.assertIn("invalid target", receipt.error)
        receipt = await adapter.send(Outbound("", "hi"))
        self.assertFalse(receipt.success)

    async def test_send_when_disconnected_is_never_sent(self):
        server = FakeIrcd()
        self.addCleanup(server.stop)
        adapter = build_adapter(server)
        self.addCleanup(adapter._fake_services.dispose)
        receipt = await adapter.send(Outbound("#test", "hello"))
        self.assertFalse(receipt.success)
        self.assertTrue(receipt.never_sent)
        self.assertIn("not connected", receipt.error)

    async def test_get_chat_info(self):
        adapter, messages, failures, statuses = await self.start()
        info = await adapter.get_chat_info("#test")
        self.assertEqual((info.name, info.kind), ("#test", "channel"))
        info = await adapter.get_chat_info("alice")
        self.assertEqual((info.name, info.kind), ("alice", "dm"))

    async def test_live_registry_join_part_and_send_text_sync(self):
        adapter, messages, failures, statuses = await self.start()
        self.assertIs(irc_plugin.adapter.live_adapter(adapter.services), adapter)
        result = adapter.join_channel("#other")
        self.assertEqual(result["channel"], "#other")
        self.assertTrue(self.server.wait_for(lambda: ("eva", "#other") in self.server.joins))
        self.assertTrue(await self.wait_for(lambda: "#other" in adapter._client.joined_channels))
        result = adapter.part_channel("#other", "done")
        self.assertEqual(result["channel"], "#other")
        self.assertTrue(
            await self.wait_for(
                lambda: adapter._client is not None and "#other" not in adapter._client.joined_channels
            )
        )
        result = adapter.send_text_sync("#test", "sync hello")
        self.assertEqual(result["parts"], 1)
        self.assertIsNotNone(self.server.wait_for_message("#test", "sync hello"))
        result = adapter.send_text_sync("#test", "waves", action=True)
        self.assertIsNotNone(self.server.wait_for_message("#test", "ACTION waves"))
        with self.assertRaises(IrcError):
            adapter.join_channel("notachannel")
        await adapter.disconnect()
        self.assertIsNone(irc_plugin.adapter.live_adapter(adapter.services))
        with self.assertRaises(IrcError):
            adapter.join_channel("#other")


class TestHomeChannel(AdapterAsyncTest):
    async def test_home_channel_precedence(self):
        adapter = build_adapter(None, settings={"default_channel": "#default"})
        try:
            services = adapter.services
            self.assertEqual(irc_plugin.adapter.resolve_home_channel(services, None, adapter.config), "#default")
            fake = FakeServices(secrets={"EVA_IRC_HOME_CHANNEL": "#env-home"})
            try:
                self.assertEqual(
                    irc_plugin.adapter.resolve_home_channel(fake.to_services(), None, adapter.config),
                    "#env-home",
                )
            finally:
                fake.dispose()
            self.assertEqual(
                irc_plugin.adapter.resolve_home_channel(
                    services, PlatformSettings(home_channel=HomeChat("#home")), adapter.config
                ),
                "#home",
            )
        finally:
            adapter._fake_services.dispose()


class TestStandaloneSend(AdapterAsyncTest):
    async def test_standalone_send_without_config_is_a_receipt_error(self):
        fake = FakeServices()
        self.addCleanup(fake.dispose)
        receipt = await irc_plugin.standalone_send(
            fake.to_services(), Outbound("#test", "hi"), PlatformSettings()
        )
        self.assertFalse(receipt.success)
        self.assertIn("not configured", receipt.error)

    async def test_standalone_send_refuses_media(self):
        fake = FakeServices(
            settings={"server": "127.0.0.1", "port": self.server.port}, secrets={}
        )
        self.addCleanup(fake.dispose)
        receipt = await irc_plugin.standalone_send(
            fake.to_services(),
            Outbound("#test", "caption", payload=Media("image", "/tmp/x.png")),
            PlatformSettings(),
        )
        self.assertFalse(receipt.success)
        self.assertIn("text only", receipt.error)

    async def test_standalone_send_needs_a_target(self):
        fake = FakeServices(
            settings={"server": "127.0.0.1", "port": self.server.port, "nick": "eva"},
            secrets={},
        )
        self.addCleanup(fake.dispose)
        receipt = await irc_plugin.standalone_send(
            fake.to_services(), Outbound("", "hi"), PlatformSettings()
        )
        self.assertFalse(receipt.success)
        self.assertIn("no target", receipt.error)

    async def test_standalone_send_connects_sends_and_quits(self):
        fake = FakeServices(
            settings={"server": "127.0.0.1", "port": self.server.port, "nick": "eva", "connect_timeout": 3.0},
            secrets={},
        )
        self.addCleanup(fake.dispose)
        receipt = await irc_plugin.standalone_send(
            fake.to_services(), Outbound("#test", "hello from cron"), PlatformSettings()
        )
        self.assertTrue(receipt.success, receipt.error)
        message = self.server.wait_for_message("#test", "hello from cron")
        self.assertIsNotNone(message)
        self.assertTrue(self.server.wait_for(lambda: len(self.server.quits) == 1))
        # record in local history
        rows = irc_plugin.irc_store.IrcStore(fake.to_services().data_dir).recent("#test", 5)
        self.assertTrue(any(row["text"] == "hello from cron" and row["nick"] == "eva" for row in rows))

    async def test_standalone_send_uses_home_channel_then_default_channel(self):
        fake = FakeServices(
            settings={"server": "127.0.0.1", "port": self.server.port, "nick": "eva",
                      "default_channel": "#default", "connect_timeout": 3.0},
            secrets={"EVA_IRC_HOME_CHANNEL": "#env-home"},
        )
        self.addCleanup(fake.dispose)
        receipt = await irc_plugin.standalone_send(
            fake.to_services(), Outbound("", "env home"), PlatformSettings()
        )
        self.assertTrue(receipt.success, receipt.error)
        self.assertIsNotNone(self.server.wait_for_message("#env-home", "env home"))

        fake2 = FakeServices(
            settings={"server": "127.0.0.1", "port": self.server.port, "nick": "eva",
                      "default_channel": "#default", "connect_timeout": 3.0},
            secrets={},
        )
        self.addCleanup(fake2.dispose)
        receipt = await irc_plugin.standalone_send(
            fake2.to_services(), Outbound("", "default home"), PlatformSettings()
        )
        self.assertTrue(receipt.success, receipt.error)
        self.assertIsNotNone(self.server.wait_for_message("#default", "default home"))
        receipt = await irc_plugin.standalone_send(
            fake2.to_services(), Outbound("", "settings home"),
            PlatformSettings(home_channel=HomeChat("#settings-home")),
        )
        self.assertTrue(receipt.success, receipt.error)
        self.assertIsNotNone(self.server.wait_for_message("#settings-home", "settings home"))

    async def test_standalone_send_splits_long_text(self):
        fake = FakeServices(
            settings={"server": "127.0.0.1", "port": self.server.port, "nick": "eva",
                      "message_limit": 80, "connect_timeout": 3.0},
            secrets={},
        )
        self.addCleanup(fake.dispose)
        text = "word " * 60
        receipt = await irc_plugin.standalone_send(
            fake.to_services(), Outbound("#test", text), PlatformSettings()
        )
        self.assertTrue(receipt.success, receipt.error)
        self.assertGreater(len(receipt.delivered_ids), 1)
        self.assertTrue(
            await self.wait_for(lambda: len(self.server.messages_to("#test")) == len(receipt.delivered_ids))
        )

    async def test_standalone_send_password_failure_is_reported(self):
        server = FakeIrcd(require_password="right")
        self.addCleanup(server.stop)
        fake = FakeServices(
            settings={"server": "127.0.0.1", "port": server.port, "nick": "eva", "connect_timeout": 2.0},
            secrets={},
        )
        self.addCleanup(fake.dispose)
        receipt = await irc_plugin.standalone_send(
            fake.to_services(), Outbound("#test", "hi"), PlatformSettings()
        )
        self.assertFalse(receipt.success)
        self.assertIn("password", receipt.error.lower())

    def test_one_shot_send_helper_with_action(self):
        server = FakeIrcd()
        self.addCleanup(server.stop)
        fake = FakeServices(
            settings={"server": "127.0.0.1", "port": server.port, "nick": "eva", "connect_timeout": 3.0},
            secrets={},
        )
        self.addCleanup(fake.dispose)
        import asyncio

        result = asyncio.run(
            asyncio.to_thread(
                irc_plugin.adapter.one_shot_send, fake.to_services(), "#test", "hello action", action=True
            )
        )
        self.assertEqual(result["target"], "#test")
        self.assertEqual(result["parts"], 1)
        message = server.wait_for_message("#test", "ACTION hello action")
        self.assertIsNotNone(message)
        self.assertEqual(message["text"], "\x01ACTION hello action\x01")
