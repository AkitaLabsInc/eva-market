"""Parameter models and handlers for the drug-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import DrugError, DrugStore

SearchSource = Literal["all", "canada", "us"]


class DrugSearchParams(ToolParams):
    query: str = Field(
        ...,
        description=(
            "Drug name, brand name, or 8-digit Canadian DIN (e.g. 'metformin', "
            "'Lipitor', '02230711')."
        ),
    )
    source: SearchSource = Field(
        default="all",
        description="Registry to search: all (Health Canada DPD + DailyMed), canada (DPD only) or us (DailyMed only).",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=25,
        description="Max results (1-25). Omit to use the plugin's default_search_limit setting.",
    )


class DrugShortagesParams(ToolParams):
    query: str | None = Field(
        default=None,
        description="Optional drug name, brand name or 8-digit DIN to filter shortage reports.",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=50,
        description="Max reports (1-50, default 20).",
    )


class DrugLabelParams(ToolParams):
    query: str | None = Field(
        default=None,
        description="Drug name to search on DailyMed; the top match's label is returned with the match list.",
    )
    setid: str | None = Field(
        default=None,
        description="DailyMed SPL setid UUID to open a specific label directly (instead of query).",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description="Max DailyMed search matches to list (1-10, default 5).",
    )


class DrugInteractionsParams(ToolParams):
    rxcuis: list[str] | None = Field(
        default=None,
        description="2-8 RxNorm RxCUIs (e.g. ['11289', '5640']) to resolve and check label text for.",
    )
    names: list[str] | None = Field(
        default=None,
        description="2-8 drug names (e.g. ['warfarin', 'ibuprofen']) to resolve via RxNorm and check label text for.",
    )


def _error(exc: DrugError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _failed(action: str, exc: Exception) -> ToolError:
    return ToolError(
        f"Drug Desk {action} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return DrugStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("status", exc)


def search(services: Services, args: DrugSearchParams) -> object:
    try:
        return DrugStore(services).search(
            args.query, source=args.source, limit=args.limit
        )
    except DrugError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("search", exc)


def shortages(services: Services, args: DrugShortagesParams) -> object:
    try:
        return DrugStore(services).shortages(query=args.query, limit=args.limit)
    except DrugError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("shortages lookup", exc)


def label(services: Services, args: DrugLabelParams) -> object:
    try:
        return DrugStore(services).label(
            query=args.query, setid=args.setid, limit=args.limit
        )
    except DrugError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("label lookup", exc)


def interactions(services: Services, args: DrugInteractionsParams) -> object:
    try:
        return DrugStore(services).interactions(rxcuis=args.rxcuis, names=args.names)
    except DrugError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("interaction lookup", exc)
