"""Agent-facing tools for the Memory Atlas plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import atlas_service as svc
from .atlas_core import AtlasError


class SearchParams(ToolParams, extra="ignore"):
    query: str = Field(description="What to recall: keywords, a name, or a phrase")
    limit: int | None = Field(default=10, description="Maximum results (default 10)")


class NodeParams(ToolParams, extra="ignore"):
    ref: str = Field(description="Node ID, file path, exact title, alias or unique title prefix")


class IngestParams(ToolParams, extra="ignore"):
    roots: list[str] | None = Field(default=None, description="Extra file/directory roots to ingest this run")
    include_archive: bool | None = Field(default=None, description="Also import Eva Echo archive notes (default from settings)")


class MapParams(ToolParams, extra="ignore"):
    limit: int | None = Field(default=2000, description="Maximum map points to return")


def _guard(fn) -> Any:
    try:
        return fn()
    except AtlasError as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"atlas failed: {type(exc).__name__}: {exc}")


def search(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.search(services, str(args.get("query") or ""), limit=int(args.get("limit") or 10)))


def node(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.node(services, str(args.get("ref") or "")))


def ingest(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.ingest(
        services, roots=args.get("roots"), include_archive=args.get("include_archive")))


def stats(services: Services) -> Any:
    return _guard(lambda: svc.stats(services))


def map_points(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.map_points(services, limit=int(args.get("limit") or 2000)))


def precache(services: Services) -> Any:
    return _guard(lambda: svc.precache(services))


class PathParams(ToolParams, extra="ignore"):
    start: str = Field(description="Start node id, title or alias")
    end: str = Field(description="End node id, title or alias")
    depth: int | None = Field(default=6, description="Maximum hops to search")


class ExportParams(ToolParams, extra="ignore"):
    out: str | None = Field(default=None, description="Output directory (default <profile>/atlas-vault)")


def path(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.path(services, str(args.get("start") or ""), str(args.get("end") or ""),
                                   max_depth=int(args.get("depth") or 6)))


def export_obsidian(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.export_obsidian(services, str(args.get("out") or "")))
