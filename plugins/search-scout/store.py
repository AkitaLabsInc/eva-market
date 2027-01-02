"""Federated web and news search sources for the search-scout plugin.

Providers:
- Tavily: ``POST https://api.tavily.com/search`` with ``Authorization: Bearer <key>``
  (current docs; the legacy ``api_key`` body field is not sent).
- Brave Search: ``GET https://api.search.brave.com/res/v1/web/search`` and
  ``/res/v1/news/search`` with the ``X-Subscription-Token`` header.
- Perplexity: ``POST https://api.perplexity.ai/chat/completions`` with
  ``Authorization: Bearer <key>``; the model comes from ``perplexity_model``
  (default ``sonar``). Sources are read from ``search_results`` / ``citations``.

Tests inject a ``fetcher(method, url, headers, body)`` returning decoded JSON so
nothing touches the network. Keys are read from plugin settings or profile secrets
(``TAVILY_API_KEY`` / ``BRAVE_API_KEY`` / ``PERPLEXITY_API_KEY``), are never echoed,
and are redacted from error messages. Request URLs never carry credentials.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

USER_AGENT = "EvaSearchScout/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
TAVILY_URL = "https://api.tavily.com/search"
BRAVE_WEB_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_NEWS_URL = "https://api.search.brave.com/res/v1/news/search"
PERPLEXITY_URL = "https://api.perplexity.ai/chat/completions"

MAX_BODY_BYTES = 4 * 1024 * 1024
ERROR_DETAIL_LIMIT = 180
SUMMARY_LIMIT = 600
SNIPPET_LIMIT = 600
TITLE_LIMIT = 300
MAX_LIMIT = 20
NEWS_DEFAULT_DAYS = 7
NEWS_MAX_DAYS = 365
RRF_K = 60
CHECKED_ON = "2027-01-02"

ALLOWED_PROVIDERS = ("tavily", "brave", "perplexity")
PROVIDER_LABELS = {
    "tavily": "Tavily",
    "brave": "Brave Search",
    "perplexity": "Perplexity",
}
PROVIDER_SECRETS = {
    "tavily": ("tavily_api_key", "TAVILY_API_KEY"),
    "brave": ("brave_api_key", "BRAVE_API_KEY"),
    "perplexity": ("perplexity_api_key", "PERPLEXITY_API_KEY"),
}

DEFAULTS: dict[str, Any] = {
    "tavily_api_key": "",
    "brave_api_key": "",
    "perplexity_api_key": "",
    "perplexity_model": "sonar",
    "request_timeout_seconds": 20,
}

FRESHNESS_ALIASES = {
    "day": "day",
    "d": "day",
    "pd": "day",
    "24h": "day",
    "1d": "day",
    "week": "week",
    "w": "week",
    "pw": "week",
    "7d": "week",
    "month": "month",
    "m": "month",
    "pm": "month",
    "31d": "month",
    "year": "year",
    "y": "year",
    "py": "year",
    "365d": "year",
}

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")

Fetcher = Callable[[str, str, dict[str, str], bytes | None], Any]


class SearchError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# -- small helpers ---------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _clip(value: Any, limit: int) -> str:
    text = _clean(value) or ""
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _num(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _redact(text: Any, *keys: str) -> str:
    """Remove credential values from text destined for an error message."""
    out = str(text or "")
    for key in keys:
        if key:
            out = out.replace(key, "[REDACTED]")
    return out


def _short(text: Any, limit: int = ERROR_DETAIL_LIMIT) -> str:
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        return value[: limit - 1].rstrip() + "…"
    return value


def error_detail(raw: Any, *keys: str) -> str:
    """Short, key-redacted detail from an upstream JSON error body."""
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = json.loads(bytes(raw).decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return ""
    if not isinstance(raw, dict):
        return ""
    parts: list[str] = []
    err = raw.get("error")
    if isinstance(err, dict):
        err_type = _clean(err.get("type"))
        err_code = _clean(err.get("code"))
        code = err_type or (err_code if err_code and not err_code.isdigit() else None)
        message = _clean(err.get("message")) or _clean(err.get("detail")) or _clean(err.get("title"))
        parts = [part for part in (code, message) if part]
    elif isinstance(err, str):
        parts = [_clean(err) or ""]
    elif "detail" in raw:
        detail = raw.get("detail")
        if isinstance(detail, dict):
            parts = [
                part
                for part in (
                    _clean(detail.get("error")),
                    _clean(detail.get("message")),
                )
                if part
            ]
        elif isinstance(detail, list):
            for item in detail[:3]:
                if isinstance(item, dict):
                    loc_raw = item.get("loc")
                    loc = (
                        ".".join(str(part) for part in loc_raw)
                        if isinstance(loc_raw, list) and loc_raw
                        else ""
                    )
                    msg = _clean(item.get("msg")) or _clean(item.get("error"))
                    if msg:
                        parts.append(f"{loc}: {msg}" if loc else msg)
                else:
                    cleaned = _clean(item)
                    if cleaned:
                        parts.append(cleaned)
            if not parts:
                cleaned = _clean(detail)
                if cleaned:
                    parts = [cleaned]
        else:
            cleaned = _clean(detail)
            if cleaned:
                parts = [cleaned]
    else:
        for field in ("message", "title", "reason", "detail"):
            cleaned = _clean(raw.get(field))
            if cleaned:
                parts.append(cleaned)
                break
    return _short(_redact(": ".join(part for part in parts if part), *keys))


def _valid_url(url: Any) -> bool:
    if not url:
        return False
    try:
        parts = urllib.parse.urlsplit(str(url))
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def _dedupe_key(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    return urllib.parse.urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path.rstrip("/") or "/",
            parts.query,
            "",
        )
    )


def _clean_query(query: Any, *, max_len: int) -> str:
    if not isinstance(query, str):
        raise SearchError("query must be a string.", reason="invalid_arguments")
    text = " ".join(query.split())
    if not text:
        raise SearchError("query is required.", reason="invalid_arguments")
    if len(text) > max_len:
        raise SearchError(
            f"query must be at most {max_len} characters.", reason="invalid_arguments"
        )
    return text


def _clean_limit(limit: Any) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = 10
    return max(1, min(value, MAX_LIMIT))


def _clean_days(days: Any) -> int | None:
    if days is None:
        return None
    if isinstance(days, bool):
        raise SearchError("days must be an integer between 1 and 365.", reason="invalid_arguments")
    try:
        value = int(days)
    except (TypeError, ValueError):
        raise SearchError(
            "days must be an integer between 1 and 365.", reason="invalid_arguments"
        ) from None
    if value < 1 or value > NEWS_MAX_DAYS:
        raise SearchError("days must be between 1 and 365.", reason="invalid_arguments")
    return value


def _parse_freshness(freshness: Any) -> str | None:
    if freshness is None:
        return None
    if not isinstance(freshness, str):
        raise SearchError(
            "freshness must be one of: day, week, month, year.", reason="invalid_arguments"
        )
    raw = freshness.strip().lower()
    if not raw:
        return None
    mapped = FRESHNESS_ALIASES.get(raw)
    if mapped is None:
        raise SearchError(
            "freshness must be one of: day, week, month, year.", reason="invalid_arguments"
        )
    return mapped


def _utc_date(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%d")


def _last_check() -> dict[str, Any]:
    return {
        "checked_on": CHECKED_ON,
        "method": "provider docs reviewed and unauthenticated endpoint probes sent (no keyed requests)",
        "probes": [
            "Tavily POST https://api.tavily.com/search without a key returned HTTP 401 with detail.error 'Unauthorized: missing or invalid API key.'",
            "Brave GET /res/v1/web/search and /res/v1/news/search without a token returned HTTP 422 VALIDATION (missing x-subscription-token header).",
            "Perplexity POST https://api.perplexity.ai/chat/completions without a key returned HTTP 401 invalid_api_key.",
        ],
        "unverified": [
            "Authenticated 200 response bodies were not exercised without live keys; normalizers follow current provider docs and are tested offline against documented fixtures.",
            "Brave plan entitlements differ by subscription (Web Search vs News Search, extra snippets); HTTP 400 OPTION_NOT_IN_PLAN or 403 API_KEY_NOT_GRANTED is reported per provider.",
            "Perplexity docs now recommend the Agent API (POST /v1/agent) and state Sonar Chat Completions support ended 2026-09-27 while synchronous /chat/completions requests are being reformulated; if perplexity_model is rejected, update it or expect an auth/model error from that provider.",
            "Tavily current docs use Authorization: Bearer and time_range/start_date; the historical api_key body field and days field are not sent.",
        ],
    }


def _merge_results(
    per_provider: list[tuple[str, list[dict[str, Any]]]], limit: int
) -> list[dict[str, Any]]:
    """Dedupe by URL and rank with reciprocal rank fusion across providers."""
    merged: dict[str, dict[str, Any]] = {}
    rrf: dict[str, float] = {}
    first_seen: dict[str, int] = {}
    order = 0
    for provider_name, rows in per_provider:
        for position, row in enumerate(rows, start=1):
            url = row.get("url")
            if not url:
                continue
            key = _dedupe_key(url)
            if key not in merged:
                merged[key] = {
                    "provider": provider_name,
                    "providers": [provider_name],
                    "url": url,
                    "title": row.get("title") or url,
                    "snippet": row.get("snippet") or "",
                }
                score = row.get("score")
                if score is not None:
                    merged[key]["score"] = score
                published = row.get("published")
                if published:
                    merged[key]["published"] = published
                rrf[key] = 0.0
                first_seen[key] = order
                order += 1
            else:
                entry = merged[key]
                if provider_name not in entry["providers"]:
                    entry["providers"].append(provider_name)
                if len(row.get("snippet") or "") > len(entry.get("snippet") or ""):
                    entry["snippet"] = row.get("snippet") or ""
                if not entry.get("published") and row.get("published"):
                    entry["published"] = row["published"]
                score = row.get("score")
                if score is not None:
                    current = entry.get("score")
                    entry["score"] = score if current is None else max(current, score)
            rrf[key] += 1.0 / (RRF_K + position)

    ranked = sorted(merged.items(), key=lambda item: (-rrf[item[0]], first_seen[item[0]]))
    out: list[dict[str, Any]] = []
    for key, entry in ranked[:limit]:
        result = {
            "provider": entry["provider"],
            "providers": list(entry["providers"]),
            "title": entry["title"],
            "url": entry["url"],
            "snippet": entry["snippet"],
        }
        if entry.get("score") is not None:
            result["score"] = entry["score"]
        if entry.get("published"):
            result["published"] = entry["published"]
        out.append(result)
    return out


class SearchScout:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock

    # -- settings and keys -------------------------------------------------

    def _setting(self, key: str) -> Any:
        default = DEFAULTS[key]
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key, default)
        except Exception:  # noqa: BLE001 - settings must never break status
            return default
        return default if value is None else value

    def _timeout(self) -> float:
        raw = _num(self._setting("request_timeout_seconds"))
        value = int(raw) if raw is not None and float(raw).is_integer() else 20
        return float(max(5, min(60, value)))

    def _perplexity_model(self) -> tuple[str, bool]:
        """Return (model, invalid_setting_ignored)."""
        raw = str(self._setting("perplexity_model") or "").strip()
        if not raw:
            return "sonar", False
        if _MODEL_RE.fullmatch(raw):
            return raw, False
        return "sonar", True

    def _secret_for(self, provider: str) -> tuple[str, str | None]:
        setting_key, env_name = PROVIDER_SECRETS[provider]
        value = str(self._setting(setting_key) or "").strip()
        if value:
            return value, "settings"
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            try:
                env_value = secrets.get(env_name)
            except Exception:  # noqa: BLE001 - unavailable scopes simply mean no key
                env_value = None
            if isinstance(env_value, str) and env_value.strip():
                return env_value.strip(), "environment"
        return "", None

    def _require_key(self, provider: str) -> tuple[str, str | None]:
        key, source = self._secret_for(provider)
        if key:
            return key, source
        setting_key, env_name = PROVIDER_SECRETS[provider]
        raise SearchError(
            f"{PROVIDER_LABELS[provider]} API key not configured "
            f"(set {setting_key} or {env_name}).",
            reason="missing_key",
        )

    def _resolve_providers(
        self, requested: Any
    ) -> tuple[list[tuple[str, str]], list[dict[str, str]], list[str]]:
        if isinstance(requested, str):
            tokens = [part.strip().lower() for part in requested.split(",") if part.strip()]
        elif isinstance(requested, (list, tuple)):
            tokens = [str(part).strip().lower() for part in requested if str(part).strip()]
        elif requested is None:
            tokens = []
        else:
            raise SearchError(
                "providers must be a comma-separated string of provider names.",
                reason="invalid_arguments",
            )
        if tokens:
            names = list(dict.fromkeys(tokens))
            unknown = [name for name in names if name not in ALLOWED_PROVIDERS]
            if unknown:
                raise SearchError(
                    f"Unknown provider(s): {', '.join(unknown)}. "
                    "Choose from: tavily, brave, perplexity.",
                    reason="invalid_arguments",
                )
            explicit = True
        else:
            names = list(ALLOWED_PROVIDERS)
            explicit = False

        selected: list[tuple[str, str]] = []
        errors: list[dict[str, str]] = []
        for name in names:
            key, _source = self._secret_for(name)
            if key:
                selected.append((name, key))
            elif explicit:
                setting_key, env_name = PROVIDER_SECRETS[name]
                errors.append(
                    {
                        "provider": name,
                        "reason": "missing_key",
                        "error": (
                            f"{name}: API key not configured "
                            f"(set {setting_key} or {env_name})."
                        ),
                    }
                )
        if not selected:
            if explicit and len(names) == 1:
                provider = names[0]
                setting_key, env_name = PROVIDER_SECRETS[provider]
                raise SearchError(
                    f"{PROVIDER_LABELS[provider]} API key not configured "
                    f"(set {setting_key} or {env_name}).",
                    reason="missing_key",
                )
            raise SearchError(
                "No search provider key configured (set tavily_api_key or "
                "TAVILY_API_KEY, brave_api_key or BRAVE_API_KEY, perplexity_api_key "
                "or PERPLEXITY_API_KEY).",
                reason="missing_key",
            )
        requested_names = names if explicit else [name for name, _ in selected]
        return selected, errors, requested_names

    # -- HTTP --------------------------------------------------------------

    def _redaction_keys(self, current: str) -> tuple[str, ...]:
        """Every configured credential, so no provider key can leak in any error."""
        keys: list[str] = [current] if current else []
        for name in ALLOWED_PROVIDERS:
            value, _ = self._secret_for(name)
            if value and value not in keys:
                keys.append(value)
        return tuple(keys)

    def _check_embedded_error(self, payload: Any, keys: tuple[str, ...], label: str) -> None:
        if not isinstance(payload, dict):
            return
        success_keys = ("results", "choices", "web")
        if payload.get("error") not in (None, "", {}, []) and not any(
            field in payload for field in success_keys
        ):
            detail = error_detail(payload, *keys) or "upstream error"
            raise SearchError(f"{label}: {detail}", reason="http")
        if "detail" in payload and not any(field in payload for field in success_keys):
            detail = error_detail(payload, *keys) or "upstream error"
            raise SearchError(f"{label}: {detail}", reason="http")

    def _request_json(
        self,
        label: str,
        method: str,
        url: str,
        headers: dict[str, str],
        *,
        key: str,
        body: bytes | None = None,
    ) -> Any:
        merged = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        merged.update({str(k): str(v) for k, v in headers.items()})
        keys = self._redaction_keys(key)
        if self._fetcher is not None:
            try:
                raw = self._fetcher(method, url, merged, body)
            except SearchError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                detail = _short(_redact(getattr(exc, "reason", None) or exc, *keys))
                suffix = f": {detail}" if detail else ""
                raise SearchError(
                    f"{label}: request failed ({type(exc).__name__}{suffix})",
                    reason="network",
                ) from None
            if isinstance(raw, (dict, list)):
                payload = raw
            elif isinstance(raw, (bytes, bytearray)):
                try:
                    payload = json.loads(bytes(raw).decode("utf-8", "replace"))
                except (ValueError, TypeError):
                    detail = error_detail(raw, *keys)
                    suffix = f" — {detail}" if detail else ""
                    raise SearchError(
                        f"{label}: response was not valid JSON{suffix}",
                        reason="bad_upstream_response",
                    ) from None
            else:
                raise SearchError(
                    f"{label}: unexpected response type", reason="bad_upstream_response"
                )
            self._check_embedded_error(payload, keys, label)
            return payload

        request = urllib.request.Request(
            url, data=body, headers=merged, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                raw = response.read(MAX_BODY_BYTES + 1)
                if len(raw) > MAX_BODY_BYTES:
                    raise SearchError(
                        f"{label}: response too large", reason="too_large"
                    )
        except SearchError:
            raise
        except urllib.error.HTTPError as exc:
            error_body = b""
            try:
                error_body = exc.read(2048)
            except Exception:  # noqa: BLE001 - error body is best-effort
                error_body = b""
            detail = error_detail(error_body, *keys)
            code = int(exc.code)
            reason = (
                "auth"
                if code in (401, 403)
                else (
                    "not_found"
                    if code == 404
                    else (
                        "rate_limited"
                        if code == 429
                        else (
                            "invalid_arguments"
                            if code in (400, 422)
                            else (
                                "plan_limit"
                                if code in (432, 433)
                                else ("busy" if code == 434 else "http")
                            )
                        )
                    )
                )
            )
            suffix = f" — {detail}" if detail else ""
            raise SearchError(
                f"{label}: HTTP {code}{suffix}", reason=reason
            ) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            detail = _short(
                _redact(getattr(exc, "reason", None) or exc, *keys)
            )
            suffix = f" — {detail}" if detail else ""
            raise SearchError(
                f"{label}: network error ({type(exc).__name__}{suffix})",
                reason="network",
            ) from None
        except (ValueError, TypeError) as exc:
            detail = _short(_redact(exc, *keys))
            suffix = f" — {detail}" if detail else ""
            raise SearchError(
                f"{label}: request error ({type(exc).__name__}{suffix})",
                reason="network",
            ) from None
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            detail = error_detail(raw, *keys)
            suffix = f" — {detail}" if detail else ""
            raise SearchError(
                f"{label}: response was not valid JSON{suffix}",
                reason="bad_upstream_response",
            ) from None
        self._check_embedded_error(payload, keys, label)
        return payload

    # -- providers ---------------------------------------------------------

    def _tavily_search(
        self,
        query: str,
        limit: int,
        *,
        key: str,
        news: bool,
        days: int | None,
        freshness: str | None,
        now: float,
    ) -> tuple[list[dict[str, Any]], str | None]:
        body: dict[str, Any] = {
            "query": query,
            "max_results": limit,
            "topic": "news" if news else "general",
            "search_depth": "basic",
            "include_answer": False,
            "include_raw_content": False,
            "include_published_date": True,
        }
        if news:
            if days is not None:
                start = datetime.fromtimestamp(now, tz=UTC) - timedelta(days=days)
                body["start_date"] = start.strftime("%Y-%m-%d")
        elif freshness:
            body["time_range"] = freshness
        raw_body = json.dumps(body).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        payload = self._request_json(
            "tavily", "POST", TAVILY_URL, headers, key=key, body=raw_body
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise SearchError(
                "tavily: unexpected response format", reason="bad_upstream_response"
            )
        rows: list[dict[str, Any]] = []
        for item in payload["results"]:
            if not isinstance(item, dict):
                continue
            url = _clean(item.get("url"))
            if not _valid_url(url):
                continue
            row: dict[str, Any] = {
                "provider": "tavily",
                "title": _clip(item.get("title") or url, TITLE_LIMIT),
                "url": url,
                "snippet": _clip(item.get("content") or "", SNIPPET_LIMIT),
            }
            score = _num(item.get("score"))
            if score is not None:
                row["score"] = score
            published = _clean(item.get("published_date"))
            if published:
                row["published"] = published
            rows.append(row)
        return rows[:limit], None

    def _brave_freshness(
        self,
        *,
        days: int | None,
        freshness: str | None,
        now: float,
    ) -> str | None:
        if days is not None:
            if days == 1:
                return "pd"
            if days == 7:
                return "pw"
            if days == 31:
                return "pm"
            if days == 365:
                return "py"
            today = datetime.fromtimestamp(now, tz=UTC).date()
            start = today - timedelta(days=days)
            return f"{start.strftime('%Y-%m-%d')}to{today.strftime('%Y-%m-%d')}"
        if freshness:
            return {
                "day": "pd",
                "week": "pw",
                "month": "pm",
                "year": "py",
            }[freshness]
        return None

    def _brave_search(
        self,
        query: str,
        limit: int,
        *,
        key: str,
        news: bool,
        days: int | None,
        freshness: str | None,
        now: float,
    ) -> tuple[list[dict[str, Any]], str | None]:
        params: list[tuple[str, str]] = [
            ("q", query),
            ("count", str(limit)),
            ("extra_snippets", "false"),
        ]
        freshness_value = self._brave_freshness(
            days=days, freshness=freshness, now=now
        )
        if freshness_value:
            params.append(("freshness", freshness_value))
        if not news:
            params.append(("text_decorations", "false"))
        url = f"{BRAVE_NEWS_URL if news else BRAVE_WEB_URL}?{urllib.parse.urlencode(params)}"
        headers = {"X-Subscription-Token": key}
        payload = self._request_json(
            "brave news" if news else "brave", "GET", url, headers, key=key
        )
        if news:
            if not isinstance(payload, dict) or not isinstance(
                payload.get("results"), list
            ):
                raise SearchError(
                    "brave news: unexpected response format",
                    reason="bad_upstream_response",
                )
            raw_rows = payload["results"]
        else:
            web = payload.get("web") if isinstance(payload, dict) else None
            if not isinstance(web, dict) or not isinstance(web.get("results"), list):
                raise SearchError(
                    "brave: unexpected response format", reason="bad_upstream_response"
                )
            raw_rows = web["results"]
        rows: list[dict[str, Any]] = []
        for item in raw_rows:
            if not isinstance(item, dict):
                continue
            item_url = _clean(item.get("url"))
            if not _valid_url(item_url):
                continue
            snippet = _clean(item.get("description"))
            if not snippet:
                extras = item.get("extra_snippets")
                if isinstance(extras, list):
                    for extra in extras:
                        cleaned = _clean(extra)
                        if cleaned:
                            snippet = cleaned
                            break
            row: dict[str, Any] = {
                "provider": "brave",
                "title": _clip(item.get("title") or item_url, TITLE_LIMIT),
                "url": item_url,
                "snippet": _clip(snippet or "", SNIPPET_LIMIT),
            }
            published = _clean(item.get("page_age")) or _clean(item.get("age"))
            if published:
                row["published"] = published
            rows.append(row)
        return rows[:limit], None

    def _perplexity_recency(
        self, *, days: int | None, freshness: str | None
    ) -> str | None:
        if days is not None:
            if days <= 1:
                return "day"
            if days <= 7:
                return "week"
            if days <= 31:
                return "month"
            if days <= 365:
                return "year"
            return None
        return freshness

    def _perplexity_chat(
        self,
        query: str,
        *,
        key: str,
        model: str,
        news: bool = False,
        days: int | None = None,
        freshness: str | None = None,
    ) -> dict[str, Any]:
        messages: list[dict[str, str]] = []
        if news:
            messages.append(
                {
                    "role": "system",
                    "content": "Focus on recent news coverage and cite sources.",
                }
            )
        messages.append({"role": "user", "content": query})
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        recency = self._perplexity_recency(days=days, freshness=freshness)
        if recency:
            body["search_recency_filter"] = recency
        raw_body = json.dumps(body).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        payload = self._request_json(
            "perplexity", "POST", PERPLEXITY_URL, headers, key=key, body=raw_body
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("choices"), list):
            raise SearchError(
                "perplexity: unexpected response format", reason="bad_upstream_response"
            )
        answer = ""
        for choice in payload["choices"]:
            if not isinstance(choice, dict):
                continue
            message = choice.get("message")
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                answer = content.strip()
                break

        search_rows: list[dict[str, Any]] = []
        meta_by_key: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        raw_results = payload.get("search_results")
        if isinstance(raw_results, list):
            for item in raw_results:
                if not isinstance(item, dict):
                    continue
                item_url = _clean(item.get("url"))
                if not _valid_url(item_url):
                    continue
                key_url = _dedupe_key(item_url)
                if key_url in seen:
                    continue
                seen.add(key_url)
                row: dict[str, Any] = {
                    "provider": "perplexity",
                    "title": _clip(item.get("title") or item_url, TITLE_LIMIT),
                    "url": item_url,
                    "snippet": _clip(item.get("snippet") or "", SNIPPET_LIMIT),
                }
                published = _clean(item.get("date")) or _clean(item.get("last_updated"))
                if published:
                    row["published"] = published
                search_rows.append(row)
                meta_by_key[key_url] = row

        raw_citations = payload.get("citations")
        answer_citations: list[dict[str, Any]] = []
        if isinstance(raw_citations, list) and raw_citations:
            for position, item in enumerate(raw_citations, start=1):
                if isinstance(item, str):
                    citation_url = _clean(item)
                elif isinstance(item, dict):
                    citation_url = _clean(item.get("url"))
                else:
                    citation_url = None
                if not _valid_url(citation_url):
                    continue
                key_url = _dedupe_key(citation_url)
                meta = meta_by_key.get(key_url)
                entry: dict[str, Any] = {
                    "index": position,
                    "title": (meta or {}).get("title")
                    or urllib.parse.urlsplit(citation_url).hostname
                    or citation_url,
                    "url": citation_url,
                    "snippet": (meta or {}).get("snippet") or "",
                }
                if meta and meta.get("published"):
                    entry["published"] = meta["published"]
                answer_citations.append(entry)
        if not answer_citations:
            for position, row in enumerate(search_rows, start=1):
                entry = {
                    "index": position,
                    "title": row["title"],
                    "url": row["url"],
                    "snippet": row.get("snippet") or "",
                }
                if row.get("published"):
                    entry["published"] = row["published"]
                answer_citations.append(entry)

        sources = list(search_rows)
        if isinstance(raw_citations, list):
            for item in raw_citations:
                if isinstance(item, str):
                    citation_url = _clean(item)
                elif isinstance(item, dict):
                    citation_url = _clean(item.get("url"))
                else:
                    citation_url = None
                if not _valid_url(citation_url):
                    continue
                key_url = _dedupe_key(citation_url)
                if key_url in seen:
                    continue
                seen.add(key_url)
                sources.append(
                    {
                        "provider": "perplexity",
                        "title": urllib.parse.urlsplit(citation_url).hostname
                        or citation_url,
                        "url": citation_url,
                        "snippet": "",
                    }
                )

        if not answer and not sources:
            raise SearchError(
                "perplexity: response had no answer text or sources",
                reason="bad_upstream_response",
            )

        usage: dict[str, int] | None = None
        raw_usage = payload.get("usage")
        if isinstance(raw_usage, dict):
            counts = {}
            for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = raw_usage.get(field)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    counts[field] = int(value)
            usage = counts or None

        return {
            "answer": answer or None,
            "model": _clean(payload.get("model")) or model,
            "sources": sources,
            "citations": answer_citations,
            "usage": usage,
        }

    # -- federation --------------------------------------------------------

    def _federated(
        self,
        mode: str,
        query: str,
        *,
        providers: Any,
        limit: int,
        freshness: str | None,
        days: int | None,
    ) -> dict[str, Any]:
        now = self._clock()
        selected, errors, requested_names = self._resolve_providers(providers)
        per_provider: list[tuple[str, list[dict[str, Any]]]] = []
        answers: dict[str, str] = {}
        providers_ok: list[str] = []

        for name, key in selected:
            try:
                if name == "tavily":
                    rows, _ = self._tavily_search(
                        query,
                        limit,
                        key=key,
                        news=(mode == "news"),
                        days=days,
                        freshness=freshness,
                        now=now,
                    )
                elif name == "brave":
                    rows, _ = self._brave_search(
                        query,
                        limit,
                        key=key,
                        news=(mode == "news"),
                        days=days,
                        freshness=freshness,
                        now=now,
                    )
                else:
                    model, _ = self._perplexity_model()
                    out = self._perplexity_chat(
                        query,
                        key=key,
                        model=model,
                        news=(mode == "news"),
                        days=days,
                        freshness=freshness,
                    )
                    rows = out["sources"][:limit]
                    if out.get("answer"):
                        answers[name] = out["answer"]
            except SearchError as exc:
                errors.append(
                    {"provider": name, "reason": exc.reason, "error": str(exc)}
                )
                continue
            except Exception as exc:  # noqa: BLE001 - one provider must not break the rest
                detail = _short(_redact(exc, *self._redaction_keys(key)))
                suffix = f": {detail}" if detail else ""
                errors.append(
                    {
                        "provider": name,
                        "reason": "error",
                        "error": f"{name}: request failed ({type(exc).__name__}{suffix})",
                    }
                )
                continue
            providers_ok.append(name)
            per_provider.append((name, rows))

        if not providers_ok:
            if len(errors) == 1:
                only = errors[0]
                raise SearchError(only["error"], reason=only["reason"] or "error")
            summary = "; ".join(
                f"{item['provider']}: {item['error']}" for item in errors
            ) or "no providers were queried"
            raise SearchError(
                f"All search providers failed: {_short(summary, SUMMARY_LIMIT)}",
                reason="all_failed",
            )

        results = _merge_results(per_provider, limit)
        payload: dict[str, Any] = {
            "ok": True,
            "mode": mode,
            "query": query,
            "limit": limit,
            "providers_requested": requested_names,
            "providers_ok": providers_ok,
            "providers_failed": [item["provider"] for item in errors],
            "partial": bool(errors),
            "errors": errors,
            "count": len(results),
            "results": results,
            "ranking": (
                "reciprocal rank fusion (k=60) across providers; score is the "
                "provider-native relevance score when supplied"
            ),
            "note": (
                "Third-party search results can be incomplete, stale or wrong; "
                "open and cite the source URLs before relying on a claim."
            ),
        }
        if mode == "web":
            payload["freshness"] = freshness
        else:
            payload["days"] = days
        if answers:
            payload["answers"] = answers
        return payload

    # -- public operations -------------------------------------------------

    def search_web(
        self,
        query: Any,
        *,
        providers: Any = None,
        limit: Any = 10,
        freshness: Any = None,
    ) -> dict[str, Any]:
        cleaned = _clean_query(query, max_len=600)
        count = _clean_limit(limit)
        fresh = _parse_freshness(freshness)
        return self._federated(
            "web",
            cleaned,
            providers=providers,
            limit=count,
            freshness=fresh,
            days=None,
        )

    def search_news(
        self,
        query: Any,
        *,
        providers: Any = None,
        limit: Any = 10,
        days: Any = NEWS_DEFAULT_DAYS,
    ) -> dict[str, Any]:
        cleaned = _clean_query(query, max_len=400)
        count = _clean_limit(limit)
        window = _clean_days(days)
        return self._federated(
            "news",
            cleaned,
            providers=providers,
            limit=count,
            freshness=None,
            days=window,
        )

    def search_answer(self, query: Any, *, freshness: Any = None) -> dict[str, Any]:
        cleaned = _clean_query(query, max_len=2000)
        fresh = _parse_freshness(freshness)
        key, _ = self._require_key("perplexity")
        model, _ = self._perplexity_model()
        out = self._perplexity_chat(
            cleaned, key=key, model=model, news=False, days=None, freshness=fresh
        )
        if not out.get("answer"):
            raise SearchError(
                "perplexity: response had no answer text",
                reason="bad_upstream_response",
            )
        citations = list(out.get("citations") or [])[:MAX_LIMIT]
        result: dict[str, Any] = {
            "ok": True,
            "mode": "answer",
            "provider": "perplexity",
            "model": out.get("model") or model,
            "query": cleaned,
            "answer": out["answer"],
            "count": len(citations),
            "citations": citations,
            "note": (
                "AI-synthesized answer from Perplexity; verify claims against "
                "the cited sources before relying on them."
            ),
        }
        if fresh:
            result["freshness"] = fresh
        if out.get("usage"):
            result["usage"] = out["usage"]
        return result

    def status(self) -> dict[str, Any]:
        model, invalid_model = self._perplexity_model()
        providers: dict[str, Any] = {}
        configured: list[str] = []
        for name in ALLOWED_PROVIDERS:
            key, source = self._secret_for(name)
            if key:
                configured.append(name)
            setting_key, env_name = PROVIDER_SECRETS[name]
            if name == "tavily":
                providers[name] = {
                    "role": "web + news search",
                    "configured": bool(key),
                    "key_source": source,
                    "setting": setting_key,
                    "env_var": env_name,
                    "base_url": "https://api.tavily.com",
                    "auth": "Authorization: Bearer <key> header (current docs)",
                    "endpoints": {
                        "web": "POST /search (topic=general)",
                        "news": "POST /search (topic=news, start_date, include_published_date)",
                    },
                    "limits": {
                        "max_results": MAX_LIMIT,
                        "topics": ["general", "news", "finance"],
                        "time_range": ["day", "week", "month", "year"],
                    },
                }
            elif name == "brave":
                providers[name] = {
                    "role": "web + news search",
                    "configured": bool(key),
                    "key_source": source,
                    "setting": setting_key,
                    "env_var": env_name,
                    "base_url": "https://api.search.brave.com/res/v1",
                    "auth": "X-Subscription-Token header",
                    "endpoints": {
                        "web": "GET /web/search",
                        "news": "GET /news/search",
                    },
                    "limits": {
                        "max_count_web": 20,
                        "max_count_news_upstream": 50,
                        "max_results_returned": MAX_LIMIT,
                        "freshness": [
                            "pd",
                            "pw",
                            "pm",
                            "py",
                            "YYYY-MM-DDtoYYYY-MM-DD",
                        ],
                    },
                    "plan_note": (
                        "News Search must be included in the Brave plan; otherwise "
                        "HTTP 400 OPTION_NOT_IN_PLAN or 403 API_KEY_NOT_GRANTED "
                        "is reported per provider."
                    ),
                }
            else:
                providers[name] = {
                    "role": "synthesized answer + cited sources",
                    "configured": bool(key),
                    "key_source": source,
                    "setting": setting_key,
                    "env_var": env_name,
                    "base_url": "https://api.perplexity.ai",
                    "model": model,
                    "model_setting": "perplexity_model",
                    "model_default": "sonar",
                    "auth": "Authorization: Bearer <key> header",
                    "endpoints": {
                        "answer": "POST /chat/completions",
                        "web": "POST /chat/completions (sources from search_results/citations)",
                        "news": "POST /chat/completions (news-biased prompt + search_recency_filter)",
                    },
                    "limits": {
                        "max_sources_returned": MAX_LIMIT,
                        "recency_filter": ["day", "week", "month", "year"],
                    },
                    "note": (
                        "Perplexity docs (checked 2027-01-02) recommend moving from "
                        "Sonar Chat Completions to the Agent API (POST /v1/agent); "
                        "synchronous /chat/completions requests are described as still "
                        "working while being reformulated, and perplexity_model stays "
                        "configurable for this reason."
                    ),
                }

        notes = [
            "Keys are read from plugin settings or TAVILY_API_KEY / BRAVE_API_KEY / PERPLEXITY_API_KEY and are never shown.",
            "No telemetry, no subprocesses, no extra dependencies; requests use stdlib urllib over fixed HTTPS URLs.",
            "Queries are sent to the selected third-party providers; verify and cite source URLs before relying on a claim.",
            "Limits: search_web and search_news return at most 20 merged results; request_timeout_seconds applies per provider call.",
        ]
        if invalid_model:
            notes.append(
                "The configured perplexity_model contains unsupported characters; the default 'sonar' is used instead."
            )
        return {
            "ok": True,
            "plugin": "search-scout",
            "version": "0.1.0",
            "providers": providers,
            "configured_providers": configured,
            "default_provider": configured[0] if configured else None,
            "federation": (
                "Every configured provider (or the providers CSV) is queried; a "
                "failing provider is reported in errors while the rest return "
                "partial results."
            ),
            "models": {"perplexity": model},
            "settings": {
                "request_timeout_seconds": int(self._timeout()),
                "perplexity_model": model,
                "max_limit": MAX_LIMIT,
                "news_default_days": NEWS_DEFAULT_DAYS,
                "news_max_days": NEWS_MAX_DAYS,
            },
            "last_check": _last_check(),
            "notes": notes,
        }
