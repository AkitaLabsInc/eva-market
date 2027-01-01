"""A tiny in-process IRC server (ircd) for offline tests: real TCP sockets, real IRC lines.

It speaks enough of RFC 1459 / 2812 and IRCv3 CAP to exercise the plugin's client:

- PASS (optional password), NICK/USER registration, 001/002/376 numerics,
- CAP LS [302] / REQ / ACK / NAK / END and SASL PLAIN (AUTHENTICATE + 903/904),
- 433 nick-in-use for configured taken nicks,
- JOIN (with 332 topic and 353/366 names), PART, PRIVMSG, NOTICE, TOPIC, PING/PONG, QUIT,
- helpers to push server lines at every registered client, inspect every received line and
  message, and drop client connections to test reconnects.
"""

from __future__ import annotations

import base64
import socket
import threading
import time
from typing import Callable


class FakeClient:
    """One accepted connection on the fake server."""

    def __init__(self, server: "FakeIrcd", sock: socket.socket, index: int) -> None:
        self.server = server
        self.sock = sock
        self.index = index
        self._send_lock = threading.Lock()
        self._buf = b""
        self.nick = ""
        self.user = ""
        self.realname = ""
        self.password = ""
        self.registered = False
        self.cap_pending = False
        self.cap_ls_sent = False
        self.sasl_authed = False
        self.sasl_attempts: list[str] = []
        self.joined: set[str] = set()
        self.quit_reason = ""
        self.closed = False
        self.thread = threading.Thread(target=self._read_loop, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def send(self, line: str) -> None:
        data = (line + "\r\n").encode("utf-8")
        with self._send_lock:
            if self.closed:
                return
            try:
                self.sock.sendall(data)
            except OSError:
                self.closed = True

    def close(self) -> None:
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def _read_loop(self) -> None:
        try:
            while not self.closed:
                try:
                    chunk = self.sock.recv(4096)
                except OSError:
                    break
                if not chunk:
                    break
                self._buf += chunk
                while b"\n" in self._buf:
                    raw, self._buf = self._buf.split(b"\n", 1)
                    line = raw.decode("utf-8", errors="replace").rstrip("\r")
                    if line:
                        try:
                            self.server._on_line(self, line)
                        except Exception:  # noqa: BLE001 - a test server must keep reading
                            import traceback

                            traceback.print_exc()
        finally:
            self.close()
            self.server._client_gone(self)


class FakeIrcd:
    """A minimal threaded IRC server bound to 127.0.0.1 on an ephemeral port."""

    def __init__(
        self,
        *,
        require_password: str | None = None,
        sasl: tuple[str, str] | None = None,
        taken_nicks: tuple[str, ...] | list[str] = (),
        topics: dict[str, str] | None = None,
        members: dict[str, list[str]] | None = None,
        host: str = "127.0.0.1",
    ) -> None:
        self.require_password = require_password
        self.sasl = sasl
        self.taken_nicks = {nick.lower() for nick in taken_nicks}
        self.topics = dict(topics or {})
        self.members = {key: list(value) for key, value in (members or {}).items()}
        self.lock = threading.RLock()
        self.received: list[str] = []
        self.commands: list[tuple[str, str]] = []
        self.command_log: list[tuple[str, str]] = []
        self.registrations: list[str] = []
        self.messages: list[dict[str, str]] = []
        self.pongs: list[str] = []
        self.pings: list[str] = []
        self.joins: list[tuple[str, str]] = []
        self.parts: list[tuple[str, str, str]] = []
        self.quits: list[tuple[str, str]] = []
        self.clients: list[FakeClient] = []
        self.connections = 0
        self._stop = threading.Event()
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._listener.bind((host, 0))
            self._listener.listen(16)
            self._listener.settimeout(0.2)
        except OSError:
            self._listener.close()
            raise
        self.host, self.port = self._listener.getsockname()
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()

    # ── lifecycle ────────────────────────────────────────────────────────────

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            with self.lock:
                self.connections += 1
                client = FakeClient(self, sock, self.connections)
                self.clients.append(client)
            client.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        with self.lock:
            clients = list(self.clients)
        for client in clients:
            client.close()
        self._accept_thread.join(timeout=2.0)

    def __enter__(self) -> "FakeIrcd":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def _client_gone(self, client: FakeClient) -> None:
        with self.lock:
            if client in self.clients:
                self.clients.remove(client)

    # ── line handling ────────────────────────────────────────────────────────

    def _on_line(self, client: FakeClient, line: str) -> None:
        head, _, rest = line.partition(" ")
        command = head.upper()
        with self.lock:
            self.received.append(line)
            self.commands.append((command, line))
            self.command_log.append((command, line))
        if command == "PASS":
            client.password = rest.lstrip(":")
            return
        if command == "CAP":
            self._handle_cap(client, rest)
            return
        if command == "NICK":
            self._handle_nick(client, rest.strip().lstrip(":"))
            return
        if command == "USER":
            fields = rest.split(" ", 3)
            client.user = fields[0] if fields else ""
            client.realname = fields[3].lstrip(":") if len(fields) > 3 else ""
            self._maybe_register(client)
            return
        if command == "PING":
            token = rest.lstrip(":")
            with self.lock:
                self.pings.append(token)
            client.send(f":fakeircd PONG fakeircd :{token}")
            return
        if command == "PONG":
            with self.lock:
                self.pongs.append(rest.lstrip(":"))
            return
        if command == "JOIN":
            self._handle_join(client, rest.lstrip(":").split(",")[0].strip())
            return
        if command == "PART":
            self._handle_part(client, rest)
            return
        if command == "PRIVMSG":
            self._handle_privmsg(client, rest)
            return
        if command == "NOTICE":
            target, _, text = rest.partition(" :")
            with self.lock:
                self.messages.append(
                    {"kind": "notice", "nick": client.nick, "target": target,
                     "text": text.lstrip(":")}
                )
            return
        if command == "TOPIC":
            channel, _, topic = rest.partition(" :")
            channel = channel.strip()
            if channel:
                with self.lock:
                    self.topics[channel] = topic
                self.push(f":{client.nick}!{client.user}@fakehost TOPIC {channel} :{topic}")
            return
        if command == "AUTHENTICATE":
            self._handle_authenticate(client, rest.strip())
            return
        if command == "QUIT":
            reason = rest.lstrip(":")
            with self.lock:
                self.quits.append((client.nick, reason))
            client.send("ERROR :Closing Link: fakeircd (Quit)")
            client.close()
            return
        # Any other command is recorded in self.commands and ignored.

    def _handle_cap(self, client: FakeClient, rest: str) -> None:
        bits = rest.split(" ", 1)
        sub = bits[0].upper()
        arg = bits[1] if len(bits) > 1 else ""
        if sub == "LS":
            client.cap_pending = True
            client.cap_ls_sent = True
            caps = "multi-prefix sasl" if self.sasl is not None else "multi-prefix"
            version = "302 " if "302" in arg.split() else ""
            client.send(f":fakeircd CAP * LS {version}:{caps}")
            return
        if sub == "REQ":
            wanted = arg.lstrip(":").strip()
            if "sasl" in wanted.split() and self.sasl is not None:
                client.send(f":fakeircd CAP {client.nick or '*'} ACK :sasl")
            else:
                client.send(f":fakeircd CAP {client.nick or '*'} NAK :{wanted}")
            return
        if sub == "END":
            client.cap_pending = False
            self._maybe_register(client)
            return

    def _handle_authenticate(self, client: FakeClient, token: str) -> None:
        if token.upper() == "PLAIN":
            client.send("AUTHENTICATE +")
            return
        if token == "+":
            return
        with self.lock:
            client.sasl_attempts.append(token)
        decoded = ""
        try:
            decoded = base64.b64decode(token).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - malformed base64 is a failed attempt
            decoded = ""
        bits = decoded.split("\x00")
        ok = (
            self.sasl is not None
            and len(bits) >= 3
            and bits[-2] == self.sasl[0]
            and bits[-1] == self.sasl[1]
        )
        if ok:
            client.sasl_authed = True
            client.send(":fakeircd 903 * :SASL authentication successful")
        else:
            client.send(":fakeircd 904 * :SASL authentication failed")

    def _handle_nick(self, client: FakeClient, nick: str) -> None:
        if not nick:
            return
        with self.lock:
            taken = nick.lower() in self.taken_nicks or any(
                other is not client and other.registered and other.nick.lower() == nick.lower()
                for other in self.clients
            )
        if taken:
            client.send(f":fakeircd 433 * {nick} :Nickname is already in use")
            return
        old = client.nick
        client.nick = nick
        if client.registered and old:
            self.push(
                f":{old}!{client.user}@fakehost NICK :{nick}", channels=client.joined
            )
        else:
            self._maybe_register(client)

    def _maybe_register(self, client: FakeClient) -> None:
        if client.registered or not client.nick or not client.user:
            return
        if client.cap_pending:
            return
        if self.require_password is not None and client.password != self.require_password:
            client.send(":fakeircd 464 * :Password incorrect")
            return
        if self.sasl is not None and not client.sasl_authed:
            client.send(":fakeircd 904 * :SASL authentication failed")
            return
        client.registered = True
        with self.lock:
            self.registrations.append(client.nick)
        client.send(
            f":fakeircd 001 {client.nick} :Welcome to the Fake IRC Network "
            f"{client.nick}!{client.user}@fakehost"
        )
        client.send(f":fakeircd 002 {client.nick} :Your host is fakeircd, running version test")
        client.send(f":fakeircd 376 {client.nick} :End of /MOTD command.")

    def _handle_join(self, client: FakeClient, channel: str) -> None:
        if not channel:
            return
        with self.lock:
            client.joined.add(channel)
            self.joins.append((client.nick, channel))
            members = self.members.setdefault(channel, [])
            if client.nick not in members:
                members.append(client.nick)
            names = " ".join(self.members.get(channel) or [client.nick])
            topic = self.topics.get(channel, "")
            others = [
                other for other in self.clients
                if other is not client and other.registered and channel in other.joined
            ]
        client.send(f":{client.nick}!{client.user}@fakehost JOIN :{channel}")
        if topic:
            client.send(f":fakeircd 332 {client.nick} {channel} :{topic}")
        client.send(f":fakeircd 353 {client.nick} = {channel} :{names}")
        client.send(f":fakeircd 366 {client.nick} {channel} :End of /NAMES list.")
        for other in others:
            other.send(f":{client.nick}!{client.user}@fakehost JOIN :{channel}")

    def _handle_part(self, client: FakeClient, rest: str) -> None:
        channel, _, reason = rest.partition(" ")
        reason = reason.lstrip(":")
        channel = channel.strip()
        if not channel:
            return
        with self.lock:
            client.joined.discard(channel)
            members = self.members.get(channel)
            if members and client.nick in members:
                members.remove(client.nick)
            self.parts.append((client.nick, channel, reason))
        suffix = f" :{reason}" if reason else ""
        client.send(f":{client.nick}!{client.user}@fakehost PART {channel}{suffix}")

    def _handle_privmsg(self, client: FakeClient, rest: str) -> None:
        if " :" in rest:
            target, text = rest.split(" :", 1)
        else:
            target, _, text = rest.partition(" ")
        target = target.split(" ", 1)[0].strip()
        if text.startswith(":"):
            text = text[1:]
        record = {
            "kind": "privmsg",
            "nick": client.nick,
            "target": target,
            "text": text,
            "raw": f":{client.nick}!{client.user}@fakehost PRIVMSG {target} :{text}",
        }
        with self.lock:
            self.messages.append(record)
            recipients = [
                other for other in self.clients
                if other is not client and other.registered
                and (target in other.joined or other.nick.lower() == target.lower())
            ]
        for other in recipients:
            other.send(record["raw"])

    # ── test helpers ─────────────────────────────────────────────────────────

    def push(self, line: str, *, channels: set[str] | None = None) -> None:
        """Send a raw IRC line to every registered client (optionally only those in *channels*)."""
        with self.lock:
            clients = [
                client for client in self.clients
                if client.registered and (channels is None or channels & client.joined)
            ]
        for client in clients:
            client.send(line)

    def push_privmsg(self, nick: str, target: str, text: str, *, host: str = "fakehost") -> None:
        self.push(f":{nick}!{nick.lower()}@{host} PRIVMSG {target} :{text}")

    def push_action(self, nick: str, target: str, text: str) -> None:
        self.push(f":{nick}!{nick.lower()}@fakehost PRIVMSG {target} :\x01ACTION {text}\x01")

    def push_notice(self, nick: str, target: str, text: str) -> None:
        self.push(f":{nick}!{nick.lower()}@fakehost NOTICE {target} :{text}")

    def push_join(self, nick: str, channel: str) -> None:
        self.push(f":{nick}!{nick.lower()}@fakehost JOIN :{channel}")

    def push_part(self, nick: str, channel: str, reason: str = "") -> None:
        suffix = f" :{reason}" if reason else ""
        self.push(f":{nick}!{nick.lower()}@fakehost PART {channel}{suffix}")

    def push_topic(self, nick: str, channel: str, topic: str) -> None:
        self.push(f":{nick}!{nick.lower()}@fakehost TOPIC {channel} :{topic}")

    def push_nick(self, old: str, new: str) -> None:
        with self.lock:
            for client in self.clients:
                if client.registered and client.nick.lower() == old.lower():
                    client.nick = new
        self.push(f":{old}!{old.lower()}@fakehost NICK :{new}")

    def push_quit(self, nick: str, reason: str = "bye") -> None:
        self.push(f":{nick}!{nick.lower()}@fakehost QUIT :{reason}")

    def close_clients(self) -> None:
        """Drop every client connection (simulates a server restart)."""
        with self.lock:
            clients = list(self.clients)
        for client in clients:
            client.close()

    def wait_for(self, predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return bool(predicate())

    def wait_for_command(
        self, command: str, predicate: Callable[[str], bool] | None = None, timeout: float = 5.0,
    ) -> bool:
        name = command.upper()
        return self.wait_for(
            lambda: any(
                cmd == name and (predicate is None or predicate(line))
                for cmd, line in self.commands
            ),
            timeout,
        )

    def wait_for_message(
        self, target: str | None = None, text: str | None = None, timeout: float = 5.0,
    ) -> dict[str, str] | None:
        def matches(message: dict[str, str]) -> bool:
            return (
                message.get("kind") == "privmsg"
                and (target is None or message.get("target") == target)
                and (text is None or text in (message.get("text") or ""))
            )

        self.wait_for(lambda: any(matches(m) for m in self.messages), timeout)
        with self.lock:
            for message in self.messages:
                if matches(message):
                    return dict(message)
        return None

    def messages_to(self, target: str) -> list[dict[str, str]]:
        with self.lock:
            return [
                dict(m) for m in self.messages
                if m.get("kind") == "privmsg" and m.get("target") == target
            ]
