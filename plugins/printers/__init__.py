"""Printers for Eva — 3D printer control over the network with two dialects.

OctoPrint REST (``X-Api-Key``; OctoPi or an OctoEverywhere shared-connection URL as the
base URL) and Moonraker/Klipper.  Printers are configured as a JSON list (name, kind,
url, api_key, verify_tls) in ``printers.json`` under the plugin data directory or in the
``printers`` plugin setting, which overrides the file.

Tools (toolset ``printers``): printers_list, printer_status, printer_files,
printer_start, printer_pause, printer_resume, printer_cancel, printer_preheat,
printer_gcode.

CLI: ``eva printers list | status | files | start | pause | resume | cancel | preheat |
gcode | add | remove``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import printers_tools as _t
from .printers_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "printers"


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="List configured 3D printers")
def printers_list(ctx: ToolCall) -> object:
    """List the configured 3D printers without contacting them.

    Returns {printers, count, source}. Each printer has name, kind ('octoprint' or
    'moonraker'), url (base URL with any query string hidden), api_key_set and
    verify_tls. source is 'file' (printers.json in the plugin data directory),
    'setting' (the plugin's `printers` setting, which overrides the file) or 'none'.
    API keys are never returned.
    """
    return _t.list_printers(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="Show printer state, job and temperatures")
def printer_status(ctx: ToolCall, args: _t.PrinterParams) -> object:
    """Show a configured printer's state, current job, progress and temperatures.

    `printer` selects the configured printer; omit it when only one printer is
    configured. Read-only: no printer state is changed.

    Returns {printer, kind, url, state, raw_state, state_detail, job, temperatures,
    notes}. state is normalised across dialects to one of: idle, printing, paused,
    cancelling, complete, cancelled, error, offline, starting or unknown. raw_state
    keeps the dialect's own state string (OctoPrint /api/job state; Moonraker
    print_stats.state or Klipper state). job has file, name, progress_pct (0-100),
    elapsed_seconds, remaining_seconds and estimated_seconds; fields the dialect does
    not report are null. temperatures has hotend, bed and chamber, each {actual,
    target} in degrees Celsius or null. notes lists non-fatal details (for example
    OctoPrint answering 409 when temperatures are unavailable because the printer is
    not operational).
    """
    return _t.status(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="📁", summary="List files stored on a printer")
def printer_files(ctx: ToolCall, args: _t.FilesParams) -> object:
    """List the printable files stored on a configured printer. Read-only.

    `printer` selects the printer (optional when one is configured). `location` is
    OctoPrint's storage location: 'local' by default, or e.g. 'sdcard'. It is ignored
    for Moonraker, which lists the 'gcodes' root.

    Returns {printer, kind, files, count, ...}. OctoPrint results (recursive listing)
    include location, free and total; Moonraker results include root. Each file row
    has name, path, size (bytes), modified (UTC ISO timestamp or null), type
    (OctoPrint: 'machinecode', 'folder', 'model'; Moonraker: 'file' or 'directory')
    and, for OctoPrint, display and origin. Rows are sorted by path. Pass a row's
    `path` to printer_start.
    """
    return _t.files(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="▶️", summary="Start printing a file")
def printer_start(ctx: ToolCall, args: _t.StartParams) -> object:
    """Start printing a file that is already stored on the printer.

    `file` is the relative path as returned by printer_files (for example
    'Astronaut.gco' or 'parts/bracket.gcode'); '..' segments and absolute paths are
    refused. `printer` selects the printer (optional when one is configured).
    `location` is OctoPrint's storage location ('local' by default or 'sdcard') and is
    ignored for Moonraker, whose start endpoint uses the gcodes root.

    This begins a physical print. Only start one when the user asked for that file on
    that printer. Returns {ok, printer, kind, action: 'start', file, location} for
    OctoPrint or {..., root: 'gcodes'} for Moonraker; success means the printer
    accepted the command, not that the first layer succeeded (use printer_status).
    """
    return _t.start(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="⏸️", summary="Pause the current print")
def printer_pause(ctx: ToolCall, args: _t.PrinterParams) -> object:
    """Pause the current print on a configured printer.

    `printer` selects the printer; omit it when only one printer is configured.
    Returns {ok, printer, kind, action: 'pause'}. Some printers finish the current
    move before pausing; check printer_status if you need to confirm the paused state.
    """
    return _t.pause(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="▶️", summary="Resume a paused print")
def printer_resume(ctx: ToolCall, args: _t.PrinterParams) -> object:
    """Resume a paused print on a configured printer.

    `printer` selects the printer; omit it when only one printer is configured.
    Returns {ok, printer, kind, action: 'resume'}.
    """
    return _t.resume(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="⏹️", summary="Cancel the current print")
def printer_cancel(ctx: ToolCall, args: _t.PrinterParams) -> object:
    """Cancel the current print on a configured printer.

    `printer` selects the printer; omit it when only one printer is configured.
    Cancelling cannot be undone from here and usually requires clearing the bed.
    Returns {ok, printer, kind, action: 'cancel'}.
    """
    return _t.cancel(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="🔥", summary="Set printer hotend and bed temperatures")
def printer_preheat(ctx: ToolCall, args: _t.PreheatParams) -> object:
    """Set hotend and/or bed target temperatures without waiting for them to be reached.

    `printer` selects the printer (optional when one is configured). hotend and bed
    are integer targets in degrees Celsius (hotend 0-350, bed 0-150); 0 turns that
    heater off and omitting one leaves it unchanged. At least one must be given.
    OctoPrint uses /api/printer/tool and /api/printer/bed target commands; Moonraker
    runs M104/M140. The command is non-blocking; use printer_status to watch actual
    temperatures. Returns {ok, printer, kind, action: 'preheat', targets}.
    """
    return _t.preheat(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="⌨️", summary="Send raw G-code to a printer")
def printer_gcode(ctx: ToolCall, args: _t.GcodeParams) -> object:
    """Send raw G-code lines directly to the printer.

    Use for homing, diagnostics or macros (for example 'G28' or 'M114'). This can
    move axes, heat heaters or change printer state, so send only commands the user
    asked for. `printer` selects the printer (optional when one is configured).
    `gcode` holds one or more lines separated by newlines (max 100 lines and 8192
    characters; blank lines are dropped). OctoPrint receives the lines as
    /api/printer/command `commands`; Moonraker as /printer/gcode/script `script`.
    Returns {ok, printer, kind, action: 'gcode', lines} with the exact lines sent.
    """
    return _t.gcode(ctx.services, args.model_dump(exclude_none=True))


__all__ = [
    "TOOLSET",
    "plugin",
    "printer_cancel",
    "printer_files",
    "printer_gcode",
    "printer_pause",
    "printer_preheat",
    "printer_resume",
    "printer_start",
    "printer_status",
    "printers_list",
]
