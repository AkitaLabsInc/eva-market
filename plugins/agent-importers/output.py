"""Console output and file-policy checks for the import commands.

The importers print progress and ask questions as plain functions.  This module is the one place
that knows how a line reaches the user and whether a file write is allowed: a CLI handler opens a
:func:`using` block with its ``CliContext`` and every helper below reads the current one.  Outside
such a block (unit tests calling an importer directly) output goes to standard output and no file
policy is applied.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator, Optional


class _Console:
    """What the helpers below need from a ``CliContext``."""

    def __init__(self, echo, ui=None, policy=None, redaction=None) -> None:
        self._echo = echo
        self._ui = ui
        self._policy = policy
        self._redaction = redaction

    def line(self, text: str = "") -> None:
        for part in str(text).splitlines() or [""]:
            self._echo(part)

    def styled(self, text: str, style: str) -> None:
        for part in str(text).splitlines() or [""]:
            self._echo(part, style=style)

    @property
    def interactive(self) -> bool:
        return self._ui is not None and bool(getattr(self._ui, "interactive", False))

    def confirm(self, question: str, default: bool) -> bool:
        if not self.interactive or self._ui is None:
            return default
        try:
            return bool(self._ui.confirm(question, default=default))
        except Exception:
            return default

    def check_write(self, path: Path) -> Optional[str]:
        if self._policy is None:
            return None
        try:
            return self._policy.check_write(str(path))
        except Exception:
            return None

    def check_read(self, path: Path) -> Optional[str]:
        if self._policy is None:
            return None
        try:
            return self._policy.check_read(str(path))
        except Exception:
            return None

    def redact(self, text: str) -> str:
        if self._redaction is None:
            return text
        try:
            return str(self._redaction.redact(text))
        except Exception:
            return text


class _PlainConsole:
    """Fallback when no CLI handler is running (direct importer calls from tests or scripts)."""

    interactive = False

    def line(self, text: str = "") -> None:
        print(text)

    def styled(self, text: str, style: str) -> None:
        for part in str(text).splitlines() or [""]:
            print(part)

    def confirm(self, question: str, default: bool) -> bool:
        return default

    def check_write(self, path: Path) -> Optional[str]:
        return None

    def check_read(self, path: Path) -> Optional[str]:
        return None

    def redact(self, text: str) -> str:
        return text


_current: ContextVar[Any] = ContextVar("agent_importers_console", default=None)


def _console():
    found = _current.get()
    return found if found is not None else _PLAIN


_PLAIN = _PlainConsole()


@contextmanager
def using(ctx) -> Iterator[None]:
    """Route the helpers below to ``ctx.echo``/``ctx.ui``/``ctx.services`` for one command."""
    services = getattr(ctx, "services", None)
    console = _Console(
        echo=ctx.echo,
        ui=getattr(ctx, "ui", None),
        policy=getattr(services, "policy", None),
        redaction=getattr(services, "redaction", None),
    )
    token = _current.set(console)
    try:
        yield console
    finally:
        _current.reset(token)


# ── printing helpers (the old hermes_cli.cli_output names) ──────────────────────


def print_line(text: Any = "") -> None:
    _console().line("" if text is None else str(text))


def print_header(text: str) -> None:
    _console().styled(text, "header")


def print_info(text: str) -> None:
    _console().styled(text, "info")


def print_success(text: str) -> None:
    _console().styled(text, "success")


def print_warning(text: str) -> None:
    _console().styled(text, "warning")


def print_error(text: str) -> None:
    _console().styled(text, "error")


def prompt_yes_no(question: str, default: bool = False) -> bool:
    return _console().confirm(question, default)


def ask(prompt: str, default: str = "") -> Optional[str]:
    """Ask for one line of text; None when nobody can answer here."""
    running = _console()
    ui = getattr(running, "_ui", None)
    if ui is None or not getattr(running, "interactive", False):
        return None
    try:
        return ui.ask(prompt, default=default)
    except Exception:
        return None


def is_interactive() -> bool:
    """Whether a person can answer at this terminal."""
    return bool(_console().interactive)


def read_input(*, raw: bool = False) -> str:
    """Read pasted text through the CLI's input surface; empty when there is none."""
    running = _console()
    ui = getattr(running, "_ui", None)
    if ui is not None:
        try:
            return ui.read_input(raw=raw)
        except Exception:
            return ""
    if sys.stdin is not None and not sys.stdin.isatty():
        try:
            return sys.stdin.read()
        except OSError:
            return ""
    return ""


def redact(text: str) -> str:
    """Mask secrets recognized by the host (Eva's redaction service) in ``text``."""
    return _console().redact(text)


def check_write(path: Path) -> Optional[str]:
    """The host's refusal for writing ``path``, or None."""
    return _console().check_write(Path(path))


def check_read(path: Path) -> Optional[str]:
    """The host's refusal for reading ``path``, or None."""
    return _console().check_read(Path(path))
