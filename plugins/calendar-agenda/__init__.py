"""Calendar Agenda for Eva: today's Google Calendar agenda, with outcomes.

Surfaces (all backed by the same core in ``agenda.py``):

- tools ``calendar_agenda_list_today`` and ``calendar_agenda_set_state``
  in toolset ``calendar_agenda``;
- HTTP routes ``GET /today`` and ``PATCH /events/{event_id}/state`` mounted
  under ``/plugins/calendar-agenda``;
- CLI ``eva calendar-agenda login|status|logout`` for the Google sign-in.

The plugin declares its own Google OAuth client in ``plugin.yaml`` and every
Calendar call goes through ``services.oauth`` — no token ever reaches this
code.
"""

from __future__ import annotations

import json
import logging
from typing import Literal

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    OAuthError,
    Plugin,
    Services,
    ToolCall,
    ToolParams,
)
from hermes_sdk.platform import RouteRequest, RouteResponse
from pydantic import BaseModel, Field, ValidationError

from . import agenda as _core
from . import handlers as _handlers

logger = logging.getLogger(__name__)

plugin = Plugin()

TOOLSET = "calendar_agenda"
OAUTH_CLIENT = "google"
CLIENT_ID_ENV = "CALENDAR_AGENDA_GOOGLE_CLIENT_ID"
CLIENT_SECRET_ENV = "CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET"


# ── tool inputs ───────────────────────────────────────────────────────────────


class SetStateParams(ToolParams, extra="ignore"):
    event_id: str = Field(
        description="Exact Google Calendar event ID, as returned by calendar_agenda_list_today.",
    )
    outcome: Literal["done", "interrupted", "cancelled", "skipped"] = Field(
        description="What happened to the planned activity. Keeping the time block "
        "is separate: use keep_slot for that.",
    )
    keep_slot: bool = Field(
        description="True keeps the scheduled time block exactly as planned; "
        "false releases the slot (shortening the end where that is safe).",
    )
    actual_end: str | None = Field(
        default=None,
        description="Optional ISO 8601 timestamp with timezone offset saying when "
        "the work actually ended. Defaults to the current time.",
    )


# ── model-callable tools ──────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="🗓️", summary="Read today's Google Calendar agenda")
def calendar_agenda_list_today(ctx: ToolCall) -> object:
    """Read today's agenda on the primary Google Calendar (Asia/Tokyo day).

    Returns the date, timezone and each event's id, summary, start, end,
    allDay flag, recorded state (result / keepSlot / updatedAt),
    hasAttendees and timeChangeAllowed. Event descriptions and locations
    are deliberately not included.
    """
    return _handlers.today(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗓️",
    summary="Record a Google Calendar event's outcome and slot state",
)
def calendar_agenda_set_state(ctx: ToolCall, args: SetStateParams) -> object:
    """Record what happened to one specific event. Call only when the user asks
    for a state change on that event.

    ``outcome`` (done, interrupted, cancelled, skipped) and ``keep_slot``
    are independent: keep_slot=true freezes the scheduled block,
    keep_slot=false releases it. For a personal event owned by the user with
    no guests, releasing shortens the end to actual_end (or now) when that
    moment lies inside the event; the original end is saved privately and
    restored by a later keep_slot=true. Guest, shared, all-day and
    not-clearly-owned events never have their times changed — only their
    stored record is updated. Titles and Calendar status are never touched,
    and the update is verified by re-reading the event before succeeding.
    """
    return _handlers.record_state(ctx.services, args.model_dump(exclude_none=True))


# ── HTTP routes ───────────────────────────────────────────────────────────────


class StateUpdate(BaseModel):
    outcome: Literal["done", "interrupted", "cancelled", "skipped"]
    keep_slot: bool
    actual_end: str | None = None


def _reply(status: int, payload: object) -> RouteResponse:
    return RouteResponse(
        status=status,
        body=json.dumps(payload, ensure_ascii=False, default=str),
        content_type="application/json",
    )


@plugin.http_route("GET", "/today")
def calendar_agenda_today_route(services: Services, request: RouteRequest) -> RouteResponse:
    """Today's agenda as JSON; a generic 503 (no internals leaked) on failure."""
    try:
        return _reply(200, _core.load_agenda(services=services))
    except (Exception, SystemExit) as exc:
        logger.error("Calendar Agenda read failed (%s)", type(exc).__name__)
        return _reply(503, {"detail": "Google Calendar is temporarily unavailable"})


@plugin.http_route("PATCH", "/events/{event_id}/state")
def calendar_agenda_update_state_route(
    services: Services, request: RouteRequest
) -> RouteResponse:
    """State update as JSON. Body: ``{outcome, keep_slot, actual_end?}``."""
    event_id = request.params.get("event_id", "")
    try:
        body = StateUpdate.model_validate_json(request.body or b"{}")
    except ValidationError as exc:
        return _reply(422, {"detail": exc.errors(include_url=False, include_context=False)})
    try:
        result = _core.write_state(
            event_id=event_id,
            outcome=body.outcome,
            keep_slot=body.keep_slot,
            actual_end=body.actual_end,
            services=services,
        )
        return _reply(200, result)
    except ValueError as exc:
        return _reply(400, {"detail": str(exc)})
    except (Exception, SystemExit) as exc:
        logger.error("Calendar Agenda update failed (%s)", type(exc).__name__)
        return _reply(503, {"detail": "Calendar state update failed"})


