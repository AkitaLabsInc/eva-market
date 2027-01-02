"""Parameter models and tool handlers for the parcel-rates plugin."""
from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import ConfigDict, Field

from .store import ParcelError, ParcelStore


class AddressParams(ToolParams):
    name: str | None = Field(
        default=None, description="Recipient or sender name (optional, up to 100 chars)."
    )
    company: str | None = Field(
        default=None, description="Company name (optional, up to 100 chars)."
    )
    street1: str = Field(description="Street address line 1 (required, up to 120 chars).")
    street2: str | None = Field(
        default=None, description="Apartment, suite or unit line (optional, up to 120 chars)."
    )
    city: str = Field(description="City (required, up to 60 chars).")
    state: str = Field(description="State or province code (required, e.g. 'CA' or 'ON').")
    zip: str = Field(
        description="ZIP or postal code (required, e.g. '94104' or 'M5V 2T6')."
    )
    country: str = Field(
        default="US",
        description="Two-letter country code: 'US' or 'CA' (default 'US').",
    )
    phone: str | None = Field(
        default=None,
        description="Phone number for the carrier (optional, up to 30 chars).",
    )


class ParcelParams(ToolParams):
    weight_oz: float = Field(
        description=(
            "Parcel weight in ounces (oz), greater than 0 and at most 8000 (500 lb). "
            "16 oz = 1 lb."
        )
    )
    length_in: float | None = Field(
        default=None,
        description=(
            "Length in inches (greater than 0, at most 108); supply together with width_in "
            "and height_in, or omit all three."
        ),
    )
    width_in: float | None = Field(
        default=None,
        description="Width in inches (greater than 0, at most 108); supply with length_in and height_in.",
    )
    height_in: float | None = Field(
        default=None,
        description="Height in inches (greater than 0, at most 108); supply with length_in and width_in.",
    )
    predefined_package: str | None = Field(
        default=None,
        description=(
            "Optional EasyPost predefined package name (e.g. 'FlatRateEnvelope', "
            "'SmallFlatRateBox', 'Parcel'), up to 40 chars; use instead of dimensions."
        ),
    )


class RateQuoteParams(ToolParams):
    model_config = ConfigDict(populate_by_name=True)

    from_address: AddressParams = Field(
        alias="from",
        description="Origin address: street1, city, state, zip required; country US or CA (default US).",
    )
    to: AddressParams = Field(
        description="Destination address: street1, city, state, zip required; country US or CA (default US).",
    )
    parcel: ParcelParams = Field(
        description="Parcel weight in ounces and optional dimensions or predefined package."
    )
    carriers: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional carrier filter: a carrier name or comma-separated names/list "
            "(e.g. 'USPS' or ['USPS', 'UPS']), matched case-insensitively."
        ),
    )
    limit: int | None = Field(
        default=None,
        description=(
            "Maximum rates returned after sorting cheapest first (1-50; default comes from "
            "the default_rate_limit setting, 25)."
        ),
    )


class VerifyAddressParams(ToolParams):
    address: AddressParams = Field(
        description="Address to verify: street1, city, state, zip required; country US or CA (default US)."
    )


def _error(exc: ParcelError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = int(exc.status)
    if exc.upstream_code:
        details["upstream_code"] = str(exc.upstream_code)
    if exc.field:
        details["field"] = str(exc.field)
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"EasyPost {what} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> Any:
    try:
        return ParcelStore(services).status()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def rate_quote(services: Services, args: RateQuoteParams) -> Any:
    try:
        return ParcelStore(services).rate_quote(
            {
                "from": args.from_address.model_dump(),
                "to": args.to.model_dump(),
                "parcel": args.parcel.model_dump(),
                "carriers": args.carriers,
                "limit": args.limit,
            }
        )
    except ParcelError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("rate quote", exc)


def verify_address(services: Services, args: VerifyAddressParams) -> Any:
    try:
        return ParcelStore(services).verify_address(args.address.model_dump())
    except ParcelError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("address verification", exc)
