"""``eva import-agent`` and ``eva claw``: the preview → confirm → apply flow.

The command surface itself (arguments, subcommands) is declared on the plugin in ``__init__.py``;
this module receives the parsed values and runs the import.  OpenClaw runs through
:mod:`.openclaw`, imported only when an OpenClaw command runs.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, NamedTuple, Optional

from hermes_sdk import CliContext, CliResult

from . import output as _output
from . import routine_rehearsal
from .eva_cron import RoutineCron
from .importer import AGENT_DEFAULT_DIRS, SUPPORTED_AGENTS, AgentImporter, detect_agents
from .output import is_interactive, print_error, print_header, print_info, print_line, print_success

logger = logging.getLogger(__name__)

HELP = "Import an OpenClaw, Claude Code, Codex CLI, Cursor, Antigravity, Grok Bot or OpenBot setup into Eva"
DESCRIPTION = (
    "One-command import of another agent's setup into Eva. Maps CLAUDE.md/AGENTS.md "
    "instructions, Cursor and Antigravity rules, permission allowlists, MCP servers, skills, and memories into "
    "their Eva equivalents; Grok Bot and OpenBot routines become cron jobs, and each Antigravity --project "
    "folder gets its own profile. Always shows a preview before making changes. "
    "API keys and credentials are "
    "never imported — run 'eva setup' for those. OpenClaw (the former 'eva claw migrate') "
    "imports allowlisted secrets only with --migrate-secrets.")
CLAW_HELP = "OpenClaw migration tools"
CLAW_DESCRIPTION = ("Migrate settings, memories, skills, and API keys from OpenClaw to Eva "
                    "('eva claw migrate' is the same as 'eva import-agent openclaw')")

OPENCLAW = "openclaw"
GROK_BOT = "grok-bot"
OPENBOT = "openbot"
ANTIGRAVITY = "antigravity"
# Flags only the routine-carrying importers (grok-bot, openbot) understand, as (dest, "not passed").
_ROUTINE_FLAGS = (("activate_routines", False), ("bot", None))
# Flags only `import-agent grok-bot` understands.
_GROK_BOT_ONLY_FLAGS = (("status", False), ("export_prompt", False))
# Flags only `import-agent openclaw` understands, as (dest, value meaning "not passed").
_OPENCLAW_ONLY_FLAGS = (("preset", None), ("migrate_secrets", False), ("no_backup", False),
                        ("workspace_target", None), ("skill_conflict", None))
# Antigravity-only flag.
_PROJECT_FLAGS = (("project", None),)


def _dirs_hint() -> str:
    dirs = ["~/.openclaw"] + [f"~/{AGENT_DEFAULT_DIRS[a]}" for a in SUPPORTED_AGENTS]
    return ", ".join(dirs[:-1]) + f" or {dirs[-1]}"


class _BotTarget(NamedTuple):
    """One target with its own profile: where its import lands. Absent when it is this profile."""

    bot: str
    profile: str
    home: Path


_CREATED_AT_RE = re.compile(r"^Profile '(?P<name>[^']+)' created at (?P<path>.+)$", re.MULTILINE)
_PROFILE_PATH_RE = re.compile(r"^Path:\s+(?P<path>.+)$", re.MULTILINE)


def _eva_argv() -> list[str]:
    """How to run Eva's own CLI in a child process (the plugin's public seam for profiles)."""
    exe = shutil.which("eva") or shutil.which("hermes")
    if exe:
        return [exe]
    return [sys.executable, "-P", "-m", "hermes_cli.main"]


def _profile_cli(eva_home: Path, *args: str) -> subprocess.CompletedProcess:
    """Run ``eva profile <args>`` in a child process, anchored to the profile this import is in.

    The command line is the plugin's public seam for profiles: profile creation is private core
    with no SDK surface, so a profile is created the way a user would create it rather than by
    reaching into the running Eva. ``HERMES_HOME`` names the home the child acts for (a named
    profile's directory included), and the platform home travels with it because the profiles root
    is derived from it — a child left on its own would write into a different install.
    """
    env = dict(os.environ, HERMES_HOME=str(eva_home), HOME=str(Path.home()), USERPROFILE=str(Path.home()))
    argv = [*_eva_argv(), "profile", *args]
    try:
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", check=False, env=env, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(argv, 1, "", str(exc))


def _profile_home(profile: str, eva_home: Path) -> Optional[Path]:
    """The directory ``eva profile show <name>`` reports, or None when it cannot be read."""
    proc = _profile_cli(eva_home, "show", profile)
    found = _PROFILE_PATH_RE.search(proc.stdout or "") if proc.returncode == 0 else None
    return Path(found.group("path").strip()).expanduser() if found else None


def _last_line(text: str) -> str:
    """The line of CLI output worth repeating — its error, not its progress chatter."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "no output"


def _create_profile(profile: str, eva_home: Path, keep_soul: bool = False) -> Optional[tuple[str, Path]]:
    """Create a profile with ``eva profile create <name> --clone``; ``(name, home)`` back.

    Cloning is what lets the new profile answer a chat without more setup: this profile's
    ``config.yaml`` and ``.env`` come along, messaging channels do not (two gateways must not fight
    over one bot token). ``--no-alias`` keeps the footprint to the profile itself — an import should
    not install a wrapper script unasked.
    """
    for name in (profile, f"{profile}-bot"):
        proc = _profile_cli(eva_home, "create", name, "--clone", "--no-alias")
        output = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        if proc.returncode == 0:
            created = _CREATED_AT_RE.search(proc.stdout or "")
            home = (Path(created.group("path").strip()).expanduser() if created
                    else _profile_home(name, eva_home))
            if home is None:
                print_error(f"Created profile '{name}' but could not read its directory back from the CLI.")
                return None
            # `--clone` copies this profile's SOUL.md, and a role only replaces a SOUL.md that still
            # holds Eva's default. Keeping the clone would send the role to memory instead, so the
            # profile is left without one, for the project to own.
            soul = home / "SOUL.md"
            if soul.is_file() and not keep_soul:
                soul.unlink()
            return name, home
        if "already exists" in output:  # made before: merge into it, never clobber it
            home = _profile_home(name, eva_home)
            if home is not None:
                return name, home
            print_error(f"Profile '{name}' already exists, but its directory could not be read back.")
            return None
        if name == profile and ("is not a valid profile name" in output or "is reserved" in output):
            continue  # the requested name is refused; a `-bot` suffix is a valid id
        print_error(f"Could not create profile '{name}': {_last_line(output)}")
        return None
    return None


def handle_cli(ctx: CliContext, raw_args: Mapping[str, Any]) -> CliResult:
    """``eva import-agent`` entry point: run the import under this CLI context."""
    with _output.using(ctx):
        try:
            import_agent_command(_namespace(raw_args), ctx)
        except SystemExit as exc:
            return CliResult("", int(exc.code or 0))
        return CliResult("", 0)


def handle_claw_cli(ctx: CliContext, raw_args: Mapping[str, Any], action: str) -> CliResult:
    """``eva claw migrate`` / ``eva claw cleanup`` entry point."""
    from .openclaw import claw_command

    with _output.using(ctx):
        args = _namespace(raw_args)
        args.claw_action = action
        eva_home, profile, connected, _cron, _prefix = _context(ctx)
        try:
            claw_command(args, eva_home, connected, profile)
        except SystemExit as exc:
            return CliResult("", int(exc.code or 0))
        return CliResult("", 0)


def _namespace(raw_args: Mapping[str, Any]) -> SimpleNamespace:
    """The parsed CLI values as the attribute-style namespace the flow below reads."""
    values = dict(raw_args)
    for key in ("bot", "project"):
        value = values.get(key)
        if isinstance(value, str):  # a repeated option arrives as a tuple; stay safe for one value
            values[key] = (value,)
    values.setdefault("pasted_text", None)
    return SimpleNamespace(**values)


def _context(ctx: CliContext):
    """(profile home, profile name, connected platforms, cron adapter, cli prefix) for this run."""
    services = ctx.services
    eva_home = Path(services.profile_home)
    profile = getattr(services, "profile", "default") or "default"
    try:
        connected = tuple(str(p) for p in services.policy.connected_platforms())
    except Exception:
        connected = ()
    try:
        cron: Optional[RoutineCron] = RoutineCron(services.cron, connected)
    except Exception:
        cron = None
    prefix = getattr(services, "cli_prefix", "eva") or "eva"
    return eva_home, profile, connected, cron, prefix


def _resolve_agent(args) -> Optional[str]:
    """The agent named on the command line, else the one detected setup. None (reason printed)
    when nothing is found, or several are and no --source picks one."""
    if args.agent:
        return args.agent
    from .antigravity import detect_antigravity
    from .grok_bot import detect_grok_bot
    from .openbot import find_user_data
    from .openclaw import _find_openclaw_dirs
    detected = (([OPENCLAW] if _find_openclaw_dirs() else []) + detect_agents()
                + ([ANTIGRAVITY] if detect_antigravity() else [])
                + ([GROK_BOT] if detect_grok_bot() else []) + ([OPENBOT] if find_user_data() else []))
    if not detected:
        print_line()
        print_error(f"No supported agent setup found ({_dirs_hint()}).")
        print_info("Specify one explicitly: eva import-agent claude-code --source /path")
        return None
    if len(detected) > 1 and args.source is None:
        print_line()
        print_info("Multiple agent setups detected: " + ", ".join(detected))
        print_info("Pick one: " + "   or   ".join(f"eva import-agent {a}" for a in detected))
        return None
    return detected[0]


def _flags_passed(args, flags) -> list[str]:
    return ["--" + dest.replace("_", "-") for dest, unset in flags
            if getattr(args, dest, unset) != unset]


def _grok_bot_read_only(args, eva_home: Path, profile: str) -> None:
    """``--status`` (where the migration stands) or ``--export-prompt`` (one Bot's export steps):
    both only print."""
    from .grok_bot import print_export_instructions
    from .grok_bot_status import print_progress
    if args.status:
        if args.source == "-":
            print_line()
            print_error("--status reads export files; --source - is for importing a pasted reply.")
            raise SystemExit(1)
        print_progress(Path(args.source).expanduser().resolve() if args.source else None,
                       eva_home, profile)
        return
    _print_banner()
    print_export_instructions(None, args.bot or (), standalone=True)


def _confirm_picked_bots(make_importer, args) -> None:
    """``--bot`` picked a Bot the export does not hold (a reply copied from another Bot's chat, or a
    near-identical name): say so plainly. With none of the picked Bots in it, nothing is imported
    unless the user confirms importing the export's own Bot(s) instead; ``-y`` does not confirm it."""
    if not args.bot:
        return
    found = [str(bot["name"]).strip() for _, bot in make_importer(False).load_bots()]
    have = {name.lower() for name in found}
    missing = [name for name in args.bot if name.strip().lower() not in have]
    if not found or not missing:  # an unreadable export is reported by the import itself
        return
    print_line()
    if len(missing) < len(args.bot):
        print_info(f"Not in this export, so not imported: {', '.join(repr(n) for n in missing)}.")
        return
    print_error(f"This export is from a different Bot. You picked {', '.join(repr(n) for n in missing)}; "
                f"the export is from {', '.join(repr(n) for n in found)}.")
    print_info("Pasted into the wrong chat? Get the picked Bot's own export: "
               f"eva import-agent grok-bot --export-prompt --bot {shlex.quote(missing[0])}")
    if args.yes or args.dry_run or not is_interactive():
        print_info("Nothing was imported.")
        raise SystemExit(1)
    if not _output.prompt_yes_no(f"Import {', '.join(repr(n) for n in found)} instead?", default=False):
        print_info("Nothing was imported.")
        raise SystemExit(1)
    args.bot = tuple(found)


def import_agent_command(args, ctx: CliContext) -> None:
    """Handle ``eva import-agent``."""
    eva_home, profile, connected, cron, cli_prefix = _context(ctx)
    if getattr(args, "sync", False):
        from .sync import sync_imported_agents
        sync_imported_agents(args, eva_home)
        return

    agent = _resolve_agent(args)
    if agent is None:
        return
    # Before the OpenClaw hand-off too: a read-only `--status` must never run a migration.
    for owners, label, flags in (((OPENCLAW,), "OpenClaw", _OPENCLAW_ONLY_FLAGS),
                                 ((GROK_BOT, OPENBOT), "Grok Bot and OpenBot", _ROUTINE_FLAGS),
                                 ((GROK_BOT,), "Grok Bot", _GROK_BOT_ONLY_FLAGS),
                                 ((ANTIGRAVITY,), "Antigravity", _PROJECT_FLAGS)):
        if agent not in owners and (passed := _flags_passed(args, flags)):
            print_line()
            print_error(f"{', '.join(passed)} only apply to {label} imports; nothing was imported.")
            print_info(f"Use them with: eva import-agent {owners[0]} {' '.join(passed)} ...")
            return
    if agent == OPENCLAW:
        from .openclaw import migrate_command
        migrate_command(args, eva_home, connected, profile)
        return
    if agent == GROK_BOT and (args.status or args.export_prompt):
        _grok_bot_read_only(args, eva_home, profile)
        return
    explicit_source, overwrite = args.source, args.overwrite
    from_setup = getattr(args, "from_setup", False)
    if agent == GROK_BOT:
        from .grok_bot import PASTED, GrokBotImporter, read_pasted_export, resolve_export_files
        _print_banner()
        export_files = resolve_export_files(args, eva_home)
        if not export_files:
            return
        pasted = args.pasted_text or (read_pasted_export() if export_files == [PASTED] else None)
        source_label = ", ".join(str(p) for p in export_files)

        def make_importer(execute: bool, target: Optional[_BotTarget] = None):
            return GrokBotImporter(export_files, eva_home.resolve(), execute=execute,
                                   overwrite=overwrite, activate_routines=args.activate_routines,
                                   bot_names=args.bot or (), pasted=pasted, cron=cron)

        _confirm_picked_bots(make_importer, args)
    elif agent == OPENBOT:
        from .openbot import OpenBotImporter, find_user_data
        _print_banner()
        user_data = find_user_data(Path(explicit_source).expanduser() if explicit_source else None)
        if user_data is None:
            print_line()
            print_error("OpenBot's data folder (with openbot.db) was not found"
                        + (f" at {explicit_source}" if explicit_source else "") + ".")
            print_info("Point at it: eva import-agent openbot --source '<OpenBot user data folder>'")
            raise SystemExit(1)
        source_label = str(user_data)

        def make_importer(execute: bool, target: Optional[_BotTarget] = None):
            return OpenBotImporter(user_data, eva_home.resolve(), execute=execute, overwrite=overwrite,
                                   activate_routines=args.activate_routines, bot_names=args.bot or (),
                                   cron=cron)
    elif agent == ANTIGRAVITY:
        _print_banner()
        make_importer, source_label, project_targets, new_profiles = _antigravity_source(args, eva_home)
    else:
        source_dir = Path(explicit_source or Path.home() / AGENT_DEFAULT_DIRS[agent])
        _print_banner()
        if not source_dir.is_dir():
            print_line()
            print_error(f"Agent directory not found: {source_dir}")
            print_info(f"Specify a custom path: eva import-agent {agent} --source /path/to/{AGENT_DEFAULT_DIRS[agent]}")
            raise SystemExit(1)
        source_label = str(source_dir)

        def make_importer(execute: bool, target: Optional[_BotTarget] = None):
            return AgentImporter(agent, source_dir.resolve(), eva_home.resolve(),
                                 execute=execute, overwrite=overwrite)

    print_line()
    print_header("Import Settings")
    print_info(f"Agent:       {agent}")
    print_info(f"Source:      {source_label}")
    print_info(f"Target:      {eva_home}")
    print_info(f"Overwrite:   {'yes' if overwrite else 'no (skip conflicts)'}")
    print_info("Secrets:     never imported" + ("" if from_setup else " — run 'eva setup' for credentials"))

    targets: list[Optional[_BotTarget]] = [None]
    if agent == ANTIGRAVITY:
        targets = project_targets

    def importer_for(execute: bool, target: Optional[_BotTarget]):
        return make_importer(execute) if target is None else make_importer(execute, target)

    def run_imports(execute: bool, phase: str
                    ) -> Optional[list[tuple[Optional[_BotTarget], dict[str, Any]]]]:
        """Run the importer for every target; on failure print the error and return None."""
        done: list[tuple[Optional[_BotTarget], dict[str, Any]]] = []
        for target in targets:
            try:
                done.append((target, importer_for(execute, target).run()))
            except Exception as e:
                print_line()
                print_error(f"Import{phase} failed: {e}")
                logger.debug(f"import-agent{phase} error", exc_info=True)
                return None
        return done

    def combined(reports: list[tuple[Optional[_BotTarget], dict[str, Any]]]) -> dict[str, int]:
        return {key: sum(r.get("summary", {}).get(key, 0) for _, r in reports)
                for key in ("imported", "conflict", "skipped", "error")}

    def retry_on_sync() -> None:
        # Dry runs and non-interactive previews without --yes are read-only.
        if agent in (GROK_BOT, OPENBOT, ANTIGRAVITY) or args.dry_run or not (args.yes or is_interactive()):
            return
        from .sync import load_sync_manifest, save_sync_manifest

        try:
            manifest = load_sync_manifest(eva_home)
            entry = manifest["agents"].get(agent)
            if isinstance(entry, dict) and entry.get("source") == str(source_dir.resolve()) and "digest" in entry:
                del entry["digest"]
                save_sync_manifest(eva_home, manifest)
        except OSError as exc:
            logger.warning("Could not update import sync manifest: %s", exc)

    # Phase 1: preview (always)
    preview = run_imports(False, " preview")
    if preview is None:
        retry_on_sync()
        raise SystemExit(1)
    summary = combined(preview)
    if summary.get("imported", 0) == 0 and summary.get("conflict", 0) == 0:
        print_line()
        print_info(f"Nothing to import from {agent}.")
        for target, report in preview:
            _print_target_heading(target)
            print_import_report(report, dry_run=True, from_setup=from_setup, eva_home=eva_home)
        if summary.get("error"):  # e.g. an export refused for carrying credentials
            retry_on_sync()
            raise SystemExit(1)
        return
    print_line()
    print_header(f"Import Preview — {summary.get('imported', 0)} item(s) would be imported")
    print_info("No changes have been made yet. Review the list below:")
    for target, report in preview:
        _print_target_heading(target)
        print_import_report(report, dry_run=True, from_setup=from_setup, eva_home=eva_home)
    if args.dry_run:
        return

    # Phase 2: confirm and execute
    print_line()
    if not args.yes:
        if not is_interactive():
            print_info("Non-interactive session — preview only.")
            again = (f" --source {shlex.quote(explicit_source)}" if explicit_source else "") + "".join(
                f" --bot {shlex.quote(name)}" for name in (args.bot or ()))
            again += "".join(f" --project {shlex.quote(p)}" for p in getattr(args, "project", None) or [])
            print_info(f"To execute, re-run with: eva import-agent {agent}{again} --yes"
                       + (" (piping the reply in again)" if explicit_source == "-" else ""))
            return
        if not _output.prompt_yes_no("Proceed with import?", default=True):
            print_info("Import cancelled.")
            if agent != ANTIGRAVITY and any(target is not None for target in targets):
                print_info("The profiles created above stay; nothing was imported into them.")
            return
    source_digest = None
    if agent not in (GROK_BOT, OPENBOT, ANTIGRAVITY):
        from .sync import compute_source_digest

        # An edit during the copy must still be visible to the next sync.
        try:
            source_digest = compute_source_digest(agent, source_dir.resolve())
        except OSError as exc:
            logger.warning("Could not update import sync manifest: %s", exc)
    if agent == ANTIGRAVITY and new_profiles:
        targets = _create_project_profiles(targets, new_profiles, eva_home)
    applied = run_imports(True, "")
    if applied is None:
        retry_on_sync()
        raise SystemExit(1)
    for target, report in applied:
        _print_target_heading(target)
        print_import_report(report, dry_run=False, from_setup=from_setup, eva_home=eva_home)
        if agent in (GROK_BOT, OPENBOT):
            _print_routine_next_steps(report, "Grok Bot" if agent == GROK_BOT else "OpenBot",
                                      cron=cron, cli_prefix=cli_prefix)
    if source_digest is not None:
        _register_for_sync(agent, source_dir, eva_home, overwrite, applied[0][1], source_digest)
    print_line()
    if errors := combined(applied).get("error"):
        print_error(f"Import finished with {errors} error(s); see the list above.")
    else:
        print_success("Import complete.")
    if any(target is not None for target, _ in applied):
        print_info("Each project has its own profile now: 'eva -p <profile> chat' talks to it.")
    if from_setup:
        print_info("API keys and credentials were NOT imported.")
    else:
        print_info("API keys and credentials were NOT imported — run 'eva setup' "
                   f"to configure providers, or add them to {_tilde(eva_home)}/.env.")
    if combined(applied).get("error"):
        raise SystemExit(1)


def _profiles_root(eva_home: Path) -> Path:
    """Where named profiles live: the profiles dir this profile is in, else ``<home>/profiles``."""
    home = Path(eva_home)
    return home.parent if home.parent.name == "profiles" else home / "profiles"


def _antigravity_source(args, eva_home: Path):
    """The Antigravity import plan: ``~/.gemini`` into this profile, each ``--project`` folder into a
    profile of its own. Nothing is created here: a new profile's home is where it WILL be, so the
    preview shows each destination; :func:`_create_project_profiles` makes them after the yes.
    Returns ``(make_importer, source label, targets, names of profiles still to create)``."""
    from .antigravity import DEFAULT_DIR, AntigravityImporter, plan_project_profiles

    personal = Path(args.source or Path.home() / DEFAULT_DIR).expanduser().resolve()
    folders = list(dict.fromkeys(Path(p).expanduser().resolve() for p in (args.project or [])))
    missing = [f for f in folders if not f.is_dir()]
    if missing or not (personal.is_dir() or folders):
        print_line()
        print_error(f"Project folder not found: {missing[0]}" if missing
                    else f"Antigravity folder not found: {personal}")
        print_info("Point at it: eva import-agent antigravity --source ~/.gemini --project <folder>")
        raise SystemExit(1)
    plans = plan_project_profiles(folders, lambda name: _profile_home(name, eva_home), _profiles_root(eva_home))
    new_profiles = {p.profile for p in plans if not p.exists}
    targets: list[Optional[_BotTarget]] = [None] if personal.is_dir() else []
    targets += [_BotTarget(bot=str(p.folder), profile=p.profile, home=p.home) for p in plans]

    def make_importer(execute: bool, target: Optional[_BotTarget] = None):
        if target is None:
            return AntigravityImporter(personal, eva_home.resolve(), execute=execute,
                                       overwrite=args.overwrite)
        return AntigravityImporter(Path(target.bot), target.home, project=True, execute=execute,
                                   overwrite=args.overwrite, fresh=target.profile in new_profiles)

    label = _tilde(personal) if personal.is_dir() else "(no ~/.gemini; project folders only)"
    label += "".join(f"\n  Project:     {_tilde(p.folder)} → profile '{p.profile}'"
                     + ("" if p.exists else " (created when you confirm)") for p in plans)
    return make_importer, label, targets, new_profiles


def _create_project_profiles(targets: list[Optional[_BotTarget]],
                             new: set[str], eva_home: Path) -> list[Optional[_BotTarget]]:
    """Create the planned project profiles (a clone of this one, SOUL.md kept); exits 1 on failure so
    a project never lands in the profile running the import."""
    created: list[Optional[_BotTarget]] = []
    for target in targets:
        if target is None or target.profile not in new:
            created.append(target)
            continue
        if (home := _profile_home(target.profile, eva_home)) is not None:
            # Made since the preview, so not a clone this import may overwrite: import into it as an
            # existing profile (``new`` is the set the importers read ``fresh`` from).
            new.discard(target.profile)
            created.append(target._replace(home=home))
            continue
        made = _create_profile(target.profile, eva_home, keep_soul=True)
        if made is None:
            print_info("Nothing more was imported; re-run once the profile above can be created.")
            raise SystemExit(1)
        created.append(target._replace(profile=made[0], home=made[1]))
    return created


def _tilde(path) -> str:
    """``/home/me/work/api`` → ``~/work/api`` for display, as the report already shows destinations."""
    text, home = str(path), str(Path.home())
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def _print_banner() -> None:
    print_line()
    print_line("┌─────────────────────────────────────────────────────────┐")
    print_line("│          ☤ Eva — Import From Another Agent          │")
    print_line("└─────────────────────────────────────────────────────────┘")


def _print_target_heading(target: Optional[_BotTarget]) -> None:
    """Name the target whose report follows (per-project profiles); silent for a single-target import."""
    if target is not None:
        print_line()
        print_header(f"{_tilde(target.bot)} → profile '{target.profile}'")


def _print_routine_next_steps(report: dict[str, Any], product: str, cron=None,
                              cli_prefix: str = "eva") -> None:
    """Grok and OpenBot imports are one-off (not sync sources); say how to switch the routines over."""
    jobs = [i for i in report.get("items", []) if i.get("kind") == "routine" and i.get("status") == "imported"]
    paused = [i for i in jobs if i.get("paused")]
    if rehearsal := routine_rehearsal.format_rows(routine_rehearsal.rehearse(report, cron)):
        # Read back through the cron service: what each routine would do once resumed (nothing runs).
        print_line()
        print_info("Before you resume them — each imported routine, checked here (nothing was run):")
        for line in rehearsal:
            print_info(f"  {line}")
    if paused:
        print_line()
        print_info(f"{len(paused)} routine(s) were created PAUSED so they don't run twice. Once you turn "
                   f"the routine off in {product}, resume its copy here:")
        for item in paused:
            print_info(f"  {cli_prefix} cron resume {item.get('job_id')}    # {item.get('destination')}")
    if jobs:
        for item in jobs:
            deliver = str(item.get("deliver") or "local")
            if deliver != "local":
                print_info(f"  {item.get('destination')}: results are delivered to {deliver}.")
        local = [i for i in jobs if str(i.get("deliver") or "local") == "local"]
        if local:
            # No delivery target: name where the output actually lands, per job (#264).
            output = Path(report.get("target") or ".") / "cron" / "output"
            for item in local:
                print_info(f"  {item.get('destination')}: results land in "
                           f"{output / str(item.get('job_id') or '<id>')}/ — "
                           f"to have them sent somewhere: {cli_prefix} cron edit {item.get('job_id')} "
                           f"--deliver <platform>")


def _register_for_sync(agent: str, source_dir: Path, eva_home: Path, overwrite: bool,
                       report: dict[str, Any], source_digest: str) -> None:
    from .sync import update_sync_manifest
    try:
        update_sync_manifest(agent, source_dir.resolve(), eva_home.resolve(), overwrite, report,
                             source_digest=source_digest)
        print_info("Source registered for sync — re-run 'eva import-agent --sync' "
                   "any time to pull in changes.")
    except OSError as exc:
        logger.warning("Could not update import sync manifest: %s", exc)


def print_import_report(report: dict[str, Any], dry_run: bool, from_setup: bool = False,
                        eva_home: Optional[Path] = None) -> None:
    """Print a formatted per-item import report."""
    print_line()
    print_header("Dry Run Results" if dry_run else "Import Results")
    if dry_run:
        print_info("No files were modified. This is a preview of what would happen.")
    print_line()
    # (status, group heading, summary label)
    groups = (
        ("imported", "✓ Would import" if dry_run else "✓ Imported",
         "would import" if dry_run else "imported"),
        ("conflict", "⚠ Conflicts (skipped — use --overwrite to force)", "conflict(s)"),
        ("skipped", "─ Skipped", "skipped"),
        ("error", "✗ Errors", "error(s)"))
    for status, label, _ in groups:
        group_items = [i for i in report.get("items", []) if i.get("status") == status]
        if not group_items:
            continue
        print_line(f"  {label}:")
        for item in group_items:
            destination = str(item.get("destination") or "").replace(str(Path.home()), "~")
            if status != "imported":
                tail = f" {item.get('reason', '')}"
            elif item.get("kind") == "hooks":  # several hooks land on one list: name the hook too
                tail = f"{item.get('source')} → {destination}"
            else:
                tail = f"→ {destination}"
            print_line(f"      {item.get('kind', 'unknown'):<22s} {tail}")
            for note in item.get("notes") or ():
                print_line(f"          ⚠ {note}")
        print_line()
    if stripped := report.get("stripped_secrets"):
        print_line("  ⚷ Secrets stripped (never imported):")
        for name in stripped:
            print_line(f"      {name}")
        home = _tilde(eva_home) if eva_home is not None else "~/.hermes"
        print_info(f"Re-add them deliberately in {home}/.env." if from_setup
                   else "Re-add credentials deliberately via 'eva setup' or the profile's .env.")
        print_line()
    summary = report.get("summary", {})
    parts = [f"{summary[k]} {label}" for k, _, label in groups if summary.get(k)]
    if parts:
        print_info(f"Summary: {', '.join(parts)}")
