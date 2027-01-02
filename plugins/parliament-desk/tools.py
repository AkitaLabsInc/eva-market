"""Parameter models and tool handlers for the parliament-desk plugin."""

from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ParliamentStore, StoreError

logger = logging.getLogger(__name__)


class MembersParams(ToolParams):
    country: Literal["ca", "uk", "us"] = Field(
        default="ca",
        description="ca = Canadian MPs (OpenParliament), uk = UK MPs/Lords (Hansard). us is not supported for members.",
    )
    query: str | None = Field(
        default=None,
        max_length=120,
        description="Optional name search (case-insensitive substring). For CA it filters the current MP list locally; for UK it is Hansard searchTerm.",
    )
    riding: str | None = Field(
        default=None,
        max_length=120,
        description="Optional CA riding or province substring (e.g. 'Edmonton' or 'ON'); ignored for UK.",
    )
    house: Literal["Commons", "Lords"] | None = Field(
        default=None,
        description="UK house (Commons default, or Lords); ignored for CA.",
    )
    limit: int = Field(default=10, ge=1, le=25, description="Maximum members returned (1-25).")


class BillsParams(ToolParams):
    country: Literal["ca", "uk", "us"] = Field(
        default="ca",
        description="ca = Canadian federal bills (OpenParliament), us = state bills (OpenStates, API key required). uk is not covered by Hansard.",
    )
    query: str | None = Field(
        default=None,
        max_length=120,
        description="Optional keyword filter matched locally on title/number for CA; passed as q= for OpenStates US.",
    )
    session: str | None = Field(
        default=None,
        max_length=12,
        description="Optional CA parliament session such as '45-1' (also passed as session= for OpenStates).",
    )
    jurisdiction: str | None = Field(
        default=None,
        max_length=12,
        description="US state code for country='us' (required there), e.g. 'ca', 'ny', 'tx'; ignored for CA.",
    )
    limit: int = Field(default=10, ge=1, le=25, description="Maximum bills returned (1-25).")


class DebatesParams(ToolParams):
    country: Literal["ca", "uk", "us"] = Field(
        default="ca",
        description="ca = Canadian House of Commons speeches (OpenParliament), uk = UK Parliament debates (Hansard). us is not supported.",
    )
    query: str | None = Field(
        default=None,
        max_length=120,
        description="Optional keyword filter; matched locally for CA and sent as searchTerm for UK.",
    )
    house: Literal["Commons", "Lords"] | None = Field(
        default=None,
        description="UK house (Commons default, or Lords); ignored for CA.",
    )
    limit: int = Field(default=10, ge=1, le=25, description="Maximum debate rows returned (1-25).")


class VotesParams(ToolParams):
    country: Literal["ca", "uk", "us"] = Field(
        default="ca",
        description="ca = Canadian House of Commons votes (OpenParliament), uk = Commons/Lords divisions (Hansard). us is not supported.",
    )
    query: str | None = Field(
        default=None,
        max_length=120,
        description="Optional keyword filter; matched locally for CA and sent as searchTerm for UK.",
    )
    house: Literal["Commons", "Lords"] | None = Field(
        default=None,
        description="UK house (Commons default, or Lords); ignored for CA.",
    )
    limit: int = Field(default=10, ge=1, le=20, description="Maximum vote rows returned (1-20).")


def _fail(exc: StoreError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services) -> object:
    try:
        return ParliamentStore(services).status()
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parliament_status", exc)


def handle_members(services: Services, args: MembersParams) -> object:
    try:
        return ParliamentStore(services).members(
            args.country, args.query, args.riding, args.house, args.limit
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parliament_members", exc)


def handle_bills(services: Services, args: BillsParams) -> object:
    try:
        return ParliamentStore(services).bills(
            args.country, args.query, args.session, args.jurisdiction, args.limit
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parliament_bills", exc)


def handle_debates(services: Services, args: DebatesParams) -> object:
    try:
        return ParliamentStore(services).debates(args.country, args.query, args.house, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parliament_debates", exc)


def handle_votes(services: Services, args: VotesParams) -> object:
    try:
        return ParliamentStore(services).votes(args.country, args.query, args.house, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("parliament_votes", exc)
