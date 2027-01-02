"""Parameter models and handlers for the policy-watch plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import PolicyError, PolicyStore


class PolicySearchParams(ToolParams):
    query: str = Field(description="Keyword or phrase to search for (max 200 characters).")
    sources: str = Field(
        default="federal_register,congress,govuk",
        description="Comma-separated sources: federal_register, congress, govuk (aliases: fr, uk, all).",
    )
    limit: int = Field(default=10, description="Maximum results per source (clamped to 1-100).")


def _error(exc: PolicyError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return PolicyStore(services).status()
    except PolicyError as exc:
        return _error(exc)


def search(services: Services, args: PolicySearchParams) -> object:
    try:
        return PolicyStore(services).search(query=args.query, sources=args.sources, limit=args.limit)
    except PolicyError as exc:
        return _error(exc)
