"""Parameter models and handlers for the fuel-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import FuelError, FuelStore


class FuelPricesParams(ToolParams):
    fuel: str | None = Field(
        default=None,
        description=(
            "Fuel type: regular, midgrade, premium or diesel (default regular). "
            "Diesel is EIA 'No 2 Diesel Retail Prices'."
        ),
    )
    region: str | None = Field(
        default=None,
        description=(
            "Verified geography: us (default), east_coast (PADD 1), midwest (PADD 2), "
            "gulf_coast (PADD 3), rocky_mountain (PADD 4) or west_coast (PADD 5)."
        ),
    )
    weeks: int | None = Field(
        default=None,
        description=(
            "Number of weekly points to return (1-12; default 1). Points are newest "
            "first; periods are survey week-ending dates YYYY-MM-DD."
        ),
    )


class FuelRegionsParams(ToolParams):
    fuel: str | None = Field(
        default=None,
        description=(
            "Fuel type: regular, midgrade, premium or diesel (default regular)."
        ),
    )


def _error(exc: FuelError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    if exc.signup_url:
        details["signup_url"] = exc.signup_url
    return ToolError(str(exc), details)


def _failed(action: str, exc: Exception) -> ToolError:
    return ToolError(
        f"Fuel Desk {action} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return FuelStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("status", exc)


def prices(services: Services, args: FuelPricesParams) -> object:
    try:
        return FuelStore(services).prices(args.fuel, args.region, args.weeks)
    except FuelError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("price lookup", exc)


def regions(services: Services, args: FuelRegionsParams) -> object:
    try:
        return FuelStore(services).regions(args.fuel)
    except FuelError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("regional lookup", exc)
