"""agent-importers — ``eva import-agent`` (and ``eva claw``) for Eva.

Imports another agent's setup (instructions, permission rules, MCP servers, skills, memories) into
the active Eva profile, preview first.  The command spellings, their flags and the per-profile sync
manifest (``HERMES_HOME/import-sync.json``) match what Eva core shipped before the move.

Everything is declared through the Eva Python SDK: the ``import-agent`` and ``claw`` CLI commands,
the ``openclaw-migration`` skill and the plain files each importer writes into the profile.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin

from . import cli as _cli

plugin = Plugin()


_IMPORT_ARGS = (
    CliArgument("agent", optional=True,
                choices=("openclaw", "claude-code", "codex", "cursor", "antigravity", "grok-bot", "openbot"),
                help=f"Which agent to import from (default: auto-detect {_cli._dirs_hint()})"),
    CliArgument("--source",
                help=f"Path to the agent's config directory (default: {_cli._dirs_hint()}); for "
                     "grok-bot, the export file the Bot wrote (or a folder of them, or - to read a pasted reply "
                     "from stdin); for openbot, its user data folder (the one holding openbot.db); for "
                     "antigravity, its ~/.gemini folder"),
    CliArgument("--dry-run", flag=True,
                help="Preview only — stop after showing what would be imported"),
    CliArgument("--overwrite", flag=True,
                help="Overwrite existing Eva items on name conflicts (default: skip)"),
    CliArgument("--yes", flag=True, aliases=("-y",), help="Skip confirmation prompts"),
    CliArgument("--sync", flag=True,
                help="Re-import every previously imported source whose files changed since the last "
                     "import (registered in HERMES_HOME/import-sync.json). Runs without prompts; "
                     "combine with --dry-run to preview."),
    CliArgument("--from-setup", flag=True, hidden=True, help="Run as part of eva setup"),
    CliArgument("--preset", choices=("user-data", "full"),
                help="OpenClaw migration preset (default: full). Neither preset imports secrets — "
                     "pass --migrate-secrets to include API keys."),
    CliArgument("--migrate-secrets", flag=True,
                help="OpenClaw: include allowlisted secrets (TELEGRAM_BOT_TOKEN, API keys, etc.). "
                     "Required even under --preset full."),
    CliArgument("--no-backup", flag=True,
                help="OpenClaw: skip the pre-migration zip snapshot of the Eva home (by default one "
                     "archive is written to its backups/ dir before apply)."),
    CliArgument("--workspace-target", help="OpenClaw: absolute path to copy workspace instructions into"),
    CliArgument("--skill-conflict", choices=("skip", "overwrite", "rename"),
                help="OpenClaw: how to handle skill name conflicts (default: skip)"),
    CliArgument("--activate-routines", flag=True,
                help="Grok Bot / OpenBot: create the imported cron jobs active (default: paused, so they "
                     "don't run alongside the originals until you turn those off)"),
    CliArgument("--bot", repeat=True,
                help="Grok Bot / OpenBot: import only this Bot or agent, by name (repeatable). Grok Bot: an "
                     "export from a different Bot is refused unless you confirm it"),
    CliArgument("--status", flag=True,
                help="Grok Bot: list every Bot as imported, exported but not imported, or still needing "
                     "an export; changes nothing"),
    CliArgument("--export-prompt", flag=True,
                help="Grok Bot: print the message that makes a Bot export itself, labelled for the Bot(s) "
                     "named with --bot, and stop"),
    CliArgument("--project", repeat=True,
                help="Antigravity: also import this project folder's .agents/ rules, skills and MCP servers "
                     "into a profile of its own (repeatable)"),
)

_CLAW_MIGRATE_ARGS = (
    CliArgument("--source", help="Path to OpenClaw directory (default: ~/.openclaw)"),
    CliArgument("--dry-run", flag=True,
                help="Preview only — stop after showing what would be migrated"),
    CliArgument("--overwrite", flag=True,
                help="Overwrite existing files (default: refuse to apply when the plan has conflicts)"),
    CliArgument("--preset", choices=("user-data", "full"), default="full",
                help="OpenClaw migration preset (default: full). Neither preset imports secrets — "
                     "pass --migrate-secrets to include API keys."),
    CliArgument("--migrate-secrets", flag=True,
                help="Include allowlisted secrets (TELEGRAM_BOT_TOKEN, API keys, etc.). "
                     "Required even under --preset full."),
    CliArgument("--no-backup", flag=True,
                help="Skip the pre-migration zip snapshot of the Eva home"),
    CliArgument("--workspace-target", help="Absolute path to copy workspace instructions into"),
    CliArgument("--skill-conflict", choices=("skip", "overwrite", "rename"), default="skip",
                help="How to handle skill name conflicts (default: skip)"),
    CliArgument("--yes", flag=True, aliases=("-y",), help="Skip confirmation prompts"),
)

_CLAW_CLEANUP_ARGS = (
    CliArgument("--source", help="Path to a specific OpenClaw directory to clean up"),
    CliArgument("--dry-run", flag=True,
                help="Preview what would be archived without making changes"),
    CliArgument("--yes", flag=True, aliases=("-y",), help="Skip confirmation prompts"),
)


@plugin.cli_command("import-agent", _cli.HELP, arguments=_IMPORT_ARGS)
def import_agent(ctx: CliContext, args) -> CliResult:
    """Import an OpenClaw, Claude Code, Codex CLI, Cursor, Antigravity, Grok Bot or OpenBot setup."""
    return _cli.handle_cli(ctx, args)


@plugin.cli_command("claw", _cli.CLAW_HELP)
def claw(ctx: CliContext, args) -> CliResult:
    """OpenClaw migration tools: ``eva claw migrate`` and ``eva claw cleanup``."""
    return _cli.handle_claw_cli(ctx, {}, action="")


@plugin.cli_command("claw migrate",
                    "Migrate from OpenClaw to Eva (same as 'eva import-agent openclaw')",
                    arguments=_CLAW_MIGRATE_ARGS)
def claw_migrate(ctx: CliContext, args) -> CliResult:
    """Import settings, memories, skills, and API keys from an OpenClaw installation. Always shows a
    preview before making changes."""
    return _cli.handle_claw_cli(ctx, args, action="migrate")


@plugin.cli_command("claw cleanup", "Archive leftover OpenClaw directories after migration",
                    arguments=_CLAW_CLEANUP_ARGS, aliases=("clean",))
def claw_cleanup(ctx: CliContext, args) -> CliResult:
    """Scan for and archive leftover OpenClaw directories to prevent state fragmentation."""
    return _cli.handle_claw_cli(ctx, args, action="cleanup")


plugin.skill("openclaw-migration", "skills/openclaw-migration/SKILL.md",
             "Guided OpenClaw → Eva migration (memories, skills, settings; secrets only on request).")

__all__ = ["plugin"]
