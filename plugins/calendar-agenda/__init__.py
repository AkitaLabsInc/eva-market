"""Calendar Agenda for Eva — today's Google Calendar agenda and per-event outcome state.

Two agent tools (toolset ``calendar_agenda``) plus two API routes under
``/plugins/calendar-agenda``:

- ``calendar_agenda_list_today`` / ``GET /today`` read today's primary-calendar
  agenda in Asia/Tokyo (IDs, titles, times and the recorded outcome/slot state;
  never descriptions or locations).
- ``calendar_agenda_set_state`` / ``PATCH /events/{event_id}/state`` record the
  two-axis state in the event's private extended properties and make the guarded
  end-time adjustment.

Sign-in belongs to Eva's OAuth service: the ``oauth:`` block in ``plugin.yaml``
declares the ``google`` client, and every Calendar call goes through
``services.oauth.request`` — the plugin never sees a token. ``eva calendar-agenda
login|status|logout`` drives the sign-in; ``eva auth add calendar-agenda:google``
works too.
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

from . import calendar_agenda_service as _service
from . import tools as _tools

logger = logging.getLogger(__name__)

plugin = Plugin()

TOOLSET = "calendar_agenda"
OAUTH_CLIENT = "google"
CLIENT_ID_ENV = "CALENDAR_AGENDA_GOOGLE_CLIENT_ID"
CLIENT_SECRET_ENV = "CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET"


# ── model inputs (the old tool JSON schema as strict grouped parameters) ──────


class SetStateParams(ToolParams, extra="ignore"):
    event_id: str = Field(
        description="Exact Google Calendar event ID from calendar_agenda_list_today.",
    )
    outcome: Literal["done", "interrupted", "cancelled", "skipped"] = Field(
        description="What happened to the planned activity; 'frozen' is represented separately by keep_slot=true.",
    )
    keep_slot: bool = Field(
        description="True to preserve the scheduled time block (凍結); false to release it where safe.",
    )
    actual_end: str | None = Field(
        default=None,
        description="Optional ISO 8601 timestamp with timezone offset for when work actually ended; defaults to now.",
    )


# ── tools (toolset name kept: `calendar_agenda`, tool names unchanged) ───────


@plugin.tool(toolset=TOOLSET, emoji="🗓️", summary="Read today's Google Calendar agenda")
def calendar_agenda_list_today(ctx: ToolCall) -> object:
    """Read today's Google Calendar agenda in Asia/Tokyo. Returns event IDs, titles,
    times and the Eva outcome/slot state; it does not return descriptions or locations."""
    return _tools._handle_list_today(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🗓️", summary="Record a Google Calendar event's outcome and slot state")
def calendar_agenda_set_state(ctx: ToolCall, args: SetStateParams) -> object:
    """Record a Google Calendar event's result and whether its schedule slot should remain as two
    independent state fields. Use only when the user requests a state change for a specific event.
    Results: done, interrupted, cancelled, skipped. 'Frozen' means keep_slot=true.
    For a personal event owned by the user, keep_slot=false shortens the event end to actual_end
    (or the current time if omitted) only if that time is inside the remaining timed interval; the
    original end is saved and can be restored by setting keep_slot=true later. Events with guests,
    all-day events, or events not clearly owned by the user never have their calendar times changed;
    their private Eva state alone is updated. The visible title and Google event status are never changed."""
    return _tools._handle_set_state(ctx.services, args.model_dump(exclude_none=True))


# ── API routes (mounted under /plugins/calendar-agenda on the API server) ────


class StateUpdate(BaseModel):
    outcome: Literal["done", "interrupted", "cancelled", "skipped"]
    keep_slot: bool
    actual_end: str | None = None


def _json_response(status: int, payload: object) -> RouteResponse:
    return RouteResponse(
        status=status,
        body=json.dumps(payload, ensure_ascii=False, default=str),
        content_type="application/json",
    )


@plugin.http_route("GET", "/today")
def calendar_agenda_today_route(services: Services, request: RouteRequest) -> RouteResponse:
    """Today's agenda with state; 503 with a generic message on failure."""
    try:
        return _json_response(200, _service.list_today_events(services=services))
    except (Exception, SystemExit) as exc:
        logger.error("Calendar Agenda read failed (%s)", type(exc).__name__)
        return _json_response(503, {"detail": "Google Calendar is temporarily unavailable"})


