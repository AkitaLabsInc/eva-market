"""Parameter models and handlers for the comics-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ComicsError, ComicsStore


class GetParams(ToolParams):
    num: int = Field(
        ge=1,
        description=(
            "xkcd comic number (1 or greater; latest was 3345 on 2027-01-02). Missing "
            "numbers such as 404 return ToolError reason not_found."
        ),
    )


def _error(exc: ComicsError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> ComicsStore:
    return ComicsStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except ComicsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Comics status failed ({type(exc).__name__}).", {"reason": "error"})


def latest(services: Services) -> object:
    try:
        return _store(services).latest()
    except ComicsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Comics latest lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def get(services: Services, args: GetParams) -> object:
    try:
        return _store(services).get(args.num)
    except ComicsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Comics lookup failed ({type(exc).__name__}).", {"reason": "error"})


def random(services: Services) -> object:
    try:
        return _store(services).random()
    except ComicsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Comics random lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )
