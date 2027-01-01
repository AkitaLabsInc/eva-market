"""A small standard-library IRC client: socket + ssl + select + threading.

One supervisor thread owns the connection for the client's lifetime:

- connects over TCP or TLS, sends PASS/NICK/USER, optionally negotiates CAP + SASL PLAIN,
- joins the configured channels after the 001 welcome,
- reads lines with select(), answers server PINGs and sends keepalive PINGs,
- reconnects with exponential backoff when a registered session drops,
- calls back with parsed events, connection state and fatal errors.

It never imports Eva; the adapter translates events into ``hermes_sdk.platform`` records.
"""

from __future__ import annotations

import base64
import logging
import random
import select
import socket
import ssl
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from .irc_codec import (
    CTCP_DELIMITER,
    IRC_LINE_LIMIT,
    MAX_HOSTNAME_BYTES,
    MAX_NICK_LENGTH,
    IrcLine,
    action_text_budget,
    alternate_nick,
    irc_casefold,
    is_channel,
    line_text_budget,
    parse_ctcp,
    parse_line,
    sanitize_outbound,
    split_message,
    strip_formatting,
    valid_target,
)

logger = logging.getLogger(__name__)

#: Capability-negotiation and error numerics that decide registration.
NUMERIC_WELCOME = "001"
NUMERIC_NICK_IN_USE = "433"
NUMERIC_PASSWD_MISMATCH = "464"
NUMERIC_SASL_SUCCESS = "903"
NUMERIC_SASL_FAILED = frozenset({"904", "905", "906"})
NUMERIC_SERVER_ERRORS = frozenset(
    {"401", "403", "404", "405", "471", "473", "474", "475", "476", "477", "481", "482"}
)

#: How long one blocking socket operation may take once the session is up.
IO_TIMEOUT_SECONDS = 30.0
#: Most PRIVMSGs one send may produce; longer text is truncated with a visible notice so a
#: huge reply cannot flood a channel (or trip an ircd's flood protection) indefinitely.
MAX_SEND_PARTS = 64
TRUNCATION_NOTICE = "[truncated: message too long for IRC]"


class IrcError(Exception):
    """Base class for IRC client failures."""


class IrcNotConnected(IrcError):
    """Raised when a send or join is attempted without a live registered session."""


class IrcClosed(IrcError):
    """The socket could not be opened, or the server closed it."""


class IrcTimeout(IrcError):
    """Registration or a socket read ran past its deadline."""


class IrcAuthError(IrcError):
    """The server rejected the PASS password or SASL credentials (fatal until config changes)."""


class IrcFatal(IrcError):
    """A deterministic failure reconnecting cannot fix (e.g. every candidate nick is taken)."""


class IrcStopped(IrcError):
    """Internal: stop() requested during the handshake."""


@dataclass(frozen=True)
class IrcEvent:
    """One parsed inbound IRC event, delivered from the reader thread."""

    kind: str
    """privmsg | action | notice | join | part | kick | nick | quit | topic | names | error"""
    nick: str = ""
    user: str = ""
    host: str = ""
    target: str = ""
    text: str = ""
    victim: str = ""
    members: tuple[str, ...] = ()
    ts: float = field(default_factory=time.time)


@dataclass(frozen=True)
class IrcClientConfig:
    """Everything the socket client needs; secrets are excluded from ``repr``."""

    host: str
    port: int
    tls: bool = False
    tls_verify: bool = True
    tls_ca_file: str = ""
    nick: str = "eva"
    username: str = "eva"
    realname: str = "Eva"
    server_password: str = field(default="", repr=False)
    sasl_username: str = ""
    sasl_password: str = field(default="", repr=False)
    channels: tuple[str, ...] = ()
    connect_timeout: float = 15.0
    ping_interval: float = 120.0
    ping_timeout: float = 300.0
    reconnect_base: float = 2.0
    reconnect_max: float = 60.0
    message_limit: int = 0


def build_ssl_context(*, verify: bool = True, ca_file: str = "") -> ssl.SSLContext:
    """TLS context for IRC: system trust (or a custom CA file) and hostname verification.

    ``verify=False`` disables both chain and hostname checks; the adapter warns when it
    is used. There is deliberately no plaintext fallback from a failed TLS handshake.
    """
    if verify:
        context = ssl.create_default_context(cafile=ca_file or None)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


