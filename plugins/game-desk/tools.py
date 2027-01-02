"""Parameter models and handlers for the game-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_NEWS_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_QUERY_LENGTH,
    GameDeskError,
    GameDeskStore,
)


class GameSearchParams(ToolParams):
    query: str = Field(
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description="Game title (or partial title) to search for on the Steam store.",
    )
    cc: Literal["CA", "US"] | None = Field(
        default=None,
        description=(
            "Optional region code: 'CA' (default) or 'US'; omitted uses the plugin "
            "region setting (default CA, currency CAD)."
        ),
    )


class GameDetailParams(ToolParams):
    appid: int = Field(
        description=(
            "Steam application (app) id, e.g. 620 for Portal 2. Find ids with "
            "game_search."
        ),
    )


class GameFreebiesParams(ToolParams):
    cc: Literal["CA", "US"] | None = Field(
        default=None,
        description=(
            "Optional region code: 'CA' (default) or 'US'; omitted uses the plugin "
            "region setting (default CA)."
        ),
    )


class GameNewsParams(ToolParams):
    appid: int = Field(
        description="Steam application (app) id, e.g. 620 for Portal 2."
    )
    limit: int = Field(
        default=DEFAULT_NEWS_LIMIT,
        ge=1,
        le=MAX_NEWS_LIMIT,
        description=(
            f"Maximum news items to return (1-{MAX_NEWS_LIMIT}, default "
            f"{DEFAULT_NEWS_LIMIT})."
        ),
    )


class GamePlayersParams(ToolParams):
    appid: int = Field(
        description="Steam application (app) id, e.g. 620 for Portal 2."
    )


# Short aliases matching the plugin's tool names.
SearchParams = GameSearchParams
DetailParams = GameDetailParams
FreebiesParams = GameFreebiesParams
NewsParams = GameNewsParams
PlayersParams = GamePlayersParams


def _error(exc: GameDeskError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Game Desk {what} failed ({type(exc).__name__}).",
        {"reason": "error"},
    )


def _store(services: Services) -> GameDeskStore:
    return GameDeskStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except GameDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def search(services: Services, args: GameSearchParams) -> object:
    try:
        return _store(services).search(query=args.query, cc=args.cc)
    except GameDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def detail(services: Services, args: GameDetailParams) -> object:
    try:
        return _store(services).detail(appid=args.appid)
    except GameDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)


def freebies(services: Services, args: GameFreebiesParams) -> object:
    try:
        return _store(services).freebies(cc=args.cc)
    except GameDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("freebies", exc)


def news(services: Services, args: GameNewsParams) -> object:
    try:
        return _store(services).news(appid=args.appid, limit=args.limit)
    except GameDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("news", exc)


def players(services: Services, args: GamePlayersParams) -> object:
    try:
        return _store(services).players(appid=args.appid)
    except GameDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("players", exc)
