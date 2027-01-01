"""Model-facing parameter models and tool handlers for Options Lab.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into
JSON values or ``ToolError`` and never include credentials, raw request URLs or
query strings in messages.
"""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import OptionsError, OptionsService

logger = logging.getLogger(__name__)


class ChainParams(ToolParams):
    symbol: str = Field(
        description="Underlying symbol: US ticker or index (AAPL, SPY, SPX, ^SPX, _SPX) or crypto (BTC, ETH, USDC; BTC-USD accepted)."
    )
    provider: str | None = Field(
        default="auto",
        description="auto (Cboe for US with marketdata.app fallback when keyed; Deribit for crypto), cboe, deribit or marketdata.",
    )
    expiry: str | None = Field(
        default=None,
        description="Optional expiry date YYYY-MM-DD to filter the chain (omit or 'all' for every expiry).",
    )
    option_type: str | None = Field(
        default="both",
        description="call, put or both (default both).",
    )
    min_strike: float | None = Field(default=None, description="Optional minimum strike filter.")
    max_strike: float | None = Field(default=None, description="Optional maximum strike filter.")
    min_dte: int | None = Field(default=None, ge=0, description="Optional minimum days to expiry.")
    max_dte: int | None = Field(default=None, ge=0, description="Optional maximum days to expiry.")
    min_open_interest: float | None = Field(
        default=None, ge=0, description="Optional minimum open interest filter."
    )
    min_volume: float | None = Field(
        default=None, ge=0, description="Optional minimum volume filter."
    )
    limit: int = Field(
        default=50, ge=1, le=5000,
        description="Maximum rows in this page (default 50; clamped to the plugin's max_rows setting, default 500).",
    )
    offset: int = Field(
        default=0, ge=0, description="Number of filtered rows to skip (pagination)."
    )


class SummaryParams(ToolParams):
    symbol: str = Field(
        description="Underlying symbol: US ticker or index (AAPL, SPY, SPX, ^SPX) or crypto (BTC, ETH, USDC)."
    )
    provider: str | None = Field(
        default="auto",
        description="auto, cboe, deribit or marketdata. marketdata requires EVA_FINANCE_MARKETDATA_API_KEY.",
    )
    expiry: str | None = Field(
        default=None,
        description="Optional expiry date YYYY-MM-DD to summarise only that expiry (omit for all expiries).",
    )


class GreeksParams(ToolParams):
    symbol: str | None = Field(
        default=None,
        description="Optional underlying symbol. With strike + expiry/dte it looks up the listed contract, spot, quote and provider IV (unless you supply them).",
    )
    strike: float = Field(description="Option strike price (in the underlying's price units).")
    option_type: str = Field(default="call", description="call or put.")
    expiry: str | None = Field(
        default=None, description="Expiry date YYYY-MM-DD. Supply this or dte."
    )
    dte: int | None = Field(
        default=None, ge=0, le=36500,
        description="Days to expiry (used when expiry is omitted; time = dte/365 years).",
    )
    underlying_price: float | None = Field(
        default=None,
        description="Underlying spot price for a standalone calculation. Omit with symbol to let the chain supply it.",
    )
    market_price: float | None = Field(
        default=None,
        description="Quoted option premium (per share for US options, coin for crypto). Enables the implied-volatility solve.",
    )
    volatility: float | None = Field(
        default=None,
        description="Annualised volatility as a decimal fraction (0.25 = 25%); used as the fair-value volatility when given.",
    )
    risk_free_rate: float | None = Field(
        default=None,
        description="Override the risk_free_rate setting as a decimal (0.04 = 4%).",
    )
    dividend_yield: float | None = Field(
        default=None,
        description="Continuous dividend yield as a decimal (0.015 = 1.5%); defaults to the default_dividend_yield setting (0).",
    )
    provider: str | None = Field(
        default="auto",
        description="Provider for an optional chain lookup: auto, cboe, deribit or marketdata.",
    )


class ScreenerParams(ToolParams):
    symbol: str = Field(
        description="US equity/ETF ticker (share-settled chains only; index and crypto chains are not screened)."
    )
    provider: str | None = Field(
        default="auto", description="auto, cboe or marketdata."
    )
    strategy: str | None = Field(
        default="covered_call",
        description="covered_call or cash_secured_put.",
    )
    expiry: str | None = Field(
        default=None, description="Optional exact expiry YYYY-MM-DD (overrides the DTE range)."
    )
    min_dte: int | None = Field(default=14, ge=0, description="Minimum days to expiry (default 14).")
    max_dte: int | None = Field(default=45, ge=0, description="Maximum days to expiry (default 45).")
    target_delta: float | None = Field(
        default=0.30,
        description="Absolute delta target (0.30 = 30-delta): calls near +target for covered calls, puts near −target for cash-secured puts.",
    )
    delta_tolerance: float | None = Field(
        default=0.15, description="Accept candidates with |delta − target| ≤ tolerance (default 0.15)."
    )
    min_open_interest: float | None = Field(
        default=100, ge=0, description="Minimum open interest (default 100; 0 disables)."
    )
    min_volume: float | None = Field(
        default=10, ge=0, description="Minimum volume (default 10; 0 disables)."
    )
    limit: int | None = Field(
        default=10, ge=1, le=100, description="Maximum candidates returned (default 10)."
    )


