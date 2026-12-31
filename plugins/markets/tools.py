"""Model-facing parameter models and tool handlers for the markets plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON
values or ``ToolError`` and never include credentials or raw provider URLs in messages.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .markets_service import MarketError, MarketService

logger = logging.getLogger(__name__)

AssetClass = Literal["auto", "equity", "crypto", "fx", "etf", "index"]


class QuoteParams(ToolParams):
    symbols: str | list[str] = Field(
        description=(
            "One symbol, a comma-separated string of symbols, or a list. Examples: 'AAPL', "
            "'AAPL,MSFT', ['NVDA','BTC-USD'], 'EUR/USD'."
        ),
    )
    asset_class: AssetClass = Field(
        default="auto",
        description=(
            "'auto' detects crypto (BTC-USD, ETH/USD, bare BTC) and FX pairs (EUR/USD, EURUSD) "
            "and otherwise uses the profile's default_asset_class setting (equity by default). "
            "Pass 'etf' or 'index' to force those equity-provider paths."
        ),
    )


class HistoryParams(ToolParams):
    symbol: str = Field(
        description="Ticker (AAPL), crypto pair (BTC-USD) or crypto base (BTC -> BTC-USD). FX is not supported.",
    )
    interval: str = Field(
        default="1d",
        description=(
            "Bar size. Crypto: 1m, 5m, 15m, 30m, 1h, 4h, 6h, 1d, 1w. Equities: 1m-1h, 4h "
            "(Twelve Data only) and 1d, 1w, 1M (daily/weekly/monthly). Also accepts aliases "
            "such as '1day', 'daily', '1week', '1month'."
        ),
    )
    lookback_days: int | None = Field(
        default=None,
        ge=1,
        le=3650,
        description="Keep only bars within the last N days (1-3650). Optional.",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=5000,
        description="Maximum number of most recent bars to return (default 100 when neither limit nor lookback_days is given).",
    )


class SearchParams(ToolParams):
    query: str = Field(
        description="Ticker fragment or company/product name, e.g. 'AAPL', 'apple', 'bitcoin'.",
    )
    asset_class: AssetClass = Field(
        default="auto",
        description="'auto' searches crypto (keyless Coinbase) and equities (configured key); 'crypto', 'equity', 'etf' or 'index' narrows the search. FX search is not available.",
    )


class ConvertParams(ToolParams):
    amount: float = Field(description="Amount to convert; may be negative or fractional.")
    from_currency: str | None = Field(
        default=None,
        description="Source ISO currency code (e.g. USD). Defaults to the profile's fiat_base setting (USD).",
    )
    to_currency: str = Field(description="Target ISO currency code (e.g. EUR, JPY, CAD).")
    date: str | None = Field(
        default=None,
        description="Optional reference date YYYY-MM-DD (not in the future); omit for the latest daily rate.",
    )


def _service(services: Services) -> MarketService:
    return MarketService(services)


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:
            return text
    return text


def handle_quote(services: Services, args: QuoteParams) -> object:
    try:
        return _service(services).quote(args.symbols, args.asset_class)
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except MarketError as exc:
        return ToolError(_error(services, exc), {"reason": "no_data"})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("market_quote failed (%s)", type(exc).__name__)
        return ToolError(f"Market quote request failed ({type(exc).__name__}).")


def handle_history(services: Services, args: HistoryParams) -> object:
    try:
        return _service(services).history(
            args.symbol, args.interval, args.lookback_days, args.limit
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except MarketError as exc:
        return ToolError(_error(services, exc), {"reason": "no_data"})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("market_history failed (%s)", type(exc).__name__)
        return ToolError(f"Market history request failed ({type(exc).__name__}).")


def handle_search(services: Services, args: SearchParams) -> object:
    try:
        return _service(services).search(args.query, args.asset_class)
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except MarketError as exc:
        return ToolError(_error(services, exc), {"reason": "no_data"})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("market_search failed (%s)", type(exc).__name__)
        return ToolError(f"Market search request failed ({type(exc).__name__}).")


def handle_convert(services: Services, args: ConvertParams) -> object:
    try:
        return _service(services).convert(
            args.amount, args.from_currency, args.to_currency, args.date
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except MarketError as exc:
        return ToolError(_error(services, exc), {"reason": "no_data"})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("market_convert failed (%s)", type(exc).__name__)
        return ToolError(f"Market conversion failed ({type(exc).__name__}).")


def handle_providers(services: Services) -> object:
    try:
        return _service(services).providers()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("market_providers failed (%s)", type(exc).__name__)
        return ToolError(f"Market provider listing failed ({type(exc).__name__}).")