@plugin.http_route("PATCH", "/events/{event_id}/state")
def calendar_agenda_update_state_route(services: Services, request: RouteRequest) -> RouteResponse:
    """Same state update as the tool (body: {outcome, keep_slot, actual_end?})."""
    event_id = request.params.get("event_id", "")
    try:
        body = StateUpdate.model_validate_json(request.body or b"{}")
    except ValidationError as exc:
        return _json_response(422, {"detail": exc.errors(include_url=False, include_context=False)})
    try:
        result = _service.set_event_state(
            event_id=event_id,
            outcome=body.outcome,
            keep_slot=body.keep_slot,
            actual_end=body.actual_end,
            services=services,
        )
        return _json_response(200, result)
    except ValueError as exc:
        return _json_response(400, {"detail": str(exc)})
    except (Exception, SystemExit) as exc:
        logger.error("Calendar Agenda update failed (%s)", type(exc).__name__)
        return _json_response(503, {"detail": "Calendar state update failed"})


# ── CLI: eva calendar-agenda login|status|logout ──────────────────────────────

_SETUP_HELP = (
    "Calendar Agenda needs a Google Cloud OAuth client of your own first.\n"
    "  1. In Google Cloud Console, enable the Google Calendar API and configure the\n"
    "     OAuth consent screen (External); add your own account as a test user.\n"
    "  2. Credentials -> Create credentials -> OAuth client ID -> Desktop app.\n"
    "  3. Run: eva calendar-agenda login --client-id <id> --client-secret <secret>\n"
    "The values are saved as CALENDAR_AGENDA_GOOGLE_CLIENT_ID and\n"
    "CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET in your profile's .env."
)


def _secret(services: Services, name: str) -> str:
    try:
        return str(services.secrets.get(name) or "").strip()
    except Exception:
        return ""


def _save_secret(ctx: CliContext, name: str, value: str) -> None:
    try:
        ctx.services.secrets.set(name, value)
    except Exception as exc:  # admin pin, or a name Eva owns: say what happened, do not continue silently
        ctx.echo(f"Could not save {name}: {exc}", style="warning")
        return
    ctx.echo(f"Saved {name} to {ctx.services.secrets.location()}.")


def _login(ctx: CliContext, args: dict) -> CliResult:
    services = ctx.services
    client_id = str(args.get("client_id") or "").strip()
    client_secret = str(args.get("client_secret") or "").strip()
    if client_id:
        _save_secret(ctx, CLIENT_ID_ENV, client_id)
    if client_secret:
        _save_secret(ctx, CLIENT_SECRET_ENV, client_secret)
    if not _secret(services, CLIENT_ID_ENV) or not _secret(services, CLIENT_SECRET_ENV):
        return CliResult(_SETUP_HELP, 1)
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


def _status(ctx: CliContext) -> CliResult:
    status = ctx.services.oauth.status(OAUTH_CLIENT)
    lines = [f"calendar-agenda: {status.state}" + (" (signed in)" if status.signed_in else "")]
    if status.scopes:
        lines.append(f"  scopes: {' '.join(status.scopes)}")
    if status.expires_at:
        lines.append(f"  expires_at: {status.expires_at}")
    if status.refreshable:
        lines.append("  refreshable: yes")
    if status.revoked_reason:
        lines.append(f"  revoked: {status.revoked_reason}")
    return CliResult("\n".join(lines), 0)


def _logout(ctx: CliContext) -> CliResult:
    removed = ctx.services.oauth.sign_out(OAUTH_CLIENT)
    return CliResult("Logged out of Calendar Agenda." if removed else "No Calendar Agenda sign-in to remove.", 0)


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
        CliArgument("--client-id", help="Google Cloud OAuth client ID (saved as CALENDAR_AGENDA_GOOGLE_CLIENT_ID)"),
        CliArgument(
            "--client-secret",
            help="Google Cloud OAuth client secret (saved as CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET)",
        ),
        CliArgument("--no-browser", flag=True, help="Do not open a browser automatically"),
        CliArgument("--timeout", kind=float, help="Sign-in timeout in seconds"),
    ),
)
def calendar_agenda_cli(ctx: CliContext, args) -> CliResult:
    action = str(args.get("action") or "login").strip().lower()
    if action == "login":
        return _login(ctx, args)
    if action == "status":
        return _status(ctx)
    return _logout(ctx)


__all__ = [
    "CLIENT_ID_ENV",
    "CLIENT_SECRET_ENV",
    "OAUTH_CLIENT",
    "SetStateParams",
    "StateUpdate",
    "TOOLSET",
    "calendar_agenda_cli",
    "calendar_agenda_list_today",
    "calendar_agenda_set_state",
    "calendar_agenda_today_route",
    "calendar_agenda_update_state_route",
    "plugin",
]
