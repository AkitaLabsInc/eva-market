"""``eva import-agent grok-bot --status``: where a many-Bot migration stands, read-only.

Joins three things that already exist on disk:

- the Bots the Grok Bot app on this computer lists (:mod:`.grok_bot_cache`);
- the exports found the way an import finds them (``--source``, else ``~/Downloads``), parsed with
  the import's own reader, so a cut-off or refused file is a problem to fix, never progress;
- the profiles an import was applied to: each one's ``grok-bot-import/imported.json`` (written when
  an import is applied), plus the import note an earlier plugin version left in ``MEMORY.md``.

A Bot is "imported" only when a profile records the applied import; an export file alone is
"exported, not imported". Nothing is written.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional, Sequence

from .grok_bot import AGENT, GrokBotImporter, applied_ledger_path, find_export_files, read_applied_ledger
from .importer import read_text

# The import note every applied Grok Bot import with routines has left in the profile's MEMORY.md.
_LEGACY_NOTE_RE = re.compile(r"Imported from Grok Bot on (?P<date>\d{4}-\d{2}-\d{2}): Bot '(?P<name>.+?)' routines")


class Stage(Enum):
    IMPORTED = "imported"
    EXPORTED = "exported, not imported"
    NEEDS_EXPORT = "needs an export"


@dataclass(frozen=True)
class BotProgress:
    name: str
    stage: Stage
    detail: str  # the profile and date, or the export file
    next_step: str  # the command that moves it on; empty once imported


@dataclass(frozen=True)
class Applied:
    profile: str
    when: str


def profile_homes(eva_home: Path, profile: str = "default") -> list[tuple[str, Path]]:
    """(profile name, home) for the profile running the command. A plugin's services name its
    profile and its home, not every other profile's directory, so this is the one it reports on."""
    return [(profile or "default", Path(eva_home))]


def applied_imports(homes: Sequence[tuple[str, Path]]) -> dict[str, tuple[str, list[Applied]]]:
    """Bot name (lowercase) → (its spelling, every profile its import was applied to)."""
    found: dict[str, tuple[str, list[Applied]]] = {}
    for profile, home in homes:
        ledger = read_applied_ledger(applied_ledger_path(home, AGENT))
        records = {key: (str(r.get("name") or key), str(r.get("imported_at") or "")[:10])
                   for key, r in ledger.items() if not r.get("failed")}
        memory = home / "memories" / "MEMORY.md"
        if memory.is_file():
            for match in _LEGACY_NOTE_RE.finditer(read_text(memory)):
                if match["name"].lower() not in ledger:  # a failed import's note is not an import
                    records.setdefault(match["name"].lower(), (match["name"], match["date"]))
        for key, (name, when) in records.items():
            found.setdefault(key, (name, []))[1].append(Applied(profile, when))
    return found


def collect_progress(source: Optional[Path], eva_home: Optional[Path] = None,
                     profile: str = "default") -> tuple[list[BotProgress], list[str]]:
    """Every Bot the app lists, an export holds or a profile imported, in app order; and the export
    files that could not be read (each named with its reason)."""
    from .grok_bot_cache import read_cache

    eva_home = Path(eva_home) if eva_home is not None else Path.home() / ".hermes"
    files = find_export_files(source)
    reader = GrokBotImporter(files, eva_home)
    exported = {str(bot["name"]).strip().lower(): (str(bot["name"]).strip(), path)
                for path, bot in reader.load_bots()}
    problems = [f"{Path(str(i['source'])).name}: {i['reason']}" for i in reader.items if i.get("status") == "error"]
    applied = applied_imports(profile_homes(eva_home, profile))

    names: dict[str, str] = {}
    for name in [*read_cache().bots, *(n for n, _ in exported.values()), *(n for n, _ in applied.values())]:
        names.setdefault(name.lower(), name)
    rows: list[BotProgress] = []
    for key, name in names.items():
        quoted = shlex.quote(name)
        if key in applied:
            where = ", ".join(f"profile '{a.profile}'" + (f" ({a.when})" if a.when else "") for a in applied[key][1])
            rows.append(BotProgress(name, Stage.IMPORTED, where, ""))
        elif key in exported:
            files = reader.origins[key]
            # Its own file, so the import does not re-read every other (perhaps broken) export; a
            # Bot split across files imports from the place this status read, so no part is left out.
            where = (_shell_path(files[0]) if len(files) == 1 else
                     _shell_path(source) if source is not None else "")
            rows.append(BotProgress(name, Stage.EXPORTED, " + ".join(f.name for f in files),
                                    "eva import-agent grok-bot" + (f" --source {where}" if where else "")
                                    + f" --bot {quoted}"))
        else:
            rows.append(BotProgress(name, Stage.NEEDS_EXPORT, "",
                                    f"eva import-agent grok-bot --export-prompt --bot {quoted}"))
    return rows, problems


def _shell_path(path: Path) -> str:
    """``path`` as a pasteable argument, ``~/``-relative when under the home directory."""
    try:
        return "~/" + shlex.quote(path.relative_to(Path.home()).as_posix())
    except ValueError:
        return shlex.quote(str(path))


def print_progress(source: Optional[Path], eva_home: Optional[Path] = None,
                   profile: str = "default") -> None:
    from .output import print_header, print_info, print_warning

    rows, problems = collect_progress(source, eva_home, profile)
    from .output import print_line
    print_line()
    print_header("Grok Bot migration status")
    if not rows:
        print_info("No Grok Bots found: the Grok Bot app is not on this computer, no export was found"
                   + (f" in {source}" if source is not None else " in ~/Downloads")
                   + " and no profile has imported one yet.")
    width = max((len(r.name) for r in rows), default=0)
    for row in rows:
        detail = f" → {row.detail}" if row.stage is Stage.IMPORTED else (f" ({row.detail})" if row.detail else "")
        step = f"    next: {row.next_step}" if row.next_step else ""
        print_line(f"  {row.name:<{width}}  {row.stage.value}{detail}{step}")
    if problems:
        print_line()
        print_warning("Exports that could not be read (they do not count as progress):")
        for problem in problems:
            print_line(f"    {problem}")
    if rows:
        done = sum(r.stage is Stage.IMPORTED for r in rows)
        exported = sum(r.stage is Stage.EXPORTED for r in rows)
        print_line()
        print_info(f"{done} of {len(rows)} imported, {exported} exported but not imported, "
                   f"{len(rows) - done - exported} still need an export.")
