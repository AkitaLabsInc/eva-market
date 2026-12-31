"""RSS Reader for Eva — Desktop reader backend, /rss command, rss_reader tool and digest blueprint.

The Desktop half (``desktop/plugin.js``) owns the feed library; this side fetches public
feeds, bridges commands/results over ``services.events``, stores profile-local state under
``services.data_dir`` and exposes the dashboard routes in ``dashboard/plugin_api.py``.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from hermes_sdk import CommandContext, Plugin, ToolCall, ToolError

from . import platform as _platform
from . import tools as _tools
from .tools import RssParams

plugin = Plugin()

_REFRESH_RE = re.compile(r"^(?P<minutes>[1-9]\d{0,3})m$", re.IGNORECASE)
_REFINE_RE = re.compile(r"^(?P<days>[1-9]\d{0,2})d$", re.IGNORECASE)
_ALLOWED_MINUTES = {5, 10, 15, 30, 60, 120, 180}
_MAX_DAYS = 365
_MAX_TEXT = 200

#: Last frame handed to the event bridge. Shared with tools for tests.
_LAST_EVENT = _tools._LAST_EVENT


def _usage() -> str:
    return (
        "Usage: /rss refresh [5m|10m|15m|30m|60m|120m|180m] | /rss mute <keyword|tag <key>> | "
        "/rss unmute <keyword or tag> | /rss tag <key> <article> | /rss untag <article> | "
        "/rss refine [starred|XXd] | /rss add <url or website>[, name] [to <folder>] | "
        "/rss remove <feed> | /rss find <text> | /rss mark-read {all|feed <name>|folder <name>} | "
        "/rss digest {unread [XXd]|saved} | /rss digest-post [unread|saved|all] | /rss health"
    )


def _parse(raw_args: str) -> tuple[str, dict[str, Any]] | None:
    raw = str(raw_args or "").strip()
    if not raw or raw.lower() in {"help", "--help", "-h"}:
        return None

    parts = raw.split(None, 1)
    action = parts[0].lower()
    rest = parts[1].strip() if len(parts) == 2 else ""

    if action == "refresh":
        if not rest:
            return "refresh", {}
        match = _REFRESH_RE.fullmatch(rest)
        if not match or int(match.group("minutes")) not in _ALLOWED_MINUTES:
            raise ValueError(
                "Refresh period must be 5m, 10m, 15m, 30m, 60m, 120m, or 180m."
            )
        return "refresh-period", {"minutes": int(match.group("minutes"))}

    if action == "mute":
        lowered = rest.lower()
        if lowered.startswith("tag "):
            key = rest[4:].strip()
            if not key:
                raise ValueError("Usage: /rss mute tag <tag key>")
            return "add-filter", {"kind": "tag", "tag": key}
        phrase = rest[:_MAX_TEXT].strip()
        if not phrase:
            raise ValueError("Usage: /rss mute <keyword or phrase> | /rss mute tag <tag key>")
        return "add-filter", {"kind": "keyword", "phrase": phrase}

    if action == "unmute":
        target = rest[:_MAX_TEXT].strip()
        if not target:
            raise ValueError("Usage: /rss unmute <keyword or tag>")
        return "remove-filter", {"phrase": target}

    if action == "tag":
        bits = rest.split(None, 1)
        if len(bits) != 2:
            raise ValueError("Usage: /rss tag <tag key> <article title or id>")
        return "tag", {"tag": bits[0], "title": bits[1], "id": bits[1]}

    if action == "untag":
        target = rest[:_MAX_TEXT].strip()
        if not target:
            raise ValueError("Usage: /rss untag <article title or id>")
        return "untag", {"title": target, "id": target}

    if action == "refine":
        if rest.lower() in {"starred", "stars"}:
            return "refine-starred", {}
        if not rest:
            return "refine", {"days": 30}
        match = _REFINE_RE.fullmatch(rest)
        if not match or int(match.group("days")) > _MAX_DAYS:
            raise ValueError(
                "Refinement period must be 1d to 365d, for example 30d. "
                "Use /rss refine starred for starred articles."
            )
        return "refine", {"days": int(match.group("days"))}

    if action == "mark-read":
        parts = rest.split(None, 1)
        scope = parts[0].lower() if parts else ""
        if scope == "all" and len(parts) == 1:
            return "mark-read", {"scope": "all"}
        if scope not in {"feed", "folder"} or len(parts) != 2 or not parts[1].strip():
            raise ValueError("Usage: /rss mark-read all | feed <name> | folder <name>")
        return "mark-read", {
            "scope": scope,
            "target": parts[1].strip()[:100],
        }

    if action == "digest":
        parts = rest.split(None, 1)
        scope = parts[0].lower() if parts else ""
        if scope == "saved" and len(parts) == 1:
            return "digest", {"scope": "saved"}
        if scope != "unread":
            raise ValueError("Usage: /rss digest unread [XXd] | saved")
        if len(parts) == 1:
            return "digest", {"scope": "unread", "days": None}
        match = _REFINE_RE.fullmatch(parts[1].strip())
        if not match or int(match.group("days")) > _MAX_DAYS:
            raise ValueError("Digest period must be 1d to 365d, for example 7d.")
        return "digest", {"scope": "unread", "days": int(match.group("days"))}

    if action == "health":
        if rest:
            raise ValueError("Usage: /rss health")
        return "health", {}

    if action == "digest-post":
        scope = rest.strip().lower() if rest.strip() else "unread"
        if scope not in {"unread", "saved", "all"}:
            raise ValueError("Usage: /rss digest-post [unread|saved|all]")
        return "digest-post", {"scope": scope}

    if action == "add":
        match = re.fullmatch(r"(.+?)\s+to\s+(.+)", rest, re.IGNORECASE)
        source = (match.group(1) if match else rest).strip()[:_MAX_TEXT]
        folder = (match.group(2) if match else "").strip()[:100]
        if not source:
            raise ValueError("Give a feed URL or website name to add.")
        return "add", {"source": source, "folder": folder}

    if action in {"remove", "unsubscribe"}:
        target = rest[:100].strip()
        if not target:
            raise ValueError("Usage: /rss remove <feed name or url>")
        return "remove", {"target": target}

    if action in {"find", "search"}:
        phrase = rest[:_MAX_TEXT].strip()
        if not phrase:
            raise ValueError("Usage: /rss find <text in titles or article bodies>")
        return "find", {"query": phrase}

    raise ValueError(f"Unknown RSS action '{action}'. {_usage()}")


def _enqueue(services, action: str, payload: dict[str, Any], reply: bool = False) -> str:
    """Push a command to the Desktop half over the SDK event service."""
    return _tools._enqueue(services, action, payload, reply=reply)


def _wait_result(services, command_id: str, timeout: float = 45.0) -> str:
    path = _tools.result_path(services, command_id)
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
            result = data.get("result") or {}
            articles = result.get("articles") if isinstance(result, dict) else None
            if not isinstance(articles, list):
                return json.dumps(result, ensure_ascii=True)[:50000]
            query = result.get("query") or ""
            if not articles:
                return (
                    f"No article titles match {query}."
                    if query
                    else "No matching article titles."
                )
            count = result.get("count", len(articles))
            lines = [
                f"{count} title match{'es' if count != 1 else ''} for {query}. "
                f"Reading {len(articles)} post{'s' if len(articles) != 1 else ''}:"
            ]
            for article in articles:
                title = str(article.get("title") or "Untitled")
                feed = str(article.get("feed") or "")
                url = str(article.get("url") or "")
                body = str(article.get("body") or article.get("excerpt") or "").strip()
                lines.append("")
                lines.append(f"## {title}" + (f" ({feed})" if feed else ""))
                if url:
                    lines.append(url)
                if body:
                    lines.append(body[:8000])
            extra = result.get("more_titles") if isinstance(result, dict) else None
            if isinstance(extra, list) and extra:
                lines.append("")
                lines.append(f"{len(extra)} more title matches:")
                for article in extra[:40]:
                    title = str(article.get("title") or "Untitled")
                    feed = str(article.get("feed") or "")
                    lines.append(f"- {title}" + (f" ({feed})" if feed else ""))
            return "\n".join(lines)[:50000]
        time.sleep(min(0.35, max(0.0, deadline - time.time())))
    return "RSS Reader did not answer. Keep Eva desktop running and try again."


def _post_digest(ctx: CommandContext, scope: str) -> str:
    """Post a plain-text digest into the current chat, or return it as the reply."""
    services = ctx.services
    payload = {
        "view": scope if scope in {"unread", "saved", "all"} else "unread",
        "limit": _platform.MAX_ARTICLES,
    }
    raw = _tools._run(services, "list-articles", payload)
    articles = _platform.parse_articles(raw)
    if not articles:
        if "did not answer" in str(raw) or str(raw).startswith(
            ("RSS tools are off.", "RSS Reader could not send", "RSS Reader: ")
        ):
            return str(raw)
        return f"No {scope} articles in RSS Reader."

    text = _platform.render_digest(articles, scope)
    try:
        origin = ctx.session.origin
    except Exception:
        origin = None
    if origin is not None and getattr(origin, "chat_id", ""):
        try:
            posted = ctx.session.post(text)
        except Exception:
            posted = None
        if posted is not None and getattr(posted, "ok", False):
            shown = min(len(articles), _platform.MAX_ARTICLES)
            return f"RSS digest posted to {origin.platform} ({shown} articles)."
    return text


def _handle(ctx: CommandContext, raw_args: str) -> str:
    try:
        parsed = _parse(raw_args)
        if parsed is None:
            return _usage()
        action, payload = parsed
        services = ctx.services
        if action == "digest-post":
            return _post_digest(ctx, payload.get("scope") or "unread")
        if action == "find":
            return _wait_result(services, _enqueue(services, action, payload, reply=True))
        _enqueue(services, action, payload)
    except RuntimeError as exc:
        return f"RSS Reader could not send the command: {exc}"
    except ValueError as exc:
        return f"RSS Reader: {exc}"
    except OSError as exc:
        return f"RSS Reader could not queue the command: {exc}"

    if action == "refresh":
        return "RSS Reader refresh queued."
    if action == "refresh-period":
        return f"RSS Reader refresh period change queued: every {payload['minutes']} minutes."
    if action == "refine":
        return f"RSS Reader refinement queued for the last {payload['days']} days."
    if action == "refine-starred":
        return "RSS Reader starred-interest refinement queued."
    if action == "mark-read":
        scope = (
            payload["scope"]
            if payload["scope"] == "all"
            else f"{payload['scope']} {payload['target']}"
        )
        return f"RSS Reader mark-read queued for {scope}."
    if action == "digest":
        period = f" from the last {payload['days']} days" if payload.get("days") else ""
        return f"RSS Reader {payload['scope']} digest queued{period}."
    if action == "health":
        return "RSS Reader health check queued."
    if action == "remove":
        return f"RSS Reader unsubscribe queued for {payload['target']}."
    if action == "tag":
        return (
            f"RSS Reader tag queued: {payload.get('tag')} on "
            f"{payload.get('title') or payload.get('id')}."
        )
    if action == "untag":
        return f"RSS Reader untag queued for {payload.get('title') or payload.get('id')}."
    if action == "add-filter":
        if payload.get("kind") == "tag":
            return f"RSS Reader tag filter queued for {payload.get('tag')}."
        return f"RSS Reader keyword filter queued for {payload.get('phrase')}."
    if action == "remove-filter":
        return (
            "RSS Reader filter removal queued for "
            f"{payload.get('phrase') or payload.get('tag') or payload.get('id')}."
        )
    return f"RSS Reader subscription queued for {payload['source']}."


@plugin.command(
    "rss",
    description=(
        "Control RSS Reader feeds, refresh, mutes, grading, triage, digests, and health."
    ),
    args_hint=(
        "refresh [5m|10m|15m|30m|60m|120m|180m] | mute <keyword|tag <key>> | "
        "unmute <keyword or tag> | tag <key> <article> | untag <article> | "
        "refine [starred|XXd] | add <website> [to <folder>] | remove <feed> | "
        "find <text> | mark-read {all|feed <name>|folder <name>} | "
        "digest {unread [XXd]|saved} | digest-post [unread|saved|all] | health"
    ),
    argument_mode="mixed",
)
def run_rss_command(ctx: CommandContext, raw_args: str) -> str:
    """Control RSS Reader feeds, refresh, mutes, grading, triage, digests, and health."""
    return _handle(ctx, raw_args)


@plugin.tool(
    toolset="rss-reader",
    available=_tools.tools_enabled,
    emoji="📰",
    summary="Search and manage the RSS Reader library",
)
def rss_reader(ctx: ToolCall, args: RssParams) -> object:
    """When the user refers to RSS, RSS Reader, feeds, or an article they saw there, use this tool as library context. find searches titles, summaries, and full captured text; put distinctive topic words in query (example: paizo), not filler like 'that article'. get_article loads one post by id. list_articles lists recent rows. Eva desktop must be running; the RSS Reader page does not need to be open."""
    return _tools.handle_rss(ctx.services, args.model_dump(exclude_none=True))


plugin.blueprint(
    "daily-digest",
    title="RSS daily digest",
    description=(
        "Summarize new articles from your RSS Reader subscriptions into a "
        "short digest, on the days and at the time you pick."
    ),
    category="reading",
    schedule_template="{minute} {hour} * * {dow}",
    prompt_template=_platform.DIGEST_PROMPT,
    slots=_platform.DIGEST_SLOTS,
    deliver_default="origin",
    tags=("rss", "digest", "daily"),
)

__all__ = [
    "RssParams",
    "plugin",
    "rss_reader",
    "run_rss_command",
    "_handle",
    "_parse",
]
