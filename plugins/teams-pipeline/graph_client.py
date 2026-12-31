"""Reusable Microsoft Graph REST client helpers over ``services.http``.

Every request goes through the plugin's ``HttpService`` (``services.http.request``), so the
profile's network policy applies and Eva never hands the plugin a raw socket. The bearer token
comes from the plugin's own app-only token provider; the host redacts a credential it attached
itself, not one the plugin adds here.

``services.http.request`` returns the whole body (capped by Eva at 10 MiB) and never follows a
redirect, so this client follows redirects itself, re-checking every hop and dropping the
Authorization header once a download leaves the Graph origin.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import quote, urlencode, urljoin, urlsplit

from hermes_sdk import HttpError

from .graph_auth import MicrosoftGraphTokenProvider, format_graph_error


DEFAULT_GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_DOWNLOAD_REDIRECTS = 5
_QUERY_SAFE = "$'(),/:"  # keep OData syntax readable; spaces still become %20

Headers = dict[str, str] | None
Params = Mapping[str, Any] | None


def _header(headers: Mapping[str, Any] | None, name: str) -> str | None:
    """Case-insensitive header lookup; None when absent."""
    if not headers:
        return None
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return None if value is None else str(value)
    return None


def parse_retry_after_seconds(headers: Mapping[str, Any] | None) -> float | None:
    """``Retry-After`` as seconds (delta-seconds or an HTTP date), or None."""
    raw = _header(headers, "retry-after")
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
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
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _origin(url: str) -> tuple[str, str, int] | None:
    """Normalized ``(scheme, host, port)`` for an HTTP(S) URL without userinfo, or ``None``."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host or parts.username is not None or parts.password is not None:
        return None
    return scheme, host, (443 if scheme == "https" else 80) if port is None else port


@dataclass
class _Reply:
    """One answer of ``services.http`` with the URL it actually came from."""

    method: str
    url: str
    status: int
    headers: Mapping[str, str]
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def content_type(self) -> str | None:
        return _header(self.headers, "content-type")


class MicrosoftGraphClientError(RuntimeError):
    """Base class for Graph client failures."""


class MicrosoftGraphAPIError(MicrosoftGraphClientError):
    """Raised when a Graph API request fails."""

    def __init__(self, status_code: int, method: str, url: str, message: str, *,
                 retry_after_seconds: float | None = None, payload: Any = None) -> None:
        self.status_code, self.method, self.url = status_code, method, url
        self.retry_after_seconds, self.payload = retry_after_seconds, payload
        super().__init__(f"Microsoft Graph API error {status_code} for {method} {url}: {message}")


