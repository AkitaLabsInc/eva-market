"""HTTP transport for the border-waits plugin.

Primary path: ``services.http.request`` from the Eva SDK, which applies the profile's network
policy and checks every resolved address at connect time. When no ``Services`` object is
available (offline unit use), a stdlib urllib fallback applies the same public-address guard
(``ensure_public_http_url``) before opening a connection.

With ``socks_proxy`` set (``host:port``, e.g. a local Tor SOCKS listener), requests go through
a minimal SOCKS5 client instead — needed on networks where a feed's address range is
unreachable directly (some government ranges drop SYNs from datacenter egress).

The transport adds bounded retries on network errors and 429/502/503/504, follows at most two
redirects to an allow-listed https host, caps the body size and never puts the request URL in
an error message.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping

from hermes_sdk import HttpError

DEFAULT_USER_AGENT = "EvaBorderWaits/0.1 (+https://github.com/AkitaLabsInc/eva-market)"
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "application/json, text/csv;q=0.9, */*;q=0.5",
}

DEFAULT_TIMEOUT = 15.0
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_ATTEMPTS = 2
BASE_BACKOFF_SECONDS = 0.5
MAX_REDIRECTS = 2
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRY_STATUSES = frozenset({429, 502, 503, 504})


class FetchError(RuntimeError):
    """One feed request that did not produce usable data."""

    def __init__(
        self,
        message: str,
        *,
        source: str = "",
        status: int | None = None,
        kind: str = "error",
    ) -> None:
        super().__init__(message)
        self.source = source
        self.status = status
        self.kind = kind  # network | http | rate_limit | refused | redirect | too_large


# ── public-address guard (urllib fallback) ─────────────────────────────────────


def ensure_public_http_url(url: str) -> str:
    """Refuse non-HTTP(S), credentialed, non-standard-port, local or private destinations.

    Used only by the stdlib fallback path. The SDK path is checked by Eva's HttpService.
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid URL") from exc
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("only http and https URLs are allowed")
    if parsed.username or parsed.password:
        raise ValueError("URLs with credentials are not allowed")
    if port is not None and port not in {80, 443}:
        raise ValueError("only standard HTTP/HTTPS ports are allowed")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or "." not in host and not _is_ip_literal(host):
        raise ValueError("host must be a public address")
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("private hosts are blocked")
    if _is_ip_literal(host):
        if not ipaddress.ip_address(host).is_global:
            raise ValueError("private addresses are blocked")
        return url
    try:
        infos = socket.getaddrinfo(host, port or (443 if parsed.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("host could not be resolved") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses or any(not ipaddress.ip_address(addr).is_global for addr in addresses):
        raise ValueError("host must resolve only to public addresses")
    return url


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        ensure_public_http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class HttpTransport:
    """GET bytes from a feed URL via the SDK HTTP service or a guarded urllib fallback."""

    def __init__(
        self,
        services: Any = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        sleep: Callable[[float], None] = time.sleep,
        socks_proxy: str | None = None,
    ) -> None:
        self._services = services
        self._timeout = float(timeout)
        self._sleep = sleep
        self._socks_proxy = _parse_socks_proxy(socks_proxy)
        self._opener = urllib.request.build_opener(_GuardedRedirectHandler())

    @property
    def uses_sdk(self) -> bool:
        """Whether requests go through Eva's services.http (the normal case)."""
        if self._socks_proxy:
            return False
        return getattr(self._services, "http", None) is not None

    def get(
        self,
        url: str,
        *,
        source: str,
        headers: Mapping[str, str] | None = None,
        allowed_hosts: set[str] | frozenset[str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        """GET one URL, returning (status, headers, body). Raises FetchError on failure."""
        current = url
        hops = 0
        while True:
            status, resp_headers, body = self._request_with_retries(
                current, source=source, headers=headers
            )
            if status not in REDIRECT_STATUSES:
                return status, resp_headers, body
            location = _header(resp_headers, "location")
            if not location:
                raise FetchError(
                    f"{source}: feed answered HTTP {status} without a redirect target",
                    source=source,
                    status=status,
                    kind="redirect",
                )
            if hops >= MAX_REDIRECTS:
                raise FetchError(f"{source}: too many redirects", source=source, kind="redirect")
            try:
                target = urllib.parse.urljoin(current, location)
                parsed = urllib.parse.urlsplit(target)
            except ValueError as exc:
                raise FetchError(f"{source}: invalid redirect target", source=source,
                                 kind="redirect") from exc
            if parsed.scheme != "https" or parsed.username or parsed.password:
                raise FetchError(
                    f"{source}: redirect target must be an https URL without credentials",
                    source=source,
                    kind="refused",
                )
            allowed = set(allowed_hosts) if allowed_hosts else {host_of(current)}
            if (parsed.hostname or "").lower() not in allowed:
                raise FetchError(
                    f"{source}: redirect target host is not allow-listed",
                    source=source,
                    kind="refused",
                )
            current = target
            hops += 1

    # ── internals ────────────────────────────────────────────────────────────

    def _request_with_retries(
        self,
        url: str,
        *,
        source: str,
        headers: Mapping[str, str] | None,
    ) -> tuple[int, dict[str, str], bytes]:
        attempt = 0
        while True:
            attempt += 1
            try:
                if self._socks_proxy:
                    status, resp_headers, body = self._socks_once(
                        url, source=source, headers=headers)
                elif self.uses_sdk:
                    status, resp_headers, body = self._sdk_once(url, source=source, headers=headers)
                else:
                    status, resp_headers, body = self._urllib_once(url, source=source, headers=headers)
            except FetchError as exc:
                if exc.kind == "network" and attempt < MAX_ATTEMPTS:
                    self._sleep(BASE_BACKOFF_SECONDS * attempt)
                    continue
                raise
            if status in RETRY_STATUSES and attempt < MAX_ATTEMPTS:
                self._sleep(BASE_BACKOFF_SECONDS * attempt)
                continue
            if status not in REDIRECT_STATUSES and not 200 <= status < 300:
                kind = "rate_limit" if status == 429 else "http"
                raise FetchError(
                    f"{source}: feed returned HTTP {status}",
                    source=source,
                    status=status,
                    kind=kind,
                )
            return status, resp_headers, body

    def _merge_headers(self, headers: Mapping[str, str] | None) -> dict[str, str]:
        merged = dict(DEFAULT_HEADERS)
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        return merged

    def _sdk_once(
        self,
        url: str,
        *,
        source: str,
        headers: Mapping[str, str] | None,
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            response = self._services.http.request(
                "GET", url, headers=self._merge_headers(headers), timeout=self._timeout
            )
        except HttpError as exc:
            reason = getattr(exc, "reason", "failed")
            kind = "refused" if reason == "refused" else "network"
            detail = str(exc) or "request failed"
            raise FetchError(f"{source}: {detail}", source=source, kind=kind) from exc
        except Exception as exc:  # defensive: host transport failure
            raise FetchError(f"{source}: request failed ({type(exc).__name__})",
                             source=source, kind="network") from exc
        status = int(getattr(response, "status", 0) or 0)
        resp_headers = {str(k): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()}
        body = bytes(getattr(response, "body", b"") or b"")
        if len(body) > MAX_BODY_BYTES:
            raise FetchError(f"{source}: response exceeds {MAX_BODY_BYTES} bytes",
                             source=source, status=status, kind="too_large")
        return status, resp_headers, body

    def _urllib_once(
        self,
        url: str,
        *,
        source: str,
        headers: Mapping[str, str] | None,
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            ensure_public_http_url(url)
        except ValueError as exc:
            raise FetchError(f"{source}: {exc}", source=source, kind="refused") from exc
        request = urllib.request.Request(url, headers=self._merge_headers(headers), method="GET")
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise FetchError(f"{source}: response exceeds {MAX_BODY_BYTES} bytes",
                                     source=source, kind="too_large")
                return int(response.status), dict(response.headers.items()), body
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(MAX_BODY_BYTES) or b""
            except Exception:
                body = b""
            return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, body
        except FetchError:
            raise
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            raise FetchError(f"{source}: network error ({type(exc).__name__})",
                             source=source, kind="network") from exc


    def _socks_once(
        self,
        url: str,
        *,
        source: str,
        headers: Mapping[str, str] | None,
    ) -> tuple[int, dict[str, str], bytes]:
        """One GET through a SOCKS5 proxy (no-auth, remote DNS), minimal HTTP/1.1 client."""
        try:
            ensure_public_http_url(url)
        except ValueError as exc:
            raise FetchError(f"{source}: {exc}", source=source, kind="refused") from exc
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        is_https = parsed.scheme == "https"
        port = parsed.port or (443 if is_https else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        timeout = max(self._timeout, 60.0)  # Tor exits can be slow to handshake
        raw_sock = None
        try:
            raw_sock = socket.create_connection(self._socks_proxy, timeout=timeout)  # type: ignore[arg-type]
            raw_sock.settimeout(timeout)
            raw_sock.sendall(b"\x05\x01\x00")  # VER, NMETHODS=1, NO-AUTH
            greeting = _recv_exact(raw_sock, 2)
            if greeting != b"\x05\x00":
                raise FetchError(f"{source}: SOCKS proxy refused no-auth", source=source, kind="network")
            host_bytes = host.encode("idna")
            request = (
                b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", port)
            )
            raw_sock.sendall(request)
            reply = _recv_exact(raw_sock, 4)
            if reply[1] != 0x00:
                raise FetchError(
                    f"{source}: SOCKS CONNECT failed (code {reply[1]})", source=source, kind="network")
            atyp = reply[3]
            if atyp == 0x01:
                _recv_exact(raw_sock, 4)
            elif atyp == 0x03:
                _recv_exact(raw_sock, _recv_exact(raw_sock, 1)[0])
            elif atyp == 0x04:
                _recv_exact(raw_sock, 16)
            _recv_exact(raw_sock, 2)
            sock: Any = raw_sock
            if is_https:
                context = ssl.create_default_context()
                sock = context.wrap_socket(raw_sock, server_hostname=host)
            merged = self._merge_headers(headers)
            lines = [f"GET {path} HTTP/1.1", f"Host: {host}"]
            for key, value in merged.items():
                if key.lower() != "host":
                    lines.append(f"{key}: {value}")
            lines.append("Connection: close")
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8", "replace"))
            chunks: list[bytes] = []
            total = 0
            while True:
                block = sock.recv(65536)
                if not block:
                    break
                chunks.append(block)
                total += len(block)
                if total > MAX_BODY_BYTES + 65536:
                    raise FetchError(
                        f"{source}: response exceeds {MAX_BODY_BYTES} bytes",
                        source=source, kind="too_large")
            raw = b"".join(chunks)
            try:
                sock.close()
            except OSError:
                pass
            return _parse_http_response(raw, source=source)
        except FetchError:
            raise
        except (OSError, TimeoutError, ssl.SSLError) as exc:
            raise FetchError(f"{source}: network error ({type(exc).__name__})",
                             source=source, kind="network") from exc
        finally:
            if raw_sock is not None:
                try:
                    raw_sock.close()
                except OSError:
                    pass


def _parse_socks_proxy(value: str | None) -> tuple[str, int] | None:
    """Parse ``host:port`` / ``socks5://host:port`` (loopback/private proxies allowed)."""
    if not value or not str(value).strip():
        return None
    text = str(value).strip()
    if "://" in text:
        parsed = urllib.parse.urlsplit(text)
        host, port = parsed.hostname, parsed.port
        if parsed.scheme not in {"socks5", "socks5h", "socks4", "socks4a"} or not host or not port:
            return None
        return host, int(port)
    host, sep, port = text.rpartition(":")
    if not sep or not host:
        return None
    try:
        return host.strip().lower(), int(port)
    except ValueError:
        return None


def _recv_exact(sock: Any, count: int) -> bytes:
    data = b""
    while len(data) < count:
        block = sock.recv(count - len(data))
        if not block:
            raise ConnectionError("connection closed early")
        data += block
    return data


def _parse_http_response(raw: bytes, *, source: str) -> tuple[int, dict[str, str], bytes]:
    head, separator, body = raw.partition(b"\r\n\r\n")
    if not separator:
        head, separator, body = raw.partition(b"\n\n")
    if not separator:
        raise FetchError(f"{source}: malformed HTTP response", source=source, kind="network")
    lines = head.decode("iso-8859-1", "replace").splitlines()
    if not lines:
        raise FetchError(f"{source}: empty HTTP response", source=source, kind="network")
    parts = lines[0].split(" ", 2)
    try:
        status = int(parts[1])
    except (IndexError, ValueError) as exc:
        raise FetchError(f"{source}: malformed HTTP status line", source=source, kind="network") from exc
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    if headers.get("transfer-encoding", "").lower().count("chunked"):
        body = _decode_chunked(body)
    if len(body) > MAX_BODY_BYTES:
        raise FetchError(f"{source}: response exceeds {MAX_BODY_BYTES} bytes",
                         source=source, status=status, kind="too_large")
    return status, headers, body


def _decode_chunked(body: bytes) -> bytes:
    out = bytearray()
    pos = 0
    while pos < len(body):
        end = body.find(b"\r\n", pos)
        if end == -1:
            break
        size_text = body[pos:end].split(b";", 1)[0].strip()
        try:
            size = int(size_text, 16)
        except ValueError:
            break
        if size == 0:
            break
        start = end + 2
        out += body[start:start + size]
        pos = start + size + 2
    return bytes(out)


def _header(headers: Mapping[str, str], name: str) -> str:
    lowered = name.lower()
    for key, value in headers.items():
        if str(key).lower() == lowered:
            return str(value)
    return ""
