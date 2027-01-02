"""Parameter models and handlers for the fight-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_DAYS,
    DEFAULT_LIMIT,
    MAX_DAYS,
    MAX_LIMIT,
    MAX_WRESTLER_QUERY_CHARS,
    NEWS_DEFAULT_LIMIT,
    NEWS_MAX_LIMIT,
    WRESTLER_DEFAULT_LIMIT,
    WRESTLER_MAX_LIMIT,
    FightError,
    FightStore,
)

Promotion = Literal["ufc", "wwe", "aew", "tna", "all"]
WrestlingPromotion = Literal["wwe", "aew", "tna"]
AnyPromotion = Literal["ufc", "wwe", "aew", "tna"]


class EventsParams(ToolParams):
    promotion: Promotion = Field(
        default="all",
        description="Promotion filter: ufc, wwe, aew, tna or all (default all).",
    )
    from_date: str | None = Field(
        default=None,
        max_length=10,
        description="Optional inclusive start calendar date in YYYY-MM-DD form (UTC for UFC; organizer date for wrestling). Default: today's UTC date.",
    )
    to_date: str | None = Field(
        default=None,
        max_length=10,
        description="Optional inclusive end calendar date in YYYY-MM-DD form. When omitted, the window ends days after from_date (default 30 days).",
    )
    days: int = Field(
        default=DEFAULT_DAYS,
        ge=1,
        le=MAX_DAYS,
        description=f"Window length in days when to_date is omitted (1-{MAX_DAYS}, default {DEFAULT_DAYS}).",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum events to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


class CardParams(ToolParams):
    promotion: AnyPromotion = Field(
        ...,
        description="Promotion: ufc (ESPN scoreboard), or wwe, aew, tna (smackdownonyou event listing).",
    )
    event: str | int = Field(
        ...,
        description=(
            "UFC: ESPN event id (e.g. 600062421, string or integer) or a substring of the event name "
            "(e.g. 'Rodriguez vs. Garcia'). WWE/AEW/TNA: event slug (e.g. "
            "wwe-monday-night-raw-2027-01-04-e8085598c73bd1b1) or a substring of the event title."
        ),
    )


class NewsParams(ToolParams):
    promotion: Promotion = Field(
        default="all",
        description="Promotion filter: ufc, wwe, aew, tna or all (default all).",
    )
    limit: int = Field(
        default=NEWS_DEFAULT_LIMIT,
        ge=1,
        le=NEWS_MAX_LIMIT,
        description=f"Maximum news items to return (1-{NEWS_MAX_LIMIT}, default {NEWS_DEFAULT_LIMIT}).",
    )


class WrestlerParams(ToolParams):
    promotion: WrestlingPromotion = Field(
        default="wwe",
        description="Wrestling promotion to scope the profile/search: wwe, aew or tna (default wwe).",
    )
    query: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_WRESTLER_QUERY_CHARS,
        description="Wrestler name search text (e.g. 'Roman Reigns'). Provide query or slug.",
    )
    slug: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="Exact smackdownonyou wrestler slug (e.g. roman-reigns). Provide query or slug.",
    )
    limit: int = Field(
        default=WRESTLER_DEFAULT_LIMIT,
        ge=1,
        le=WRESTLER_MAX_LIMIT,
        description=f"Maximum recent indexed matches to include (1-{WRESTLER_MAX_LIMIT}, default {WRESTLER_DEFAULT_LIMIT}).",
    )


def _store(services: Services) -> FightStore:
    return FightStore(services)


def _error(exc: FightError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except FightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"fight status failed ({type(exc).__name__}).", {"reason": "error"})


def promotions(services: Services) -> object:
    try:
        return _store(services).promotions()
    except FightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"fight promotions failed ({type(exc).__name__}).", {"reason": "error"})


def events(services: Services, args: EventsParams) -> object:
    try:
        return _store(services).events(
            args.promotion,
            from_date=args.from_date,
            to_date=args.to_date,
            days=args.days,
            limit=args.limit,
        )
    except FightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"fight events failed ({type(exc).__name__}).", {"reason": "error"})


def card(services: Services, args: CardParams) -> object:
    try:
        return _store(services).card(args.promotion, args.event)
    except FightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"fight card failed ({type(exc).__name__}).", {"reason": "error"})


def news(services: Services, args: NewsParams) -> object:
    try:
        return _store(services).news(args.promotion, limit=args.limit)
    except FightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"fight news failed ({type(exc).__name__}).", {"reason": "error"})


def wrestler(services: Services, args: WrestlerParams) -> object:
    try:
        return _store(services).wrestler(
            args.promotion,
            query=args.query,
            slug=args.slug,
            limit=args.limit,
        )
    except FightError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"fight wrestler failed ({type(exc).__name__}).", {"reason": "error"})
