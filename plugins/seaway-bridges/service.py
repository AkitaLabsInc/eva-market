"""Seaway-bridges service: cached page access, status aggregation and lookup.

``SeawayService`` wraps the five official bridge-status pages with a short-lived cache kept
in the profile's plugin state (``cache_ttl_seconds``, default 45 s). A failed refresh serves
the last cached page labelled ``stale`` with the error attached; with no cache it raises
``SeawayError``. When ``group='all'`` and only some pages fail, the successful groups are
still returned, ``complete`` is false and ``errors`` lists the failed groups; if every page
fails the call raises.

Pages are cached and fetched per group, so asking for one group never downloads the other
four, and status/closures/lookup calls share the same cached HTML.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

from . import sources
from .sources import GROUPS, GROUP_ORDER, SourceError, resolve_group
from .transport import FetchError, HttpTransport

DEFAULT_CACHE_TTL = 45
DEFAULT_TIMEOUT = 15
CACHE_KEY_PREFIX = "page.cache."
STATES: tuple[str, ...] = ("available", "raising_soon", "unavailable", "unknown")


class SeawayError(RuntimeError):
    """An expected failure the tools report verbatim to the model or user."""

    def __init__(self, message: str, *, reason: str = "error", group: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.group = group


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cache_key(group_id: str) -> str:
    return CACHE_KEY_PREFIX + group_id


class SeawayService:
    """Cached access to the five bridge-status pages plus status aggregation and lookup."""

    def __init__(
        self,
        services: Any,
        *,
        transport: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._clock = clock
        timeout = self._positive_setting("request_timeout_seconds", DEFAULT_TIMEOUT)
        self._transport = transport or HttpTransport(services, timeout=timeout)

    # ── settings and cache plumbing ──────────────────────────────────────────

    def _setting(self, key: str, default: Any) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key, default)
        except Exception:  # settings service unavailable or refuses the key
            return default
        return default if value is None else value

    def _positive_setting(self, key: str, default: int) -> int:
        value = self._setting(key, default)
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default
        return number if number > 0 else default

    def _cache_ttl(self) -> int:
        value = self._setting("cache_ttl_seconds", DEFAULT_CACHE_TTL)
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return DEFAULT_CACHE_TTL

    def _read_cache(self, group_id: str) -> dict[str, Any] | None:
        state = getattr(self._services, "state", None)
        if state is None:
            return None
        try:
            entry = state.get(cache_key(group_id))
        except Exception:
            return None
        if not isinstance(entry, dict):
            return None
        fetched_at = entry.get("fetched_at")
        bridges = entry.get("bridges")
        closures = entry.get("closures")
        if not isinstance(fetched_at, (int, float)) or not isinstance(bridges, list):
            return None
        if not isinstance(closures, list):
            return None
        if not bridges or not all(
            isinstance(item, dict) and item.get("group") == group_id for item in bridges
        ):
            return None
        if not all(isinstance(item, dict) for item in closures):
            return None
        return {
            "fetched_at": float(fetched_at),
            "page_title": entry.get("page_title"),
            "bridges": bridges,
            "closures": closures,
        }

    def _write_cache(self, group_id: str, page: dict[str, Any], fetched_at: float) -> None:
        state = getattr(self._services, "state", None)
        if state is None:
            return
        try:
            state.set(cache_key(group_id), {
                "fetched_at": fetched_at,
                "page_title": page.get("page_title"),
                "bridges": page["bridges"],
                "closures": page["closures"],
            })
        except Exception:
            pass

    def _load_group(self, group_id: str, *, refresh: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return ``(page, meta)`` for one group, using the cache when fresh."""
        spec = GROUPS[group_id]
        ttl = self._cache_ttl()
        now = self._clock()
        cached = None if refresh or ttl <= 0 else self._read_cache(group_id)
        if cached is not None:
            age = now - cached["fetched_at"]
            if 0 <= age < ttl:
                meta = {
                    "group": group_id,
                    "label": spec["label"],
                    "url": spec["url"],
                    "ok": True,
                    "cached": True,
                    "stale": False,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                }
                page = {
                    "page_title": cached.get("page_title"),
                    "bridges": list(cached["bridges"]),
                    "closures": list(cached["closures"]),
                }
                return page, meta

        try:
            _status, _headers, body = self._transport.get(
                spec["url"], source=spec["label"], allowed_hosts=sources.SITE_HOSTS
            )
            page = sources.parse_page(body, spec)
        except (FetchError, SourceError) as exc:
            if cached is not None:
                age = max(0, now - cached["fetched_at"])
                meta = {
                    "group": group_id,
                    "label": spec["label"],
                    "url": spec["url"],
                    "ok": True,
                    "cached": True,
                    "stale": True,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                    "error": str(exc),
                }
                stale_page = {
                    "page_title": cached.get("page_title"),
                    "bridges": list(cached["bridges"]),
                    "closures": list(cached["closures"]),
                }
                return stale_page, meta
            raise SeawayError(str(exc), reason="fetch_failed", group=group_id) from exc

        if ttl > 0:
            self._write_cache(group_id, page, now)
        meta = {
            "group": group_id,
            "label": spec["label"],
            "url": spec["url"],
            "ok": True,
            "cached": False,
            "stale": False,
            "fetched_at": iso_utc(now),
            "cache_age_seconds": 0,
        }
        return page, meta

    # ── validation helpers ───────────────────────────────────────────────────

    @staticmethod
    def _resolve(group: Any) -> str:
        try:
            return resolve_group(group)
        except ValueError as exc:
            raise SeawayError(str(exc), reason="invalid_arguments") from exc

    @staticmethod
    def _state_counts(bridges: list[dict[str, Any]]) -> dict[str, int]:
        counts = {state: 0 for state in STATES}
        for bridge in bridges:
            state = bridge.get("state")
            counts[state if state in counts else "unknown"] += 1
        return counts

    # ── collection ───────────────────────────────────────────────────────────

    def _collect(self, group: Any = "all", *, refresh: bool = False) -> dict[str, Any]:
        group_id = self._resolve(group)
        selected = list(GROUP_ORDER) if group_id == "all" else [group_id]
        bridges: list[dict[str, Any]] = []
        closures: list[dict[str, Any]] = []
        groups_meta: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []

        for name in selected:
            spec = GROUPS[name]
            try:
                page, meta = self._load_group(name, refresh=refresh)
            except SeawayError as exc:
                if group_id != "all":
                    raise
                errors.append({
                    "group": name,
                    "label": spec["label"],
                    "reason": exc.reason,
                    "message": str(exc),
                })
                groups_meta[name] = {
                    "group": name,
                    "label": spec["label"],
                    "url": spec["url"],
                    "ok": False,
                    "cached": False,
                    "stale": False,
                    "fetched_at": None,
                    "cache_age_seconds": None,
                    "bridge_count": 0,
                    "closure_count": 0,
                    "error": str(exc),
                }
                continue
            bridges.extend(page["bridges"])
            closures.extend(page["closures"])
            entry = dict(meta)
            entry["bridge_count"] = len(page["bridges"])
            entry["closure_count"] = len(page["closures"])
            groups_meta[name] = entry

        if group_id == "all" and errors and len(errors) == len(selected):
            details = "; ".join(item["message"] for item in errors)
            raise SeawayError(
                f"Could not fetch any bridge-status page ({details}).",
                reason="fetch_failed",
            )

        return {
            "group": group_id,
            "bridges": bridges,
            "closures": closures,
            "groups": groups_meta,
            "errors": errors,
        }

    # ── public operations ────────────────────────────────────────────────────

    def status(self, group: Any = "all", refresh: bool = False) -> dict[str, Any]:
        """Current bridge statuses (and closure notices) for one group or all of them."""
        collected = self._collect(group, refresh=refresh)
        result: dict[str, Any] = {
            "generated_at": iso_utc(self._clock()),
            "group": collected["group"],
            "complete": not collected["errors"],
            "bridge_count": len(collected["bridges"]),
            "closure_count": len(collected["closures"]),
            "counts": self._state_counts(collected["bridges"]),
            "bridges": collected["bridges"],
            "closures": collected["closures"],
            "groups": collected["groups"],
        }
        if collected["errors"]:
            result["errors"] = collected["errors"]
        return result

    def closures(self, group: Any = "all", refresh: bool = False) -> dict[str, Any]:
        """Planned bridge-closure notices published on the pages."""
        collected = self._collect(group, refresh=refresh)
        result: dict[str, Any] = {
            "generated_at": iso_utc(self._clock()),
            "group": collected["group"],
            "complete": not collected["errors"],
            "count": len(collected["closures"]),
            "closures": collected["closures"],
            "groups": collected["groups"],
        }
        if collected["errors"]:
            result["errors"] = collected["errors"]
        return result

    def lookup(self, query: Any, group: Any = "all", refresh: bool = False) -> dict[str, Any]:
        """Find bridges whose name contains *query* (case/accent/punctuation-insensitive)."""
        text = str(query or "").strip()
        if not text:
            raise SeawayError("A bridge name substring is required.", reason="invalid_arguments")
        needle = sources.fold(text)
        if not needle:
            raise SeawayError(
                "The bridge name substring must contain letters or digits.",
                reason="invalid_arguments",
            )
        collected = self._collect(group, refresh=refresh)
        order = {name: index for index, name in enumerate(GROUP_ORDER)}
        scored: list[tuple[int, int, str, dict[str, Any]]] = []
        for bridge in collected["bridges"]:
            name = sources.fold(bridge["name"])
            if not name or needle not in name:
                continue
            if name == needle:
                score = 0
            elif name.startswith(needle):
                score = 1
            elif f" {needle}" in name:
                score = 2
            else:
                score = 3
            scored.append((
                score,
                order.get(bridge.get("group"), len(GROUP_ORDER)),
                str(bridge["name"]).lower(),
                bridge,
            ))
        scored.sort(key=lambda item: (item[0], item[1], item[2]))
        matches = [item[3] for item in scored]
        result: dict[str, Any] = {
            "generated_at": iso_utc(self._clock()),
            "query": text,
            "group": collected["group"],
            "complete": not collected["errors"],
            "count": len(matches),
            "matches": matches,
            "groups": collected["groups"],
        }
        if collected["errors"]:
            result["errors"] = collected["errors"]
        return result
