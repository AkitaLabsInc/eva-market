"""Parameter models and tool handlers for the eu-macro-desk plugin."""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import EuMacroStore, StoreError

logger = logging.getLogger(__name__)


class EurostatParams(ToolParams):
    dataset: str = Field(
        min_length=2,
        max_length=61,
        description=(
            "Eurostat dataset code, e.g. 'une_rt_m' (unemployment monthly), 'prc_hicp_manr' "
            "(HICP annual rate) or 'nama_10_gdp' (GDP). Lowercase letters, digits, underscores."
        ),
    )
    filters: dict[str, str] | None = Field(
        default=None,
        description=(
            "Optional Eurostat query filters from the allowlist: geo, time, sinceTimePeriod, "
            "untilTimePeriod, lastTimePeriod, unit, freq, sex, age, coicop, na_item, s_adj, "
            "indic_bt, nace_r2, currency, bop_item, geoLevel. Values are codes, comma-separated "
            "for multiple values (e.g. {\"geo\":\"DE,FR\", \"coicop\":\"CP00\"}). When no time "
            "filter is given, lastTimePeriod defaults to the plugin setting."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="Maximum latest observations returned (1-100, default from settings: 24).",
    )


class EcbParams(ToolParams):
    flow_ref: str = Field(
        min_length=2,
        max_length=20,
        description="ECB dataflow reference, e.g. 'EXR' (exchange rates), 'SST' or 'ICP'.",
    )
    key: str = Field(
        min_length=1,
        max_length=120,
        description=(
            "ECB dimension key in flow order with dots, e.g. 'D.USD.EUR.SP00.A' for EXR daily "
            "USD/EUR. Leave a dimension empty with consecutive dots to allow all values."
        ),
    )
    start: str | None = Field(
        default=None,
        description="Optional start period: YYYY, YYYY-MM or YYYY-MM-DD (ECB startPeriod).",
    )
    end: str | None = Field(
        default=None,
        description="Optional end period: YYYY, YYYY-MM or YYYY-MM-DD (ECB endPeriod).",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="Latest non-null observations per series (1-100, default from settings: 24).",
    )
    max_series: int | None = Field(
        default=None,
        ge=1,
        le=20,
        description="Maximum series returned (1-20, default from settings: 5).",
    )


def _fail(exc: StoreError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services) -> object:
    try:
        return EuMacroStore(services).status()
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("macro_status", exc)


def handle_eurostat(services: Services, args: EurostatParams) -> object:
    try:
        return EuMacroStore(services).eurostat_dataset(args.dataset, args.filters, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("eurostat_dataset", exc)


def handle_ecb(services: Services, args: EcbParams) -> object:
    try:
        return EuMacroStore(services).ecb_series(
            args.flow_ref, args.key, args.start, args.end, args.limit, args.max_series
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("ecb_series", exc)
