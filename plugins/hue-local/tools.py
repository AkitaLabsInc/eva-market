"""Parameter models and handlers for the hue-local plugin.

Every handler returns a JSON-serializable result or a ``ToolError``; no exception
escapes the tool boundary, and no error text contains the API username or a
request URL.
"""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import HueError, HueStore


class ControlParams(ToolParams):
    light_id: str = Field(
        ...,
        max_length=32,
        description="Numeric Hue light id from hue_lights, e.g. '1'.",
    )
    on: bool | None = Field(
        default=None,
        description="True to turn the light on, False to turn it off.",
    )
    brightness: int | None = Field(
        default=None,
        description="Brightness percentage, 0-100 (mapped to Hue bri 0-254).",
    )
    rgb: list[int] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Colour as [r, g, b], each 0-255; converted to CIE xy (sRGB D65).",
    )
    color_temp_kelvin: int | None = Field(
        default=None,
        description="Colour temperature in Kelvin, 2000-6535 (mapped to Hue ct 153-500 mired).",
    )
    dry_run: bool | None = Field(
        default=None,
        description="Override the dry_run setting for this call: True previews without sending, False sends. Omit to use the setting (default false).",
    )


def _error(exc: HueError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> HueStore:
    return HueStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hue Local status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def lights(services: Services) -> object:
    try:
        return _store(services).lights()
    except HueError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hue light listing failed ({type(exc).__name__}).", {"reason": "error"}
        )


def control(services: Services, args: ControlParams) -> object:
    try:
        return _store(services).control(
            args.light_id,
            on=args.on,
            brightness=args.brightness,
            rgb=args.rgb,
            color_temp_kelvin=args.color_temp_kelvin,
            dry_run=args.dry_run,
        )
    except HueError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hue light control failed ({type(exc).__name__}).", {"reason": "error"}
        )


def groups(services: Services) -> object:
    try:
        return _store(services).groups()
    except HueError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hue group listing failed ({type(exc).__name__}).", {"reason": "error"}
        )
