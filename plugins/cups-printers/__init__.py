"""CUPS Printers for Eva — paper printers via CUPS (`eva cups …`).

Distinct from the `printers` plugin: that one drives 3D printers over
OctoPrint/Moonraker HTTP.  This one drives paper printers through the
local CUPS client tools (`lpstat`, `lp`, `cancel`, `cupsenable`, …).
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (CupsCancelParams, CupsInfoParams, CupsJobsParams, CupsListParams,
                    CupsPrintParams, CupsPrinterParams, CupsStatusParams)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "cups"


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="CUPS scheduler/printer status")
def cups_status(ctx: ToolCall, args: CupsStatusParams) -> object:
    """Report whether the CUPS scheduler is reachable, the default printer and queue count.

    Also reports which CUPS client binaries are present. When CUPS is not
    installed or cupsd is not running this returns `server_reachable: false`
    (with a detail hint) rather than raising.
    """
    return _tools.status(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="List CUPS paper printers")
def cups_list(ctx: ToolCall, args: CupsListParams) -> object:
    """List CUPS queues from `lpstat -p` with enabled/disabled, idle/printing state and the default."""
    return _tools.list_printers(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="CUPS printer details and defaults")
def cups_info(ctx: ToolCall, args: CupsInfoParams) -> object:
    """Details for one queue: `lpstat -l -p` long form plus parsed `lpoptions -p` defaults.

    Returns the make/model, `media` (paper) and `sides` defaults and the
    full option dict with the available choices from `lpoptions -l`.
    """
    return _tools.info(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="Print a file via CUPS")
def cups_print(ctx: ToolCall, args: CupsPrintParams) -> object:
    """Print a file with `lp` (optional queue, copies 1-99, allowlisted -o options).

    Requires `confirm=true` because printing consumes paper/toner. The file
    must live under the plugin data directory, the profile home or the
    workspace. Options are limited to an allowlist (media, sides,
    fit-to-page, …); unknown printers are rejected against `lpstat -p`
    when CUPS answers.
    """
    return _tools.print_file(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="List CUPS print jobs")
def cups_jobs(ctx: ToolCall, args: CupsJobsParams) -> object:
    """Queued CUPS jobs from `lpstat -o` (falling back to `lpq -a`): id, printer, owner, size, submitted."""
    return _tools.jobs(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="Cancel a CUPS print job")
def cups_cancel(ctx: ToolCall, args: CupsCancelParams) -> object:
    """Cancel one job (`cancel <job-id>`) or all jobs on a queue (`cancel -a <printer>`).

    Requires `confirm=true`. CUPS decides who may cancel what; its stderr
    (e.g. cancelling another user's job) is returned verbatim.
    """
    return _tools.cancel(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="Enable a CUPS printer queue")
def cups_enable(ctx: ToolCall, args: CupsPrinterParams) -> object:
    """Run `cupsenable <printer>`. Requires `confirm=true`; may need CUPS privileges — stderr is verbatim."""
    return _tools.enable(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="Disable a CUPS printer queue")
def cups_disable(ctx: ToolCall, args: CupsPrinterParams) -> object:
    """Run `cupsdisable <printer>` (queued jobs are held, not printed). Requires `confirm=true`; stderr is verbatim."""
    return _tools.disable(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🖨️", summary="Set the CUPS default printer")
def cups_set_default(ctx: ToolCall, args: CupsPrinterParams) -> object:
    """Set the system default destination with `lpoptions -d <printer>`. Requires `confirm=true`."""
    return _tools.set_default(ctx.services, args)
