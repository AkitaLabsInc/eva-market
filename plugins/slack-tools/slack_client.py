"""Slack Web API transport for the slack-tools plugin.

Every request goes through ``services.http.request`` (the SDK host applies the profile's
network policy) to ``https://slack.com/api/<method>`` with the token in the
``Authorization: Bearer`` header — tokens never appear in URLs, results or errors.

Slack answers almost always with HTTP 200 and an ``ok`` / ``error`` envelope; HTTP 429 (or
an ``ok:false`` ``ratelimited`` error) carries a ``Retry-After`` header. This module maps
those envelopes to :class:`SlackError` with a stable ``reason`` and retries once after the
advertised wait when it is within the configured limit; otherwise it reports the rate
limit honestly with the retry-after seconds.
"""

from __future__ import annotations

import json
import time
from typing import Any, Mapping
from urllib.parse import urlencode

from hermes_sdk import HttpError

SLACK_API_BASE = "https://slack.com/api/"
USER_AGENT = "EvaSlackTools/0.1.0"
MAX_BODY_BYTES = 10 * 1024 * 1024
DEFAULT_RETRY_AFTER = 1.0
MAX_RATE_LIMIT_RETRIES = 1

_SCOPE_HINTS = {
    "conversations.list": "channels:read (and groups:read to list private channels)",
    "conversations.history": "channels:history (and groups:history for private channels)",
    "conversations.replies": "channels:history (and groups:history for private channels)",
    "users.list": "users:read (and users:read.email to see email addresses)",
    "search.messages": "search:read on a user token (EVA_SLACK_USER_TOKEN)",
    "chat.postMessage": "chat:write",
}

_AUTH_ERRORS = frozenset(
    {"not_authed", "invalid_auth", "token_revoked", "token_expired", "account_inactive"}
)
_ARG_ERRORS = frozenset(
    {
        "no_text",
        "msg_too_long",
        "invalid_arguments",
        "invalid_arg_name",
        "invalid_cursor",
        "invalid_limit",
        "invalid_ts_oldest",
        "invalid_ts_latest",
        "missing_argument",
        "no_query",
    }
)
_TRANSIENT_ERRORS = frozenset(
    {
        "service_unavailable",
        "internal_error",
        "fatal_error",
        "request_timeout",
        "accesslimited",
    }
)


def clean_text(text: object) -> str:
    """Collapse whitespace and trim for single-line error messages."""
    return " ".join(str(text or "").split())


def scrub_tokens(text: object, tokens: tuple[str, ...]) -> str:
    """Replace any literal token value in *text* with ``[REDACTED]``."""
    out = str(text)
    for token in tokens:
        if token:
            out = out.replace(token, "[REDACTED]")
    return out


