"""Model-facing parameter models and tool handlers for the package-tracker plugin."""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .errors import ParcelError
from .service import MAX_LIST_NUMBERS, ParcelService

logger = logging.getLogger(__name__)


class TrackParams(ToolParams):
    number: str = Field(
        min_length=1,
        max_length=64,
        description=(
            "Tracking number, e.g. '1Z999AA10123456784', '9400111899223397910390', "
            "'7023210215628702' or 'INTLCMJ012345678'. Spaces and hyphens are ignored."
        ),
    )
    carrier: str | None = Field(
        default=None,
        description=(
            "Optional carrier id or alias: canadapost (canada-post), usps, ups, fedex, "
            "dhl, or dragonfly (intelcom, dragonfly-ca). Omit or pass 'auto' to detect "
            "from the tracking number format."
        ),
    )
    refresh: bool = Field(
        default=False,
        description=(
            "When true, bypass the short-lived result cache and query the carrier or "
            "aggregator now."
        ),
    )


class TrackListParams(ToolParams):
    numbers: list[str] = Field(
        min_length=1,
        max_length=MAX_LIST_NUMBERS,
        description=(
            f"Up to {MAX_LIST_NUMBERS} tracking numbers to look up, in order. Each may be "
            "from a different carrier when carrier is omitted."
        ),
    )
    carrier: str | None = Field(
        default=None,
        description=(
            "Optional carrier id or alias applied to every number (same carriers as "
            "track_parcel). Omit or pass 'auto' for per-number format detection."
        ),
    )
    refresh: bool = Field(
        default=False,
        description="When true, bypass the short-lived result cache for every lookup.",
    )


class CarrierListParams(ToolParams):
    pass


def _tool_error(exc: ParcelError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.carrier:
        details["carrier"] = exc.carrier
    if exc.provider:
        details["provider"] = exc.provider
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    logger.error("package-tracker %s failed (%s)", what, type(exc).__name__)
    return ToolError(f"Package tracking {what} failed ({type(exc).__name__}).")


def _service(services: Services) -> ParcelService:
    return ParcelService(services)


def handle_track(services: Services, args: TrackParams) -> Any:
    try:
        return _service(services).track(
            args.number, carrier=args.carrier, refresh=args.refresh
        )
    except ParcelError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("lookup", exc)


def handle_track_list(services: Services, args: TrackListParams) -> Any:
    try:
        return _service(services).track_list(
            args.numbers, carrier=args.carrier, refresh=args.refresh
        )
    except ParcelError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("list lookup", exc)


def handle_carriers(services: Services, args: CarrierListParams) -> Any:
    try:
        return _service(services).carrier_list()
    except ParcelError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("carrier list", exc)
