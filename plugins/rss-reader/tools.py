"""RSS Reader tool and Desktop command bridge for Eva.

The Desktop reader owns the feed library (IndexedDB/localStorage). Python reaches it
through ``services.events.emit("command", record)`` (the Desktop half subscribes to
``plugin.rss-reader.command``) and receives results through the dashboard route that
writes ``results/<id>.json`` under this plugin's ``services.data_dir``.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from hermes_sdk import Services, ToolError, ToolParams

_ACTIONS = (
    "list_feeds",
    "list_articles",
    "find",
    "get_article",
    "capture_article",
    "add_feed",
    "remove_feed",
    "move_feed",
    "list_folders",
    "add_folder",
    "refresh",
    "health",
    "tag_article",
    "untag_article",
    "reclassify",
    "list_filters",
    "add_filter",
    "remove_filter",
    "mark_read",
    "star",
)

#: Last frame handed to ``services.events.emit``. Test seam: the bridge is a
#: fire-and-forget transport with no delivery receipt in a bare process.
_LAST_EVENT: dict[str, Any] = {}

_SAFE_ID = re.compile(r"[^a-zA-Z0-9_-]")
_LEGACY_FILES = ("tools-enabled.json", "saved.json", "preference-report.md")


class RssParams(ToolParams, extra="ignore"):
    """The old ``rss_reader`` JSON schema as SDK typed parameters."""

    action: Literal[
        "list_feeds",
        "list_articles",
        "find",
        "get_article",
        "capture_article",
        "add_feed",
        "remove_feed",
        "move_feed",
        "list_folders",
        "add_folder",
        "refresh",
        "health",
        "tag_article",
        "untag_article",
        "reclassify",
        "list_filters",
        "add_filter",
        "remove_filter",
        "mark_read",
        "star",
    ] = Field(description="Library action to run.")
    query: str | None = Field(
        default=None,
        description=(
            "Search phrase for find. Matches titles, summaries, and full article text. "
            "Use topic words, not 'rss article'."
        ),
    )
    view: Literal["all", "unread", "saved"] | None = Field(
        default=None, description="Article list view. Default all."
    )
    feed: str | None = Field(default=None, description="Feed title or id.")
    folder: str | None = Field(default=None, description="Folder name.")
    url: str | None = Field(default=None, description="Feed or website URL for add_feed.")
    id: str | None = Field(default=None, description="Article or feed id.")
    title: str | None = Field(
        default=None, description="Article or feed title when id is unknown."
    )
    limit: int | None = Field(default=None, description="Max articles to return (1-80).")
    phrase: str | None = Field(
        default=None, description="Mute keyword, or the filter to remove."
    )
    tag: str | None = Field(
        default=None,
        description="Grading tag key or label (important, interesting, spam, ...).",
    )
    kind: Literal["keyword", "tag"] | None = Field(
        default=None, description="Filter type for add_filter. Default keyword."
    )
    saved: bool | None = Field(
        default=None, description="Star (true) or unstar (false). Default true."
    )


# ── profile-local state under services.data_dir ──────────────────────────────


def _migrate_legacy(services: Services, base: Path) -> None:
    """Copy pre-SDK files from ``<profile>/rss-reader`` once, leaving the originals."""
    try:
        legacy = Path(services.profile_home) / "rss-reader"
    except Exception:
        return
    if not legacy.is_dir():
        return
    for name in _LEGACY_FILES:
        source = legacy / name
        target = base / name
        if source.is_file() and not target.exists():
            try:
                shutil.copy2(source, target)
            except OSError:
                pass
    source_results = legacy / "results"
    if not source_results.is_dir():
        return
    try:
        target_results = base / "results"
        target_results.mkdir(parents=True, exist_ok=True)
        for source in source_results.glob("*.json"):
            target = target_results / source.name
            if source.is_file() and not target.exists():
                shutil.copy2(source, target)
    except OSError:
        pass


def state_dir(services: Services) -> Path:
    """The plugin's data directory, created on demand."""
    base = Path(services.data_dir)
    base.mkdir(parents=True, exist_ok=True)
    _migrate_legacy(services, base)
    return base


