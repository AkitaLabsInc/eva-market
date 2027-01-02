"""Parameter models and handlers for the er-wait plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ERWaitError, ERWaitStore


class HospitalsParams(ToolParams):
    province: str | None = Field(
        default=None,
        description=(
            "Optional two-letter Canadian province/territory code (e.g. AB, ON, BC) "
            "or full province name. Omit for all available provinces."
        ),
    )
    lat: float | None = Field(
        default=None,
        description="Optional latitude in decimal degrees (supply with lon) for distance sorting.",
    )
    lon: float | None = Field(
        default=None,
        description="Optional longitude in decimal degrees (supply with lat) for distance sorting.",
    )
    radius_km: float | None = Field(
        default=None,
        description=(
            "Optional radius in km (1-100, requires lat and lon) used to filter "
            "facilities when coordinates are given."
        ),
    )
    limit: int | None = Field(
        default=None,
        description="Maximum results (1-25; default 25).",
    )


class NowParams(ToolParams):
    lat: float | None = Field(
        default=None,
        description="Latitude in decimal degrees (required; -90 to 90).",
    )
    lon: float | None = Field(
        default=None,
        description="Longitude in decimal degrees (required; -180 to 180).",
    )
    radius_km: float | None = Field(
        default=None,
        description="Search radius in km (1-100, default 50).",
    )
    province: str | None = Field(
        default=None,
        description="Optional two-letter province/territory code to restrict results.",
    )
    limit: int | None = Field(
        default=None,
        description="Maximum open ERs and closures returned (1-25; default 25).",
    )


class ClosuresParams(ToolParams):
    province: str | None = Field(
        default=None,
        description="Optional two-letter province/territory code (e.g. ON, NS, AB).",
    )
    limit: int | None = Field(
        default=None,
        description="Maximum closures returned (1-50; default 50).",
    )


def _error(exc: ERWaitError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    for key, value in exc.details.items():
        details.setdefault(key, value)
    return ToolError(str(exc), details)


def _guard(name: str, call: object) -> object:
    try:
        return call()  # type: ignore[operator]
    except ERWaitError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"ER Wait {name} failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def status(services: Services) -> object:
    def call() -> object:
        return ERWaitStore(services).status()

    return _guard("status", call)


def hospitals(services: Services, args: HospitalsParams) -> object:
    def call() -> object:
        return ERWaitStore(services).hospitals(
            args.province,
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
            limit=args.limit,
        )

    return _guard("hospitals", call)


def now(services: Services, args: NowParams) -> object:
    def call() -> object:
        return ERWaitStore(services).now(
            args.lat,
            args.lon,
            radius_km=args.radius_km,
            province=args.province,
            limit=args.limit,
        )

    return _guard("now", call)


def closures(services: Services, args: ClosuresParams) -> object:
    def call() -> object:
        return ERWaitStore(services).closures(
            args.province, limit=args.limit
        )

    return _guard("closures", call)