# ── CLI: eva calendar-agenda login|status|logout ──────────────────────────────

_SETUP_TEXT = (
    "Calendar Agenda signs in with a Google OAuth client of your own.\n"
    "  1. In the Google Cloud Console, enable the Google Calendar API and set\n"
    "     up the OAuth consent screen (External); add your own account as a\n"
    "     test user.\n"
    "  2. Credentials -> Create credentials -> OAuth client ID -> Desktop app.\n"
    "  3. Run: eva calendar-agenda login --client-id <id> --client-secret <secret>\n"
    "The two values are stored as CALENDAR_AGENDA_GOOGLE_CLIENT_ID and\n"
    "CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET in this profile's .env."
)


def _read_secret(services: Services, name: str) -> str:
    try:
        return str(services.secrets.get(name) or "").strip()
    except Exception:
        return ""


def _store_secret(ctx: CliContext, name: str, value: str) -> None:
    try:
        ctx.services.secrets.set(name, value)
    except Exception as exc:
        ctx.echo(f"Could not save {name}: {exc}", style="warning")
        return
    ctx.echo(f"Saved {name} to {ctx.services.secrets.location()}.")


def _do_login(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    client_id = str(args.get("client_id") or "").strip()
    client_secret = str(args.get("client_secret") or "").strip()
    if client_id:
        _store_secret(ctx, CLIENT_ID_ENV, client_id)
    if client_secret:
        _store_secret(ctx, CLIENT_SECRET_ENV, client_secret)
    if not _read_secret(services, CLIENT_ID_ENV) or not _read_secret(
        services, CLIENT_SECRET_ENV
    ):
        return CliResult(_SETUP_TEXT, 1)
    timeout = args.get("timeout")
    try:
        status = services.oauth.sign_in(
            OAUTH_CLIENT,
            open_browser=not bool(args.get("no_browser")),
            timeout=float(timeout) if timeout is not None else None,
        )
    except OAuthError as exc:
        return CliResult(f"Calendar Agenda sign-in failed: {exc}", 1)
    if not status.signed_in:
        return CliResult(f"Calendar Agenda sign-in did not complete ({status.state}).", 1)
    return CliResult("Calendar Agenda: signed in.", 0)


def _show_status(ctx: CliContext) -> CliResult:
    status = ctx.services.oauth.status(OAUTH_CLIENT)
    lines = [
        f"calendar-agenda: {status.state}" + (" (signed in)" if status.signed_in else "")
    ]
    if status.scopes:
        lines.append(f"  scopes: {' '.join(status.scopes)}")
    if status.expires_at:
        lines.append(f"  expires_at: {status.expires_at}")
    if status.refreshable:
        lines.append("  refreshable: yes")
    if status.revoked_reason:
        lines.append(f"  revoked: {status.revoked_reason}")
    return CliResult("\n".join(lines), 0)


def _do_logout(ctx: CliContext) -> CliResult:
    removed = ctx.services.oauth.sign_out(OAUTH_CLIENT)
    text = (
        "Logged out of Calendar Agenda."
        if removed
        else "No Calendar Agenda sign-in to remove."
    )
    return CliResult(text, 0)


@plugin.cli_command(
    "calendar-agenda",
    "Google Calendar Agenda sign-in: login, status or logout",
    arguments=(
        CliArgument(
            "action",
            help="login (default), status or logout",
            choices=("login", "status", "logout"),
            default="login",
            optional=True,
        ),
        CliArgument(
            "--client-id",
            help="Google Cloud OAuth client ID (stored as CALENDAR_AGENDA_GOOGLE_CLIENT_ID)",
        ),
        CliArgument(
            "--client-secret",
            help="Google Cloud OAuth client secret (stored as CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET)",
        ),
        CliArgument("--no-browser", flag=True, help="Do not open a browser automatically"),
        CliArgument("--timeout", kind=float, help="Sign-in timeout in seconds"),
    ),
)
def calendar_agenda_cli(ctx: CliContext, args) -> CliResult:
    action = str(args.get("action") or "login").strip().lower()
    if action == "login":
        return _do_login(ctx, args)
    if action == "status":
        return _show_status(ctx)
    return _do_logout(ctx)


__all__ = [
    "CLIENT_ID_ENV",
    "CLIENT_SECRET_ENV",
    "OAUTH_CLIENT",
    "TOOLSET",
    "SetStateParams",
    "StateUpdate",
    "calendar_agenda_cli",
    "calendar_agenda_list_today",
    "calendar_agenda_set_state",
    "calendar_agenda_today_route",
    "calendar_agenda_update_state_route",
    "plugin",
]
