"""Parameter models and handlers for the wec-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_NEWS_LIMIT,
    DEFAULT_RACES_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_QUERY_LENGTH,
    MAX_RACE_ARG_LENGTH,
    MAX_RACES_LIMIT,
    WecDeskError,
    WecDeskStore,
)


class WecNewsParams(ToolParams):
    limit: int = Field(
        default=DEFAULT_NEWS_LIMIT,
        ge=1,
        le=MAX_NEWS_LIMIT,
        description=(
            f"Maximum news items to return (1-{MAX_NEWS_LIMIT}, default {DEFAULT_NEWS_LIMIT})."
        ),
    )


class WecRacesParams(ToolParams):
    query: str | None = Field(
        default=None,
        max_length=MAX_QUERY_LENGTH,
        description=(
            "Optional case-insensitive filter on race name, slug or country code "
            "(e.g. 'le mans', 'le-mans', 'QAT')."
        ),
    )
    limit: int = Field(
        default=DEFAULT_RACES_LIMIT,
        ge=1,
        le=MAX_RACES_LIMIT,
        description=(
            f"Maximum races to return (1-{MAX_RACES_LIMIT}, default {DEFAULT_RACES_LIMIT})."
        ),
    )


class WecRaceParams(ToolParams):
    race: str = Field(
        min_length=1,
        max_length=MAX_RACE_ARG_LENGTH,
        description=(
            "Race slug such as 'qatar-1812km-2027', or the official page path "
            "'/en/race/qatar-1812km-2027' or https://www.fiawec.com/en/race/qatar-1812km-2027 URL."
        ),
    )


# Short aliases matching the plugin's tool names.
NewsParams = WecNewsParams
RacesParams = WecRacesParams
RaceParams = WecRaceParams


def _error(exc: WecDeskError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"WEC Desk {what} failed ({type(exc).__name__}).",
        {"reason": "error"},
    )


def _store(services: Services) -> WecDeskStore:
    return WecDeskStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except WecDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def news(services: Services, args: WecNewsParams) -> object:
    try:
        return _store(services).news(limit=args.limit)
    except WecDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("news", exc)


def races(services: Services, args: WecRacesParams) -> object:
    try:
        return _store(services).races(query=args.query, limit=args.limit)
    except WecDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("races", exc)


def race(services: Services, args: WecRaceParams) -> object:
    try:
        return _store(services).race(race=args.race)
    except WecDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("race", exc)


def standings(services: Services) -> object:
    try:
        return _store(services).standings()
    except WecDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("standings", exc)


def results(services: Services) -> object:
    try:
        return _store(services).results()
    except WecDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("results", exc)
