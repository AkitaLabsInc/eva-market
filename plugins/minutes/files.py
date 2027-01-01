"""Policy-checked file reads/writes for Minutes CLI and exports.

Writes go only to user-supplied paths after ``services.policy.check_write``
allows them (or under ``services.data_dir``, which is always the plugin's own).
"""

from __future__ import annotations

import os
from pathlib import Path

from .errors import MinutesError

__all__ = ["read_text_file", "write_bytes", "resolve_path"]

_MAX_READ_BYTES = 10 * 1024 * 1024


def resolve_path(path: str | os.PathLike[str]) -> Path:
    """Absolutise and expand ``~`` without requiring the file to exist."""
    return Path(os.path.expanduser(str(path))).resolve()


def read_text_file(services, path: str, *, max_bytes: int = _MAX_READ_BYTES) -> str:
    """Read a UTF-8 text file after ``services.policy.check_read`` allows it."""
    if not isinstance(path, str) or not path.strip():
        raise MinutesError("A file path is required.", "invalid_arguments")
    target = resolve_path(path)
    denial = services.policy.check_read(target)
    if denial:
        raise MinutesError(f"Read denied for {target}: {denial}", "read_denied")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise MinutesError(
            f"Could not read {target}: {exc.strerror or type(exc).__name__}", "read_failed"
        ) from exc
    if size > max_bytes:
        raise MinutesError(
            f"{target} is too large to read ({size} bytes; limit {max_bytes}).", "read_failed"
        )
    try:
        return target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise MinutesError(f"{target} is not valid UTF-8 text.", "read_failed") from exc
    except OSError as exc:
        raise MinutesError(
            f"Could not read {target}: {exc.strerror or type(exc).__name__}", "read_failed"
        ) from exc


def write_bytes(services, path: str, data: bytes) -> Path:
    """Write bytes to a user-supplied path after a policy check; returns the path."""
    if not isinstance(path, str) or not path.strip():
        raise MinutesError("A file path is required.", "invalid_arguments")
    target = resolve_path(path)
    denial = services.policy.check_write(target)
    if denial:
        raise MinutesError(f"Write denied for {target}: {denial}", "write_denied")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(data)
    except OSError as exc:
        raise MinutesError(
            f"Could not write {target}: {exc.strerror or type(exc).__name__}", "write_failed"
        ) from exc
    return target
