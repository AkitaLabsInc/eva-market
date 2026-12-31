"""Model-facing parameter models and tool handlers for the macro-data plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON
values or ``ToolError`` and never include credentials or raw request URLs in messages.
"""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .macro_service import MacroError, MacroService

logger = logging.getLogger(__name__)


class YieldCurveParams(ToolParams):
    date: str | None = Field(
        default=None,
        description=(
            "Optional ISO date YYYY-MM-DD (not in the future) for the curve published on or "
            "before that date; omit (or pass 'latest') for the latest published curve."
        ),
    )


class SeriesParams(ToolParams):
    series: str = Field(
        description=(
            "FRED series ID (e.g. UNRATE, DGS10, T10Y2Y) or friendly name: cpi, core_pce, "
            "unemployment, payrolls, claims, fed_funds, 10y_treasury, real_gdp. Requires "
            "EVA_FINANCE_FRED_API_KEY."
        ),
    )
    start: str | None = Field(
        default=None,
        description="Optional ISO start date YYYY-MM-DD (observation_start).",
    )
    end: str | None = Field(
        default=None,
        description="Optional ISO end date YYYY-MM-DD (observation_end).",
    )
    frequency: str | None = Field(
        default=None,
        description=(
            "Optional resampling frequency: d, w, m, q, sa, a (or daily, weekly, monthly, "
            "quarterly, semiannual, annual). Omit for FRED's native frequency."
        ),
    )
    aggregation: str | None = Field(
        default=None,
        description=(
            "Aggregation used when frequency is set: avg, sum or eop. Defaults by series "
            "(rates avg, claims sum, levels/indexes eop)."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=5000,
        description=(
            "Maximum observations to return (default 120, max 5000). Without a start date the "
            "most recent observations are returned, sorted ascending."
        ),
    )


class SeriesSearchParams(ToolParams):
    query: str = Field(
        description="Text to search FRED series titles for, e.g. 'consumer price index' or 'unemployment'."
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum results to return (default 10, max 50).",
    )


class DashboardParams(ToolParams):
    """No parameters: the recession-watch snapshot always covers the standard series."""


def _service(services: Services) -> MacroService:
    return MacroService(services)


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:
            return text
    return text


def handle_yield_curve(services: Services, args: YieldCurveParams) -> object:
    try:
        return _service(services).yield_curve(args.date)
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except MacroError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("macro_yield_curve failed (%s)", type(exc).__name__)
        return ToolError(f"US Treasury yield-curve request failed ({type(exc).__name__}).")


def handle_series(services: Services, args: SeriesParams) -> object:
    try:
        return _service(services).series(
            args.series,
            start=args.start,
            end=args.end,
            frequency=args.frequency,
            aggregation=args.aggregation,
            limit=args.limit,
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except MacroError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("macro_series failed (%s)", type(exc).__name__)
        return ToolError(f"FRED series request failed ({type(exc).__name__}).")


def handle_series_search(services: Services, args: SeriesSearchParams) -> object:
    try:
        return _service(services).search(args.query, args.limit)
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except MacroError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("macro_series_search failed (%s)", type(exc).__name__)
        return ToolError(f"FRED series search failed ({type(exc).__name__}).")


def handle_dashboard(services: Services, args: DashboardParams | None = None) -> object:
    try:
        return _service(services).dashboard()
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except MacroError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("macro_dashboard failed (%s)", type(exc).__name__)
        return ToolError(f"Macro dashboard request failed ({type(exc).__name__}).")
