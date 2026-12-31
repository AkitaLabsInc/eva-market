"""Teams outbound delivery (meeting-summary writer) for the Teams pipeline plugin.

Delivers a meeting summary to Teams through an incoming webhook (markdown text) or Microsoft Graph
(an HTML message in a chat or channel), using the plugin's own ``services.http`` and Graph client.
Delivery targets come from the pipeline's ``teams_delivery`` setting, with the declared ``TEAMS_*``
environment values as fallbacks (``TEAMS_DELIVERY_MODE``, ``TEAMS_INCOMING_WEBHOOK_URL``,
``TEAMS_GRAPH_ACCESS_TOKEN``, ``TEAMS_TEAM_ID``, ``TEAMS_CHANNEL_ID``, ``TEAMS_CHAT_ID``).
"""

from __future__ import annotations

import asyncio
import html
from typing import Any, Optional
from urllib.parse import quote

from hermes_sdk import HttpError

from .graph_auth import MicrosoftGraphTokenProvider
from .graph_client import MicrosoftGraphClient
from .pipeline import TeamsPipelineSinkError, _error_detail

# Env fallbacks for delivery config keys, applied only where nothing else set the key.
_ENV_KEYS = {"delivery_mode": "TEAMS_DELIVERY_MODE", "incoming_webhook_url": "TEAMS_INCOMING_WEBHOOK_URL",
             "access_token": "TEAMS_GRAPH_ACCESS_TOKEN", "team_id": "TEAMS_TEAM_ID",
             "channel_id": "TEAMS_CHANNEL_ID", "chat_id": "TEAMS_CHAT_ID"}
# The keys that name a delivery destination (any one of them makes the configured block authoritative).
_TARGET_KEYS = ("incoming_webhook_url", "chat_id", "team_id", "channel_id")

# (heading, payload attribute); the English copy mirrors core's Teams summary strings.
_LIST_SECTIONS = (("Key decisions", "key_decisions"), ("Action items", "action_items"), ("Risks", "risks"))


def _parse_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


class _StaticAccessTokenProvider:
    """Minimal token-provider shim so outbound Graph delivery can reuse the shared client."""

    def __init__(self, access_token: str) -> None:
        self._access_token = str(access_token or "").strip()

    async def get_access_token(self, *, force_refresh: bool = False) -> str:
        if not self._access_token:
            raise ValueError("TEAMS_GRAPH_ACCESS_TOKEN is required for graph delivery mode.")
        return self._access_token

    def clear_cache(self) -> None:
        return None


