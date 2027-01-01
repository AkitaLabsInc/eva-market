"""Tor for Eva — status, configuration and service control for the system Tor client.

``eva tor apply`` renders settings (SOCKS/control ports, exit country, bridges) into a
managed torrc fragment that the main torrc ``%include``s, verified with
``tor --verify-config``.  ``eva tor start|stop|bootstrap`` drive the installed
service and report circuit readiness via the control port.

Tools (toolset ``tor``): tor_status, tor_start, tor_stop, tor_apply, tor_bootstrap.
Hidden when no tor binary is installed.
"""

from __future__ import annotations

from hermes_sdk import Plugin, Services, ToolCall

from . import tor_service as svc
from . import tor_tools as _t
from .tor_cli import register as _register_cli

plugin = Plugin()
_register_cli(plugin)

TOOLSET = "tor"


def _available(services: Services) -> bool:
    try:
        return svc.have("tor")
    except Exception:
        return False


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🧅", summary="Tor status")
def tor_status(ctx: ToolCall) -> object:
    """Show whether tor is installed, listening on its SOCKS port, and its bootstrap progress/version."""
    return _t.status(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🧅", summary="Start Tor")
def tor_start(ctx: ToolCall) -> object:
    """Start the system tor service (onestart) and wait until its SOCKS port is listening."""
    return _t.start(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🧅", summary="Stop Tor")
def tor_stop(ctx: ToolCall) -> object:
    """Stop the system tor service (onestop) and confirm the SOCKS port is closed."""
    return _t.stop(ctx.services)


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🧅", summary="Apply Tor settings")
def tor_apply(ctx: ToolCall, args: _t.ApplyParams) -> object:
    """Render the plugin settings (socks_port, control_port, exit_country, bridges) into a managed torrc fragment.

    Verifies the fragment with tor --verify-config, ensures the main torrc %includes it, and
    restarts tor only when restart is true.
    """
    return _t.apply_config(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🧅", summary="Wait for Tor bootstrap")
def tor_bootstrap(ctx: ToolCall, args: _t.BootstrapParams) -> object:
    """Poll the control port until bootstrap reaches 100% (circuits ready) or the timeout expires."""
    return _t.bootstrap(ctx.services, args.model_dump(exclude_none=True))
