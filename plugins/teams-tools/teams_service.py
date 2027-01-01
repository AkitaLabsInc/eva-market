"""Microsoft Teams workspace operations over the Graph client."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any

from .graph import GraphClient, GraphError

_TAG = re.compile(r"<[^>]+>")
_BREAK = re.compile(r"<br\s*/?>|</p>|</div>", re.IGNORECASE)


def plain_text(body: Any) -> str:
    """Graph message body → plain text (HTML tags stripped, entities decoded)."""
    if not isinstance(body, dict):
        return ""
    content = str(body.get("content") or "")
    if str(body.get("contentType") or "").lower() == "html":
        content = _BREAK.sub("\n", content)
        content = _TAG.sub("", content)
        content = html.unescape(content)
    return content.strip()


def list_teams(client: GraphClient) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    url = "/teams?$select=id,displayName,description&$top=100"
    pages = 0
    while url and pages < 10 and len(rows) < 500:
        data = client.get(url) or {}
        for item in data.get("value") or []:
            rows.append({"id": item.get("id"), "name": item.get("displayName"),
                         "description": item.get("description")})
        url = data.get("@odata.nextLink")
        pages += 1
    return rows


def resolve_team(client: GraphClient, reference: str) -> dict[str, Any]:
    ref = str(reference or "").strip()
    teams = list_teams(client)
    for team in teams:
        if team["id"] == ref:
            return team
    matches = [t for t in teams if (t["name"] or "").lower() == ref.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise GraphError(
            f"No Microsoft Team matched {ref!r}. Use teams_list to see the teams the app can read.",
            reason="not_found",
        )
    shown = ", ".join(m["name"] or "" for m in matches[:5])
    raise GraphError(f"{ref!r} matches more than one team: {shown}. Use the team id.", reason="ambiguous")


def list_channels(client: GraphClient, team_id: str) -> list[dict[str, Any]]:
    data = client.get(f"/teams/{team_id}/channels?$select=id,displayName,description,membershipType&$top=100") or {}
    return [
        {"id": item.get("id"), "name": item.get("displayName"),
         "description": item.get("description"), "type": item.get("membershipType")}
        for item in data.get("value") or []
    ]


def resolve_channel(client: GraphClient, team_id: str, reference: str) -> dict[str, Any]:
    ref = str(reference or "").strip()
    channels = list_channels(client, team_id)
    for channel in channels:
        if channel["id"] == ref:
            return channel
    matches = [c for c in channels if (c["name"] or "").lower() == ref.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        names = ", ".join(c["name"] or "" for c in channels[:20])
        raise GraphError(f"No channel {ref!r} in that team. Channels: {names or '(none)'}.", reason="not_found")
    raise GraphError(f"{ref!r} matches more than one channel; use the channel id.", reason="ambiguous")


def _row(message: dict[str, Any]) -> dict[str, Any]:
    sender = ((message.get("from") or {}).get("user") or {}).get("displayName")
    if not sender:
        sender = ((message.get("from") or {}).get("application") or {}).get("displayName") or "system"
    body = message.get("body") or {}
    return {
        "id": message.get("id"),
        "created": message.get("createdDateTime") or "",
        "from": sender,
        "text": plain_text(body),
        "content_type": body.get("contentType"),
        "reply_to": message.get("replyToId"),
        "importance": message.get("importance"),
        "web_url": message.get("webUrl"),
    }


def list_messages(client: GraphClient, team_id: str, channel_id: str, *, top: int = 25,
                  since: str | None = None) -> list[dict[str, Any]]:
    top = max(1, min(int(top), 200))
    data = client.get(f"/teams/{team_id}/channels/{channel_id}/messages?$top={top}") or {}
    rows: list[dict[str, Any]] = []
    for message in data.get("value") or []:
        row = _row(message)
        if since and (row["created"] or "") < since:
            continue
        rows.append(row)
    rows.sort(key=lambda r: r.get("created") or "")
    return rows


def send_message(client: GraphClient, team_id: str, channel_id: str, text: str,
                 reply_to: str | None = None) -> dict[str, Any]:
    payload = {"body": {"contentType": "text", "content": text}}
    path = f"/teams/{team_id}/channels/{channel_id}/messages"
    if reply_to:
        path += f"/{reply_to}/replies"
    data = client.post(path, payload) or {}
    return {"id": data.get("id"), "created": data.get("createdDateTime"), "web_url": data.get("webUrl")}


def export_markdown(rows: list[dict[str, Any]], title: str) -> str:
    """Day-grouped Markdown (UTC) ready for the minutes plugin's chat-log parser."""
    lines = [f"# {title} ({len(rows)} messages)", ""]
    current_day = None
    for row in rows:
        created = row.get("created") or ""
        try:
            moment = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone(timezone.utc)
            day, clock = moment.strftime("%Y-%m-%d"), moment.strftime("%H:%M")
        except ValueError:
            day, clock = created[:10], created[11:16]
        if day != current_day:
            if current_day is not None:
                lines.append("")
            lines.append(f"## {day}")
            lines.append("")
            current_day = day
        text = " ".join(str(row.get("text") or "").split())
        lines.append(f"- {clock} {row.get('from') or 'unknown'}: {text}")
    return "\n".join(lines).rstrip() + "\n"