class UnusualParams(ToolParams):
    symbol: str = Field(
        description="Underlying symbol: US ticker or index (AAPL, SPX, ^SPX) or crypto (BTC, ETH, USDC)."
    )
    provider: str | None = Field(
        default="auto", description="auto, cboe, deribit or marketdata."
    )
    expiry: str | None = Field(
        default=None, description="Optional expiry date YYYY-MM-DD filter."
    )
    option_type: str | None = Field(
        default="both", description="call, put or both."
    )
    min_volume: float | None = Field(
        default=50, ge=0, description="Minimum contract volume (default 50)."
    )
    min_volume_oi_ratio: float | None = Field(
        default=1.0, ge=0,
        description="Minimum volume / max(open_interest, 1) ratio (default 1.0).",
    )
    limit: int | None = Field(
        default=20, ge=1, le=100, description="Maximum rows returned (default 20)."
    )


def _service(services: Services) -> OptionsService:
    return OptionsService(services)


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:  # noqa: BLE001
            return text
    return text


def _fail(services: Services, exc: BaseException, tool: str) -> ToolError:
    if isinstance(exc, ValueError):
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    if isinstance(exc, OptionsError):
        return ToolError(_error(services, exc), {"reason": exc.reason})
    logger.error("%s failed (%s)", tool, type(exc).__name__)
    return ToolError(f"{tool} request failed ({type(exc).__name__}).")


def handle_chain(services: Services, args: ChainParams) -> object:
    try:
        return _service(services).chain(
            args.symbol,
            provider=args.provider or "auto",
            expiry=args.expiry,
            option_type=args.option_type or "both",
            min_strike=args.min_strike,
            max_strike=args.max_strike,
            min_dte=args.min_dte,
            max_dte=args.max_dte,
            min_open_interest=args.min_open_interest,
            min_volume=args.min_volume,
            limit=args.limit,
            offset=args.offset,
        )
    except (ValueError, OptionsError) as exc:
        return _fail(services, exc, "options_chain")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "options_chain")


def handle_summary(services: Services, args: SummaryParams) -> object:
    try:
        return _service(services).summary(
            args.symbol, provider=args.provider or "auto", expiry=args.expiry
        )
    except (ValueError, OptionsError) as exc:
        return _fail(services, exc, "options_summary")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "options_summary")


def handle_greeks(services: Services, args: GreeksParams) -> object:
    try:
        return _service(services).greeks(
            symbol=args.symbol,
            strike=args.strike,
            option_type=args.option_type,
            expiry=args.expiry,
            dte=args.dte,
            underlying_price=args.underlying_price,
            market_price=args.market_price,
            volatility=args.volatility,
            risk_free_rate=args.risk_free_rate,
            dividend_yield=args.dividend_yield,
            provider=args.provider or "auto",
        )
    except (ValueError, OptionsError) as exc:
        return _fail(services, exc, "options_greeks")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "options_greeks")


def handle_screener(services: Services, args: ScreenerParams) -> object:
    try:
        return _service(services).screener(
            args.symbol,
            provider=args.provider or "auto",
            strategy=args.strategy or "covered_call",
            expiry=args.expiry,
            min_dte=args.min_dte,
            max_dte=args.max_dte,
            target_delta=args.target_delta,
            delta_tolerance=args.delta_tolerance,
            min_open_interest=args.min_open_interest,
            min_volume=args.min_volume,
            limit=args.limit,
        )
    except (ValueError, OptionsError) as exc:
        return _fail(services, exc, "options_screener")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "options_screener")


def handle_unusual(services: Services, args: UnusualParams) -> object:
    try:
        return _service(services).unusual(
            args.symbol,
            provider=args.provider or "auto",
            expiry=args.expiry,
            option_type=args.option_type or "both",
            min_volume=args.min_volume,
            min_volume_oi_ratio=args.min_volume_oi_ratio,
            limit=args.limit,
        )
    except (ValueError, OptionsError) as exc:
        return _fail(services, exc, "options_unusual")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "options_unusual")
