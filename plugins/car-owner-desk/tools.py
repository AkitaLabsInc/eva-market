"""Parameter models and handlers for the car-owner-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import CarOwnerDesk, CarOwnerError


class HistoryParams(ToolParams):
    vin: str | None = Field(
        default=None,
        description=(
            "Optional 17-character Vehicle Identification Number (letters and "
            "digits, excluding I, O and Q). Validated for format only; when "
            "supplied it is normalized (uppercase) and returned with the links."
        ),
    )


class InsuranceParams(ToolParams):
    region: str = Field(
        description=(
            "Canadian province/territory or US state as a 2-letter code or name "
            "(e.g. 'ON', 'Ontario', 'CA', 'California'); use 'canada' or 'us' "
            "for national links."
        ),
    )
    make: str | None = Field(
        default=None, description="Optional vehicle make (e.g. 'Toyota') to tailor the factor checklist."
    )
    model: str | None = Field(
        default=None, description="Optional vehicle model (e.g. 'Camry') to tailor the factor checklist."
    )
    year: int | None = Field(
        default=None,
        description="Optional vehicle model year (1900-2100) to tailor the factor checklist.",
    )


class RentalsParams(ToolParams):
    pickup_location: str | None = Field(
        default=None,
        description=(
            "Optional pickup city/airport (e.g. 'Toronto, ON'); used to pre-fill "
            "the KAYAK deep link when both dates are also supplied."
        ),
    )
    pickup_date: str | None = Field(
        default=None, description="Optional pickup date in YYYY-MM-DD format."
    )
    dropoff_date: str | None = Field(
        default=None,
        description="Optional dropoff date in YYYY-MM-DD format (not before pickup_date).",
    )


class RoadsideParams(ToolParams):
    region: str | None = Field(
        default=None,
        description=(
            "Optional Canadian province/territory or US state (code or name), or "
            "'canada'/'us'; omit to list all verified CAA and AAA providers."
        ),
    )


class ForumsParams(ToolParams):
    make: str | None = Field(
        default=None,
        description=(
            "Optional vehicle make (e.g. 'Toyota', 'BMW', 'VW'); adds curated "
            "make-specific communities and a Reddit search link when supplied."
        ),
    )
    model: str | None = Field(
        default=None,
        description="Optional vehicle model (e.g. 'Camry'); included in the Reddit search link.",
    )


def _error(exc: CarOwnerError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    for key, value in exc.details.items():
        details.setdefault(key, value)
    return ToolError(str(exc), details)


def _guard(name: str, call: object) -> object:
    try:
        return call()  # type: ignore[operator]
    except CarOwnerError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Car Owner Desk {name} failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def status(services: Services) -> object:
    def call() -> object:
        return CarOwnerDesk(services).status()

    return _guard("status", call)


def history_links(services: Services, args: HistoryParams) -> object:
    def call() -> object:
        return CarOwnerDesk(services).history_links(vin=args.vin)

    return _guard("history_links", call)


def insurance(services: Services, args: InsuranceParams) -> object:
    def call() -> object:
        return CarOwnerDesk(services).insurance(
            region=args.region,
            make=args.make,
            model=args.model,
            year=args.year,
        )

    return _guard("insurance", call)


def rentals(services: Services, args: RentalsParams) -> object:
    def call() -> object:
        return CarOwnerDesk(services).rentals(
            pickup_location=args.pickup_location,
            pickup_date=args.pickup_date,
            dropoff_date=args.dropoff_date,
        )

    return _guard("rentals", call)


def roadside(services: Services, args: RoadsideParams) -> object:
    def call() -> object:
        return CarOwnerDesk(services).roadside(region=args.region)

    return _guard("roadside", call)


def forums(services: Services, args: ForumsParams) -> object:
    def call() -> object:
        return CarOwnerDesk(services).forums(make=args.make, model=args.model)

    return _guard("forums", call)
