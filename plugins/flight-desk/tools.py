"""Parameter models and handlers for the flight-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import FlightError, FlightStore


class LookupParams(ToolParams):
    ident: str = Field(
        ...,
        description=(
            "Flight ident (e.g. AC101 or ACA101), aircraft registration (e.g. N123HQ) "
            "or FlightAware fa_flight_id."
        ),
    )
    provider: str | None = Field(
        default=None,
        description=(
            "Optional provider override: 'flightaware' or 'aviationstack'. Omit to use "
            "FlightAware when its key is set, otherwise Aviationstack."
        ),
    )


class BoardParams(ToolParams):
    airport: str = Field(
        ...,
        description="Airport IATA or ICAO code (e.g. YYZ, CYYZ, KJFK).",
    )
    direction: str = Field(
        ...,
        description="'arrivals' or 'departures'.",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Maximum rows to return (1-50, default 20).",
    )
    provider: str | None = Field(
        default=None,
        description="Optional provider override: 'flightaware' or 'aviationstack'.",
    )


class DelaysParams(ToolParams):
    airport: str = Field(
        ...,
        description="Airport IATA or ICAO code (e.g. YYZ, CYYZ, KJFK).",
    )
    provider: str | None = Field(
        default=None,
        description="Optional provider override; airport delays require 'flightaware'.",
    )


def _store(services: Services) -> FlightStore:
    return FlightStore(services)


def _error(exc: FlightError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    return _store(services).status()


def lookup(services: Services, args: LookupParams) -> object:
    try:
        return _store(services).lookup(args.ident, provider=args.provider)
    except FlightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Flight lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def board(services: Services, args: BoardParams) -> object:
    try:
        return _store(services).board(
            args.airport, args.direction, limit=args.limit, provider=args.provider
        )
    except FlightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Flight board lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def delays(services: Services, args: DelaysParams) -> object:
    try:
        return _store(services).delays(args.airport, provider=args.provider)
    except FlightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Airport delays lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )
