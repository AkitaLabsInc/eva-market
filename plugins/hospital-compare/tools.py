"""Parameter models and handlers for the hospital-compare plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import HospitalCompareStore, HospitalError


class HospitalSearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description="Optional hospital name or city text (max 100 characters).",
    )
    state: str | None = Field(
        default=None,
        description="Optional two-letter US state/territory code (e.g. CA, VT).",
    )
    limit: int | None = Field(
        default=None,
        description="Maximum results (1-25; default 10).",
    )


class HospitalDetailParams(ToolParams):
    provider_id: str = Field(
        ...,
        description="CMS 6-digit facility_id (for example 010001; keep leading zeros).",
    )


class HospitalWaitsParams(ToolParams):
    trust: str | None = Field(
        default=None,
        description=(
            "Optional NHS trust name, slug or ODS code for a single-trust RTT "
            "wait lookup (requires specialty), or a trust-directory lookup "
            "when specialty is omitted."
        ),
    )
    query: str | None = Field(
        default=None,
        description=(
            "Optional text to match NHS trusts by name, slug, city, postcode "
            "or ODS code; with specialty, returns RTT waits for matching trusts."
        ),
    )
    specialty: str | None = Field(
        default=None,
        description=(
            "Optional NHS specialty slug, code or name (e.g. trauma-orthopaedics). "
            "Omit with trust/query for a directory-only lookup (no wait data)."
        ),
    )
    limit: int | None = Field(
        default=None,
        description="Maximum results (1-25; default 25).",
    )


def _error(exc: HospitalError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    for key, value in exc.details.items():
        details.setdefault(key, value)
    return ToolError(str(exc), details)


def _guard(name: str, call: object) -> object:
    try:
        return call()  # type: ignore[operator]
    except HospitalError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hospital Compare {name} failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def status(services: Services) -> object:
    def call() -> object:
        return HospitalCompareStore(services).status()

    return _guard("status", call)


def search(services: Services, args: HospitalSearchParams) -> object:
    def call() -> object:
        return HospitalCompareStore(services).search(
            args.query, state=args.state, limit=args.limit
        )

    return _guard("search", call)


def detail(services: Services, args: HospitalDetailParams) -> object:
    def call() -> object:
        return HospitalCompareStore(services).detail(args.provider_id)

    return _guard("detail", call)


def waits(services: Services, args: HospitalWaitsParams) -> object:
    def call() -> object:
        return HospitalCompareStore(services).waits(
            args.trust,
            query=args.query,
            specialty=args.specialty,
            limit=args.limit,
        )

    return _guard("waits", call)
