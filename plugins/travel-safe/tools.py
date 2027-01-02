"""Parameter models and handlers for the travel-safe plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_COUNTRIES_LIMIT,
    MAX_COUNTRIES_LIMIT,
    MAX_COUNTRY_CHARS,
    MAX_QUERY_CHARS,
    TravelSafeError,
    TravelSafeStore,
)


class CountriesParams(ToolParams):
    query: str | None = Field(
        default=None,
        max_length=MAX_QUERY_CHARS,
        description=(
            "Optional filter matched locally against country name, slug, title and "
            "FCDO synonyms (e.g. 'united', 'korea', 'america', 'dubai')."
        ),
    )
    limit: int = Field(
        default=DEFAULT_COUNTRIES_LIMIT,
        ge=1,
        le=MAX_COUNTRIES_LIMIT,
        description=(
            f"Maximum countries to return (1-{MAX_COUNTRIES_LIMIT}, default "
            f"{DEFAULT_COUNTRIES_LIMIT})."
        ),
    )


class CountryParams(ToolParams):
    country: str = Field(
        min_length=1,
        max_length=MAX_COUNTRY_CHARS,
        description=(
            "Country slug or name, e.g. 'france', 'usa', 'United States', 'UAE', "
            "'dubai'. Slugs are tried directly; names and FCDO synonyms are resolved "
            "against the FCDO index."
        ),
    )


# Short aliases matching the plugin's tool names.
TravelCountriesParams = CountriesParams
TravelAdviceParams = CountryParams
TravelWarningsParams = CountryParams


def _error(exc: TravelSafeError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Travel Safe {what} failed ({type(exc).__name__}).",
        {"reason": "error"},
    )


def _store(services: Services) -> TravelSafeStore:
    return TravelSafeStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except TravelSafeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def countries(services: Services, args: CountriesParams) -> object:
    try:
        return _store(services).countries(query=args.query, limit=args.limit)
    except TravelSafeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("countries", exc)


def advice(services: Services, args: CountryParams) -> object:
    try:
        return _store(services).advice(country=args.country)
    except TravelSafeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("advice", exc)


def warnings(services: Services, args: CountryParams) -> object:
    try:
        return _store(services).warnings(country=args.country)
    except TravelSafeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("warnings", exc)