class TeamsSummaryWriter:
    """Deliver a meeting summary to Teams via incoming webhook or Graph."""

    def __init__(self, services: Any, *, graph_client: Any | None = None) -> None:
        # Graph delivery needs a Graph client: *graph_client*, or one built from the resolved
        # access token ("" = the profile's app-only MSGRAPH_* credentials).
        self.services = services
        self._graph_client = graph_client

    async def write_summary(self, payload: Any, config: dict[str, Any] | None, existing_record: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        merged = self._resolve_delivery_config(config)
        if existing_record and not _parse_bool(merged.get("force_resend"), default=False):
            return dict(existing_record)
        mode = str(merged.get("delivery_mode") or merged.get("mode") or "").strip().lower()
        if not mode and merged.get("incoming_webhook_url"):
            mode = "incoming_webhook"
        elif not mode and (merged.get("chat_id") or (merged.get("team_id") and merged.get("channel_id"))):
            mode = "graph"
        if mode == "incoming_webhook":
            return await self._write_summary_via_incoming_webhook(payload, merged)
        if mode == "graph":
            return await self._write_summary_via_graph(payload, merged)
        raise TeamsPipelineSinkError("Teams delivery_mode must be 'incoming_webhook' or 'graph'.")

    def _resolve_delivery_config(self, config: dict[str, Any] | None) -> dict[str, Any]:
        merged: dict[str, Any] = {key: value for key, value in dict(config or {}).items() if value is not None}
        # `mode` and `delivery_mode` are two spellings of one choice; a configured one wins over the env.
        if merged.get("mode") and not merged.get("delivery_mode"):
            merged["delivery_mode"] = merged["mode"]
        elif merged.get("delivery_mode") and not merged.get("mode"):
            merged["mode"] = merged["delivery_mode"]
        has_target = any(str(merged.get(key) or "").strip() for key in _TARGET_KEYS) or bool(merged.get("incoming_webhook_urls"))
        for key, env in _ENV_KEYS.items():
            if merged.get(key):
                continue
            # A configured target is the whole target: the TEAMS_* values only fill an empty config,
            # so an env chat_id cannot outrank a configured channel (and vice versa).
            if has_target and key != "access_token":
                continue
            value = self.services.secrets.get(env) if self.services is not None else None
            if value and str(value).strip():
                merged[key] = str(value).strip()
        if merged.get("delivery_mode") and not merged.get("mode"):
            merged["mode"] = merged["delivery_mode"]
        return merged

    async def _write_summary_via_incoming_webhook(self, payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        webhook_url = str(config.get("incoming_webhook_url") or "").strip()
        if not webhook_url:
            raise TeamsPipelineSinkError("TEAMS_INCOMING_WEBHOOK_URL is required for incoming_webhook mode.")
        body = {"text": self._render_summary_markdown(payload)}
        try:
            response = await asyncio.to_thread(
                self.services.http.request, "POST", webhook_url, json=body, timeout=20.0)
        except HttpError as exc:
            raise TeamsPipelineSinkError(f"Teams webhook delivery failed: {exc}") from exc
        if not 200 <= response.status < 300:
            raise TeamsPipelineSinkError(
                f"Teams webhook delivery failed with HTTP {response.status}: {_error_detail(response)}")
        return {"delivery_mode": "incoming_webhook", "webhook_url": webhook_url,
                "status_code": response.status, "delivered": True}

    async def _write_summary_via_graph(self, payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        graph_client = self._build_graph_client(config)
        chat_id = str(config.get("chat_id") or "").strip()
        if chat_id:
            path = f"/chats/{quote(chat_id, safe='')}/messages"
            target = {"target_type": "chat", "chat_id": chat_id}
        else:
            team_id = str(config.get("team_id") or "").strip()
            channel_id = str(config.get("channel_id") or "").strip()
            if not team_id or not channel_id:
                raise TeamsPipelineSinkError("Graph delivery mode requires chat_id, or both team_id and channel_id.")
            path = f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/messages"
            target = {"target_type": "channel", "team_id": team_id, "channel_id": channel_id}
        try:
            response = await graph_client.post_json(
                path, json_body={"body": {"contentType": "html", "content": self._render_summary_html(payload)}})
        except Exception as exc:
            raise TeamsPipelineSinkError(f"Teams Graph delivery failed: {exc}") from exc
        return {"delivery_mode": "graph", **target, "message_id": (response or {}).get("id"),
                "web_url": (response or {}).get("webUrl")}

    def _build_graph_client(self, config: dict[str, Any]) -> Any:
        if self._graph_client is not None:
            return self._graph_client
        token = str(config.get("access_token") or "").strip()
        provider: Any = _StaticAccessTokenProvider(token) if token else MicrosoftGraphTokenProvider.from_services(self.services)
        return MicrosoftGraphClient(provider, http=self.services.http)

    def _render_summary_markdown(self, payload: Any) -> str:
        summary = self._text(getattr(payload, "summary", None), "No summary available.")
        lines = [f"**{self._title(payload)}**", "", f"Summary: {summary}"]
        for heading, attr in _LIST_SECTIONS:
            lines += ["", f"{heading}:", *self._bullet_lines(getattr(payload, attr, None))]
        return "\n".join(lines)

    def _render_summary_html(self, payload: Any) -> str:
        summary = html.escape(self._text(getattr(payload, "summary", None), "No summary available."))
        blocks = [f"<h2>{html.escape(self._title(payload))}</h2>", "<h3>Summary</h3>", f"<p>{summary}</p>"]
        for heading, attr in _LIST_SECTIONS:
            rendered = "".join(f"<li>{html.escape(str(item))}</li>" for item in (getattr(payload, attr, None) or []) if str(item).strip())
            blocks += [f"<h3>{html.escape(heading)}</h3>",
                       f"<ul>{rendered}</ul>" if rendered else "<p>None</p>"]
        return "".join(blocks)

    @staticmethod
    def _title(payload: Any) -> str:
        if title := getattr(payload, "title", None):
            return str(title)
        meeting_ref = getattr(payload, "meeting_ref", None)
        meeting_id = (getattr(meeting_ref, "meeting_id", None) if meeting_ref else None)
        return f"Meeting {meeting_id or 'summary'}"

    @staticmethod
    def _text(value: Any, default: str) -> str:
        return str(value or "").strip() or default

    @classmethod
    def _bullet_lines(cls, values: Any) -> list[str]:
        return [f"- {str(item).strip()}" for item in (values or []) if str(item).strip()] or ["- None"]
