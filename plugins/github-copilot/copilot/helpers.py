"""Small self-contained helpers: base-URL host checks, the reasoning-effort ladder and bounded HTTP GET.

Vendored so the plugin depends only on the Eva Python plugin SDK and the standard library.
"""

from __future__ import annotations

import contextlib
import json
import threading
import urllib.request
from typing import Any, Optional, Sequence
from urllib.parse import urlparse

# ─── base URL host checks ───


def _parse_base_url(base_url: str):
    raw = (base_url or "").strip()
    return urlparse(raw if "://" in raw else f"//{raw}") if raw else None


def base_url_hostname(base_url: str) -> str:
    """Lowercased hostname for a base URL (bare ``host[:port][/path]`` accepted), or ``""``."""
    parsed = _parse_base_url(base_url)
    return (parsed.hostname or "").lower().rstrip(".") if parsed else ""


def base_url_host_matches(base_url: str, domain: str) -> bool:
    """True when the base URL's hostname is ``domain`` or a subdomain (never a substring match:
    ``evil.com/githubcopilot.com`` and ``githubcopilot.com.evil`` do not match)."""
    hostname = base_url_hostname(base_url)
    domain = (domain or "").strip().lower().rstrip(".")
    return bool(hostname and domain) and (hostname == domain or hostname.endswith("." + domain))


# ─── reasoning-effort ladder ───

EFFORT_LADDER: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
ASTRA_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
_ASTRA_MODEL_IDS = frozenset({"gpt-6-astra", "gpt-6-astra-900k"})


def is_astra_model(model: Optional[str]) -> bool:
    """``gpt-6-astra`` or its ``-900k`` alias, with or without a ``vendor/`` prefix."""
    return (model or "").strip().lower().rsplit("/", 1)[-1] in _ASTRA_MODEL_IDS


def clamp_effort(effort: Optional[str], supported: Optional[Sequence[str]]) -> Optional[str]:
    """Clamp a requested effort onto *supported*: unchanged when supported, when the set is unknown, or
    when the request is not a ladder level; else the nearest WEAKER supported level (never "none"),
    or the weakest supported one when nothing weaker exists."""
    requested = str(effort or "").strip().lower()
    if not requested or not supported:
        return effort
    supported_norm = [lvl for lvl in (str(s).strip().lower() for s in supported) if lvl in EFFORT_LADDER]
    if not supported_norm or requested in supported_norm or requested not in EFFORT_LADDER:
        return effort
    candidates = [level for level in supported_norm if level != "none"]
    if not candidates:
        return effort
    requested_idx = EFFORT_LADDER.index(requested)
    below = [level for level in candidates if EFFORT_LADDER.index(level) < requested_idx]
    return max(below, key=EFFORT_LADDER.index) if below else min(candidates, key=EFFORT_LADDER.index)


# ─── bounded HTTP GET ───

_MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB cap on any GitHub JSON reply
_DNS_GRACE_SECONDS = 5.0  # urllib's timeout does not bound getaddrinfo


def _origin(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        port = 0
    return scheme, (parsed.hostname or "").lower(), port


class _NoCredentialHopRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never carry the ``Authorization`` header to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _origin(newurl) != _origin(req.full_url):
            for name in [h for h in new.headers if h.lower() == "authorization"]:
                del new.headers[name]
        return new


def open_url(req: urllib.request.Request, *, timeout: float):
    """Open a credentialed request without forwarding its bearer token across origins."""
    return urllib.request.build_opener(_NoCredentialHopRedirect).open(req, timeout=timeout)


def urlopen_bounded(req: urllib.request.Request, timeout: float):
    """``open_url`` on a daemon thread, abandoned after *timeout* + grace.

    A DNS/getaddrinfo hang ignores the socket timeout; abandoning the worker keeps the caller
    from blocking on it. Raises the worker's exception or ``TimeoutError``.
    """
    box: dict[str, Any] = {}
    abandoned = threading.Event()

    def _worker() -> None:
        try:
            resp = open_url(req, timeout=timeout)
        except BaseException as exc:  # re-raised on the caller's thread
            box["exc"] = exc
            return
        if abandoned.is_set():  # caller already timed out — release the socket
            with contextlib.suppress(Exception):
                resp.close()
            return
        box["resp"] = resp

    worker = threading.Thread(target=_worker, name="copilot-http", daemon=True)
    worker.start()
    worker.join(timeout + _DNS_GRACE_SECONDS)
    if worker.is_alive():
        abandoned.set()
        raise TimeoutError("Copilot request exceeded hard cap of "
                           f"{timeout + _DNS_GRACE_SECONDS:.0f}s (DNS/getaddrinfo hang?)")
    if "exc" in box:
        raise box["exc"]
    if "resp" not in box:
        raise TimeoutError("Copilot request worker died without result")
    return box["resp"]


def _read_bounded(resp, max_bytes: int) -> bytes:
    """Read at most *max_bytes*; fail loudly when the reply is larger."""
    raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"GitHub response exceeds {max_bytes} bytes")
    return raw


def get_json(
    url: str, *, timeout: float, headers: Optional[dict[str, str]] = None,
    max_bytes: int = _MAX_RESPONSE_BYTES,
) -> Any:
    """GET ``url`` and parse the JSON body. Raises on any failure."""
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urlopen_bounded(req, timeout) as resp:
        return json.loads(_read_bounded(resp, max_bytes).decode())