class MicrosoftGraphClient:
    """Minimal async Graph client. Retry policy (JSON requests and downloads alike):
    transport/policy errors back off exponentially; 401 clears the token cache and refetches;
    429/5xx honor ``Retry-After``."""

    def __init__(self, token_provider: MicrosoftGraphTokenProvider, *, http: Any,
                 base_url: str = DEFAULT_GRAPH_BASE_URL, timeout: float = 60.0, max_retries: int = 3,
                 sleep: Callable[[float], Awaitable[None]] | None = None,
                 user_agent: str = "Eva-TeamsPipeline/graph-client") -> None:
        self.token_provider, self.http, self.base_url, self.timeout = token_provider, http, base_url.rstrip("/"), timeout
        self.max_retries, self.user_agent = max(0, int(max_retries)), user_agent
        self._sleep = sleep or asyncio.sleep

    async def get_json(self, path: str, *, params: Params = None, headers: Headers = None) -> Any:
        return self._decode_json(await self._request("GET", path, params=params, headers=headers))

    async def post_json(self, path: str, *, json_body: Any | None = None, headers: Headers = None) -> Any:
        return self._decode_json(await self._request("POST", path, json_body=json_body, headers=headers))

    async def patch_json(self, path: str, *, json_body: Any | None = None, headers: Headers = None) -> Any:
        """Decoded body, or ``{}`` for a 204 / bodiless response."""
        response = await self._request("PATCH", path, json_body=json_body, headers=headers)
        return self._decode_json(response) if response.status != 204 and response.body else {}

    async def delete(self, path: str, *, headers: Headers = None) -> dict[str, Any]:
        """Decoded body, or ``{"deleted": True, "status_code"}`` for a 204 / bodiless response."""
        response = await self._request("DELETE", path, headers=headers)
        if response.status != 204 and response.body:
            return self._decode_json(response)
        return {"deleted": True, "status_code": response.status}

    async def collect_paginated(self, path: str, *, params: Params = None, headers: Headers = None) -> list[Any]:
        """Follow ``@odata.nextLink`` and concatenate every page's ``value`` list."""
        items: list[Any] = []
        # Query params go on the first request only; @odata.nextLink already embeds them.
        next_url, next_params = self._resolve_url(path, params), None
        while next_url:
            payload = self._decode_json(await self._request("GET", next_url, params=next_params, headers=headers))
            if not isinstance(payload, dict):
                raise MicrosoftGraphClientError(
                    f"Expected paginated Graph response dict, got {type(payload).__name__}.")
            if isinstance(payload.get("value"), list):
                items.extend(payload["value"])
            next_url = payload.get("@odata.nextLink")
            next_params = None
        return items

    async def download_to_file(self, path: str, destination: str | Path, *, headers: Headers = None,
                               chunk_size: int = 65536) -> dict[str, Any]:
        """Fetch a Graph resource to disk; written to ``.part`` and renamed into place only on success.

        ``chunk_size`` is kept for call-site compatibility: ``services.http.request`` delivers the
        whole body (Eva caps a plain response at 10 MiB), so it does not change how bytes arrive.
        """
        del chunk_size
        url, target = self._resolve_url(path), Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_target = target.with_suffix(target.suffix + ".part")

        async def perform(request_headers: dict[str, str]) -> tuple[_Reply, str | None]:
            current_url, hop_headers = url, dict(request_headers)
            try:
                for hop in range(MAX_DOWNLOAD_REDIRECTS + 1):
                    reply = await self._send("GET", current_url, headers=hop_headers)
                    if reply.status in _REDIRECT_STATUSES:
                        location = str(_header(reply.headers, "location") or "").strip()
                        if not location:
                            return reply, None
                        if hop >= MAX_DOWNLOAD_REDIRECTS:
                            break
                        next_url = self._validate_redirect_url(current_url, location, url)
                        if not self._is_graph_origin(next_url):
                            hop_headers = {k: v for k, v in hop_headers.items() if k.lower() != "authorization"}
                        current_url = next_url
                        continue
                    if not (200 <= reply.status < 300):
                        return reply, None
                    tmp_target.write_bytes(reply.body)
                    return reply, reply.content_type
            except Exception:
                tmp_target.unlink(missing_ok=True)
                raise
            raise MicrosoftGraphClientError(
                f"Microsoft Graph download exceeded {MAX_DOWNLOAD_REDIRECTS} redirects for GET {url}.")

        content_type = await self._with_retries("GET", url, "*/*", None, headers, perform, "download")
        os.replace(tmp_target, target)
        return {"path": str(target), "size_bytes": target.stat().st_size, "content_type": content_type}

    async def _request(self, method: str, path_or_url: str, *, params: Params = None,
                       json_body: Any | None = None, headers: Headers = None) -> _Reply:
        url = self._resolve_url(path_or_url, params)

        async def perform(request_headers: dict[str, str]) -> tuple[_Reply, _Reply]:
            reply = await self._send(method, url, headers=request_headers, json_body=json_body)
            return reply, reply

        return await self._with_retries(method, url, "application/json", json_body, headers, perform, "request")

    async def _send(self, method: str, url: str, *, headers: dict[str, str],
                    json_body: Any | None = None) -> _Reply:
        """One request through ``services.http`` (off the event loop, with the caller's context)."""
        try:
            response = await asyncio.to_thread(
                self.http.request, method, url, headers=headers, json=json_body, timeout=self.timeout)
        except HttpError:
            raise
        return _Reply(method, url, response.status, dict(response.headers), response.body)

    async def _with_retries(
        self, method: str, url: str, accept: str, json_body: Any | None, headers: Headers,
        perform: Callable[[dict[str, str]], Awaitable[tuple[_Reply, Any]]], kind: str,
    ) -> Any:
        """Run ``perform`` (-> ``(reply, result)``) under the retry policy. ``kind``
        only labels transport-failure messages. Raises ``MicrosoftGraphAPIError`` once
        retries are exhausted or the status is not retryable; only same-origin 401 forces a token refresh."""
        last_error: Exception | None = None
        same_origin = self._is_graph_origin(url)
        for attempt in range(self.max_retries + 1):
            auth_headers: dict[str, str] = {}
            if same_origin:
                token = await self.token_provider.get_access_token(
                    force_refresh=isinstance(last_error, MicrosoftGraphAPIError) and last_error.status_code == 401)
                auth_headers["Authorization"] = f"Bearer {token}"
            request_headers = {**auth_headers, "Accept": accept, "User-Agent": self.user_agent,
                               **({"Content-Type": "application/json"} if json_body is not None else {}),
                               **(headers or {})}
            exhausted = attempt >= self.max_retries
            reply: _Reply | None = None
            try:
                reply, result = await perform(request_headers)
            except HttpError as exc:
                last_error, reply = exc, None
                if exhausted:
                    raise MicrosoftGraphClientError(
                        f"Microsoft Graph {kind} failed for {method} {url}: {exc}") from exc
            else:
                if 200 <= reply.status < 300:
                    return result
                last_error = self._build_api_error(method, url, reply)
                status = reply.status
                response_is_graph = self._is_graph_origin(reply.url)
                if exhausted or not ((status == 401 and response_is_graph) or status == 429 or 500 <= status < 600):
                    raise last_error
                if status == 401:
                    self.token_provider.clear_cache()
            await self._sleep(self._retry_delay(reply, attempt))
        raise MicrosoftGraphClientError(f"Microsoft Graph {kind} exhausted retries for {method} {url}.")

    def _is_graph_origin(self, url: str) -> bool:
        base_origin, target_origin = _origin(self.base_url), _origin(url)
        return base_origin is not None and target_origin == base_origin

    def _validate_redirect_url(self, current_url: str, location: str, original_url: str) -> str:
        next_url = urljoin(current_url, location)
        origin = _origin(next_url)
        allowed_schemes = {"https", "http"} if urlsplit(self.base_url).scheme.lower() == "http" else {"https"}
        if origin is None or origin[0] not in allowed_schemes:
            raise MicrosoftGraphClientError(f"Refusing disallowed redirect target for GET {original_url}.")
        return next_url

    def _resolve_url(self, path_or_url: str, params: Params = None) -> str:
        if path_or_url.startswith(("http://", "https://")):
            url = path_or_url
        else:
            url = f"{self.base_url}{path_or_url if path_or_url.startswith('/') else '/' + path_or_url}"
        if params:
            query = urlencode({key: value for key, value in params.items() if value is not None},
                              doseq=True, safe=_QUERY_SAFE, quote_via=quote)
            if query:
                url = f"{url}{'&' if '?' in url else '?'}{query}"
        return url

    @staticmethod
    def _decode_json(reply: _Reply) -> Any:
        try:
            return reply.json()
        except ValueError as exc:
            raise MicrosoftGraphClientError(
                f"Microsoft Graph response was not valid JSON for {reply.method} {reply.url}") from exc

    @staticmethod
    def _retry_delay(reply: _Reply | None, attempt: int) -> float:
        retry_after = parse_retry_after_seconds(reply.headers) if reply is not None else None
        return min(8.0, 0.5 * (2 ** attempt)) if retry_after is None else retry_after

    @staticmethod
    def _build_api_error(method: str, url: str, reply: _Reply) -> MicrosoftGraphAPIError:
        try:
            payload: Any = reply.json()
        except ValueError:
            payload = None
        detail = format_graph_error(payload.get("error")) if isinstance(payload, dict) else None
        return MicrosoftGraphAPIError(
            reply.status, method, url, reply.text.strip() or "unknown error" if detail is None else detail,
            retry_after_seconds=parse_retry_after_seconds(reply.headers), payload=payload)
