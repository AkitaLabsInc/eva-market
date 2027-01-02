"""Parameter models and handlers for the nature-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import NatureError, NatureStore


class NatureNearbyParams(ToolParams):
    lat: float = Field(
        ...,
        ge=-90,
        le=90,
        description="Latitude in decimal degrees (-90 to 90).",
    )
    lon: float = Field(
        ...,
        ge=-180,
        le=180,
        description="Longitude in decimal degrees (-180 to 180).",
    )
    radius_km: float = Field(
        default=5.0,
        ge=0.1,
        le=50.0,
        description="Search radius in kilometres (0.1-50, default 5).",
    )
    taxon_name: str | None = Field(
        default=None,
        description="Optional scientific or common name filter, e.g. 'Cardinalis cardinalis' or 'monarch'.",
    )
    quality: str = Field(
        default="research",
        description="Observation quality grade: research (default), casual, needs_id, or all (omit the upstream filter).",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=25,
        description="Max observations to return (1-25). Omit to use default_nearby_limit (default 15).",
    )


class NatureTaxonParams(ToolParams):
    query: str = Field(
        ...,
        description="Taxon name or numeric iNaturalist taxon id, e.g. 'northern cardinal' or '9083'.",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=20,
        description="Max taxa to return (1-20). Omit to use default_taxon_limit (default 10).",
    )


class NatureObservationParams(ToolParams):
    id: int = Field(
        ...,
        ge=1,
        description="iNaturalist observation id (positive integer).",
    )


def _error(exc: NatureError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return NatureStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Nature Desk status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def nearby(services: Services, args: NatureNearbyParams) -> object:
    try:
        return NatureStore(services).nearby(
            args.lat,
            args.lon,
            radius_km=args.radius_km,
            taxon_name=args.taxon_name,
            quality=args.quality,
            limit=args.limit,
        )
    except NatureError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Nature Desk nearby lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def taxon(services: Services, args: NatureTaxonParams) -> object:
    try:
        return NatureStore(services).taxon(args.query, limit=args.limit)
    except NatureError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Nature Desk taxon search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def observation(services: Services, args: NatureObservationParams) -> object:
    try:
        return NatureStore(services).observation(args.id)
    except NatureError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Nature Desk observation lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