EventCallback = Callable[[IrcEvent], None]
StateCallback = Callable[..., None]


class IrcClient:
    """One IRC connection with a supervisor thread that keeps it alive."""

    def __init__(
        self,
        config: IrcClientConfig,
        *,
        on_event: EventCallback | None = None,
        on_connected: Callable[[str], None] | None = None,
        on_disconnected: Callable[[str, bool], None] | None = None,
        on_retrying: Callable[[str], None] | None = None,
        on_fatal: Callable[[str, str, bool], None] | None = None,
    ) -> None:
        self.config = config
        self.on_event = on_event
        self.on_connected = on_connected
        self.on_disconnected = on_disconnected
        self.on_retrying = on_retrying
        self.on_fatal = on_fatal

        self._stop = threading.Event()
        self._quitting = threading.Event()
        self._ready = threading.Event()
        self._ready_ok = False
        self._fatal_error: tuple[str, str] | None = None
        self._socket_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._sock: socket.socket | ssl.SSLSocket | None = None
        self._thread: threading.Thread | None = None
        self._buf = b""
        self._nick = config.nick
        self._registered = False
        self._ever_registered = False
        self._joined: dict[str, None] = {}
        self._names_buf: dict[str, list[str]] = {}
        self._nick_attempts = 0
        self._last_recv = 0.0
        self._last_ping = 0.0

    # ── public state ────────────────────────────────────────────────────────

    @property
    def nick(self) -> str:
        return self._nick

    @property
    def is_connected(self) -> bool:
        return self._registered and self._sock is not None

    @property
    def joined_channels(self) -> tuple[str, ...]:
        return tuple(self._joined.keys())

    @property
    def fatal_error(self) -> tuple[str, str] | None:
        """``(code, message)`` once a fatal (non-retryable) failure was seen."""
        return self._fatal_error

    # ── lifecycle ───────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the supervisor thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="irc-client", daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float) -> bool:
        """Block until the first registration attempt succeeds or fails."""
        if not self._ready.wait(timeout):
            return False
        return self._ready_ok and self._registered

    def stop(self) -> None:
        """Send QUIT (best effort), wait for the server to close, and stop the thread."""
        self._quitting.set()
        try:
            if self._registered and self._sock is not None:
                self._send_raw("QUIT :Eva shutting down")
        except Exception:  # noqa: BLE001 - shutdown is best effort
            pass
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            # Let the reader drain the server's ERROR/close and close the socket itself:
            # closing while inbound data is unread sends a TCP RST that can lose the QUIT.
            thread.join(timeout=1.5)
        self._stop.set()
        self._close_socket()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._ready.set()

    # ── supervisor ──────────────────────────────────────────────────────────

    def _run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            error = "connection closed"
            was_registered = False
            try:
                self._session()
            except IrcAuthError as exc:
                retryable = self._ever_registered
                self._fail("irc_auth_failed", str(exc), retryable)
                return
            except IrcFatal as exc:
                self._fail("irc_fatal", str(exc), False)
                return
            except IrcStopped:
                self._ready.set()
                return
            except Exception as exc:  # noqa: BLE001 - any read/connect failure drops the session
                error = str(exc) or type(exc).__name__
                if not self._stop.is_set() and not self._quitting.is_set():
                    stage = "reconnect" if self._ever_registered else "initial"
                    logger.warning(
                        "[irc] %s session to %s:%s failed: %s",
                        stage, self.config.host, self.config.port, error,
                    )
            finally:
                was_registered = self._registered
                self._registered = False
                self._joined.clear()
                self._close_socket()
            if self._stop.is_set():
                self._ready.set()
                return
            if self._quitting.is_set():
                # Deliberate QUIT: the server closed its side; the supervisor is done.
                self._ready.set()
                return
            if not self._ever_registered:
                # The first attempt failed: connect() reports False and the gateway retries.
                self._ready.set()
                return
            if was_registered:
                attempt = 0
            self._safe(self.on_disconnected, error, True)
            self._safe(self.on_retrying, error)
            delay = self._backoff(attempt)
            attempt += 1
            logger.info(
                "[irc] reconnecting to %s:%s in %.2fs", self.config.host, self.config.port, delay
            )
            self._stop.wait(delay)

    def _fail(self, code: str, message: str, retryable: bool) -> None:
        self._fatal_error = (code, message)
        self._registered = False
        self._close_socket()
        self._ready.set()
        self._safe(self.on_fatal, code, message, retryable)

    def _backoff(self, attempt: int) -> float:
        base = max(0.05, float(self.config.reconnect_base or 0.05))
        cap = max(base, float(self.config.reconnect_max or base))
        delay = min(cap, base * (2 ** min(attempt, 10)))
        return delay * (1.0 + random.random() * 0.25)

    def _safe(self, callback: Callable[..., None] | None, *args: object) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:  # noqa: BLE001 - a callback must never kill the client thread
            logger.exception("[irc] client callback failed")

    # ── one connection ──────────────────────────────────────────────────────

    def _session(self) -> None:
        cfg = self.config
        self._nick = cfg.nick
        self._buf = b""
        self._names_buf = {}
        self._nick_attempts = 0
        self._last_recv = time.monotonic()
        try:
            sock = socket.create_connection((cfg.host, cfg.port), timeout=cfg.connect_timeout)
        except OSError as exc:
            raise IrcClosed(f"cannot connect to {cfg.host}:{cfg.port}: {exc}") from exc
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        if cfg.tls:
            try:
                context = build_ssl_context(verify=cfg.tls_verify, ca_file=cfg.tls_ca_file)
                sock = context.wrap_socket(
                    sock, server_hostname=cfg.host if context.check_hostname else None
                )
            except (OSError, ssl.SSLError, ValueError) as exc:
                try:
                    sock.close()
                except OSError:
                    pass
                raise IrcClosed(
                    f"TLS connection to {cfg.host}:{cfg.port} failed: {exc}"
                ) from exc
        try:
            sock.settimeout(cfg.connect_timeout)
        except OSError:
            pass
        with self._socket_lock:
            self._sock = sock
        if cfg.server_password:
            self._send_raw(f"PASS {cfg.server_password}")
        if cfg.sasl_username:
            self._send_raw("CAP LS 302")
        self._send_raw(f"NICK {self._nick}")
        self._send_raw(f"USER {cfg.username} 0 * :{cfg.realname}")
        self._registration_loop()
        # Registered: from here on the socket is a live IRC session.
        self._registered = True
        self._ever_registered = True
        self._ready_ok = True
        try:
            sock.settimeout(IO_TIMEOUT_SECONDS)
        except OSError:
            pass
        for channel in cfg.channels:
            if is_channel(channel):
                try:
                    self._send_raw(f"JOIN {channel}")
                except IrcError as exc:
                    logger.warning("[irc] JOIN %s failed: %s", channel, exc)
        self._ready.set()
        self._safe(self.on_connected, self._nick)
        self._read_loop()

    def _registration_loop(self) -> None:
        cfg = self.config
        deadline = time.monotonic() + cfg.connect_timeout
        while True:
            if self._stop.is_set():
                raise IrcStopped()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise IrcTimeout("registration timed out")
            line = self._read_line(remaining)
            if not line:
                continue
            msg = parse_line(line)
            if msg is None:
                continue
            command = msg.command
            if command == "PING":
                self._reply_pong(msg)
                continue
            if command == "ERROR":
                raise IrcClosed(f"server refused the connection: {msg.text or 'ERROR'}")
            if command == NUMERIC_WELCOME:
                if msg.params:
                    self._nick = msg.params[0]
                return
            if command == NUMERIC_NICK_IN_USE:
                self._nick_attempts += 1
                if self._nick_attempts > 4:
                    raise IrcFatal(f"nick {self._nick!r} is already in use")
                self._nick = alternate_nick(cfg.nick, self._nick_attempts)
                self._send_raw(f"NICK {self._nick}")
                continue
            if command == NUMERIC_PASSWD_MISMATCH:
                raise IrcAuthError("server password (PASS) rejected")
            if command in NUMERIC_SASL_FAILED:
                raise IrcAuthError(f"SASL authentication failed ({msg.text or command})")
            if command == NUMERIC_SASL_SUCCESS:
                self._send_raw("CAP END")
                continue
            if command == "CAP":
                self._handle_cap(msg)
                continue
            if command == "AUTHENTICATE":
                token = msg.params[0] if msg.params else ""
                if token == "+":
                    self._send_sasl_credentials()
                continue
            # Other numerics/notices during registration (MOTD, LUSERS, …) are ignored.

    def _handle_cap(self, msg: IrcLine) -> None:
        params = msg.params
        if len(params) < 2:
            return
        sub = params[1].upper()
        caps = params[-1] if len(params) >= 3 else ""
        names = {part.split("=", 1)[0] for part in caps.split()}
        if sub == "LS":
            if not self.config.sasl_username:
                self._send_raw("CAP END")
                return
            if "sasl" in names:
                self._send_raw("CAP REQ :sasl")
                return
            continuation = "*" in params[2:-1]
            if not continuation:
                raise IrcAuthError("server does not offer SASL authentication")
            return
        if sub == "ACK":
            if "sasl" in names:
                self._send_raw("AUTHENTICATE PLAIN")
            else:
                raise IrcAuthError("server refused the SASL capability")
            return
        if sub == "NAK":
            raise IrcAuthError("server refused the SASL capability")

    def _send_sasl_credentials(self) -> None:
        cfg = self.config
        raw = f"\x00{cfg.sasl_username}\x00{cfg.sasl_password}".encode("utf-8")
        payload = base64.b64encode(raw).decode("ascii")
        for index in range(0, len(payload), 400):
            self._send_raw(f"AUTHENTICATE {payload[index:index + 400]}")
        if len(payload) % 400 == 0:  # SASL chunking terminator
            self._send_raw("AUTHENTICATE +")

    def _read_loop(self) -> None:
        cfg = self.config
        self._last_recv = time.monotonic()
        self._last_ping = self._last_recv
        while not self._stop.is_set():
            now = time.monotonic()
            if cfg.ping_interval > 0 and now - self._last_ping >= cfg.ping_interval:
                self._send_raw(f"PING :{self._nick}")
                self._last_ping = now
            if cfg.ping_timeout > 0 and now - self._last_recv >= cfg.ping_timeout:
                raise IrcClosed("no data from server (keepalive timeout)")
            timeout = 0.25
            if cfg.ping_interval > 0:
                timeout = max(0.05, min(timeout, cfg.ping_interval - (now - self._last_ping)))
            line = self._read_line(timeout)
            if not line:
                continue
            msg = parse_line(line)
            if msg is None:
                continue
            if msg.command == "PING":
                self._reply_pong(msg)
                continue
            if msg.command == "ERROR":
                raise IrcClosed(f"server closed the connection: {msg.text or 'ERROR'}")
            self._handle_message(msg)

    def _reply_pong(self, msg: IrcLine) -> None:
        token = msg.params[0] if msg.params else ""
        self._send_raw(f"PONG :{token}" if token else "PONG")

    # ── inbound parsing ─────────────────────────────────────────────────────

    def _handle_message(self, msg: IrcLine) -> None:
        command = msg.command
        nick = msg.nick
        if command == "PRIVMSG":
            if len(msg.params) < 2:
                return
            target = msg.params[0]
            verb, body = parse_ctcp(msg.params[-1])
            if verb == "ACTION":
                text = strip_formatting(body)
                if text:
                    self._emit(IrcEvent("action", nick=nick, user=msg.user, host=msg.host,
                                        target=target, text=text))
                return
            if verb:
                return  # other CTCP requests (VERSION, PING, TIME…) are ignored
            text = strip_formatting(msg.params[-1])
            if text:
                self._emit(IrcEvent("privmsg", nick=nick, user=msg.user, host=msg.host,
                                    target=target, text=text))
            return
        if command == "NOTICE":
            if len(msg.params) < 2:
                return
            self._emit(IrcEvent("notice", nick=nick, user=msg.user, host=msg.host,
                                target=msg.params[0], text=strip_formatting(msg.params[-1])))
            return
        if command == "JOIN":
            channel = msg.params[0] if msg.params else ""
            if not channel:
                return
            if irc_casefold(nick) == irc_casefold(self._nick) and is_channel(channel):
                self._joined[channel] = None
            self._emit(IrcEvent("join", nick=nick, user=msg.user, host=msg.host, target=channel))
            return
        if command == "PART":
            channel = msg.params[0] if msg.params else ""
            reason = msg.params[1] if len(msg.params) > 1 else ""
            if not channel:
                return
            if irc_casefold(nick) == irc_casefold(self._nick):
                self._drop_joined(channel)
            self._emit(IrcEvent("part", nick=nick, user=msg.user, host=msg.host,
                                target=channel, text=reason))
            return
        if command == "KICK":
            channel = msg.params[0] if msg.params else ""
            victim = msg.params[1] if len(msg.params) > 1 else ""
            reason = msg.params[2] if len(msg.params) > 2 else ""
            if not channel:
                return
            if irc_casefold(victim) == irc_casefold(self._nick):
                self._drop_joined(channel)
            self._emit(IrcEvent("kick", nick=nick, user=msg.user, host=msg.host,
                                target=channel, text=reason, victim=victim))
            return
        if command == "NICK":
            new_nick = msg.params[0] if msg.params else ""
            if not new_nick:
                return
            if irc_casefold(nick) == irc_casefold(self._nick):
                self._nick = new_nick
            self._emit(IrcEvent("nick", nick=nick, user=msg.user, host=msg.host, text=new_nick))
            return
        if command == "QUIT":
            reason = msg.params[0] if msg.params else ""
            self._emit(IrcEvent("quit", nick=nick, user=msg.user, host=msg.host, text=reason))
            return
        if command == "TOPIC":
            channel = msg.params[0] if msg.params else ""
            topic = msg.params[1] if len(msg.params) > 1 else ""
            if channel:
                self._emit(IrcEvent("topic", nick=nick, target=channel, text=topic))
            return
        if command == "332":
            if len(msg.params) >= 3:
                self._emit(IrcEvent("topic", target=msg.params[1], text=msg.params[2]))
            return
        if command == "353":
            if len(msg.params) >= 3:
                channel = msg.params[2] if len(msg.params) >= 4 else msg.params[1]
                bucket = self._names_buf.setdefault(channel, [])
                for entry in msg.params[-1].split():
                    clean = entry.lstrip("@+%&~")
                    if clean and clean not in bucket:
                        bucket.append(clean)
            return
        if command == "366":
            if len(msg.params) >= 2:
                channel = msg.params[1]
                members = tuple(self._names_buf.pop(channel, []))
                self._emit(IrcEvent("names", target=channel, members=members))
            return
        if command in NUMERIC_SERVER_ERRORS:
            target = msg.params[1] if len(msg.params) > 1 else ""
            self._emit(IrcEvent("error", nick=nick, target=target, text=msg.text or command))
            return
        # 433 after registration, CAP, AUTHENTICATE, MOTD and the rest are ignored.

    def _drop_joined(self, channel: str) -> None:
        folded = irc_casefold(channel)
        for name in list(self._joined):
            if irc_casefold(name) == folded:
                del self._joined[name]

    def is_joined(self, channel: str) -> bool:
        folded = irc_casefold(channel)
        return any(irc_casefold(name) == folded for name in self._joined)

    def _emit(self, event: IrcEvent) -> None:
        self._safe(self.on_event, event)

    # ── socket I/O ──────────────────────────────────────────────────────────

    def _fill(self, timeout: float) -> bool:
        """Wait up to *timeout* seconds and read one chunk into the buffer (True if read)."""
        sock = self._sock
        if sock is None:
            raise IrcClosed("socket is closed")
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            ready = isinstance(sock, ssl.SSLSocket) and sock.pending() > 0
            if not ready:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                try:
                    readable, _, _ = select.select([sock], [], [], remaining)
                except (OSError, ValueError) as exc:
                    raise IrcClosed(f"socket closed: {exc}") from exc
                ready = bool(readable)
            if not ready:
                return False
            try:
                chunk = sock.recv(4096)
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                continue
            except socket.timeout:
                continue
            except OSError as exc:
                raise IrcClosed(f"read failed: {exc}") from exc
            if not chunk:
                raise IrcClosed("connection closed by server")
            self._buf += chunk
            self._last_recv = time.monotonic()
            if len(self._buf) > 256 * 1024:  # a broken server must not grow memory forever
                self._buf = b""
                raise IrcClosed("oversized line from server")
            return True

    def _read_line(self, timeout: float) -> str | None:
        """Return the next complete line (without CRLF), or None when *timeout* elapses."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            newline = self._buf.find(b"\n")
            if newline != -1:
                raw = self._buf[:newline]
                self._buf = self._buf[newline + 1:]
                if len(raw) > 64 * 1024:
                    return ""  # absurdly long line: skip it
                return raw.decode("utf-8", errors="replace").rstrip("\r")
            remaining = deadline - time.monotonic()
            if not self._fill(max(0.0, remaining)):
                return None

    def _send_raw(self, line: str) -> None:
        if "\r" in line or "\n" in line:
            raise IrcError("IRC line must not contain CR or LF")
        data = line.encode("utf-8", errors="replace")
        if len(data) > IRC_LINE_LIMIT - 2:
            data = data[: IRC_LINE_LIMIT - 2]
        with self._send_lock:
            sock = self._sock
            if sock is None:
                raise IrcNotConnected("IRC is not connected")
            try:
                sock.sendall(data + b"\r\n")
            except OSError as exc:
                raise IrcClosed(f"send failed: {exc}") from exc

    def _close_socket(self) -> None:
        with self._socket_lock:
            sock = self._sock
            self._sock = None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    # ── outbound ────────────────────────────────────────────────────────────

    def payloads_for(self, target: str, text: str, *, action: bool = False) -> list[str]:
        """Split *text* into PRIVMSG payloads that fit the 512-byte IRC line limit."""
        target = str(target or "").strip()
        if not valid_target(target):
            raise IrcError(f"invalid IRC target {target!r}")
        cfg = self.config
        budget = line_text_budget(
            self._nick or cfg.nick, cfg.username, target, host_bytes=MAX_HOSTNAME_BYTES
        )
        if cfg.message_limit and cfg.message_limit > 0:
            budget = min(budget, int(cfg.message_limit))
        clean = sanitize_outbound(text)
        if action:
            chunks = split_message(clean, action_text_budget(budget))
        else:
            chunks = split_message(clean, budget)
        if len(chunks) > MAX_SEND_PARTS:
            chunks = chunks[:MAX_SEND_PARTS]
            chunks[-1] = TRUNCATION_NOTICE[: max(1, budget)]
        if action:
            return [f"{CTCP_DELIMITER}ACTION {chunk}{CTCP_DELIMITER}" for chunk in chunks]
        return chunks

    def send_payload(self, target: str, payload: str) -> str:
        """Send one already-sized PRIVMSG payload; returns a synthetic message id."""
        if not self.is_connected:
            raise IrcNotConnected("IRC is not connected")
        if not payload:
            raise IrcError("empty IRC message payload")
        self._send_raw(f"PRIVMSG {target} :{payload}")
        return f"irc-{uuid.uuid4().hex[:16]}"

    def send_privmsg(self, target: str, text: str, *, action: bool = False) -> list[str]:
        """Send *text* (split as needed) to a channel or nick; returns the message ids."""
        if not self.is_connected:
            raise IrcNotConnected("IRC is not connected")
        payloads = self.payloads_for(target, text, action=action)
        return [self.send_payload(target, payload) for payload in payloads]

    def join_channel(self, channel: str) -> None:
        channel = str(channel or "").strip()
        if not is_channel(channel):
            raise IrcError(f"not an IRC channel: {channel!r}")
        if not self.is_connected:
            raise IrcNotConnected("IRC is not connected")
        self._send_raw(f"JOIN {channel}")

    def part_channel(self, channel: str, reason: str = "") -> None:
        channel = str(channel or "").strip()
        if not is_channel(channel):
            raise IrcError(f"not an IRC channel: {channel!r}")
        if not self.is_connected:
            raise IrcNotConnected("IRC is not connected")
        clean = sanitize_outbound(reason).replace("\n", " ").strip()
        clean = clean[:300]
        self._send_raw(f"PART {channel} :{clean}" if clean else f"PART {channel}")

    def set_nick(self, nick: str) -> None:
        """Ask the server to change our nick (used by tests/tools; nick echoes update state)."""
        nick = str(nick or "").strip()
        if not nick or len(nick) > MAX_NICK_LENGTH or any(ch.isspace() for ch in nick):
            raise IrcError(f"invalid nick {nick!r}")
        if not self.is_connected:
            raise IrcNotConnected("IRC is not connected")
        self._send_raw(f"NICK {nick}")

    def quit(self, reason: str = "Eva shutting down") -> None:
        """Send QUIT without stopping the supervisor (tests / one-shot clients)."""
        if not self.is_connected:
            return
        clean = sanitize_outbound(reason).replace("\n", " ").strip() or "bye"
        try:
            self._send_raw(f"QUIT :{clean}")
        except IrcError:
            pass
