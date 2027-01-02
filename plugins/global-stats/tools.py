"""Parameter models and handlers for the global-stats plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import GlobalError, GlobalStore

Source = Literal["wb", "who"]


class GlobalCountriesParams(ToolParams):
    source: str = Field(
        default="wb",
        description="Country list source. Only 'wb' (World Bank) is supported.",
    )
    query: str | None = Field(
        default=None,
        description=(
            "Optional case-insensitive filter over ISO2/ISO3 code, country name, region "
            "or income level."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description=(
            "Maximum countries (1-100). Omit to use the plugin's default_limit setting "
            "(default 20)."
        ),
    )


class GlobalIndicatorsParams(ToolParams):
    source: Source = Field(
        default="wb",
        description="Indicator catalog: 'wb' (World Bank) or 'who' (WHO GHO).",
    )
    query: str | None = Field(
        default=None,
        description=(
            "Optional search text. For wb: an exact indicator code (e.g. NY.GDP.MKTP.CD) "
            "or a term matched against a curated common-indicator list. For who: "
            "case-insensitive substring over IndicatorCode/IndicatorName."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=50,
        description=(
            "Maximum indicators (1-50). Omit to use the plugin's default_limit setting "
            "(default 20)."
        ),
    )


class GlobalDataParams(ToolParams):
    source: Source = Field(
        default="wb",
        description="Data source: 'wb' (World Bank) or 'who' (WHO GHO). Codespaces differ.",
    )
    country: str = Field(
        ...,
        description="3-letter ISO3 country code, e.g. CAN. Required (aggregates not accepted).",
    )
    indicator: str = Field(
        ...,
        description=(
            "Indicator code. World Bank codes look like NY.GDP.MKTP.CD; WHO GHO codes "
            "look like WHOSIS_000001 — they are not interchangeable."
        ),
    )
    year_from: int | None = Field(
        default=None,
        ge=1900,
        le=2100,
        description="Optional first year (1900-2100).",
    )
    year_to: int | None = Field(
        default=None,
        ge=1900,
        le=2100,
        description="Optional last year (1900-2100).",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=20,
        description=(
            "Maximum most-recent observations (1-20). Omit to use the plugin's "
            "default_limit setting capped at 20."
        ),
    )


def _error(exc: GlobalError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return GlobalStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Global Stats status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def countries(services: Services, args: GlobalCountriesParams) -> object:
    try:
        return GlobalStore(services).countries(
            args.query, limit=args.limit, source=args.source
        )
    except GlobalError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Global Stats country list failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def indicators(services: Services, args: GlobalIndicatorsParams) -> object:
    try:
        return GlobalStore(services).indicators(
            args.source, args.query, limit=args.limit
        )
    except GlobalError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Global Stats indicator lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def data(services: Services, args: GlobalDataParams) -> object:
    try:
        return GlobalStore(services).data(
            args.source,
            country=args.country,
            indicator=args.indicator,
            year_from=args.year_from,
            year_to=args.year_to,
            limit=args.limit,
        )
    except GlobalError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Global Stats data lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
