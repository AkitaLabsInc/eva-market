"""Parameter models and handlers for the local-iot plugin.

Every handler returns either a JSON-serializable result or a ``ToolError``; no
exception escapes the tool boundary, and no error text contains credentials or
request URLs.
"""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import IoTError, IoTStore


class DevicesParams(ToolParams):
    probe: bool = Field(
        default=False,
        description="When true, fetch each device's current state (per-device errors are isolated).",
    )


class DeviceParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Device id from the configured devices registry, e.g. 'desk-lamp'.",
    )


class PowerParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Device id from the configured devices registry.",
    )
    on: bool = Field(..., description="True to turn the device on, False to turn it off.")


class BrightnessParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Device id from the configured devices registry.",
    )
    brightness: int = Field(
        ...,
        ge=0,
        le=100,
        description="Brightness percentage, 0-100.",
    )


class ColorParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Device id from the configured devices registry (WLED devices only).",
    )
    rgb: list[int] = Field(
        ...,
        min_length=3,
        max_length=3,
        description="RGB colour [r, g, b], each 0-255 (WLED devices only).",
    )
    effect: int | None = Field(
        default=None,
        ge=0,
        le=255,
        description="Optional WLED effect id to apply together with the colour.",
    )


def _error(exc: IoTError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return IoTStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Local IoT status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def devices(services: Services, args: DevicesParams) -> object:
    try:
        return IoTStore(services).devices(probe=bool(args.probe))
    except IoTError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Local IoT device listing failed ({type(exc).__name__}).", {"reason": "error"}
        )


def state(services: Services, args: DeviceParams) -> object:
    try:
        return IoTStore(services).state(args.device_id)
    except IoTError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Local IoT state lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def power(services: Services, args: PowerParams) -> object:
    try:
        return IoTStore(services).power(args.device_id, args.on)
    except IoTError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Local IoT power change failed ({type(exc).__name__}).", {"reason": "error"}
        )


def brightness(services: Services, args: BrightnessParams) -> object:
    try:
        return IoTStore(services).brightness(args.device_id, args.brightness)
    except IoTError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Local IoT brightness change failed ({type(exc).__name__}).", {"reason": "error"}
        )


def color(services: Services, args: ColorParams) -> object:
    try:
        return IoTStore(services).color(args.device_id, args.rgb, args.effect)
    except IoTError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Local IoT colour change failed ({type(exc).__name__}).", {"reason": "error"}
        )
