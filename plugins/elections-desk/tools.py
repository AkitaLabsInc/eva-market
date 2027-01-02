"""Parameter models and tool handlers for the elections-desk plugin."""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ElectionsError, ElectionsStore

logger = logging.getLogger(__name__)


class ListParams(ToolParams):
    limit: int = Field(
        default=20,
        description="Maximum elections to return (1-50, default 20).",
    )


class VoterInfoParams(ToolParams):
    address: str = Field(
        ...,
        description=(
            "U.S. residential address to look up (e.g. '1600 Pennsylvania Ave NW, "
            "Washington, DC 20500'). Whitespace is collapsed; blank addresses are rejected."
        ),
    )
    election_id: str | None = Field(
        default=None,
        description=(
            "Optional numeric Google election id from elections_list (e.g. '2000'). When omitted "
            "Google returns its best guess and lists alternatives in other_elections."
        ),
    )


class RepresentativesParams(ToolParams):
    address: str = Field(
        ...,
        description=(
            "U.S. residential address to look up. Note: Google turned down the Representatives "
            "API on 2025-04-30; this legacy tool may fail upstream."
        ),
    )


def _fail(exc: ElectionsError) -> ToolError:
    details = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = int(exc.status)
    return ToolError(str(exc), details)


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services) -> object:
    try:
        return ElectionsStore(services).status()
    except ElectionsError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("elections_status", exc)


def handle_list(services: Services, args: ListParams) -> object:
    try:
        return ElectionsStore(services).list_elections(limit=args.limit)
    except ElectionsError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("elections_list", exc)


def handle_voter_info(services: Services, args: VoterInfoParams) -> object:
    try:
        return ElectionsStore(services).voter_info(
            address=args.address, election_id=args.election_id
        )
    except ElectionsError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("elections_voter_info", exc)


def handle_representatives(services: Services, args: RepresentativesParams) -> object:
    try:
        return ElectionsStore(services).representatives(address=args.address)
    except ElectionsError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("elections_representatives", exc)
