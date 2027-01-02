"""Parameter models and handlers for the campaign-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_CANDIDATE_LIMIT,
    DEFAULT_COMMITTEE_LIMIT,
    DEFAULT_CONTRIBUTION_LIMIT,
    MAX_CANDIDATE_LIMIT,
    MAX_COMMITTEE_LIMIT,
    MAX_CONTRIBUTION_LIMIT,
    MAX_CYCLE,
    MAX_QUERY_CHARS,
    MIN_CYCLE,
    CampaignError,
    CampaignStore,
)

Office = Literal["house", "senate", "president"]


class CandidatesParams(ToolParams):
    query: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_QUERY_CHARS,
        description=(
            "Optional candidate name search text (1-100 characters), e.g. 'Biden' or "
            "'Smith'. Provide at least one of query, state, office or cycle."
        ),
    )
    state: str | None = Field(
        default=None,
        max_length=10,
        description=(
            "Optional 2-letter USPS state/territory code where the candidate runs, e.g. 'NY' "
            "or 'CA' ('US' for president)."
        ),
    )
    office: Office | None = Field(
        default=None,
        description="Optional federal office: house, senate or president.",
    )
    cycle: int | None = Field(
        default=None,
        ge=MIN_CYCLE,
        le=MAX_CYCLE,
        description=(
            "Optional even two-year election cycle named for its ending year (1980-2030), "
            "e.g. 2024 or 2026."
        ),
    )
    limit: int = Field(
        default=DEFAULT_CANDIDATE_LIMIT,
        ge=1,
        le=MAX_CANDIDATE_LIMIT,
        description=(
            f"Maximum candidates to return (1-{MAX_CANDIDATE_LIMIT}, default "
            f"{DEFAULT_CANDIDATE_LIMIT})."
        ),
    )


class CommitteeParams(ToolParams):
    candidate_id: str | None = Field(
        default=None,
        max_length=16,
        description=(
            "FEC candidate id (H, S or P + 8 characters, e.g. 'P80000722'). Provide exactly "
            "one of candidate_id or committee_id; candidate_id lists that candidate's committees."
        ),
    )
    committee_id: str | None = Field(
        default=None,
        max_length=16,
        description=(
            "FEC committee id (C + 8 digits, e.g. 'C00703975'). Provide exactly one of "
            "candidate_id or committee_id; committee_id returns committee detail and totals."
        ),
    )
    cycle: int | None = Field(
        default=None,
        ge=MIN_CYCLE,
        le=MAX_CYCLE,
        description=(
            "Optional even two-year cycle (e.g. 2024) used to pick the committee totals row. "
            "Omit for the newest totals row."
        ),
    )
    limit: int = Field(
        default=DEFAULT_COMMITTEE_LIMIT,
        ge=1,
        le=MAX_COMMITTEE_LIMIT,
        description=(
            f"Maximum committees to return when listing by candidate_id (1-{MAX_COMMITTEE_LIMIT}, "
            f"default {DEFAULT_COMMITTEE_LIMIT})."
        ),
    )
    include_totals: bool = Field(
        default=True,
        description=(
            "When committee_id is given, also fetch /v1/committee/{id}/totals/ (default true). "
            "Set false to make only the detail request."
        ),
    )


class ContributionsParams(ToolParams):
    committee_id: str = Field(
        ...,
        min_length=1,
        max_length=16,
        description="FEC committee id (C + 8 digits), e.g. 'C00703975'.",
    )
    cycle: int | None = Field(
        default=None,
        ge=MIN_CYCLE,
        le=MAX_CYCLE,
        description=(
            "Two-year transaction period for Schedule A receipts (even year 1980-2030). "
            "Default 2026."
        ),
    )
    limit: int = Field(
        default=DEFAULT_CONTRIBUTION_LIMIT,
        ge=1,
        le=MAX_CONTRIBUTION_LIMIT,
        description=(
            f"Maximum contributions to return (1-{MAX_CONTRIBUTION_LIMIT}, default "
            f"{DEFAULT_CONTRIBUTION_LIMIT})."
        ),
    )


def _store(services: Services) -> CampaignStore:
    return CampaignStore(services)


def _error(exc: CampaignError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except CampaignError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"campaign status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def candidates(services: Services, args: CandidatesParams) -> object:
    try:
        return _store(services).candidates(
            args.query,
            state=args.state,
            office=args.office,
            cycle=args.cycle,
            limit=args.limit,
        )
    except CampaignError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"campaign candidates failed ({type(exc).__name__}).", {"reason": "error"}
        )


def committee(services: Services, args: CommitteeParams) -> object:
    try:
        return _store(services).committee(
            candidate_id=args.candidate_id,
            committee_id=args.committee_id,
            cycle=args.cycle,
            limit=args.limit,
            include_totals=args.include_totals,
        )
    except CampaignError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"campaign committee failed ({type(exc).__name__}).", {"reason": "error"}
        )


def contributions(services: Services, args: ContributionsParams) -> object:
    try:
        return _store(services).contributions(
            args.committee_id,
            cycle=args.cycle,
            limit=args.limit,
        )
    except CampaignError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"campaign contributions failed ({type(exc).__name__}).", {"reason": "error"}
        )
