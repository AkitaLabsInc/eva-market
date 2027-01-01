"""Wire-level IRC client tests: registration, PASS, SASL, keepalive, parsing, reconnect."""

from __future__ import annotations

import base64
import ssl

import pytest

from eva_irc_plugin.irc_client import (
    IrcClient,
    IrcClientConfig,
    IrcError,
    IrcNotConnected,
    build_ssl_context,
)


def make_client(server, **overrides):
    kwargs = dict(
        host="127.0.0.1",
        port=server.port,
        nick="eva",
        username="eva",
        realname="Eva",
        channels=("#test",),
        connect_timeout=3.0,
        ping_interval=0.0,
        reconnect_base=0.05,
        reconnect_max=0.2,
    )
    kwargs.update(overrides)
    events: list = []
    states: dict[str, list] = {"connected": [], "disconnected": [], "retrying": [], "fatal": []}
    client = IrcClient(
        IrcClientConfig(**kwargs),
        on_event=events.append,
        on_connected=lambda nick: states["connected"].append(nick),
        on_disconnected=lambda reason, retry: states["disconnected"].append((reason, retry)),
        on_retrying=lambda reason: states["retrying"].append(reason),
        on_fatal=lambda code, message, retryable: states["fatal"].append((code, message, retryable)),
    )
    return client, events, states


@pytest.fixture()
def clients():
    created: list[IrcClient] = []

    def build(server, **overrides):
        client, events, states = make_client(server, **overrides)
        created.append(client)
        return client, events, states

    yield build
    for client in created:
        client.stop()


def connect(server, clients, **overrides):
    client, events, states = clients(server, **overrides)
    client.start()
    assert client.wait_ready(5.0), f"client did not register: {client.fatal_error}"
    return client, events, states


class TestRegistration:
    def test_nick_user_and_join_configured_channels(self, ircd, clients):
        server = ircd(topics={"#test": "Topic here"})
        client, events, states = clients(server)
        client.start()
        assert client.wait_ready(5.0)
        assert client.is_connected
        assert server.registrations == ["eva"]
        assert ("NICK", "NICK eva") in server.commands
        assert any(line == "USER eva 0 * :Eva" for _, line in server.commands)
        assert server.wait_for_command("JOIN", lambda line: line == "JOIN #test")
        assert server.wait_for(lambda: client.joined_channels == ("#test",))
        assert client.nick == "eva"
        assert states["connected"] == ["eva"]
        assert server.wait_for(
            lambda: any(e.kind == "topic" and e.target == "#test" and e.text == "Topic here" for e in events),
            3.0,
        )

    def test_server_password_sent_before_registration(self, ircd, clients):
        server = ircd(require_password="letmein")
        client, events, states = clients(server, server_password="letmein")
        client.start()
        assert client.wait_ready(5.0)
        assert server.received[0] == "PASS letmein"
        assert server.registrations == ["eva"]

    def test_wrong_server_password_is_a_fatal_auth_error(self, ircd, clients):
        server = ircd(require_password="letmein")
        client, events, states = clients(server, server_password="wrong")
        client.start()
        assert not client.wait_ready(5.0)
        assert not client.is_connected
        assert client.fatal_error is not None
        assert client.fatal_error[0] == "irc_auth_failed"
        assert "password" in client.fatal_error[1].lower()
        assert states["fatal"] and states["fatal"][0][2] is False

    def test_sasl_plain_flow(self, ircd, clients):
        server = ircd(sasl=("acct", "saslpw"))
        client, events, states = clients(server, sasl_username="acct", sasl_password="saslpw")
        client.start()
        assert client.wait_ready(5.0)
        assert server.registrations == ["eva"]
        for line in ("CAP LS 302", "CAP REQ :sasl", "AUTHENTICATE PLAIN", "CAP END"):
            assert line in server.received, f"missing {line!r} in {server.received}"
        attempts = [a for c in server.clients for a in c.sasl_attempts]
        assert attempts, "no AUTHENTICATE payload reached the server"
        decoded = base64.b64decode(attempts[0]).decode("utf-8")
        assert decoded == "\x00acct\x00saslpw"

    def test_sasl_failure_is_fatal(self, ircd, clients):
        server = ircd(sasl=("acct", "right"))
        client, events, states = clients(server, sasl_username="acct", sasl_password="wrong")
        client.start()
        assert not client.wait_ready(5.0)
        assert client.fatal_error is not None
        assert client.fatal_error[0] == "irc_auth_failed"
        assert "SASL" in client.fatal_error[1]
        assert states["fatal"] and states["fatal"][0][2] is False

    def test_sasl_not_offered_is_fatal(self, ircd, clients):
        server = ircd()  # no sasl configured
        client, events, states = clients(server, sasl_username="acct", sasl_password="pw")
        client.start()
        assert not client.wait_ready(5.0)
        assert client.fatal_error is not None
        assert client.fatal_error[0] == "irc_auth_failed"
        assert "SASL" in client.fatal_error[1]

    def test_nick_in_use_falls_back(self, ircd, clients):
        server = ircd(taken_nicks=("eva",))
        client, events, states = clients(server)
        client.start()
        assert client.wait_ready(5.0)
        assert server.registrations == ["eva_"]
        assert client.nick == "eva_"
        assert ("NICK", "NICK eva") in server.commands
        assert ("NICK", "NICK eva_") in server.commands

    def test_nick_in_use_exhausted_is_fatal(self, ircd, clients):
        server = ircd(taken_nicks=("eva", "eva_", "eva__", "eva___", "eva_4"))
        client, events, states = clients(server)
        client.start()
        assert not client.wait_ready(5.0)
        assert client.fatal_error is not None
        assert client.fatal_error[0] == "irc_fatal"
        assert "in use" in client.fatal_error[1]

    def test_connect_refused_is_plain_failure_not_fatal(self, ircd, clients):
        server = ircd()
        port = server.port
        server.stop()
        client, events, states = clients(server, port=port, connect_timeout=0.5)
        client.start()
        assert not client.wait_ready(3.0)
        assert client.fatal_error is None
        assert states["fatal"] == []


