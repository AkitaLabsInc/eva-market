"""Service facade for the Memory Atlas plugin: settings, store opening, operations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import atlas_core as core
from . import atlas_notes
from .atlas_core import AtlasError, AtlasStore


def _get(services, key: str, default=None):
    try:
        value = services.settings.get(key, default)
    except Exception:
        value = None
    return default if value is None else value


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def profile_home(services) -> Path:
    home = getattr(services, "profile_home", None)
    if callable(home):
        home = home()
    if home is None:
        raise AtlasError("profile home is unavailable")
    return Path(home)


def open_store(services) -> AtlasStore:
    return AtlasStore(profile_home(services) / "memories" / "atlas.db")


def _roots(services, extra: list[str] | None) -> list[Path]:
    roots: list[Path] = []
    raw = _get(services, "roots", [])
    if isinstance(raw, str):
        raw = [raw]
    for item in [*(raw or []), *(extra or [])]:
        if not isinstance(item, str) or not item.strip():
            raise AtlasError("Each library root must be a nonempty path")
        roots.append(Path(item).expanduser().absolute())
    if not roots:
        home = profile_home(services)
        for candidate in (home / "memories", home / "library", Path("/root/Documents")):
            if candidate.is_dir():
                roots.append(candidate)
    return roots


def ingest(services, *, roots: list[str] | None = None, include_archive: bool | None = None,
           precache_after: bool = True) -> dict[str, Any]:
    try:
        chunk_chars = max(300, int(_get(services, "chunk_chars", 1200)))
    except (TypeError, ValueError):
        chunk_chars = 1200
    try:
        max_mb = max(1, int(_get(services, "max_file_mb", 20)))
    except (TypeError, ValueError):
        max_mb = 20
    do_archive = _as_bool(_get(services, "include_archive", True), True) if include_archive is None else include_archive
    store = open_store(services)
    try:
        root_paths = _roots(services, roots)
        result: dict[str, Any] = {"roots": [str(p) for p in root_paths]}
        if do_archive:
            snapshot = core.sync_archive(store, store.db_path.with_name("archive.db"), finalize=False)
            result.update(archive=snapshot["archive"], facts=snapshot["facts"])
        result.update(core.ingest_tree(
            store, root_paths, chunk_size=chunk_chars, max_bytes=max_mb * 1024 * 1024, finalize=False))
        summary = store.get_cache("graph_summary")
        if summary is None:
            with store.batch():
                result["hygiene"] = core.cleanup_entities(store, finalize=False)
                result["merged_entities"] = core.merge_entities(store, finalize=False)
                result["token_edges"] = core.link_shared_tokens(store)
                summary = {"layout": core.layout(store), "pagerank": core.compute_pagerank(store),
                           "conflicts": len(core.find_conflicts(store))}
                store.set_cache("graph_summary", summary)
        else:
            result.update(hygiene={"removed": 0}, merged_entities={"merged": 0, "groups": []})
        result.update(summary)
        result["vectors"] = core.ensure_vectors(store)
        if precache_after:
            result["precache"] = store.get_cache("pack_summary") or core.precache(store)
        result["stats"] = store.stats()
        return result
    finally:
        store.close()


def search(services, query: str, *, limit: int = 10) -> dict[str, Any]:
    store = open_store(services)
    try:
        return core.search(store, query, limit=max(1, min(50, limit)))
    finally:
        store.close()


def node(services, ref: str) -> dict[str, Any]:
    store = open_store(services)
    try:
        found = store.resolve(ref)
        if not found:
            raise AtlasError(f"no atlas node matches {ref!r} (try an id, exact title, or alias)")
        body = found.get("body") or ""
        return {
            "id": found["id"], "kind": found["kind"], "title": found["title"],
            "tags": found["tags"], "source_path": found["source_path"],
            "cluster": found["cluster"], "position": [found["x"], found["y"], found["z"]],
            "span": [found["span_start"], found["span_end"]],
            "page_start": found["page_start"], "page_end": found["page_end"],
            "historical": bool(found["historical"]), "trust": found["trust"], "origin": found["origin"],
            "valid_from": found["valid_from"], "valid_to": found["valid_to"],
            "body_excerpt": " ".join(body[:1500].split()),
            "neighbours": store.neighbours(found["id"], limit=25),
            **atlas_notes.details(store.conn, found["id"]),
        }
    finally:
        store.close()


def stats(services) -> dict[str, Any]:
    store = open_store(services)
    try:
        return {"stats": store.stats(), "clusters": store.clusters()[:20],
                "db": str(store.db_path)}
    finally:
        store.close()


def map_points(services, *, limit: int = 2000) -> dict[str, Any]:
    store = open_store(services)
    try:
        return {"points": store.map_points(limit=max(1, min(10000, limit))),
                "clusters": store.clusters()}
    finally:
        store.close()


def precache(services) -> dict[str, Any]:
    store = open_store(services)
    try:
        return core.precache(store)
    finally:
        store.close()


def path(services, start: str, end: str, *, max_depth: int = 6) -> dict[str, Any]:
    store = open_store(services)
    try:
        return core.find_path(store, start, end, max_depth=max(1, min(12, max_depth)))
    finally:
        store.close()


def export_obsidian(services, out_dir: str) -> dict[str, Any]:
    store = open_store(services)
    try:
        target = Path(out_dir).expanduser() if out_dir else profile_home(services) / "atlas-vault"
        return core.export_obsidian(store, target)
    finally:
        store.close()


def viz(services, out: str = "", limit: int = 2000) -> dict[str, Any]:
    store = open_store(services)
    try:
        target = Path(out).expanduser() if out else profile_home(services) / "atlas-map.html"
        return core.render_map_html(store, target, limit=max(10, min(5000, limit)))
    finally:
        store.close()


def merge_entities(services) -> dict[str, Any]:
    store = open_store(services)
    try:
        return core.merge_entities(store)
    finally:
        store.close()


def conflicts(services) -> dict[str, Any]:
    store = open_store(services)
    try:
        return {"conflicts": core.find_conflicts(store)}
    finally:
        store.close()
