"""Parameter models and handlers for the fx-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import ConfigDict, Field

from .store import (
    MAX_HISTORY_DAYS,
    MAX_SYMBOLS,
    FxError,
    convert as _convert,
    history as _history,
    rates as _rates,
    status as _status,
)


class RatesParams(ToolParams):
    base: str | None = Field(
        default=None,
        description=(
            "Base currency code, three letters (e.g. USD, EUR). Default: the plugin's "
            "default_base setting, usually USD."
        ),
    )
    symbols: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional target currencies as a comma-separated string ('CAD,EUR') or a "
            "list (['CAD', 'EUR']); omit for every currency the provider quotes. "
            f"At most {MAX_SYMBOLS} codes."
        ),
    )


class ConvertParams(ToolParams):
    model_config = ConfigDict(populate_by_name=True)

    amount: float = Field(
        description="Amount of the source currency to convert; must be greater than 0."
    )
    from_code: str = Field(
        alias="from",
        description="Source currency code, three letters (ISO 4217 style, e.g. USD).",
    )
    to_code: str = Field(
        alias="to",
        description="Target currency code, three letters (e.g. CAD, EUR).",
    )


class HistoryParams(ToolParams):
    model_config = ConfigDict(populate_by_name=True)

    from_code: str = Field(
        alias="from",
        description="Base currency code, three letters (e.g. USD).",
    )
    to_code: str = Field(
        alias="to",
        description="Target currency code, three letters (e.g. CAD); must differ from from.",
    )
    start_date: str = Field(
        description=(
            "Start date in YYYY-MM-DD format (inclusive); start..end may cover at most "
            f"{MAX_HISTORY_DAYS} calendar days."
        ),
    )
    end_date: str = Field(
        description="End date in YYYY-MM-DD format (inclusive)."
    )


def _error(exc: FxError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"FX desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except FxError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_rates(services: Services, args: RatesParams) -> Any:
    try:
        return _rates(services, base=args.base, symbols=args.symbols)
    except FxError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("rates", exc)


def handle_convert(services: Services, args: ConvertParams) -> Any:
    try:
        return _convert(services, args.amount, args.from_code, args.to_code)
    except FxError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("convert", exc)


def handle_history(services: Services, args: HistoryParams) -> Any:
    try:
        return _history(services, args.from_code, args.to_code, args.start_date, args.end_date)
    except FxError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("history", exc)