def tools_enabled(services: Services) -> bool:
    path = state_dir(services) / "tools-enabled.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return False
    return bool(isinstance(data, dict) and data.get("enabled") is True)


def set_tools_enabled(services: Services, enabled: bool) -> bool:
    path = state_dir(services) / "tools-enabled.json"
    path.write_text(json.dumps({"enabled": bool(enabled)}), encoding="utf-8")
    return bool(enabled)


def result_path(services: Services, command_id: str) -> Path:
    ident = _SAFE_ID.sub("", str(command_id))[:80]
    folder = state_dir(services) / "results"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{ident}.json"


# ── command bridge ────────────────────────────────────────────────────────────


def _enqueue(services: Services, action: str, payload: dict[str, Any], reply: bool = True) -> str:
    """Push a command to the Desktop half over the SDK event service."""
    command_id = str(uuid.uuid4())
    record = {
        "id": command_id,
        "action": action,
        "payload": payload,
        "reply": bool(reply),
        "created_at": time.time(),
    }
    _LAST_EVENT.clear()
    _LAST_EVENT.update({"event": "plugin.rss-reader.command", "payload": record})
    try:
        services.events.emit("command", record)
    except Exception as exc:  # noqa: BLE001 - map every bridge failure to one message
        raise RuntimeError(
            "RSS Reader command bridge is unavailable; no command was sent."
        ) from exc
    return command_id


def _format_result(result: Any) -> str:
    if result is None:
        return "RSS Reader finished."
    if isinstance(result, str):
        return result[:50000]
    return json.dumps(result, ensure_ascii=True, indent=2)[:50000]


def _wait_result(services: Services, command_id: str, timeout: float = 90.0) -> str:
    path = result_path(services, command_id)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                time.sleep(0.25)
                continue
            try:
                path.unlink()
            except OSError:
                pass
            if not isinstance(data, dict):
                return "RSS Reader returned an unreadable result."
            if not data.get("ok"):
                return f"RSS Reader: {str(data.get('error') or 'command failed')[:400]}"
            return _format_result(data.get("result"))
        time.sleep(min(0.35, max(0.0, deadline - time.time())))
    return "RSS Reader did not answer. Keep Eva desktop running and try again."


def _failure(text: str) -> bool:
    return text.startswith(
        (
            "RSS tools are off.",
            "RSS Reader could not send the command",
            "RSS Reader did not answer",
            "RSS Reader returned an unreadable result",
            "RSS Reader: ",
        )
    )


def _run(services: Services, action: str, payload: dict[str, Any], timeout: float = 90.0) -> str:
    if not tools_enabled(services):
        return "RSS tools are off. Turn on Register Eva Tools in RSS Reader settings."
    try:
        command_id = _enqueue(services, action, payload)
    except RuntimeError as exc:
        return f"RSS Reader could not send the command: {exc}"
    return _wait_result(services, command_id, timeout)


def _clean(args: Mapping[str, Any] | RssParams, key: str) -> str:
    value = args.get(key) if isinstance(args, Mapping) else getattr(args, key, None)
    return str(value or "").strip()


