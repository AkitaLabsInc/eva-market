"""The active profile's SDK services for the duration of one tool call or HTTP request.

The git-review backend is shared by the agent tool (``git_review_select``) and the
Desktop pane's HTTP routes. Both run with the serving profile's ``Services``, so the
plugin reads its settings, data directory, profile home and terminal workspace from
there instead of reaching into Eva's configuration files itself.

``api.build_router()`` binds the request's services around every route handler and the
tool handler binds ``ToolCall.services``; helpers call :func:`current` to reach them.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator

_current: ContextVar[Any | None] = ContextVar("git_review_services", default=None)

SETTINGS_KEYS = ("repos", "roots", "read_only", "run_repo_programs")


@contextmanager
def using(services: Any) -> Iterator[Any]:
    """Bind *services* for the current context and restore the previous binding."""
    token = _current.set(services)
    try:
        yield services
    finally:
        _current.reset(token)


def current() -> Any:
    """The serving profile's ``Services``; raises outside a tool call or route."""
    services = _current.get()
    if services is None:
        raise RuntimeError("git-review has no active profile services")
    return services


def data_dir() -> Path:
    """The plugin's own profile-local data directory (selection DB, turn snapshots)."""
    return Path(current().data_dir)


def profile_home() -> Path:
    """The serving profile's home directory (session history lives here)."""
    return Path(current().profile_home)


def setting(name: str, default: Any = None) -> Any:
    """One plugin setting, from ``plugins.entries.git-review.settings``."""
    return current().settings.get(name, default)


def settings() -> dict[str, Any]:
    """The plugin's declared non-secret settings, unreadable ones omitted."""
    values: dict[str, Any] = {}
    for key in SETTINGS_KEYS:
        try:
            value = current().settings.get(key)
        except Exception:  # malformed settings: fall back to the callers' defaults
            continue
        if value is not None:
            values[key] = value
    return values


def terminal_cwd() -> str:
    """The profile's declared workspace (``terminal.cwd``), empty when unset or '.'."""
    try:
        value = current().host_settings.get("terminal.cwd")
    except Exception:  # no terminal setting available in this host
        return ""
    text = str(value).strip() if value else ""
    return "" if text in ("", ".") else text


def flag(value: Any) -> bool:
    """A boolean setting given as bool, 1/0 or a true/yes/on string."""
    return value is True or str(value).strip().lower() in ("1", "true", "yes", "on")
