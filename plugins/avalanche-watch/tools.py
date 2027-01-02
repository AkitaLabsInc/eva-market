"""Parameter models and handlers for the avalanche-watch plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import AvalancheError, AvalancheStore


class AvalancheRegionsParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional filter matched against region name, agency, owner, id or slug "
            "(e.g. 'banff', 'Parks Canada')."
        ),
    )


class AvalancheForecastParams(ToolParams):
    region: str = Field(
        ...,
        description=(
            "Avalanche Canada forecast region: slug, area id, or a name/substring "
            "(e.g. 'banff', 'Chic-Chocs', 'Waterton'). Ambiguous matches return choices."
        ),
    )


class AvalancheWeatherParams(ToolParams):
    lat: float = Field(
        ...,
        ge=-90,
        le=90,
        description="Latitude in decimal degrees (-90 to 90).",
    )
    lon: float = Field(
        ...,
        ge=-180,
        le=180,
        description="Longitude in decimal degrees (-180 to 180).",
    )


def _error(exc: AvalancheError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _failed(action: str, exc: Exception) -> ToolError:
    return ToolError(
        f"Avalanche Watch {action} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return AvalancheStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("status", exc)


def regions(services: Services, args: AvalancheRegionsParams) -> object:
    try:
        return AvalancheStore(services).regions(args.query)
    except AvalancheError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("region lookup", exc)


def forecast(services: Services, args: AvalancheForecastParams) -> object:
    try:
        return AvalancheStore(services).forecast(args.region)
    except AvalancheError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("forecast lookup", exc)


def weather(services: Services, args: AvalancheWeatherParams) -> object:
    try:
        return AvalancheStore(services).weather(args.lat, args.lon)
    except AvalancheError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("weather lookup", exc)
