"""mcp-serve: run Eva as a stdio MCP server (``eva mcp-serve``).

Any MCP client (Claude Code, Claude Desktop, Cursor, Codex, ...) configured with
``{"command": "eva", "args": ["mcp-serve"]}`` can list this profile's conversations, read their
messages and poll new message events. Reads go through the plugin SDK's profile services
(``services.sessions``); the server module loads only when the command runs, so discovery stays
cheap.

Sending messages, the channel directory and ``--tools`` / ``--tools-only`` are not served in
this SDK build: see ``README.md`` → "What is not served".
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin

from . import cli as _cli

plugin = Plugin()


@plugin.cli_command(
    "mcp-serve",
    "Run Eva as an MCP server (expose this profile's conversations to other agents)",
    arguments=(
        CliArgument(
            "--verbose",
            aliases=("-v",),
            flag=True,
            help="Enable verbose logging on stderr",
        ),
        CliArgument(
            "--tools",
            flag=True,
            help="Expose Eva's web, vision, image generation, skills and TTS tools as well "
                 "(not available in this SDK build: refused with an explanation)",
        ),
        CliArgument(
            "--tools-only",
            flag=True,
            help="Expose ONLY Eva's own tool face, without the conversation bridge "
                 "(not available in this SDK build: refused with an explanation)",
        ),
        CliArgument(
            "--accept-hooks",
            flag=True,
            help="With --tools or --tools-only: skip the shell-hook first-use consent check "
                 "(accepted for compatibility; --tools is refused)",
        ),
    ),
)
def mcp_serve(ctx: CliContext, args) -> CliResult:
    return _cli.handle_cli(ctx, args)


__all__ = ["plugin"]
