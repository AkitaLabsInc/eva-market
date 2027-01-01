"""High-level operations shared by the whatsapp-tools tools and CLI commands."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import exporter, files, parser, stats
from .errors import WhatsAppError

__all__ = [
    "DEFAULT_MAX_MESSAGES",
    "HARD_MAX_MESSAGES",
    "export_file",
    "parse_file",
    "resolve_date_order",
    "resolve_max_messages",
    "resolve_timezone_name",
    "stats_file",
]

DEFAULT_MAX_MESSAGES = 5000
HARD_MAX_MESSAGES = 100_000


def _setting(services: Any, key: str, default: Any) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:  # noqa: BLE001 - settings must never break a tool call
        return default
    return default if value is None else value


def resolve_max_messages(services: Any, value: Any = None) -> int:
    raw = value if value is not None else _setting(services, "max_messages", DEFAULT_MAX_MESSAGES)
    try:
        number = int(raw)
    except (TypeError, ValueError):
        number = DEFAULT_MAX_MESSAGES
    return max(1, min(number, HARD_MAX_MESSAGES))


def resolve_timezone_name(services: Any) -> str:
    raw = _setting(services, "timezone", "UTC")
    return str(raw or "").strip() or "UTC"


def resolve_date_order(services: Any, value: Any = None) -> str:
    raw = value if value is not None else _setting(services, "date_order", "auto")
    order = str(raw or "auto").strip().lower() or "auto"
    if order not in parser.DATE_ORDERS:
        raise WhatsAppError("date_order must be one of auto, mdy or dmy.", "invalid_arguments")
    return order


def _load(
    services: Any,
    path: Any,
    *,
    format: str = "auto",
    date_order: Any = None,
) -> dict[str, Any]:
    target, text = files.read_export_text(services, path)
    parsed = parser.parse_export_text(
        text,
        timezone_name=resolve_timezone_name(services),
        date_order=resolve_date_order(services, date_order),
        format=format or "auto",
        max_messages=None,
    )
    return {"path": str(target), "file_name": target.name, **parsed}


def parse_file(
    services: Any,
    path: Any,
    *,
    format: str = "auto",
    max_messages: Any = None,
    date_order: Any = None,
) -> dict[str, Any]:
    parsed = _load(services, path, format=format, date_order=date_order)
    return parser.apply_limit(parsed, resolve_max_messages(services, max_messages))


def stats_file(
    services: Any,
    path: Any,
    *,
    format: str = "auto",
    max_messages: Any = None,
    date_order: Any = None,
) -> dict[str, Any]:
    return stats.compute_stats(
        parse_file(services, path, format=format, max_messages=max_messages, date_order=date_order)
    )


def export_file(
    services: Any,
    path: Any,
    *,
    out: Any = None,
    since: Any = None,
    until: Any = None,
    format: str = "auto",
    max_messages: Any = None,
    date_order: Any = None,
) -> dict[str, Any]:
    parsed = _load(services, path, format=format, date_order=date_order)
    limit = resolve_max_messages(services, max_messages)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    document = exporter.build_export_document(
        parsed=parsed,
        since=since,
        until=until,
        max_messages=limit,
        generated_at=generated_at,
    )
    markdown = exporter.render_markdown(document)
    summary = {
        "schema": document["schema"],
        "message_count": document["message_count"],
        "authored_count": document["authored_count"],
        "system_count": document["system_count"],
        "day_count": len(document["days"]),
        "matched_count": document["matched_count"],
        "truncated": document["truncated"],
        "warnings": document["warnings"],
        "window": document["window"],
        "source": document["source"],
    }
    if out is None or not str(out).strip():
        result = dict(summary)
        result["written"] = False
        result["markdown"] = markdown
        result["json"] = document
        return result
    written = files.write_export(services, out, markdown=markdown, document=document)
    result = dict(summary)
    result.update(written)
    return result