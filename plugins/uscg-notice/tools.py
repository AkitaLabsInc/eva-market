"""Parameter models and handlers for the uscg-notice plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import UscgError, UscgStore


class UscgAlertsParams(ToolParams):
    area: str | None = Field(
        default=None,
        description=(
            "NWS marine area code: AM, AN, GM, LC, LE, LH, LM, LO, LS, PH, PK, "
            "PM, PS, PZ or SL (e.g. LM = Lake Michigan, PZ = Pacific)."
        ),
    )
    zone: str | None = Field(
        default=None,
        description=(
            "NWS marine zone id such as ANZ335, LMZ740 or PZZ135 (cannot be "
            "combined with area)."
        ),
    )
    event: str | None = Field(
        default=None,
        description=(
            "Case-insensitive event-name filter, e.g. 'Small Craft Advisory' or "
            "'gale' (applied locally after fetch)."
        ),
    )
    limit: int | None = Field(
        default=None,
        description="Maximum alerts to return (1-25, default 10).",
    )


class UscgRecallsParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional case-insensitive filter over the latest recalls page "
            "(recall number, MIC, company, model, problem, opened date)."
        ),
    )
    limit: int | None = Field(
        default=None,
        description="Maximum recalls to return (1-25, default 10).",
    )


class UscgNoticesParams(ToolParams):
    kind: str | None = Field(
        default=None,
        description="Notice kind: all, discrepancy or temporary (default all).",
    )
    district: int | None = Field(
        default=None,
        description="Optional USCG district number 1-20 (e.g. 1, 5, 7, 8, 9, 11, 13, 14, 17).",
    )
    query: str | None = Field(
        default=None,
        description=(
            "Optional case-insensitive filter over aid name, waterway, status, "
            "chart, BNM reference, id or light-list number."
        ),
    )
    limit: int | None = Field(
        default=None,
        description="Maximum notices to return (1-20, default 10).",
    )


def _error(exc: UscgError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _failed(action: str, exc: Exception) -> ToolError:
    return ToolError(
        f"USCG Notice {action} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return UscgStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("status", exc)


def alerts(services: Services, args: UscgAlertsParams) -> object:
    try:
        return UscgStore(services).alerts(args.area, args.zone, args.event, args.limit)
    except UscgError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("marine alert lookup", exc)


def recalls(services: Services, args: UscgRecallsParams) -> object:
    try:
        return UscgStore(services).recalls(args.limit, args.query)
    except UscgError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("recall lookup", exc)


def notices(services: Services, args: UscgNoticesParams) -> object:
    try:
        return UscgStore(services).notices(
            args.kind, args.district, args.query, args.limit
        )
    except UscgError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("notice lookup", exc)
