"""Parameter models and handlers for the mechanic-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import MechanicError, MechanicStore


class VinParams(ToolParams):
    vin: str = Field(
        ...,
        description=(
            "17-character Vehicle Identification Number (letters and digits, no I, O or Q). "
            "Case-insensitive; spaces are trimmed."
        ),
    )


class RecallsParams(ToolParams):
    make: str = Field(..., description="Vehicle make as used by NHTSA, e.g. 'honda' or 'Honda'.")
    model: str = Field(..., description="Vehicle model, e.g. 'civic' or 'Civic'.")
    year: int = Field(..., description="Model year (integer, e.g. 2020).")
    country: str | None = Field(
        default="both",
        description=(
            "Recall source: 'us' (NHTSA), 'canada' (link-only note to Transport Canada / "
            "recalls-rappels.canada.ca) or 'both' (default; US records plus the Canada note)."
        ),
    )


class ComplaintsParams(ToolParams):
    make: str = Field(..., description="Vehicle make, e.g. 'honda'.")
    model: str = Field(..., description="Vehicle model, e.g. 'civic'.")
    year: int = Field(..., description="Model year (integer, e.g. 2020).")
    limit: int | None = Field(
        default=None,
        description=(
            "Number of recent complaints to return (1-20, default 10). Values above 20 are "
            "capped at 20 with a warning. Component counts cover all returned complaints."
        ),
    )


class SafetyParams(ToolParams):
    make: str = Field(..., description="Vehicle make, e.g. 'honda'.")
    model: str = Field(..., description="Vehicle model, e.g. 'civic'.")
    year: int = Field(..., description="Model year (integer, e.g. 2020).")


class FuelParams(ToolParams):
    year: int = Field(
        ...,
        description="Model year (1984-2035; EPA data verified live for 1984-2027).",
    )
    make: str = Field(..., description="Vehicle make as listed by fueleconomy.gov, e.g. 'Honda'.")
    model: str = Field(
        ...,
        description=(
            "Vehicle model; case-insensitive and matched against EPA menu names, so 'civic' "
            "matches 'Civic 2Dr', 'Civic 4Dr' and 'Civic 5Dr'."
        ),
    )


class DiagnoseParams(ToolParams):
    code: str | None = Field(
        default=None,
        description=(
            "OBD-II trouble code, 5 characters: P/B/C/U, digit 0-3 then 3 hex characters "
            "(e.g. P0301, B1234, C0035, U0100)."
        ),
    )
    symptom: str | None = Field(
        default=None,
        description=(
            "Symptom or issue to triage, e.g. 'no-start/battery', 'overheating', "
            "'brake squeal/grinding', 'check engine light', 'misfire/rough idle', "
            "'oil leak/burning smell', 'coolant leak', 'AC not cold', 'transmission slipping', "
            "'vibration', 'exhaust smoke'. At least one of code or symptom is required."
        ),
    )


def _error(exc: MechanicError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _failed(action: str, exc: Exception) -> ToolError:
    return ToolError(
        f"Mechanic Desk {action} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return MechanicStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("status", exc)


def vin(services: Services, args: VinParams) -> object:
    try:
        return MechanicStore(services).vin(args.vin)
    except MechanicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("VIN decode", exc)


def recalls(services: Services, args: RecallsParams) -> object:
    try:
        return MechanicStore(services).recalls(
            args.make, args.model, args.year, args.country if args.country is not None else "both"
        )
    except MechanicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("recall lookup", exc)


def complaints(services: Services, args: ComplaintsParams) -> object:
    try:
        return MechanicStore(services).complaints(
            args.make, args.model, args.year, limit=args.limit
        )
    except MechanicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("complaint lookup", exc)


def safety(services: Services, args: SafetyParams) -> object:
    try:
        return MechanicStore(services).safety(args.make, args.model, args.year)
    except MechanicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("safety rating lookup", exc)


def fuel(services: Services, args: FuelParams) -> object:
    try:
        return MechanicStore(services).fuel(args.year, args.make, args.model)
    except MechanicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("fuel economy lookup", exc)


def diagnose(services: Services, args: DiagnoseParams) -> object:
    try:
        return MechanicStore(services).diagnose(code=args.code, symptom=args.symptom)
    except MechanicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("diagnosis", exc)