def handle_rss(services: Services, args: Mapping[str, Any] | RssParams) -> str | ToolError:
    """Run one ``rss_reader`` action through the Desktop bridge."""
    action = _clean(args, "action")
    if action not in _ACTIONS:
        return ToolError(f"Unknown RSS action '{action}'.")
    feed = _clean(args, "feed")
    folder = _clean(args, "folder")
    ident = _clean(args, "id")
    title = _clean(args, "title")
    url = _clean(args, "url")
    query = _clean(args, "query")
    view = _clean(args, "view") or "all"
    phrase = _clean(args, "phrase")
    tag = _clean(args, "tag")
    raw_limit = args.get("limit") if isinstance(args, Mapping) else getattr(args, "limit", None)
    limit = raw_limit
    raw_saved = args.get("saved") if isinstance(args, Mapping) else getattr(args, "saved", None)
    saved = raw_saved

    if action == "list_feeds":
        result = _run(services, "list-feeds", {})
    elif action == "list_folders":
        result = _run(services, "list-folders", {})
    elif action == "list_articles":
        result = _run(
            services,
            "list-articles",
            {"query": query, "view": view, "feed": feed, "folder": folder, "limit": limit},
        )
    elif action == "find":
        if not query:
            return ToolError("Give a search phrase.")
        result = _run(
            services, "find", {"query": query, "limit": limit, "feed": feed, "folder": folder}
        )
    elif action == "get_article":
        result = _run(services, "get-article", {"id": ident, "title": title, "url": url})
    elif action == "capture_article":
        result = _run(
            services, "capture", {"id": ident, "title": title, "url": url}, timeout=120.0
        )
    elif action == "add_feed":
        source = url or title or feed
        if not source:
            return ToolError("Give a feed URL or website to add.")
        result = _run(services, "add", {"source": source, "folder": folder}, timeout=120.0)
    elif action == "remove_feed":
        result = _run(services, "remove", {"target": ident or title or feed})
    elif action == "move_feed":
        result = _run(
            services, "move-feed", {"target": ident or title or feed, "folder": folder}
        )
    elif action == "add_folder":
        if not folder:
            return ToolError("Give a folder name.")
        result = _run(services, "add-folder", {"name": folder})
    elif action == "refresh":
        payload: dict[str, Any] = {}
        if ident or title or feed:
            payload["target"] = ident or title or feed
        result = _run(services, "refresh", payload, timeout=180.0)
    elif action == "health":
        result = _run(services, "health", {})
    elif action == "tag_article":
        if not tag:
            return ToolError("Give a tag key.")
        result = _run(
            services, "tag", {"tag": tag, "id": ident, "title": title, "url": url}
        )
    elif action == "untag_article":
        result = _run(services, "untag", {"id": ident, "title": title, "url": url})
    elif action == "reclassify":
        result = _run(services, "reclassify", {}, timeout=600.0)
    elif action == "list_filters":
        result = _run(services, "list-filters", {})
    elif action == "add_filter":
        kind = _clean(args, "kind").lower()
        if kind == "tag" or (tag and not phrase):
            if not tag and not phrase:
                return ToolError("Give a tag key.")
            result = _run(services, "add-filter", {"kind": "tag", "tag": tag or phrase})
        else:
            if not phrase and not query:
                return ToolError("Give a keyword.")
            result = _run(
                services, "add-filter", {"kind": "keyword", "phrase": phrase or query}
            )
    elif action == "remove_filter":
        result = _run(
            services,
            "remove-filter",
            {"id": ident, "phrase": phrase or query, "tag": tag},
        )
    elif action == "mark_read":
        if folder:
            result = _run(services, "mark-read", {"scope": "folder", "target": folder})
        elif ident or title or feed:
            result = _run(
                services, "mark-read", {"scope": "feed", "target": ident or title or feed}
            )
        else:
            result = _run(services, "mark-read", {"scope": "all"})
    elif action == "star":
        result = _run(
            services,
            "star",
            {
                "id": ident,
                "title": title,
                "url": url,
                "saved": False if saved is False else True,
            },
        )
    else:  # pragma: no cover - guarded by _ACTIONS
        return ToolError(f"Unknown RSS action '{action}'.")
    if _failure(result):
        return ToolError(result)
    return result


__all__ = [
    "RssParams",
    "handle_rss",
    "result_path",
    "set_tools_enabled",
    "state_dir",
    "tools_enabled",
]
