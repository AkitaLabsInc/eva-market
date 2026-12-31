"""Tiny JSON file helpers shared by the bot, process manager, node registry and node server.

Standard library only: atomic JSON writes (owner-only files are created 0600 before any byte
lands) and the cross-process lock around ``say_queue.jsonl``.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

try:  # POSIX only (Linux/macOS): the plugin is unsupported on Windows.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

_say_queue_lock_holder = threading.local()
_LOCK_POLL_S = 0.05
_DEFAULT_FILE_MODE = 0o644


def read_json(path: Path) -> Optional[Any]:
    """Parsed JSON from *path*, or None when missing/unreadable/malformed."""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def atomic_json_write(
    path: str | Path,
    data: Any,
    *,
    indent: int | None = 2,
    mode: int | None = None,
    ensure_ascii: bool = False,
) -> None:
    """Write JSON to *path* atomically (temp file in the same directory, fsync, replace).

    ``mode=0o600`` is the private-credential form: ``mkstemp`` creates the temp file owner-only
    from the start, so the payload is never umask-readable. Without *mode* an existing file keeps
    its permissions and a new file gets 0644.
    """
    path = Path(path)
    if mode is None:
        mode = (path.stat().st_mode & 0o777) if path.exists() else _DEFAULT_FILE_MODE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            json.dump(data, handle, indent=indent, ensure_ascii=ensure_ascii)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextmanager
def say_queue_lock(queue_path: Path, timeout: float = 10.0) -> Iterator[None]:
    """Cross-process lock around ``say_queue.jsonl`` edits. The bot's speaker re-reads and rewrites
    the queue to drop what it spoke; an agent-side append landing in between would be wiped by the
    rewrite. Reentrant per thread; waits up to *timeout* seconds for another process."""
    queue_path = Path(queue_path)
    lock_path = queue_path.with_name(queue_path.name + ".lock")

    depth = getattr(_say_queue_lock_holder, "depth", 0)
    if depth > 0:  # same thread already holds this lock
        _say_queue_lock_holder.depth = depth + 1
        try:
            yield
        finally:
            _say_queue_lock_holder.depth -= 1
        return

    if fcntl is None:  # pragma: no cover — no advisory locks on this platform
        _say_queue_lock_holder.depth = 1
        try:
            yield
        finally:
            _say_queue_lock_holder.depth = 0
        return

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as handle:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out waiting for say queue lock ({lock_path})"
                    ) from exc
                time.sleep(_LOCK_POLL_S)
        _say_queue_lock_holder.depth = 1
        try:
            yield
        finally:
            _say_queue_lock_holder.depth = 0
            with contextlib.suppress(OSError):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
