"""File storage for Agenda: the open list, the archive, and the seen cache.

Three files live under the profile's plugin data directory
(``services.data_dir``):

* ``open.json``     – the live entries, as a JSON list of rows
* ``archive.jsonl`` – closed entries, one JSON row per line, append-only
* ``seen.json``     – per-chat record of what the turn hook last showed

A missing or corrupt file reads as empty rather than raising: a damaged
agenda must never break a conversation turn.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .entries import Entry

OPEN_NAME = "open.json"
ARCHIVE_NAME = "archive.jsonl"
SEEN_NAME = "seen.json"


class Ledger:
    """Reads and writes the three Agenda files for one services object."""

    def __init__(self, services):
        self.root = Path(services.data_dir)

    # -- paths ----------------------------------------------------------------

    @property
    def open_path(self) -> Path:
        return self.root / OPEN_NAME

    @property
    def archive_path(self) -> Path:
        return self.root / ARCHIVE_NAME

    @property
    def seen_path(self) -> Path:
        return self.root / SEEN_NAME

    # -- open entries ---------------------------------------------------------

    def load_open(self) -> list[Entry]:
        try:
            rows = json.loads(self.open_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(rows, list):
            return []
        entries = []
        for row in rows:
            try:
                entries.append(Entry.from_row(row))
            except Exception:
                continue
        return entries

    def save_open(self, entries: list[Entry]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            [entry.to_row() for entry in entries], indent=1, ensure_ascii=False
        )
        self._replace_atomically(self.open_path, payload)

    # -- archive --------------------------------------------------------------

    def append_closed(self, entry: Entry) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with self.archive_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry.to_row(closed=True), ensure_ascii=False))
            handle.write("\n")

    def archive_lines(self) -> list[str]:
        if not self.archive_path.exists():
            return []
        return self.archive_path.read_text(encoding="utf-8").splitlines()

    # -- seen cache -----------------------------------------------------------

    def load_seen(self) -> dict:
        try:
            seen = json.loads(self.seen_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return seen if isinstance(seen, dict) else {}

    def save_seen(self, seen: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._replace_atomically(
            self.seen_path, json.dumps(seen, ensure_ascii=False)
        )

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def _replace_atomically(target: Path, payload: str) -> None:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=target.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
