"""Parameter models and handlers for the volcano-watch plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import LIST_LIMIT_DEFAULT, VolcanoError, VolcanoStore


class VolcanoListParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional case-insensitive substring match on volcano name "
            "(e.g. 'Kilauea' or 'sitkin')."
        ),
    )
    region: str | None = Field(
        default=None,
        description=(
            "Optional case-insensitive substring match on the USGS region "
            "string (e.g. 'Alaska', 'Hawaii', 'Washington', 'Oregon', "
            "'California', 'Northern Mariana Islands'). The API exposes "
            "region, not state."
        ),
    )
    limit: int = Field(
        default=LIST_LIMIT_DEFAULT,
        description="Maximum volcanoes returned (1-100, default 50).",
    )


class VolcanoDetailParams(ToolParams):
    vnum: str = Field(
        description=(
            "Smithsonian Global Volcanism Program volcano number (vnum), digits "
            "only, normally six digits, e.g. '311120' for Great Sitkin. Use "
            "volcano_list to find a vnum."
        ),
    )


def _error(exc: VolcanoError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> VolcanoStore:
    return VolcanoStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except VolcanoError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Volcano status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def elevated(services: Services) -> object:
    try:
        return _store(services).elevated()
    except VolcanoError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Volcano elevated lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def list_volcanoes(services: Services, args: VolcanoListParams) -> object:
    try:
        return _store(services).list_volcanoes(
            query=args.query, region=args.region, limit=args.limit
        )
    except VolcanoError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Volcano list lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def detail(services: Services, args: VolcanoDetailParams) -> object:
    try:
        return _store(services).detail(args.vnum)
    except VolcanoError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Volcano detail lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
