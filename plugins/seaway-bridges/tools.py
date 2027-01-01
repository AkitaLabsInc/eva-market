"""Model-facing parameter models and tool handlers for the seaway-bridges plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON values
or ``ToolError`` and never echo raw HTML or request URLs in messages.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import SeawayError, SeawayService

logger = logging.getLogger(__name__)

BridgeGroup = Literal[
    "all",
    "st-catharines-thorold",
    "port-colborne",
    "salaberry-beauharnois-suroit",
    "montreal-south-shore",
    "kahnawake",
]


class StatusParams(ToolParams):
    group: BridgeGroup = Field(
        default="all",
        description=(
            "Bridge group: 'all' (default, all five official pages) or one of "
            "'st-catharines-thorold', 'port-colborne', "
            "'salaberry-beauharnois-suroit', 'montreal-south-shore', 'kahnawake'."
        ),
    )
    refresh: bool = Field(
        default=False,
        description="When true, bypass the short page cache and fetch the live page now.",
    )


class ClosuresParams(ToolParams):
    group: BridgeGroup = Field(
        default="all",
        description=(
            "Bridge group to read closure notices for: 'all' (default) or one of "
            "'st-catharines-thorold', 'port-colborne', "
            "'salaberry-beauharnois-suroit', 'montreal-south-shore', 'kahnawake'."
        ),
    )
    refresh: bool = Field(
        default=False,
        description="When true, bypass the short page cache and fetch the live page now.",
    )


class LookupParams(ToolParams):
    query: str = Field(
        description=(
            "Substring of a bridge name, matched case-, accent- and punctuation-insensitively, "
            "e.g. 'bridge 4', 'Clarence', 'Victoria', 'CP Railway', 'RecreoParc'."
        ),
    )
    group: BridgeGroup = Field(
        default="all",
        description=(
            "Limit the lookup to one bridge group: 'all' (default) or one of "
            "'st-catharines-thorold', 'port-colborne', "
            "'salaberry-beauharnois-suroit', 'montreal-south-shore', 'kahnawake'."
        ),
    )
    refresh: bool = Field(
        default=False,
        description="When true, bypass the short page cache and fetch the live page now.",
    )


def _tool_error(exc: SeawayError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.group:
        details["group"] = exc.group
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    logger.error("seaway bridges %s failed (%s)", what, type(exc).__name__)
    return ToolError(f"Seaway bridges {what} request failed ({type(exc).__name__}).")


def _service(services: Services) -> SeawayService:
    return SeawayService(services)


def handle_status(services: Services, args: StatusParams) -> Any:
    try:
        return _service(services).status(group=args.group, refresh=args.refresh)
    except SeawayError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_closures(services: Services, args: ClosuresParams) -> Any:
    try:
        return _service(services).closures(group=args.group, refresh=args.refresh)
    except SeawayError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("closures", exc)


def handle_lookup(services: Services, args: LookupParams) -> Any:
    try:
        return _service(services).lookup(
            query=args.query, group=args.group, refresh=args.refresh
        )
    except SeawayError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("lookup", exc)
