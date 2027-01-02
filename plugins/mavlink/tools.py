"""Parameter models and handlers for the mavlink vehicle-control plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import MavlinkError, MavlinkStore


class ArmParams(ToolParams):
    arm: bool = Field(default=True, description="true to arm, false to disarm.")
    confirm: bool = Field(default=False, description="Must be true to arm.")


class ModeParams(ToolParams):
    mode: str = Field(description="Guided, Loiter, RTL, Hold, Manual, ... (vehicle-specific).")


class TakeoffParams(ToolParams):
    altitude_m: float = Field(description="Target altitude in metres.")
    confirm: bool = Field(default=False, description="Must be true to take off.")


class GotoParams(ToolParams):
    lat: float = Field(description="Latitude.")
    lon: float = Field(description="Longitude.")
    alt_m: float = Field(default=0.0, description="Altitude in metres (0 for rover).")
    confirm: bool = Field(default=False, description="Optional acknowledgement flag.")


class DriveParams(ToolParams):
    direction: Literal["forward", "back", "left", "right"] = Field(description="Rover movement direction.")
    speed: float = Field(description="Speed fraction 0-1 (5 m/s at 1.0).")
    duration_s: float = Field(description="Drive duration seconds (0.1-60).")


class LandParams(ToolParams):
    confirm: bool = Field(default=False, description="Must be true to land.")


class CommandsParams(ToolParams):
    limit: int = Field(default=50, description="Max command log rows (1-500).")


def _error(exc: MavlinkError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> MavlinkStore:
    return MavlinkStore(services)


def status(services: Services) -> object:
    return _store(services).status()


def arm(services: Services, args: ArmParams) -> object:
    try:
        return _store(services).arm(arm=args.arm, confirm=args.confirm)
    except MavlinkError as exc:
        return _error(exc)


def set_mode(services: Services, args: ModeParams) -> object:
    try:
        return _store(services).set_mode(mode=args.mode)
    except MavlinkError as exc:
        return _error(exc)


def takeoff(services: Services, args: TakeoffParams) -> object:
    try:
        return _store(services).takeoff(altitude_m=args.altitude_m, confirm=args.confirm)
    except MavlinkError as exc:
        return _error(exc)


def goto(services: Services, args: GotoParams) -> object:
    try:
        return _store(services).goto(lat=args.lat, lon=args.lon, alt_m=args.alt_m)
    except MavlinkError as exc:
        return _error(exc)


def drive(services: Services, args: DriveParams) -> object:
    try:
        return _store(services).drive(direction=args.direction, speed=args.speed, duration_s=args.duration_s)
    except MavlinkError as exc:
        return _error(exc)


def rtl(services: Services) -> object:
    try:
        return _store(services).rtl()
    except MavlinkError as exc:
        return _error(exc)


def land(services: Services, args: LandParams) -> object:
    try:
        return _store(services).land(confirm=args.confirm)
    except MavlinkError as exc:
        return _error(exc)


def commands(services: Services, args: CommandsParams) -> object:
    rows = _store(services).commands(limit=args.limit)
    return {"count": len(rows), "commands": rows}
