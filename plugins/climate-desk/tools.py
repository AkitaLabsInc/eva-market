"""Parameter models and handlers for the climate-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ClimateError, ClimateStore


class ClimateDailyParams(ToolParams):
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
    start_date: str | None = Field(
        default=None,
        description="Start date YYYY-MM-DD (inclusive). Omit both dates for the last 30 days UTC.",
    )
    end_date: str | None = Field(
        default=None,
        description="End date YYYY-MM-DD (inclusive, not in the future, max 366 days after start_date).",
    )
    parameters: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional comma-separated string or list subset of: "
            "T2M, T2M_MAX, T2M_MIN, PRECTOTCORR, RH2M, WS2M (default all six)."
        ),
    )


class ClimateMonthlyParams(ToolParams):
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
    year: int | None = Field(
        default=None,
        ge=1981,
        le=2100,
        description="Single calendar year (YYYY). Omit year/start_year/end_year for the previous complete UTC year.",
    )
    start_year: int | None = Field(
        default=None,
        ge=1981,
        le=2100,
        description="First year of a range (use with end_year; max 10 years).",
    )
    end_year: int | None = Field(
        default=None,
        ge=1981,
        le=2100,
        description="Last year of a range (use with start_year; max 10 years).",
    )
    parameters: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional comma-separated string or list subset of: "
            "T2M, T2M_MAX, T2M_MIN, PRECTOTCORR, RH2M, WS2M (default all six)."
        ),
    )


class ClimateNormalsParams(ToolParams):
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
    baseline_start: int | None = Field(
        default=None,
        ge=1981,
        le=2100,
        description="First baseline year (default 1991; max 30-year baseline).",
    )
    baseline_end: int | None = Field(
        default=None,
        ge=1981,
        le=2100,
        description="Last baseline year (default 2020; max 30-year baseline).",
    )
    parameters: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional comma-separated string or list subset of: "
            "T2M, T2M_MAX, T2M_MIN, PRECTOTCORR, RH2M, WS2M (default all six)."
        ),
    )


def _error(exc: ClimateError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return ClimateStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Climate Desk status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def daily(services: Services, args: ClimateDailyParams) -> object:
    try:
        return ClimateStore(services).daily(
            args.lat,
            args.lon,
            start_date=args.start_date,
            end_date=args.end_date,
            parameters=args.parameters,
        )
    except ClimateError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Climate Desk daily lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def monthly(services: Services, args: ClimateMonthlyParams) -> object:
    try:
        return ClimateStore(services).monthly(
            args.lat,
            args.lon,
            year=args.year,
            start_year=args.start_year,
            end_year=args.end_year,
            parameters=args.parameters,
        )
    except ClimateError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Climate Desk monthly lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def normals(services: Services, args: ClimateNormalsParams) -> object:
    try:
        return ClimateStore(services).normals(
            args.lat,
            args.lon,
            baseline_start=args.baseline_start,
            baseline_end=args.baseline_end,
            parameters=args.parameters,
        )
    except ClimateError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Climate Desk normals lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