class TestKeepalive:
    def test_server_ping_is_answered_with_pong(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        server.push("PING :token-123")
        assert server.wait_for(lambda: "token-123" in server.pongs, 3.0)

    def test_client_sends_keepalive_pings(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients, ping_interval=0.2, ping_timeout=5.0)
        assert server.wait_for(lambda: "eva" in server.pings, 3.0)
        assert client.is_connected


class TestInboundEvents:
    def test_privmsg_formatting_action_and_notice(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        server.push_privmsg("alice", "#test", "\x02bold\x02 \x0304red\x03 plain")
        server.push_action("alice", "#test", "waves hello")
        server.push_privmsg("alice", "#test", "\x01VERSION\x01")
        server.push_notice("NickServ", "eva", "You are now identified")
        assert server.wait_for(lambda: any(e.kind == "notice" for e in events), 3.0)
        rows = [(e.kind, e.nick, e.target, e.text) for e in events]
        assert ("privmsg", "alice", "#test", "bold red plain") in rows
        assert ("action", "alice", "#test", "waves hello") in rows
        assert ("notice", "NickServ", "eva", "You are now identified") in rows
        assert not any("VERSION" in e.text for e in events)

    def test_join_part_topic_names_nick_quit_and_kick(self, ircd, clients):
        server = ircd(topics={"#test": "Initial topic"}, members={"#test": ["alice"]})
        client, events, states = connect(server, clients)
        assert server.wait_for(
            lambda: any(e.kind == "names" and e.target == "#test" for e in events), 3.0
        )
        names = [e for e in events if e.kind == "names"][-1]
        assert "alice" in names.members and "eva" in names.members
        assert any(e.kind == "topic" and e.text == "Initial topic" for e in events)

        server.push_join("bob", "#test")
        server.push_topic("bob", "#test", "New topic")
        server.push_part("bob", "#test", "bye")
        server.push_nick("bob", "bobby")
        server.push_quit("bobby", "gone")
        server.push(":op!op@fakehost KICK #test alice :out")
        assert server.wait_for(
            lambda: any(e.kind == "kick" and e.victim == "alice" for e in events), 3.0
        )
        assert any(e.kind == "join" and e.nick == "bob" and e.target == "#test" for e in events)
        assert any(e.kind == "topic" and e.nick == "bob" and e.text == "New topic" for e in events)
        assert any(e.kind == "part" and e.nick == "bob" and e.text == "bye" for e in events)
        assert any(e.kind == "nick" and e.nick == "bob" and e.text == "bobby" for e in events)
        assert any(e.kind == "quit" and e.nick == "bobby" and e.text == "gone" for e in events)
        assert any(e.kind == "kick" and e.victim == "alice" and e.text == "out" for e in events)

    def test_own_part_and_kick_clear_joined_and_nick_change_updates_state(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        server.push_nick("eva", "eva2")
        assert server.wait_for(lambda: client.nick == "eva2", 3.0)
        server.push(":op!op@fakehost KICK #test eva2 :bye")
        assert server.wait_for(lambda: "#test" not in client.joined_channels, 3.0)
        client.join_channel("#test")
        assert server.wait_for(lambda: "#test" in client.joined_channels, 3.0)
        server.push(":eva2!eva@fakehost PART #test :leaving")
        assert server.wait_for(lambda: "#test" not in client.joined_channels, 3.0)
        kinds = [e.kind for e in events]
        assert "kick" in kinds and "part" in kinds

    def test_server_error_numeric_is_reported_as_error_event(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        server.push(":fakeircd 404 eva #test :Cannot send to channel")
        assert server.wait_for(lambda: any(e.kind == "error" for e in events), 3.0)
        event = [e for e in events if e.kind == "error"][-1]
        assert event.target == "#test" and "Cannot send" in event.text


class TestOutbound:
    def test_send_short_privmsg(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        ids = client.send_privmsg("#test", "hello wire")
        assert len(ids) == 1 and ids[0].startswith("irc-")
        message = server.wait_for_message("#test", "hello wire", 3.0)
        assert message is not None and message["nick"] == "eva"

    def test_long_message_splits_and_every_line_fits_512_bytes(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        text = "word " * 400
        ids = client.send_privmsg("#test", text)
        assert len(ids) > 1
        assert server.wait_for(lambda: len(server.messages_to("#test")) == len(ids), 3.0)
        for line in server.received:
            if line.startswith("PRIVMSG #test :"):
                assert len(line.encode("utf-8")) + 2 <= 512
                relayed = f":{client.nick}!eva@fakehost {line}"
                assert len(relayed.encode("utf-8")) + 2 <= 512
        received = server.messages_to("#test")
        assert " ".join(m["text"] for m in received) == " ".join(text.split())

    def test_message_limit_caps_each_part(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients, message_limit=40)
        ids = client.send_privmsg("#test", "x" * 90)
        assert server.wait_for(lambda: len(server.messages_to("#test")) == len(ids), 3.0)
        assert all(len(m["text"].encode("utf-8")) <= 40 for m in server.messages_to("#test"))

    def test_action_is_wrapped_in_ctcp(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        client.send_privmsg("#test", "waves", action=True)
        message = server.wait_for_message("#test", "ACTION waves", 3.0)
        assert message is not None
        assert message["text"] == "\x01ACTION waves\x01"

    def test_multibyte_outbound_stays_under_the_byte_limit(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        text = "héllo wörld " * 80
        ids = client.send_privmsg("#test", text)
        assert len(ids) > 1
        assert server.wait_for(lambda: len(server.messages_to("#test")) == len(ids), 3.0)
        for message in server.messages_to("#test"):
            relayed = f":{client.nick}!eva@fakehost PRIVMSG #test :{message['text']}"
            assert len(relayed.encode("utf-8")) + 2 <= 512
        assert " ".join(m["text"] for m in server.messages_to("#test")).split() == text.split()

    def test_invalid_targets_and_not_connected(self, ircd, clients):
        server = ircd()
        client, events, states = clients(server)
        with pytest.raises(IrcNotConnected):
            client.send_privmsg("#test", "too early")
        client.start()
        assert client.wait_ready(5.0)
        with pytest.raises(IrcError):
            client.send_privmsg("#bad target", "x")
        with pytest.raises(IrcError):
            client.join_channel("notachannel")

    def test_join_and_part_channel(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        client.join_channel("#other")
        assert server.wait_for(lambda: "#other" in client.joined_channels, 3.0)
        assert ("eva", "#other") in server.joins
        client.part_channel("#other", "done")
        assert server.wait_for(lambda: "#other" not in client.joined_channels, 3.0)
        assert server.wait_for(lambda: ("eva", "#other", "done") in server.parts, 3.0)

    def test_very_long_message_is_capped_with_a_notice(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients, message_limit=40)
        ids = client.send_privmsg("#test", "x" * 5000)
        assert len(ids) == 64
        assert server.wait_for(lambda: len(server.messages_to("#test")) == 64, 5.0)
        assert server.messages_to("#test")[-1]["text"] == "[truncated: message too long for IRC]"


class TestReconnectAndStop:
    def test_reconnects_rejoins_and_keeps_delivering(self, ircd, clients):
        server = ircd()
        client, events, states = clients(server, reconnect_base=0.05, reconnect_max=0.1)
        client.start()
        assert client.wait_ready(5.0)
        assert server.wait_for(lambda: client.joined_channels == ("#test",), 3.0)
        server.close_clients()
        assert server.wait_for(lambda: len(server.registrations) >= 2, 5.0), server.registrations
        assert server.wait_for(
            lambda: client.is_connected and client.joined_channels == ("#test",), 5.0
        )
        assert states["disconnected"] and states["disconnected"][0][1] is True
        assert states["retrying"]
        assert len(states["connected"]) >= 2
        server.push_privmsg("alice", "#test", "after reconnect")
        assert server.wait_for(lambda: any("after reconnect" in e.text for e in events), 3.0)

    def test_stop_sends_quit_and_stops_the_thread(self, ircd, clients):
        server = ircd()
        client, events, states = connect(server, clients)
        client.stop()
        assert not client.is_connected
        assert server.wait_for(lambda: any(nick == "eva" for nick, _ in server.quits), 2.0)
        assert client._thread is not None and not client._thread.is_alive()


class TestTlsContext:
    def test_verify_enabled_by_default(self):
        context = build_ssl_context()
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True
        assert context.minimum_version == ssl.TLSVersion.TLSv1_2

    def test_insecure_disables_verification(self):
        context = build_ssl_context(verify=False)
        assert context.verify_mode == ssl.CERT_NONE
        assert context.check_hostname is False
