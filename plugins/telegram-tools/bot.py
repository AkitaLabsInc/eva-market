"""Telegram Bot API client over ``services.http`` (token never logged or echoed)."""

from __future__ import annotations

import json
import os
import time
from typing import Any

ENV_TOKEN = "EVA_TELEGRAM_BOT_TOKEN"
API_BASE = "https://api.telegram.org"
MAX_MESSAGE = 4096


class TelegramError(Exception):
    """A Telegram Bot API failure with a stable reason."""

    def __init__(self, message: str, *, reason: str = "failed", code: int | None = None,
                 retry_after: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.code = code
        self.retry_after = retry_after


def resolve_token(services: Any) -> str:
    token = ""
    try:
        token = str(services.secrets.get(ENV_TOKEN) or "").strip()
    except Exception:
        token = ""
    if not token:
        token = os.environ.get(ENV_TOKEN, "").strip()
    if not token:
        raise TelegramError(
            "Telegram bot token missing: set EVA_TELEGRAM_BOT_TOKEN (a @BotFather token).",
            reason="not_configured",
        )
    return token


class TelegramClient:
    def __init__(self, services: Any, *, timeout: float = 30.0) -> None:
        self.services = services
        self.timeout = timeout
        self._token = resolve_token(services)

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{API_BASE}/bot{self._token}/{method}"
        try:
            response = self.services.http.request(
                "POST", url, json=params or {},
                headers={"Content-Type": "application/json"}, timeout=self.timeout,
            )
        except Exception as exc:  # noqa: BLE001 - transport failure
            raise TelegramError(f"Telegram request failed: {type(exc).__name__}", reason="network") from exc
        try:
            payload = json.loads(response.text)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("ok") is True:
            return payload.get("result")
        description = payload.get("description") if isinstance(payload, dict) else ""
        code = payload.get("error_code") if isinstance(payload, dict) else response.status
        if code == 429:
            retry = (payload.get("parameters") or {}).get("retry_after") if isinstance(payload, dict) else None
            raise TelegramError(
                f"Telegram rate-limited: {description or 'Too Many Requests'} (retry after {retry}s)".rstrip(),
                reason="rate_limited", code=429, retry_after=retry,
            )
        reason = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found"}.get(code, "api_error")
        raise TelegramError(f"Telegram API error {code}: {description or 'request failed'}", reason=reason, code=code)


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """Split text into chunks that fit Telegram's message limit (on newline/space boundaries)."""
    text = str(text or "")
    if len(text) <= limit:
        return [text] if text else []
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks
