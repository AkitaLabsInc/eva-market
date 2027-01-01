"""Small shared helpers: clock parsing, JSON, hashing, ids and the plugin's error type.

Every function that depends on the clock accepts an explicit ``now`` value (an ISO-8601
string, or ``None`` for the real UTC clock) so tests and reports are reproducible.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc


class SwarmError(Exception):
    """An expected, user-presentable failure with a stable reason code.

    ``commit=True`` tells the database session to keep writes made before the refusal (for
    example recycling a lease that turned out to be expired during submit) instead of
    rolling them back with the error.
    """

    def __init__(self, message: str, reason: str, *, commit: bool = False, **details: Any) -> None:
        super().__init__(message)
        self.reason = reason
        self.commit = commit
        self.details = details


def iso(moment: datetime) -> str:
    """Format an aware (or naive, treated as UTC) datetime as UTC ISO-8601 with a Z."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_now(value: str | None = None, *, field: str = "now") -> datetime:
    """Return an aware UTC datetime. ``None`` or blank means the real clock."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return datetime.now(UTC)
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as exc:
            raise SwarmError(
                f"{field} must be an ISO-8601 date-time (e.g. 2027-01-01T09:30:00Z): {value!r}",
                "invalid_time",
            ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def dumps(value: Any) -> str:
    """Compact, deterministic JSON for database columns."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def loads(text: str | None, default: Any = None) -> Any:
    """Parse a JSON column; blank or invalid content yields ``default``."""
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hash_file(path: str | Path) -> tuple[str, int]:
    """Return (sha256 hex digest, byte size) for a file, streaming in 1 MiB chunks."""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def normalize_text(text: str) -> str:
    """Lower-case and collapse whitespace: the blackboard's dedupe key basis."""
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def slugify(text: str, *, max_len: int = 40) -> str:
    """A filesystem- and blueprint-id-safe slug (lower-case, ASCII, hyphenated)."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("-")
    return cleaned


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


def plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")
