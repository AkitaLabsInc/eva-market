"""Outbound webhook helpers: ntfy and JSON notifiers.

Every request uses ``services.http.request`` (Eva's network policy, no redirects, body
cap). Failures are returned as data, never raised, so a failing notifier cannot stop the
alarm state machine. Bearer tokens come from declared secrets and are never logged,
stored in SQLite or returned.
"""

from __future__ import annotations

import re
from typing import Any

_PLACEHOLDER = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_NTFY_PRIORITY = {
    "min": 1, "low": 2, "default": 3, "normal": 3, "high": 4, "urgent": 5, "critical": 5,
}


def secret_value(services: Any, env_name: str | None) -> str:
    """Read a declared optional secret, returning an empty string when unavailable."""
    if not env_name:
        return ""
    try:
        return str(services.secrets.get(env_name) or "").strip()
    except Exception:  # noqa: BLE001 - an undeclared/unavailable secret means unsigned
        return ""


def _redact(services: Any, text: str) -> str:
    try:
        return str(services.redaction.redact(text))[:300]
    except Exception:  # noqa: BLE001 - redaction is best-effort for error text
        return text[:300]


def render_template(template: str, context: dict[str, Any]) -> str:
    """Fill ``{name}`` placeholders from context; unknown names are left alone."""
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in context and context[key] is not None:
            return str(context[key])
        return match.group(0)
    return _PLACEHOLDER.sub(replace, template)


def _request(services: Any, method: str, url: str, *, headers: dict[str, str],
             json: object = None, content: bytes | None = None, timeout: float = 10.0) -> dict[str, Any]:
    try:
        response = services.http.request(
            method, url, headers=headers, json=json, content=content, timeout=float(timeout)
        )
    except Exception as exc:  # noqa: BLE001 - HttpError plus transport errors become data
        return {"ok": False, "status": None, "error": _redact(services, f"{type(exc).__name__}: {exc}")}
    ok = 200 <= int(response.status) < 300
    result: dict[str, Any] = {"ok": ok, "status": int(response.status)}
    if not ok:
        try:
            excerpt = response.text[:240].strip()
        except Exception:  # noqa: BLE001 - an undecodable error body must not hide the status
            excerpt = ""
        result["error"] = _redact(services, excerpt or f"HTTP {response.status}")
    return result


def post_json(services: Any, url: str, payload: dict[str, Any], *, token_env: str | None = None,
              timeout: float = 10.0) -> dict[str, Any]:
    """POST a JSON document, optionally with a Bearer token from a declared secret."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = secret_value(services, token_env)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    result = _request(services, "POST", url, headers=headers, json=payload, timeout=timeout)
    result["token_used"] = bool(token)
    return result


def post_text(services: Any, url: str, text: str, *, headers: dict[str, str] | None = None,
              token_env: str | None = None, timeout: float = 10.0) -> dict[str, Any]:
    """POST plain text (used by ntfy), optionally with a Bearer token."""
    merged = {"Content-Type": "text/plain; charset=utf-8"}
    merged.update(headers or {})
    token = secret_value(services, token_env)
    if token:
        merged["Authorization"] = f"Bearer {token}"
    result = _request(services, "POST", url, headers=merged, content=text.encode("utf-8"), timeout=timeout)
    result["token_used"] = bool(token)
    return result


def _ntfy_headers(notifier: dict[str, Any], payload: dict[str, Any]) -> dict[str, str]:
    title = str(payload.get("title") or notifier.get("title") or "Home security alert")
    # Header values must be transport-safe; the full title and message are in the body.
    safe_title = title.encode("ascii", "replace").decode("ascii")
    priority_text = str(notifier.get("priority") or payload.get("priority") or "default").lower()
    priority = _NTFY_PRIORITY.get(priority_text, 3)
    tags = payload.get("tags")
    if not tags:
        tags = "rotating_light,warning" if str(payload.get("severity")) in ("critical", "error") else "warning"
    return {
        "Title": safe_title[:180],
        "Priority": str(priority),
        "Tags": str(tags)[:120],
        "X-Title": safe_title[:180],
    }


def send_notifier(services: Any, notifier: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Deliver one payload through a configured notifier; never raises."""
    notifier_id = str(notifier.get("id") or "notifier")
    kind = str(notifier.get("kind") or "json")
    url = str(notifier.get("url") or "")
    if not notifier.get("enabled", True):
        return {"ok": False, "skipped": True, "notifier_id": notifier_id, "kind": kind, "error": "notifier disabled"}
    if not url:
        return {"ok": False, "notifier_id": notifier_id, "kind": kind, "error": "notifier has no URL"}
    if kind == "ntfy":
        title = str(payload.get("title") or notifier.get("title") or "Home security alert")
        message = str(payload.get("message") or "")
        body = f"{title}\n\n{message}".strip()
        result = post_text(
            services, url, body, headers=_ntfy_headers(notifier, payload),
            token_env=notifier.get("token_env"), timeout=10.0,
        )
    else:
        document = dict(payload)
        document.setdefault("source", "eva-home-security")
        document.setdefault("notifier", notifier_id)
        result = post_json(services, url, document, token_env=notifier.get("token_env"), timeout=10.0)
    result.update({"notifier_id": notifier_id, "kind": kind})
    return result


def send_contact_webhook(services: Any, contact: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Deliver a JSON alert to a contact's own notify_url, if configured."""
    url = contact.get("notify_url")
    contact_id = str(contact.get("id") or "contact")
    if not url:
        return {"ok": False, "skipped": True, "notifier_id": contact_id, "kind": "contact", "error": "no notify_url"}
    document = dict(payload)
    document.setdefault("source", "eva-home-security")
    document["contact_id"] = contact_id
    result = post_json(services, str(url), document, timeout=10.0)
    result.update({"notifier_id": contact_id, "kind": "contact"})
    return result