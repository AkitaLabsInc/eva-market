"""HTTP transport for the flightradar plugin.

Every request goes through Eva's HostPolicy-checked ``services.http.request``. The
transport adds polite per-host pacing, bounded retries for transient 5xx and network
failures, and error messages that name the provider and status without echoing request
URLs or credentials.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping

from hermes_sdk import HttpError

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = "EvaFlightradar/0.1 (+https://github.com/AkitaLabsInc/eva-market)"
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "application/json",
}

DEFAULT_TIMEOUT = 15.0
MAX_BODY_BYTES = 10 * 1024 * 1024
MAX_ATTEMPTS = 2
BASE_BACKOFF_SECONDS = 0.5
MAX_RETRY_SLEEP_SECONDS = 5.0
RETRY_STATUSES = frozenset({502, 503, 504})


class FetchError(RuntimeError):
    """One upstream request that did not produce usable data."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        status: int | None = None,
        retry_after: float | None = None,
        kind: str = "error",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status = status
        self.retry_after = retry_after
        self.kind = kind  # network | http | auth | rate_limit | refused | parse | redirect


def parse_retry_after(value: Any, *, now: float | None = None) -> float | None:
    """``Retry-After`` as seconds from now (delta-seconds or HTTP date), or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    current = datetime.now(UTC).timestamp() if now is None else float(now)
    return max(0.0, when.timestamp() - current)


def _header(headers: Mapping[str, Any] | None, name: str) -> str | None:
    if not headers:
        return None
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return None if value is None else str(value)
    return None


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class HttpTransport:
    def __init__(
        self,
        services: Any,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        sleep: Callable[[float], Any] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        max_attempts: int = MAX_ATTEMPTS,
        redact: Callable[[str], str] | None = None,
    ) -> None:
        self._services = services
        self._timeout = float(timeout)
        self._sleep = sleep
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._max_attempts = max(1, int(max_attempts))
        self._redact = redact
        self._rate_lock = threading.Lock()
        self._last_request: dict[str, float] = {}

    # -- public methods -------------------------------------------------------

    def request(
        self,
        provider: str,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        content: bytes | None = None,
        min_interval: float = 0.0,
        include_detail: bool = True,
    ) -> tuple[int, dict[str, str], bytes]:
        """Send one request and return ``(status, headers, body)`` for a 2xx answer."""
        attempts = self._max_attempts
        last_error: FetchError | None = None
        for attempt in range(attempts):
            try:
                status, resp_headers, body = self._perform(
                    provider, method, url, headers, content, min_interval
                )
            except FetchError as exc:
                if exc.kind == "network" and attempt < attempts - 1:
                    self._sleep(BASE_BACKOFF_SECONDS * (2 ** attempt))
                    last_error = exc
                    continue
                raise
            if 200 <= status < 300:
                return status, resp_headers, body
            retry_after = parse_retry_after(
                _header(resp_headers, "retry-after"), now=self._wall_clock()
            )
            if retry_after is None:
                retry_after = parse_retry_after(
                    _header(resp_headers, "x-rate-limit-retry-after-seconds"),
                    now=self._wall_clock(),
                )
            error = self._status_error(
                provider,
                status,
                body,
                retry_after=retry_after,
                include_detail=include_detail,
            )
            if status in RETRY_STATUSES and attempt < attempts - 1:
                delay = retry_after if retry_after is not None else BASE_BACKOFF_SECONDS * (2 ** attempt)
                if delay <= MAX_RETRY_SLEEP_SECONDS:
                    self._sleep(max(0.0, delay))
                    last_error = error
                    continue
            raise error
        # Unreachable: the loop either returns or raises.
        raise last_error or FetchError(f"{provider}: request failed", provider=provider)

    def get_json(
        self,
        provider: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        min_interval: float = 0.0,
    ) -> tuple[Any, dict[str, str]]:
        """GET *url*, decode JSON, and return ``(payload, response_headers)``."""
        _, resp_headers, body = self.request(
            provider, "GET", url, headers=headers, min_interval=min_interval
        )
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise FetchError(
                f"{provider}: response was not valid JSON", provider=provider, kind="parse"
            ) from exc
        return payload, resp_headers

    # -- internals ------------------------------------------------------------

    def _throttle(self, provider: str, min_interval: float) -> None:
        if not provider or min_interval <= 0:
            return
        with self._rate_lock:
            now = float(self._monotonic())
            last = self._last_request.get(provider)
            if last is not None:
                wait = last + float(min_interval) - now
                if wait > 0:
                    self._sleep(wait)
                    now = last + float(min_interval)
            self._last_request[provider] = now

    def _perform(
        self,
        provider: str,
        method: str,
        url: str,
        headers: Mapping[str, str] | None,
        content: bytes | None,
        min_interval: float,
    ) -> tuple[int, dict[str, str], bytes]:
        self._throttle(provider, min_interval)
        http = getattr(self._services, "http", None)
        if http is None:
            raise FetchError(
                f"{provider}: HTTP service unavailable", provider=provider, kind="network"
            )
        merged = dict(DEFAULT_HEADERS)
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        try:
            response = http.request(
                method, url, headers=merged, content=content, timeout=self._timeout
            )
        except HttpError as exc:
            reason = getattr(exc, "reason", "failed")
            kind = "refused" if reason == "refused" else "network"
            detail = self._safe_text(str(exc))
            raise FetchError(
                f"{provider}: {detail or 'request failed'}", provider=provider, kind=kind
            ) from exc
        except Exception as exc:  # pragma: no cover - defensive: host transport failure
            raise FetchError(
                f"{provider}: request failed ({type(exc).__name__})",
                provider=provider,
                kind="network",
            ) from exc
        status = int(getattr(response, "status", 0) or 0)
        resp_headers = {
            str(k): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()
        }
        body = bytes(getattr(response, "body", b"") or b"")
        if len(body) > MAX_BODY_BYTES:
            raise FetchError(
                f"{provider}: response exceeds {MAX_BODY_BYTES} bytes",
                provider=provider,
                kind="http",
            )
        return status, resp_headers, body

    def _safe_text(self, text: str) -> str:
        redacted = text
        if self._redact is not None:
            try:
                redacted = self._redact(redacted)
            except Exception:
                pass
        return _clip(redacted, 200)

    def _status_error(
        self,
        provider: str,
        status: int,
        body: bytes,
        *,
        retry_after: float | None = None,
        include_detail: bool = True,
    ) -> FetchError:
        detail = ""
        if include_detail and body:
            text = body.decode("utf-8", "replace")
            if text:
                try:
                    payload = json.loads(text)
                except (ValueError, TypeError):
                    payload = None
                if isinstance(payload, dict):
                    for key in ("message", "error", "msg", "detail"):
                        value = payload.get(key)
                        if isinstance(value, str) and value.strip():
                            detail = _clip(value, 160)
                            break
                if not detail:
                    detail = _clip(text, 160)
            if detail:
                detail = self._safe_text(detail)
        if status in (401, 403):
            kind = "auth"
        elif status == 429:
            kind = "rate_limit"
        else:
            kind = "http"
        suffix = ""
        if status == 429 and retry_after is not None:
            suffix = f"; retry after {int(round(retry_after))}s"
        message = f"{provider}: HTTP {status}{suffix}" + (f": {detail}" if detail else "")
        return FetchError(
            message,
            provider=provider,
            status=status,
            kind=kind,
            retry_after=retry_after,
        )