class SlackError(Exception):
    """An expected Slack failure with a stable ``reason`` for tools and CLI.

    ``reason`` is one of: ``not_configured``, ``missing_user_token``, ``missing_scope``,
    ``invalid_auth``, ``not_in_channel``, ``channel_not_found``, ``thread_not_found``,
    ``user_not_found``, ``is_archived``, ``rate_limited``, ``invalid_arguments``,
    ``blocked``, ``unavailable``, ``parse``, ``write_denied``, ``write_failed``,
    ``api_error``.
    """

    def __init__(
        self,
        message: str,
        reason: str = "api_error",
        *,
        slack_error: str | None = None,
        method: str | None = None,
        retry_after: float | int | None = None,
        needed: str | None = None,
        provided: str | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.slack_error = slack_error
        self.method = method
        self.retry_after = retry_after
        self.needed = needed
        self.provided = provided
        self.status = status

    def details(self) -> dict[str, Any]:
        """Scalar details suitable for ``ToolError.details`` (always includes reason)."""
        out: dict[str, Any] = {"reason": self.reason}
        if self.slack_error:
            out["slack_error"] = self.slack_error
        if self.method:
            out["method"] = self.method
        if self.retry_after is not None:
            out["retry_after"] = self.retry_after
        if self.needed:
            out["needed"] = self.needed
        if self.provided:
            out["provided"] = self.provided
        if self.status is not None:
            out["status"] = int(self.status)
        return out


def _stringify_param(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _retry_after(headers: Mapping[str, str]) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return value


def _try_json(body: bytes) -> object | None:
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        return None


def _format_seconds(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 1)


class SlackClient:
    """Call Slack Web API methods for one profile's services."""

    def __init__(
        self,
        services: Any,
        *,
        timeout: float = 20.0,
        sleep=time.sleep,
        rate_limit_max_wait: float = 15.0,
        user_agent: str = USER_AGENT,
    ) -> None:
        self.services = services
        self.timeout = float(timeout)
        self.sleep = sleep
        self.rate_limit_max_wait = max(0.0, float(rate_limit_max_wait))
        self.user_agent = user_agent

    # -- public API ---------------------------------------------------------------

    def get(self, method: str, params: Mapping[str, object] | None, *, token: str) -> dict:
        """GET ``https://slack.com/api/<method>`` with query params and a Bearer token."""
        return self.call(method, params, token=token)

    def post_json(self, method: str, payload: Mapping[str, object], *, token: str) -> dict:
        """POST a JSON body to ``https://slack.com/api/<method>`` with a Bearer token."""
        return self.call(method, payload=payload, token=token)

    def call(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        token: str,
        payload: Mapping[str, object] | None = None,
    ) -> dict:
        """Send one Web API call; return the ``ok:true`` payload or raise SlackError."""
        http_method = "POST" if payload is not None else "GET"
        attempts = 0
        while True:
            status, headers, body = self._send(method, http_method, params, payload, token)
            retry_after = _retry_after(headers)
            if status == 429:
                attempts = self._rate_limited(method, retry_after, attempts)
                continue
            if 300 <= status < 400:
                raise SlackError(
                    f"Slack {method}: unexpected redirect (HTTP {status}); the API endpoint may have moved.",
                    "unavailable",
                    method=method,
                    status=status,
                )
            if not 200 <= status < 300:
                parsed = _try_json(body)
                if isinstance(parsed, dict) and parsed.get("ok") is False and parsed.get("error"):
                    code = str(parsed.get("error"))
                    if code == "ratelimited":
                        attempts = self._rate_limited(
                            method,
                            retry_after if retry_after is not None else DEFAULT_RETRY_AFTER,
                            attempts,
                        )
                        continue
                    raise self._api_error(method, code, parsed, status)
                snippet = clean_text(body.decode("utf-8", "replace"))[:180]
                raise SlackError(
                    f"Slack {method}: HTTP {status}" + (f": {snippet}" if snippet else ""),
                    "unavailable",
                    method=method,
                    status=status,
                )
            parsed = _try_json(body)
            if parsed is None:
                raise SlackError(
                    f"Slack {method}: response was not valid JSON (HTTP {status}).",
                    "parse",
                    method=method,
                    status=status,
                )
            if not isinstance(parsed, dict):
                raise SlackError(
                    f"Slack {method}: unexpected response shape (expected a JSON object).",
                    "parse",
                    method=method,
                    status=status,
                )
            if parsed.get("ok") is not True:
                code = str(parsed.get("error") or "unknown_error")
                if code == "ratelimited":
                    attempts = self._rate_limited(method, retry_after, attempts)
                    continue
                raise self._api_error(method, code, parsed, status)
            return parsed

    # -- internals ----------------------------------------------------------------

    def _send(
        self,
        method: str,
        http_method: str,
        params: Mapping[str, object] | None,
        payload: Mapping[str, object] | None,
        token: str,
    ) -> tuple[int, dict[str, str], bytes]:
        http = getattr(self.services, "http", None) if self.services is not None else None
        if http is None:
            raise SlackError(
                "network access is unavailable: this host did not provide services.http",
                "blocked",
                method=method,
            )
        query = ""
        if http_method == "GET" and params:
            clean = {
                str(key): _stringify_param(value)
                for key, value in params.items()
                if value is not None
            }
            if clean:
                query = "?" + urlencode(clean)
        url = f"{SLACK_API_BASE}{method}{query}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        kwargs: dict[str, Any] = {"headers": headers, "timeout": self.timeout}
        if http_method == "POST":
            headers["Content-Type"] = "application/json; charset=utf-8"
            kwargs["json"] = dict(payload or {})
        try:
            response = http.request(http_method, url, **kwargs)
        except HttpError as exc:
            reason = getattr(exc, "reason", "failed")
            detail = clean_text(str(exc)) or "request failed"
            raise SlackError(
                f"Slack {method}: {detail}",
                "blocked" if reason == "refused" else "unavailable",
                method=method,
            ) from exc
        except Exception as exc:  # noqa: BLE001 - host transport boundary
            raise SlackError(
                f"Slack {method}: request failed ({type(exc).__name__}).",
                "unavailable",
                method=method,
            ) from exc
        status = int(getattr(response, "status", 0) or 0)
        raw_headers = dict(getattr(response, "headers", {}) or {})
        headers_out = {str(key).lower(): str(value) for key, value in raw_headers.items()}
        body = bytes(getattr(response, "body", b"") or b"")
        if len(body) > MAX_BODY_BYTES:
            raise SlackError(
                f"Slack {method}: response exceeds the {MAX_BODY_BYTES // (1024 * 1024)} MiB limit.",
                "unavailable",
                method=method,
                status=status,
            )
        return status, headers_out, body

    def _rate_limited(self, method: str, retry_after: float | None, attempts: int) -> int:
        wait = DEFAULT_RETRY_AFTER if retry_after is None else max(0.0, float(retry_after))
        if attempts < MAX_RATE_LIMIT_RETRIES and wait <= self.rate_limit_max_wait:
            self.sleep(wait)
            return attempts + 1
        seconds = _format_seconds(wait)
        if wait > self.rate_limit_max_wait:
            why = (
                f"Slack asked to wait {seconds} second(s), above the configured "
                f"rate_limit_max_wait_seconds ({_format_seconds(self.rate_limit_max_wait)})."
            )
        else:
            why = f"Still rate limited after waiting {seconds} second(s)."
        raise SlackError(
            f"Slack rate limit reached for {method}; retry after {seconds} second(s). {why}",
            "rate_limited",
            method=method,
            retry_after=seconds,
        )

    def _api_error(
        self, method: str, code: str, payload: Mapping[str, Any], status: int
    ) -> SlackError:
        needed = payload.get("needed")
        provided = payload.get("provided")
        needed = str(needed) if needed else None
        provided = str(provided) if provided else None
        if code == "missing_scope":
            hint = _SCOPE_HINTS.get(method, "the scope this method requires")
            extra = ""
            bits = []
            if needed:
                bits.append(f"needed {needed}")
            if provided:
                bits.append(f"provided {provided}")
            if bits:
                extra = f" ({'; '.join(bits)})"
            return SlackError(
                f"Slack {method} is missing a required scope{extra}. "
                f"Grant {hint} to the Slack app and reinstall it.",
                "missing_scope",
                slack_error=code,
                method=method,
                needed=needed,
                provided=provided,
                status=status,
            )
        if code == "not_in_channel":
            return SlackError(
                f"The Slack bot is not a member of that channel ({method}). "
                "Invite the app to the channel (/invite @YourApp) and try again.",
                "not_in_channel",
                slack_error=code,
                method=method,
                status=status,
            )
        if code in _AUTH_ERRORS:
            token_var = "EVA_SLACK_USER_TOKEN" if method == "search.messages" else "EVA_SLACK_BOT_TOKEN"
            return SlackError(
                f"Slack rejected the token ({code}) calling {method}. Check {token_var} in the "
                "profile's .env (Eva secrets) and that the Slack app is still installed.",
                "invalid_auth",
                slack_error=code,
                method=method,
                status=status,
            )
        if code == "channel_not_found":
            return SlackError(
                "Slack could not find that channel. Check the channel name or id with slack_channels.",
                "channel_not_found",
                slack_error=code,
                method=method,
                status=status,
            )
        if code == "thread_not_found":
            return SlackError(
                "Slack could not find that thread. Check the thread's ts and channel.",
                "thread_not_found",
                slack_error=code,
                method=method,
                status=status,
            )
        if code == "user_not_found":
            return SlackError(
                "Slack could not find that user.",
                "user_not_found",
                slack_error=code,
                method=method,
                status=status,
            )
        if code == "is_archived":
            return SlackError(
                "That Slack channel is archived; Slack does not allow this action on it.",
                "is_archived",
                slack_error=code,
                method=method,
                status=status,
            )
        if code in _ARG_ERRORS:
            return SlackError(
                f"Slack rejected the request arguments ({code}).",
                "invalid_arguments",
                slack_error=code,
                method=method,
                status=status,
            )
        if code in _TRANSIENT_ERRORS:
            return SlackError(
                f"Slack is temporarily unavailable ({code}) calling {method}; try again shortly.",
                "unavailable",
                slack_error=code,
                method=method,
                status=status,
            )
        return SlackError(
            f"Slack API {method} returned error '{code}'.",
            "api_error",
            slack_error=code,
            method=method,
            status=status,
        )
