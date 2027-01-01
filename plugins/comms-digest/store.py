"""Saved-digest store for the comms-digest plugin.

Every ``digest_write`` call saves a record under ``services.data_dir/digests``:

    digests/<id>/digest.json   the full digest document (eva.comms-digest/1)
    digests/<id>/saved.json    record: id, saved_at, title, format, path,
                               content, markdown, counts, window, digest_path
    digests/latest.json        copy of the newest record (digest_latest reads this)

The id is a UTC timestamp (``YYYYMMDD-HHMMSS`` with a ``-2`` suffix on collision).
The newest 50 saved digests are kept; older ones are pruned. Nothing is written
outside ``services.data_dir`` here.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SAVED_SCHEMA = "eva.comms-digest-saved/1"
MAX_SAVED = 50
_ID_RE = re.compile(r"^\d{8}-\d{6}(?:-\d+)?$")


def digests_root(services: Any) -> Path:
    """The digests directory under the plugin's data directory (not created)."""
    return Path(services.data_dir) / "digests"


def allocate_id(root: Path, moment: datetime) -> str:
    """Pick the next free timestamp id under *root*."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    stamp = moment.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
    ident = stamp
    counter = 1
    while (root / ident).exists():
        counter += 1
        ident = f"{stamp}-{counter}"
    return ident


def write_json(path: Path, payload: Any) -> None:
    """Write a JSON document atomically (temp file + ``os.replace``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def save_record(
    services: Any,
    *,
    digest: dict[str, Any],
    ident: str,
    saved_dir: Path,
    fmt: str,
    content: str,
    markdown: str,
    artifact_path: Path,
    saved_at: datetime,
) -> dict[str, Any]:
    """Persist the digest document, its rendered content and the latest pointer."""
    moment = saved_at.astimezone(timezone.utc) if saved_at.tzinfo else saved_at.replace(tzinfo=timezone.utc)
    record: dict[str, Any] = {
        "schema": SAVED_SCHEMA,
        "id": ident,
        "saved_at": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "title": digest.get("title") or "",
        "format": fmt,
        "path": str(artifact_path),
        "bytes": len(content.encode("utf-8")),
        "generated_at": digest.get("generated_at") or "",
        "digest_path": str(saved_dir / "digest.json"),
        "content": content,
        "markdown": markdown,
        "counts": digest.get("counts") or {},
        "window": digest.get("window") or {},
    }
    write_json(saved_dir / "digest.json", digest)
    write_json(saved_dir / "saved.json", record)
    root = saved_dir.parent
    write_json(root / "latest.json", record)
    prune(root)
    return record


def prune(root: Path, *, keep: int | None = None) -> None:
    """Remove the oldest saved-digest directories beyond *keep* (default ``MAX_SAVED``)."""
    limit = MAX_SAVED if keep is None else int(keep)
    try:
        entries = sorted(
            [entry for entry in root.iterdir() if entry.is_dir() and _ID_RE.fullmatch(entry.name)],
            key=lambda entry: entry.name,
        )
    except OSError:
        return
    while len(entries) > limit:
        victim = entries.pop(0)
        shutil.rmtree(victim, ignore_errors=True)


def load_latest(services: Any) -> dict[str, Any]:
    """Return the newest saved digest record with its document, or a not-found dict."""
    root = digests_root(services)
    latest_file = root / "latest.json"
    record: dict[str, Any] | None = None
    if latest_file.is_file():
        try:
            candidate = json.loads(latest_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            candidate = None
        if isinstance(candidate, dict) and candidate.get("schema") == SAVED_SCHEMA:
            record = candidate
    if record is None:
        # Fallback: scan saved-digest directories newest-first (e.g. latest.json lost).
        try:
            candidates = sorted(
                [entry for entry in root.iterdir() if entry.is_dir() and _ID_RE.fullmatch(entry.name)],
                key=lambda entry: entry.name,
            )
        except OSError:
            candidates = []
        for directory in reversed(candidates):
            saved_file = directory / "saved.json"
            if not saved_file.is_file():
                continue
            try:
                candidate = json.loads(saved_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(candidate, dict) and candidate.get("schema") == SAVED_SCHEMA:
                record = candidate
                break
    if record is None:
        return {"found": False, "message": "No saved digest yet. Run digest_write (or `eva digest build`) first."}

    digest = None
    digest_path = Path(str(record.get("digest_path") or ""))
    if not digest_path.is_file() and record.get("id"):
        digest_path = root / str(record["id"]) / "digest.json"
    if digest_path.is_file():
        try:
            digest = json.loads(digest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            digest = None
    if isinstance(digest, dict):
        record = dict(record)
        record["digest"] = digest
        record["digest_path"] = str(digest_path)
    record = dict(record)
    record["found"] = True
    record["latest_path"] = str(latest_file)
    return record


__all__ = [
    "MAX_SAVED",
    "SAVED_SCHEMA",
    "allocate_id",
    "digests_root",
    "load_latest",
    "prune",
    "save_record",
    "write_json",
]