"""``eva mcp-serve`` — start the Eva MCP server on stdio.

The flags match the retired plugin. ``--tools`` / ``--tools-only`` are accepted and refused with
an explanation: Eva's plugin SDK has no seam for them (no tool input schemas, and
``services.tools.call`` only works inside a running tool call), so they cannot be served.
"""

from __future__ import annotations

from hermes_sdk import CliContext, CliResult

_TOOLS_UNSUPPORTED = (
    "eva mcp-serve: --tools and --tools-only are not available in this plugin's Eva SDK build.\n"
    "Eva's plugin SDK exposes neither a tool's input schema (services.inventory() lists names,\n"
    "toolsets and descriptions only) nor a tool call outside a running tool invocation\n"
    "(services.tools.call needs a live call's grant), so Eva's own tools cannot be served over\n"
    "MCP from here.\n"
    "The conversation bridge works without them:  eva mcp-serve [--verbose]"
)


def handle_cli(ctx: CliContext, args) -> CliResult:
    if args.get("tools") or args.get("tools_only"):
        return CliResult(_TOOLS_UNSUPPORTED, 1)
    from . import bridge

    return bridge.run_mcp_server(ctx.services, verbose=bool(args.get("verbose")))
