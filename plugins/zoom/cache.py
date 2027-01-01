"""JSON response cache stored in ``cache.json`` under ``services.data_dir``.

Every read and write is checked through ``services.policy.check_read`` /
``check_write`` on the cache file (and its temporary sibling) first. A denial,
corrupt file, read-only directory or full disk is ignored: the plugin simply
continues without caching. Writes are atomic (temp file + replace) and expired
entries are pruned as new ones are stored.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)


def iso_utc(timestamp: float) -> str:
    """Format an epoch timestamp as ``YYYY-MM-DDTHH:MM:SSZ``."""
    return datetime.fromtimestamp(float(timestamp), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class JsonCache:
    """Small TTL cache backed by one JSON file in the plugin data directory."""

    def __init__(
        self,
        directory: Path | str,
        services: Any = None,
        *,
        clock: Callable[[], float] | None = None,
        filename: str = "cache.json",
    ) -> None:
        self.directory = Path(directory)
        self.path = self.directory / filename
        self._services = services
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._warned = False

    # -- policy and IO -----------------------------------------------------------

    def _allowed(self, check: str, path: Path) -> bool:
        policy = getattr(self._services, "policy", None) if self._services is not None else None
        if policy is None:
            return True
        try:
            refusal = getattr(policy, check)(str(path))
        except Exception as exc:  # noqa: BLE001 - policy failure denies by default
            self._warn(exc)
            return False
        if refusal:
            self._warn(Exception(str(refusal)))
            return False
        return True

    def _warn(self, exc: BaseException) -> None:
        if not self._warned:
            self._warned = True
            logger.info("zoom cache unavailable (%s); continuing without it", type(exc).__name__)

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        if not self._allowed("check_read", self.path):
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            self._warn(exc)
            return {}
        entries = raw.get("entries") if isinstance(raw, dict) else None
        return entries if isinstance(entries, dict) else {}

    def _save(self, entries: dict[str, Any]) -> bool:
        if not self._allowed("check_write", self.path):
            return False
        tmp = self.path.with_name(self.path.name + ".tmp")
        if not self._allowed("check_write", tmp):
            return False
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(
                {"version": 1, "entries": entries}, ensure_ascii=False, separators=(",", ":")
            )
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except OSError as exc:
            self._warn(exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return False

    # -- cache API ---------------------------------------------------------------

    def get(self, key: str, ttl: float) -> dict[str, Any] | None:
        """Return ``{"value", "fetched_at", "fresh"}`` or None when absent/denied."""
        if ttl <= 0:
            return None
        with self._lock:
            entries = self._load()
        entry = entries.get(key)
        if not isinstance(entry, dict):
            return None
        try:
            created = float(entry.get("created_at", 0.0))
            expires_at = float(entry.get("expires_at", 0.0))
        except (TypeError, ValueError):
            return None
        now = float(self._clock())
        if created > now + 60.0:
            return None
        if expires_at and expires_at < now - 86400.0:
            return None
        fetched_at = entry.get("fetched_at")
        return {
            "value": entry.get("value"),
            "fetched_at": fetched_at if isinstance(fetched_at, str) and fetched_at else iso_utc(created),
            "fresh": (now - created) < float(ttl),
        }

    def set(
        self,
        key: str,
        value: Any,
        *,
        ttl: float,
        fetched_at: str | None = None,
    ) -> bool:
        if ttl <= 0:
            return False
        now = float(self._clock())
        with self._lock:
            entries = self._load()
            pruned: dict[str, Any] = {}
            for existing_key, entry in entries.items():
                if not isinstance(entry, dict):
                    continue
                try:
                    expires_at = float(entry.get("expires_at", 0.0))
                except (TypeError, ValueError):
                    continue
                if expires_at >= now - 86400.0:
                    pruned[existing_key] = entry
            pruned[key] = {
                "value": value,
                "created_at": now,
                "expires_at": now + float(ttl),
                "fetched_at": fetched_at or iso_utc(now),
            }
            return self._save(pruned)

    def delete(self, key: str) -> bool:
        with self._lock:
            entries = self._load()
            if key not in entries:
                return False
            entries.pop(key, None)
            return self._save(entries)

    def delete_prefix(self, prefix: str) -> int:
        """Drop every entry whose key starts with ``prefix``; returns the count removed."""
        with self._lock:
            entries = self._load()
            matching = [key for key in entries if key.startswith(prefix)]
            if not matching:
                return 0
            for key in matching:
                entries.pop(key, None)
            self._save(entries)
            return len(matching)

    def clear(self) -> bool:
        with self._lock:
            return self._save({})
