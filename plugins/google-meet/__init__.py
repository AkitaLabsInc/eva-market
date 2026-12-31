"""Google Meet for Eva — join a Meet call, transcribe it, optionally speak, follow up.

A headless Chromium joins the URL, enables live captions and scrapes them into a transcript.
The browser is driven through Playwright on Linux/macOS/Windows and through Selenium + the system
ChromeDriver on NetBSD/FreeBSD (where Playwright has no wheels). Realtime mode adds agent speech
(OpenAI Realtime + virtual audio device); remote nodes run the bot on another machine.
Explicit-by-design: only joins ``https://meet.google.com/`` URLs passed in — no calendar
scanning, auto-dial or consent announcement.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

from hermes_sdk import (
    CliArgument, CliContext, CliResult, HookContext, Plugin, ToolCall, ToolParams, session,
)
from hermes_sdk.hooks import SessionClosing
from pydantic import Field

from . import cli as _cli
from . import process_manager as pm
from . import tools as _t

logger = logging.getLogger(__name__)
plugin = Plugin()

TOOLSET = "google_meet"


def _available() -> bool:
    return _t.check_meet_requirements()


# ── model inputs (the 0.6.0 tool JSON schemas as typed parameters) ────────────

class JoinParams(ToolParams, extra="ignore"):
    url: str = Field(description="Full https://meet.google.com/... URL. Required.")
    mode: Literal["transcribe", "realtime"] | None = Field(
        default=None,
        description=("transcribe (default): listen-only, scrape captions. "
                     "realtime: also enable agent speech via meet_say "
                     "(requires an OpenAI Realtime key + platform audio bridge)."),
    )
    guest_name: Optional[str] = Field(
        default=None, description="Display name to use when joining as guest. Omit to use the configured default.")
    duration: Optional[str] = Field(
        default=None, description="Optional max duration before auto-leave (e.g. '30m', '2h', '90s'). "
                                  "Omit to stay until meet_leave is called.")
    headed: Optional[bool] = Field(
        default=None, description="Run Chromium headed instead of headless (debug only). Default false.")
    use_saved_auth: Optional[bool] = Field(
        default=None,
        description=("Opt in to join locally using the Google session saved by `eva meet auth` "
                     "(default false: join as a guest with `guest_name`). When true, the bot appears "
                     "as the user's Google account instead of `guest_name`; fails if no saved auth "
                     "file exists or when `node` is set (remote nodes are not supported yet)."))
    node: Optional[str] = Field(
        default=None,
        description=("Name of a registered remote node to run the bot on (useful when the gateway "
                     "runs on a headless Linux box but the user's Chrome with a signed-in Google "
                     "profile lives on their Mac). Pass 'auto' to use the single registered node. "
                     "Default: run locally. Nodes are approved via `eva meet node approve`."))


class StatusParams(ToolParams, extra="ignore"):
    node: Optional[str] = Field(default=None, description="Registered remote node name, or 'auto'.")


class TranscriptParams(ToolParams, extra="ignore"):
    last: Optional[int] = Field(
        default=None,
        description=("Optional: return only the last N caption lines. Useful for polling during "
                     "a meeting without re-reading the whole transcript."))
    node: Optional[str] = Field(default=None, description="Registered remote node name, or 'auto'.")


class LeaveParams(ToolParams, extra="ignore"):
    node: Optional[str] = Field(default=None, description="Registered remote node name, or 'auto'.")


class SayParams(ToolParams, extra="ignore"):
    text: str = Field(description="Text to speak.")
    node: Optional[str] = Field(default=None, description="Registered remote node name, or 'auto'.")


# ── tools (toolset name kept: `google_meet`) ───────────────────────────────────

@plugin.tool(toolset=TOOLSET, available=_available, emoji="📞", summary="Join a Google Meet call")
def meet_join(ctx: ToolCall, args: JoinParams) -> object:
    """Join a Google Meet call and start scraping live captions into a transcript file. Only
    meet.google.com URLs are accepted; no calendar scanning, no auto-dial. Spawns a headless
    Chromium subprocess that runs in parallel with the agent loop — returns immediately. Poll
    with meet_status and read captions with meet_transcript. Reminder to the agent: you
    should announce yourself in the meeting (there is no automatic consent announcement)."""
    return _t.handle_meet_join(ctx.services, args.model_dump(exclude_none=True),
                               session_id=ctx.session_id or None)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🟢", summary="Google Meet bot status")
def meet_status(ctx: ToolCall, args: StatusParams) -> object:
    """Report the current Meet session state — whether the bot is alive, has joined, is sitting
    in the lobby, number of transcript lines captured, and last-caption timestamp."""
    return _t.handle_meet_status(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📝", summary="Read the Meet transcript")
def meet_transcript(ctx: ToolCall, args: TranscriptParams) -> object:
    """Read the scraped transcript for the active Meet session. Returns
    full transcript unless 'last' is set, in which case returns the last N lines only."""
    return _t.handle_meet_transcript(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="👋", summary="Leave the Meet call")
def meet_leave(ctx: ToolCall, args: LeaveParams) -> object:
    """Leave the active Meet call cleanly, stop caption scraping, and finalize the transcript
    file. Safe to call when no meeting is active — returns an error with a reason."""
    return _t.handle_meet_leave(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🗣️", summary="Speak in the Meet call")
def meet_say(ctx: ToolCall, args: SayParams) -> object:
    """Speak text into the active Meet call. Requires the active meeting to have been joined
    with mode='realtime'. The text is queued to the bot's OpenAI Realtime session; the
    generated audio is streamed into Chrome's fake microphone via a virtual audio device
    (PulseAudio null-sink on Linux/NetBSD/FreeBSD, BlackHole on macOS). Returns immediately —
    the actual speech lags by a couple of seconds."""
    return _t.handle_meet_say(ctx.services, args.model_dump(exclude_none=True))


# ── session cleanup ────────────────────────────────────────────────────────────

def _owns_meeting(services, owner: str, session_id: str) -> bool:
    """Whether the session ending now is the conversation that joined. Compression rotates the
    session id mid-conversation, so the id recorded at join may be another link of the same
    compression chain as the one finalizing. Unknown on either side (a CLI ``eva meet join``,
    a record from before this field) keeps the old behaviour: stop. A lookup that fails raises, and
    the caller leaves the bot running (its ``duration`` and lobby limits still apply)."""
    if not owner or not session_id or owner == session_id:
        return True
    return owner in services.sessions.lineage(session_id)


@plugin.on(session.close)
def leave_on_session_close(ctx: HookContext, event: SessionClosing) -> None:
    """Leave a still-running call when the session that joined it really ends, so we don't orphan a
    headless Chromium (never raises). ``session.close`` is the SDK hook for ``on_session_finalize``:
    it fires when a whole conversation is torn down, not after every turn, so the bot outlives the
    turn that started it."""
    try:
        status = pm.status(ctx.services)
        if (status.get("ok") and status.get("alive")
                and _owns_meeting(ctx.services, status.get("sessionId") or "", event.session_id or "")):
            pm.stop(ctx.services, reason="session ended")
    except Exception as e:  # pragma: no cover — defensive
        logger.debug("google_meet session close cleanup failed: %s", e)


# ── CLI: `eva meet ...` ─────────────────────────────────────────────────────────

@plugin.cli_command("meet", "Google Meet bot (join, transcribe, follow up)")
def meet_cli(ctx: CliContext, args) -> CliResult:
    return _cli.meet_group(ctx, args)


@plugin.cli_command("meet setup", "Preflight: platform, browser backend, chromium, auth")
def meet_setup(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_setup(ctx, args)


@plugin.cli_command(
    "meet install",
    "Install prerequisites (Chromium, optional platform audio tools)",
    arguments=(
        CliArgument("--realtime", flag=True,
                    help="Also install realtime audio tools (pulseaudio-utils on Linux, BlackHole+ffmpeg on macOS, "
                         "PulseAudio on NetBSD/FreeBSD). Installs system packages (apt-get, brew, pkgin, pkg or Adamantium's "
                         "adam apps install) after a prompt."),
        CliArgument("--yes", flag=True, aliases=("-y",),
                    help="Answer yes to all prompts (use with care: system packages get installed without asking)."),
    ),
)
def meet_install(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_install(ctx, args)


@plugin.cli_command("meet auth", "Sign in to Google and save session state")
def meet_auth(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_auth(ctx, args)


@plugin.cli_command(
    "meet join",
    "Join a Meet URL",
    arguments=(
        CliArgument("url", help="https://meet.google.com/..."),
        CliArgument("--guest-name", help="Display name to use when joining as guest"),
        CliArgument("--duration", help="e.g. 30m, 2h, 90s"),
        CliArgument("--headed", flag=True, help="show browser"),
        CliArgument("--mode", choices=("transcribe", "realtime"), default="transcribe",
                    help="transcribe (default, listen-only) or realtime (speak via OpenAI Realtime)"),
        CliArgument("--node", help="remote node name, or 'auto' to use the sole registered node"),
    ),
)
def meet_join_cli(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_join(ctx, args)


@plugin.cli_command("meet status", "Print current Meet bot state")
def meet_status_cli(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_status(ctx, args)


@plugin.cli_command(
    "meet transcript", "Print the scraped transcript",
    arguments=(CliArgument("--last", kind=int, help="only the last N caption lines"),),
)
def meet_transcript_cli(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_transcript(ctx, args)


@plugin.cli_command(
    "meet say", "Speak text in an active realtime meeting",
    arguments=(
        CliArgument("text", help="what to say"),
        CliArgument("--node", help="remote node name, or 'auto' to use the sole registered node"),
    ),
)
def meet_say_cli(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_say(ctx, args)


@plugin.cli_command("meet stop", "Leave the current meeting")
def meet_stop_cli(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_stop(ctx, args)


@plugin.cli_command("meet node", "Manage remote meet node hosts (run/list/approve/remove/status/ping)")
def meet_node_cli(ctx: CliContext, args) -> CliResult:
    return _cli.node_group(ctx, args)


@plugin.cli_command(
    "meet node run", "Start a node server on this machine.",
    arguments=(
        CliArgument("--host", default="0.0.0.0", help="address to listen on (default 0.0.0.0)"),
        CliArgument("--port", kind=int, default=18789, help="port to listen on (default 18789)"),
        CliArgument("--display-name", default="eva-meet-node", help="name reported by ping"),
    ),
)
def meet_node_run(ctx: CliContext, args) -> CliResult:
    return _cli.node_run(ctx, args)


@plugin.cli_command("meet node list", "List approved remote nodes.")
def meet_node_list(ctx: CliContext, args) -> CliResult:
    return _cli.node_list(ctx, args)


@plugin.cli_command(
    "meet node approve", "Register a remote node on the gateway.",
    arguments=(
        CliArgument("name", help="short name to address the node by"),
        CliArgument("url", help="node URL, e.g. ws://host:18789"),
        CliArgument("token", help="the bearer token printed by `eva meet node run`"),
    ),
)
def meet_node_approve(ctx: CliContext, args) -> CliResult:
    return _cli.node_approve(ctx, args)


@plugin.cli_command(
    "meet node remove", "Forget a registered node.",
    arguments=(CliArgument("name", help="registered node name"),),
)
def meet_node_remove(ctx: CliContext, args) -> CliResult:
    return _cli.node_remove(ctx, args)


@plugin.cli_command(
    "meet node status", "Ping a registered node.",
    arguments=(CliArgument("name", help="registered node name"),),
)
def meet_node_status(ctx: CliContext, args) -> CliResult:
    return _cli.node_ping(ctx, args)


@plugin.cli_command(
    "meet node ping", "Alias for status.",
    arguments=(CliArgument("name", help="registered node name"),),
)
def meet_node_ping(ctx: CliContext, args) -> CliResult:
    return _cli.node_ping(ctx, args)


# ── agent skill (bundled usage guide) ───────────────────────────────────────────

plugin.skill("google_meet", "SKILL.md",
             "Join a Google Meet call, transcribe live captions, optionally speak in realtime, "
             "and follow up afterwards.")
