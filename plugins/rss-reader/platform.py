"""RSS Reader automation blueprint and digest rendering for Eva.

The retired community plugin also hooked Telegram and Discord's existing adapters to
post a digest with inline Save / Open / Mute buttons. Eva's public SDK has no seam for
attaching handlers to a core platform adapter (``Platform``/``PlatformAdapter`` adds a
new transport, not an extension of Telegram or Discord), and no API to send an inline
keyboard from a slash command. That bridge is therefore dropped: ``/rss digest-post``
posts the rendered plain-text digest into the current chat through ``session.post`` or
returns it as the command reply. The automation blueprint is declared through the SDK
(``plugin.blueprint``) and keeps its ``rss-reader:daily-digest`` name.
"""

from __future__ import annotations

import json
from typing import Any

from hermes_sdk.services import BlueprintSlot

#: Articles in one posted digest.
MAX_ARTICLES = 12

DIGEST_SLOTS: tuple[BlueprintSlot, ...] = (
    BlueprintSlot(
        name="time",
        type="time",
        label="What time should the digest arrive?",
        default="08:30",
        help="24h local time, for example 08:30",
    ),
    BlueprintSlot(
        name="recurrence",
        type="enum",
        label="Which days?",
        default="everyday",
        options=("everyday", "weekdays", "weekends"),
        help="everyday, weekdays, or weekends",
    ),
    BlueprintSlot(
        name="scope",
        type="enum",
        label="Which articles?",
        default="unread",
        options=("unread", "saved", "all"),
        help="unread, saved, or all articles",
    ),
    BlueprintSlot(
        name="feed",
        type="text",
        label="Limit to one feed or folder",
        default="all subscriptions",
        help="A feed or folder name, or 'all subscriptions' for everything",
    ),
    BlueprintSlot(
        name="deliver",
        type="enum",
        label="Where to deliver?",
        default="origin",
        options=("origin", "local", "telegram", "discord", "email"),
        strict=False,
        help="origin = the chat you set this up from, or any connected platform",
    ),
)

DIGEST_PROMPT = (
    "Build an RSS digest from the user's RSS Reader subscriptions. "
    "Use the rss_reader tool with action=list_articles, view={scope}, limit 40. "
    "The feed or folder filter is set to \"{feed}\"; when it is anything other "
    "than \"all subscriptions\", pass folder=\"{feed}\" to the tool as well. "
    "Group the top stories by feed, one line per story with its link, then "
    "close with a one-sentence pick of what to read first. Skip muted topics "
    "and keep the whole digest under 500 words. If the rss_reader tool is not "
    "available because Eva tools are not registered, tell the user to turn "
    "on Register Eva Tools in RSS Reader settings and stop."
)


def parse_articles(raw: str) -> list[dict[str, Any]]:
    """Pull the article list out of a bridge result, tolerating shapes."""
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    payload = data
    if isinstance(payload, dict):
        for key in ("result", "data", "payload"):
            if isinstance(payload.get(key), (dict, list)):
                payload = payload[key]
                break
    articles = payload.get("articles") if isinstance(payload, dict) else payload
    if not isinstance(articles, list):
        return []
    return [row for row in articles if isinstance(row, dict)]


def render_digest(articles: list[dict[str, Any]], scope: str) -> str:
    """Render the plain-text digest posted by ``/rss digest-post``."""
    shown = articles[:MAX_ARTICLES]
    lines = [
        f"RSS digest ({scope}, {len(articles)} article{'s' if len(articles) != 1 else ''})",
        "",
    ]
    for row in shown:
        title = str(row.get("title") or "Untitled").strip() or "Untitled"
        feed = str(row.get("feed") or "").strip()
        url = str(row.get("url") or "").strip()
        grade = str(row.get("grade") or "").strip()
        head = f"- {title}" + (f" [{grade}]" if grade else "") + (f" ({feed})" if feed else "")
        lines.append(head)
        if url:
            lines.append(f"  {url}")
    hidden = len(articles) - len(shown)
    if hidden > 0:
        lines.append("")
        lines.append(f"...and {hidden} more in RSS Reader.")
    return "\n".join(lines)


__all__ = ["DIGEST_PROMPT", "DIGEST_SLOTS", "MAX_ARTICLES", "parse_articles", "render_digest"]
