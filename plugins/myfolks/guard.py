"""pre_tool_call rule: refuse AI tool calls that directly name the store, its keys or the typed history.

This is defense in depth. An indirect route, such as a wildcard in a shell command, can get past it.
The protected folders come from the SDK services (``services.data_dir`` and
``services.profile_home``), never from a hard-coded Hermes path.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
from pathlib import Path
from typing import Iterable, Iterator, Optional

from . import messages

logger = logging.getLogger(__name__)

HISTORY_FILE = ".hermes_history"
_DATA_FRAGMENT = "plugin-data/myfolks"
_MAX_TOKENS = 500
_FILE_BODY_KEYS = {"content", "old_string", "new_string"}
_FILE_WRITE_TOOLS = {"write_file", "patch"}
TERMINAL_ONLY_SUBCOMMANDS = frozenset({"setup", "recover", "pair", "import", "backup", "restore", "export"})
_TERMINAL_ONLY_COMMANDS = re.compile(r"\bmyfolks\s+(" + "|".join(sorted(TERMINAL_ONLY_SUBCOMMANDS)) + r")\b")
_SEPARATORS = re.compile(r"[=:;|&<>()`,'\"\s]+")


def protected_paths(services=None, *, data_dir=None, profile_home=None) -> tuple[Path, Path]:
    """The plugin's data folder (store, versions, device key) and this profile's typed history."""
    if services is not None:
        data = Path(services.data_dir)
        home = Path(services.profile_home)
    else:
        if data_dir is None:
            raise ValueError("protected_paths needs services or data_dir/profile_home")
        data = Path(data_dir)
        home = Path(profile_home) if profile_home is not None else data.parent
    return data.resolve(), (home / HISTORY_FILE).resolve()


def _strings(args, tool_name: str, key: Optional[str] = None) -> Iterator[str]:
    if isinstance(args, str):
        if not (tool_name in _FILE_WRITE_TOOLS and key in _FILE_BODY_KEYS):
            yield args
    elif isinstance(args, dict):
        for name, value in args.items():
            yield from _strings(value, tool_name, name)
    elif isinstance(args, (list, tuple)):
        for value in args:
            yield from _strings(value, tool_name, key)


def _candidates(text: str) -> Iterator[str]:
    yield text
    try:
        words = shlex.split(text, posix=True)
    except ValueError:
        words = text.split()
    for word in words[:_MAX_TOKENS]:
        yield word
        yield from (piece for piece in _SEPARATORS.split(word) if piece and piece != word)


def _shell_words(text: str) -> list[str]:
    """Words as a shell would see them: quotes removed and joined, separators such as ; and | split off."""
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)[:_MAX_TOKENS]
    except ValueError:
        words = text.split()[:_MAX_TOKENS]
    return [piece for word in words for piece in word.lower().split() if piece]


def names_terminal_only_command(text: str) -> bool:
    """Whether a command line runs a terminal-only myfolks subcommand, however it is quoted."""
    lowered = text.lower()
    if "myfolks" not in lowered.replace('"', "").replace("'", "").replace("\\", ""):
        return False
    if _TERMINAL_ONLY_COMMANDS.search(lowered):
        return True
    words = _shell_words(text)
    for position, word in enumerate(words):
        if word.rsplit("/", 1)[-1] != "myfolks":
            continue
        following = [w for w in words[position + 1:position + 4] if not w.startswith("-")]
        if following and following[0] in TERMINAL_ONLY_SUBCOMMANDS:
            return True
    return False


def _expand(candidate: str, home: str) -> str:
    expanded = (
        candidate.replace("${HERMES_HOME}", home)
        .replace("$HERMES_HOME", home)
        .replace("${EVA_HOME}", home)
        .replace("$EVA_HOME", home)
    )
    return os.path.expanduser(os.path.expandvars(expanded))


def _resolves_inside(path_text: str, workdir: str, protected: Iterable[Path]) -> bool:
    if len(path_text) > 4096 or "\n" in path_text or "\x00" in path_text:
        return False
    path = Path(path_text if os.path.isabs(path_text) else os.path.join(workdir, path_text))
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return any(resolved == root or root in resolved.parents for root in protected)


def touches_protected(tool_name: str, args: dict, protected: tuple[Path, ...], home: str, cwd: Optional[str] = None) -> bool:
    workdir = str((args or {}).get("workdir") or cwd or os.getcwd())
    literals = [str(root) for root in protected]
    for text in _strings(args, tool_name):
        lowered = text.lower()
        if names_terminal_only_command(text):
            return True
        if _DATA_FRAGMENT in lowered or HISTORY_FILE in lowered or any(literal in text for literal in literals):
            return True
        if any(_resolves_inside(_expand(candidate, home), workdir, protected) for candidate in _candidates(text)):
            return True
    return False


FAILURE_MARKER = "guard-failed"
_FALLBACK_WORDS = ("myfolks", "plugin-data", "plugin_data", HISTORY_FILE)


def _mentions_myfolks(tool_name, args) -> bool:
    """The plain check used when the full guard errors: does the call's text name MyFolks or its data?"""
    try:
        text = f"{tool_name} {args!r}".lower()
    except Exception:
        return False
    return any(word in text for word in _FALLBACK_WORDS)


def _note_failure(directory: Optional[Path] = None) -> None:
    """Leave a marker so the owner is told once, next time they use /contacts on the computer."""
    try:
        if directory is not None:
            (Path(directory) / FAILURE_MARKER).touch()
    except Exception:
        pass


def take_failure_notice(directory) -> bool:
    """Whether the guard failed since the owner was last told. Clears the marker."""
    try:
        marker = directory / FAILURE_MARKER
        if marker.exists():
            marker.unlink()
            return True
    except Exception:
        pass
    return False


def pre_tool_call(tool_name: str, args: dict, task_id: str = "", *, services=None, data_dir=None, profile_home=None, **_context) -> Optional[str]:
    """Return the block message when this tool call names protected MyFolks data, else None."""
    protected = None
    try:
        protected = protected_paths(services, data_dir=data_dir, profile_home=profile_home)
        home = str(Path(profile_home) if profile_home is not None else Path(services.profile_home if services is not None else data_dir))
        if touches_protected(tool_name, args, protected, home):
            return messages.AI_BLOCKED
    except Exception as exc:
        logger.error("MyFolks guard failed: %s", type(exc).__name__)
        _note_failure(protected[0] if protected else (Path(data_dir) if data_dir is not None else (Path(services.data_dir) if services is not None else None)))
        if _mentions_myfolks(tool_name, args):
            return messages.AI_BLOCKED
    return None
