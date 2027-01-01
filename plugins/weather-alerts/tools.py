"""Model-facing parameter models and tool handlers for the weather-alerts plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON
values or ``ToolError`` and never include raw URLs or unredacted upstream bodies in
messages.
"""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .alerts_service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    AlertNotFound,
    ServiceError,
    WeatherAlertsService,
)
from .transport import FetchError

logger = logging.getLogger(__name__)


class ActiveParams(ToolParams):
    area: str = Field(
        description=(
            "Two-letter area code: a US state/territory code ('NY', 'CA', 'PR'), an NWS "
            "marine area code ('PZ', 'GM'), or a Canadian province/territory code ('ON', "
            "'BC', 'YT'). US codes query api.weather.gov; Canadian codes query "
            "api.weather.gc.ca."
        ),
    )
    severity: str | None = Field(
        default=None,
        description=(
            "Optional severity filter: extreme, severe, moderate, minor or unknown, or a "
            "comma-separated list matching any of them ('severe,extreme'). Matching is "
            "exact against the normalized severity. ECCC severity is derived from "
            "alert_type (warning=severe, watch=moderate, advisory/statement=minor)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description="Maximum number of alerts to return after filtering and sorting (1-100, default 20).",
    )


class DetailParams(ToolParams):
    id: str = Field(
        description=(
            "Alert id returned by alerts_active or alerts_for_point: an NWS identifier "
            "('urn:oid:...'), an ECCC item id ('2217..._fea1-1217'), a detail_url, or an "
            "explicit 'nws:<id>' / 'eccc:<id>' reference."
        ),
    )


class PointParams(ToolParams):
    lat: float = Field(
        ge=-90,
        le=90,
        description="Latitude in decimal degrees, north positive (-90 to 90).",
    )
    lon: float = Field(
        ge=-180,
        le=180,
        description="Longitude in decimal degrees, east positive (-180 to 180).",
    )


def _service(services: Services) -> WeatherAlertsService:
    return WeatherAlertsService(services)


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:
            return text
    return text


def _fetch_reason(exc: FetchError) -> str:
    return {
        "rate_limit": "rate_limit",
        "not_found": "not_found",
        "refused": "refused",
        "parse": "bad_upstream_response",
    }.get(exc.kind, "upstream")


def handle_active(services: Services, args: ActiveParams) -> object:
    try:
        return _service(services).active(args.area, args.severity, args.limit)
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except FetchError as exc:
        return ToolError(_error(services, exc), {"reason": _fetch_reason(exc)})
    except ServiceError as exc:
        return ToolError(_error(services, exc), {"reason": "upstream"})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("alerts_active failed (%s)", type(exc).__name__)
        return ToolError(f"Weather alert request failed ({type(exc).__name__}).")


def handle_detail(services: Services, args: DetailParams) -> object:
    try:
        return _service(services).detail(args.id)
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except AlertNotFound as exc:
        return ToolError(_error(services, exc), {"reason": "not_found"})
    except FetchError as exc:
        return ToolError(_error(services, exc), {"reason": _fetch_reason(exc)})
    except ServiceError as exc:
        return ToolError(_error(services, exc), {"reason": "upstream"})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("alert_detail failed (%s)", type(exc).__name__)
        return ToolError(f"Weather alert detail request failed ({type(exc).__name__}).")


def handle_point(services: Services, args: PointParams) -> object:
    try:
        return _service(services).for_point(args.lat, args.lon)
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except FetchError as exc:
        return ToolError(_error(services, exc), {"reason": _fetch_reason(exc)})
    except ServiceError as exc:
        return ToolError(_error(services, exc), {"reason": "upstream"})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("alerts_for_point failed (%s)", type(exc).__name__)
        return ToolError(f"Weather alert point request failed ({type(exc).__name__}).")
