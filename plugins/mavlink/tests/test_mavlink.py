"""MAVLink Vehicle Control: copter/rover simulator, safety gates and command log (offline)."""
from __future__ import annotations

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from mavlink_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    base = {"home_lat": 43.0, "home_lon": -79.0, "max_altitude_m": 100.0, "geofence_radius_m": 500.0}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["mavlink_status", "mavlink_arm", "mavlink_set_mode", "mavlink_takeoff",
                            "mavlink_goto", "mavlink_drive", "mavlink_rtl", "mavlink_land",
                            "mavlink_commands"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: mavlink" in text and "manifest_version: 2" in text


def test_copter_flight_safety_and_log(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter")
    status = tools.status(services)
    assert status["transport"] == "sim" and status["state"]["mode"] == "LOITER"
    assert status["state"]["armed"] is False
    assert isinstance(tools.arm(services, tools.ArmParams(arm=True, confirm=False)), ToolError)
    armed = tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    assert armed["state"]["armed"] is True
    tools.set_mode(services, tools.ModeParams(mode="GUIDED"))
    assert isinstance(tools.takeoff(services, tools.TakeoffParams(altitude_m=50, confirm=False)), ToolError)
    up = tools.takeoff(services, tools.TakeoffParams(altitude_m=50, confirm=True))
    assert up["state"]["alt_m"] == 50.0
    moved = tools.goto(services, tools.GotoParams(lat=43.001, lon=-79.0, alt_m=50))
    assert abs(moved["state"]["lat"] - 43.001) < 1e-6
    assert isinstance(tools.goto(services, tools.GotoParams(lat=43.1, lon=-79.0, alt_m=50)), ToolError)
    assert isinstance(tools.goto(services, tools.GotoParams(lat=43.001, lon=-79.0, alt_m=200)), ToolError)
    assert isinstance(tools.drive(services, tools.DriveParams(direction="forward", speed=0.5, duration_s=1)), ToolError)
    home = tools.rtl(services)
    assert home["state"]["mode"] == "RTL" and abs(home["state"]["lat"] - 43.0) < 1e-9
    assert isinstance(tools.land(services, tools.LandParams(confirm=False)), ToolError)
    landed = tools.land(services, tools.LandParams(confirm=True))
    assert landed["state"]["mode"] == "LAND" and landed["state"]["armed"] is False
    log = tools.commands(services, tools.CommandsParams(limit=50))
    names = [entry["name"] for entry in log["commands"]]
    assert "arm" in names and "takeoff" in names and "goto" in names and "land" in names


def test_rover_drive_geofence_rtl_and_wrong_vehicle(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="rover")
    state = tools.status(services)["state"]
    assert state["vehicle_type"] == "rover" and state["mode"] == "HOLD"
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    assert isinstance(tools.drive(services, tools.DriveParams(direction="forward", speed=0.5, duration_s=2)), ToolError)
    tools.set_mode(services, tools.ModeParams(mode="MANUAL"))
    moved = tools.drive(services, tools.DriveParams(direction="forward", speed=0.5, duration_s=2))
    assert moved["distance_m"] == 5.0
    assert moved["state"]["lat"] > state["lat"]
    turned = tools.drive(services, tools.DriveParams(direction="left", speed=0.2, duration_s=1))
    assert turned["state"]["heading_deg"] == 270.0
    assert isinstance(tools.takeoff(services, tools.TakeoffParams(altitude_m=10, confirm=True)), ToolError)
    assert isinstance(tools.land(services, tools.LandParams(confirm=True)), ToolError)
    assert isinstance(tools.set_mode(services, tools.ModeParams(mode="LOITER")), ToolError)
    back_home = tools.rtl(services)
    assert back_home["state"]["lat"] == 43.0 and back_home["state"]["mode"] == "RTL"
    assert back_home["state"]["armed"] is False


def test_pymavlink_transport_requires_package(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, transport="pymavlink")

