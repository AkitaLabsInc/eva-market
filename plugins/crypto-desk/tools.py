"""Parameter models and handlers for the crypto-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_MARKETS_LIMIT,
    MAX_COINS,
    MAX_MARKETS_LIMIT,
    CryptoError,
    detail as _detail,
    markets as _markets,
    price as _price,
    status as _status,
)


class PriceParams(ToolParams):
    coins: str | list[str] = Field(
        description=(
            "CoinGecko coin ids, symbols or names to quote, as a comma-separated string "
            "('bitcoin,btc') or a list (['bitcoin', 'btc']). Up to "
            f"{MAX_COINS} entries; symbols and names are resolved via CoinGecko /search."
        ),
    )
    vs_currency: str | None = Field(
        default=None,
        description=(
            "Quote currency: cad, usd, eur or gbp. Defaults to the plugin's "
            "default_vs_currency setting (usually cad)."
        ),
    )


class MarketsParams(ToolParams):
    vs_currency: str | None = Field(
        default=None,
        description=(
            "Quote currency: cad, usd, eur or gbp. Defaults to the plugin's "
            "default_vs_currency setting (usually cad)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_MARKETS_LIMIT,
        description=f"Number of coins to return, 1-{MAX_MARKETS_LIMIT} (default {DEFAULT_MARKETS_LIMIT}).",
    )
    page: int = Field(
        default=1,
        description="Page of results, 1-10 (default 1; each page holds `limit` coins).",
    )


class DetailParams(ToolParams):
    coin: str = Field(
        description="CoinGecko coin id (e.g. 'bitcoin', 'ethereum'); lowercase id, not a symbol.",
    )
    vs_currency: str | None = Field(
        default=None,
        description=(
            "Quote currency for price, market cap, ATH and ATL: cad, usd, eur or gbp. "
            "Defaults to the plugin's default_vs_currency setting (usually cad)."
        ),
    )


def _error(exc: CryptoError) -> ToolError:
    details: dict[str, Any] = dict(exc.context)
    details["reason"] = exc.reason
    if exc.status is not None:
        details["status"] = exc.status
    if exc.retry_after is not None:
        details["retry_after"] = exc.retry_after
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Crypto desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except CryptoError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_price(services: Services, args: PriceParams) -> Any:
    try:
        return _price(services, coins=args.coins, vs_currency=args.vs_currency)
    except CryptoError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("price", exc)


def handle_markets(services: Services, args: MarketsParams) -> Any:
    try:
        return _markets(
            services,
            vs_currency=args.vs_currency,
            limit=args.limit,
            page=args.page,
        )
    except CryptoError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("markets", exc)


def handle_detail(services: Services, args: DetailParams) -> Any:
    try:
        return _detail(services, coin=args.coin, vs_currency=args.vs_currency)
    except CryptoError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)
