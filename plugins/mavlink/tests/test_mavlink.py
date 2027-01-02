"""MAVLink Vehicle Control: copter/rover simulator, safety gates and command log (offline)."""
from __future__ import annotations

import importlib.util
import sqlite3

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
    result = tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    assert isinstance(result, ToolError)
    if importlib.util.find_spec("pymavlink") is None:
        assert result.details.get("reason") == "pymavlink_missing"
    else:  # package present: connection fails offline with a ToolError either way
        assert result.details.get("reason") in ("pymavlink_missing", "no_heartbeat")


def _reason(result):
    assert isinstance(result, ToolError), result
    return result.details.get("reason")


def _set_battery(services, pct):
    store = submodule("store")
    db = store.MavlinkStore(services)
    con = sqlite3.connect(str(db.path))
    try:
        con.execute("UPDATE vehicle SET battery_pct = ? WHERE id = 1", (pct,))
        con.commit()
    finally:
        con.close()


def _armed_guided(tools, services):
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    tools.set_mode(services, tools.ModeParams(mode="GUIDED"))


def test_arm_confirm_gate_battery_failsafe_and_edge(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter", battery_failsafe_pct=20.0)
    unconfirmed = tools.arm(services, tools.ArmParams(arm=True, confirm=False))
    assert _reason(unconfirmed) == "confirm_required"
    assert tools.status(services)["state"]["armed"] is False
    _set_battery(services, 10.0)
    assert _reason(tools.arm(services, tools.ArmParams(arm=True, confirm=True))) == "battery_failsafe"
    assert tools.status(services)["state"]["armed"] is False
    # confirm is checked before battery: unconfirmed + low battery still says confirm
    assert _reason(tools.arm(services, tools.ArmParams(arm=True, confirm=False))) == "confirm_required"
    _set_battery(services, 20.0)  # exactly at the failsafe is allowed (refusal is strictly below)
    assert tools.arm(services, tools.ArmParams(arm=True, confirm=True))["state"]["armed"] is True
    # disarming never needs confirm, even with a flat battery
    _set_battery(services, 0.0)
    assert tools.arm(services, tools.ArmParams(arm=False, confirm=False))["state"]["armed"] is False


def test_takeoff_confirm_armed_and_battery_gates(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter")
    # confirm is checked before armed for takeoff
    assert _reason(tools.takeoff(services, tools.TakeoffParams(altitude_m=10, confirm=False))) == "confirm_required"
    assert _reason(tools.takeoff(services, tools.TakeoffParams(altitude_m=10, confirm=True))) == "not_armed"
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    assert _reason(tools.takeoff(services, tools.TakeoffParams(altitude_m=10, confirm=False))) == "confirm_required"
    assert tools.status(services)["state"]["alt_m"] == 0.0
    _set_battery(services, 5.0)
    assert _reason(tools.takeoff(services, tools.TakeoffParams(altitude_m=10, confirm=True))) == "battery_failsafe"
    assert tools.status(services)["state"]["alt_m"] == 0.0
    _set_battery(services, 85.0)
    assert tools.takeoff(services, tools.TakeoffParams(altitude_m=10, confirm=True))["state"]["alt_m"] == 10.0


@pytest.mark.parametrize("altitude", [0.0, -5.0, 100.01, 500.0])
def test_takeoff_altitude_cap_refusals(tmp_path, altitude):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter", max_altitude_m=100.0)
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    assert _reason(tools.takeoff(services, tools.TakeoffParams(altitude_m=altitude, confirm=True))) == "bad_altitude"
    assert tools.status(services)["state"]["alt_m"] == 0.0


def test_takeoff_at_exact_altitude_cap_allowed(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter", max_altitude_m=100.0)
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    up = tools.takeoff(services, tools.TakeoffParams(altitude_m=100.0, confirm=True))
    assert up["state"]["alt_m"] == 100.0
    assert tools.status(services)["limits"]["max_altitude_m"] == 100.0


def test_goto_position_altitude_and_geofence_refusals(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter", max_altitude_m=100.0, geofence_radius_m=500.0)
    _armed_guided(tools, services)
    assert _reason(tools.goto(services, tools.GotoParams(lat=91, lon=-79.0))) == "bad_position"
    assert _reason(tools.goto(services, tools.GotoParams(lat=43.0, lon=181))) == "bad_position"
    assert _reason(tools.goto(services, tools.GotoParams(lat=43.0, lon=-79.0, alt_m=101))) == "bad_altitude"
    assert _reason(tools.goto(services, tools.GotoParams(lat=43.0, lon=-79.0, alt_m=-1))) == "bad_altitude"
    far = tools.goto(services, tools.GotoParams(lat=43.1, lon=-79.0, alt_m=50))
    assert _reason(far) == "geofence"
    state = tools.status(services)["state"]
    assert state["lat"] == 43.0 and state["lon"] == -79.0 and state["alt_m"] == 0.0
    # inside the fence (about 111 m north) succeeds and records the target
    moved = tools.goto(services, tools.GotoParams(lat=43.001, lon=-79.0, alt_m=50))
    assert moved["ok"] and moved["state"]["alt_m"] == 50.0


def test_goto_requires_armed_and_guided(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter")
    assert _reason(tools.goto(services, tools.GotoParams(lat=43.0, lon=-79.0))) == "not_armed"
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))  # still LOITER
    assert _reason(tools.goto(services, tools.GotoParams(lat=43.0, lon=-79.0))) == "not_guided"
    tools.set_mode(services, tools.ModeParams(mode="GUIDED"))
    assert tools.goto(services, tools.GotoParams(lat=43.0, lon=-79.0))["ok"]


@pytest.mark.parametrize("mode", ["GUIDED", "LOITER", "RTL", "AUTO", "POSHOLD", "ALT_HOLD", "LAND"])
def test_copter_valid_modes(tmp_path, mode):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter")
    assert tools.set_mode(services, tools.ModeParams(mode=mode))["state"]["mode"] == mode


@pytest.mark.parametrize("mode", ["MANUAL", "HOLD", "STEERING"])
def test_copter_rejects_rover_modes(tmp_path, mode):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter")
    assert _reason(tools.set_mode(services, tools.ModeParams(mode=mode))) == "bad_mode"
    assert tools.status(services)["state"]["mode"] == "LOITER"


def test_mode_names_are_case_and_space_insensitive(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter")
    assert tools.set_mode(services, tools.ModeParams(mode="guided"))["state"]["mode"] == "GUIDED"
    assert tools.set_mode(services, tools.ModeParams(mode="  Loiter "))["state"]["mode"] == "LOITER"
    assert _reason(tools.set_mode(services, tools.ModeParams(mode=""))) == "bad_mode"
    assert _reason(tools.set_mode(services, tools.ModeParams(mode="HOVER"))) == "bad_mode"


@pytest.mark.parametrize("mode", ["MANUAL", "HOLD", "AUTO", "GUIDED", "RTL", "STEERING"])
def test_rover_valid_modes(tmp_path, mode):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="rover")
    assert tools.set_mode(services, tools.ModeParams(mode=mode))["state"]["mode"] == mode


@pytest.mark.parametrize("mode", ["LOITER", "POSHOLD", "ALT_HOLD", "LAND"])
def test_rover_rejects_copter_modes(tmp_path, mode):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="rover")
    assert _reason(tools.set_mode(services, tools.ModeParams(mode=mode))) == "bad_mode"
    assert tools.status(services)["state"]["mode"] == "HOLD"


def test_land_confirm_gate_and_state(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter")
    assert _reason(tools.land(services, tools.LandParams(confirm=True))) == "not_armed"
    assert _reason(tools.land(services, tools.LandParams(confirm=False))) == "not_armed"
    _armed_guided(tools, services)
    tools.takeoff(services, tools.TakeoffParams(altitude_m=30, confirm=True))
    assert _reason(tools.land(services, tools.LandParams(confirm=False))) == "confirm_required"
    state = tools.status(services)["state"]
    assert state["armed"] is True and state["alt_m"] == 30.0
    landed = tools.land(services, tools.LandParams(confirm=True))
    assert landed["state"]["mode"] == "LAND" and landed["state"]["armed"] is False
    assert landed["state"]["alt_m"] == 0.0


def test_rtl_gates_per_vehicle_kind(tmp_path):
    tools = submodule("tools")
    copter = _services(tmp_path / "c", vehicle="copter")
    assert _reason(tools.rtl(copter)) == "not_armed"
    _armed_guided(tools, copter)
    tools.goto(copter, tools.GotoParams(lat=43.001, lon=-79.0, alt_m=20))
    home = tools.rtl(copter)
    assert home["state"]["mode"] == "RTL" and home["state"]["alt_m"] == 0.0
    assert home["state"]["armed"] is True  # copter RTL keeps the armed flag in the sim
    rover = _services(tmp_path / "r", vehicle="rover")
    back = tools.rtl(rover)  # rover RTL is allowed even unarmed and disarms
    assert back["ok"] and back["state"]["armed"] is False and back["state"]["mode"] == "RTL"


def test_wrong_vehicle_reasons(tmp_path):
    tools = submodule("tools")
    rover = _services(tmp_path / "r", vehicle="rover")
    assert _reason(tools.takeoff(rover, tools.TakeoffParams(altitude_m=10, confirm=True))) == "wrong_vehicle"
    assert _reason(tools.land(rover, tools.LandParams(confirm=True))) == "wrong_vehicle"
    copter = _services(tmp_path / "c", vehicle="copter")
    assert _reason(tools.drive(copter, tools.DriveParams(direction="forward", speed=0.5, duration_s=1))) == "wrong_vehicle"


def test_command_log_records_successes_with_args_and_limits(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter")
    # refusals are not logged
    tools.arm(services, tools.ArmParams(arm=True, confirm=False))
    tools.set_mode(services, tools.ModeParams(mode="MANUAL"))
    tools.takeoff(services, tools.TakeoffParams(altitude_m=10, confirm=True))
    assert tools.commands(services, tools.CommandsParams(limit=50))["count"] == 0
    assert tools.status(services)["state"]["commands"] == 0
    _armed_guided(tools, services)
    tools.takeoff(services, tools.TakeoffParams(altitude_m=50, confirm=True))
    log = tools.commands(services, tools.CommandsParams(limit=50))
    assert log["count"] == 3
    assert [c["name"] for c in log["commands"]] == ["takeoff", "set_mode", "arm"]  # newest first
    takeoff = log["commands"][0]
    assert takeoff["ok"] is True and takeoff["args"] == {"altitude_m": 50.0}
    assert takeoff["result"] == {"alt_m": 50.0} and takeoff["at_iso"]
    assert tools.commands(services, tools.CommandsParams(limit=1))["count"] == 1
    assert tools.commands(services, tools.CommandsParams(limit=2))["count"] == 2
    assert tools.commands(services, tools.CommandsParams(limit=0))["count"] == 3  # 0 falls back to default
    assert tools.commands(services, tools.CommandsParams(limit=9999))["count"] == 3  # clamped, no error


def test_rover_drive_validation_reasons(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path, vehicle="rover")
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    tools.set_mode(services, tools.ModeParams(mode="MANUAL"))
    svc = store.MavlinkStore(services)
    with pytest.raises(store.MavlinkError) as excinfo:
        svc.drive(direction="sideways", speed=0.5, duration_s=1)
    assert excinfo.value.reason == "bad_direction"
    for speed, duration in ((0.0, 1.0), (1.5, 1.0), (0.5, 0.0), (0.5, 61.0)):
        with pytest.raises(store.MavlinkError) as excinfo:
            svc.drive(direction="forward", speed=speed, duration_s=duration)
        assert excinfo.value.reason == "bad_drive", (speed, duration)
    # schema layer: an unknown direction never reaches the handler
    with pytest.raises(Exception):
        tools.DriveParams(direction="sideways", speed=0.5, duration_s=1)
    # mode gate: HOLD cannot drive
    tools.set_mode(services, tools.ModeParams(mode="HOLD"))
    assert _reason(tools.drive(services, tools.DriveParams(direction="forward", speed=0.5, duration_s=1))) == "bad_mode"


def test_rover_drive_geofence_refusal_keeps_position(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="rover", geofence_radius_m=10.0)
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    tools.set_mode(services, tools.ModeParams(mode="MANUAL"))
    # 1.0 speed x 10 s = 50 m, well outside the 10 m fence
    assert _reason(tools.drive(services, tools.DriveParams(direction="forward", speed=1.0, duration_s=10))) == "geofence"
    state = tools.status(services)["state"]
    assert state["lat"] == 43.0 and state["lon"] == -79.0
    moved = tools.drive(services, tools.DriveParams(direction="forward", speed=0.2, duration_s=1))
    assert moved["distance_m"] == 1.0 and moved["state"]["lat"] > 43.0


def test_rover_goto_altitude_refused(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="rover")
    _armed_guided(tools, services)
    assert _reason(tools.goto(services, tools.GotoParams(lat=43.0, lon=-79.0, alt_m=5))) == "bad_position"
    assert tools.goto(services, tools.GotoParams(lat=43.0, lon=-79.0, alt_m=0))["ok"]


def _services_no_geofence(tmp_path, **settings):
    # No geofence_radius_m key at all: no cap configured.
    base = {"home_lat": 0.0, "home_lon": 0.0, "max_altitude_m": 100.0}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def test_goto_beyond_radius_from_origin_home_refused(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter", home_lat=0.0, home_lon=0.0, geofence_radius_m=500.0)
    _armed_guided(tools, services)
    # 0.01 deg latitude from (0,0) is ~1.1 km, outside the 500 m cap.
    assert _reason(tools.goto(services, tools.GotoParams(lat=0.01, lon=0.0, alt_m=10))) == "geofence"
    state = tools.status(services)["state"]
    assert state["lat"] == 0.0 and state["lon"] == 0.0 and state["alt_m"] == 0.0


def test_goto_within_radius_from_origin_home_allowed(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter", home_lat=0.0, home_lon=0.0, geofence_radius_m=500.0)
    _armed_guided(tools, services)
    # ~111 m north of (0,0) is inside the 500 m cap.
    moved = tools.goto(services, tools.GotoParams(lat=0.001, lon=0.0, alt_m=10))
    assert moved["ok"] and moved["state"]["lat"] == 0.001


def test_goto_at_exact_geofence_boundary_from_origin_home_allowed(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    radius = store.haversine_m(0.0, 0.0, 0.001, 0.0)
    services = _services(tmp_path, vehicle="copter", home_lat=0.0, home_lon=0.0, geofence_radius_m=radius)
    _armed_guided(tools, services)
    # distance == radius is allowed (refusal is strictly beyond the cap)
    moved = tools.goto(services, tools.GotoParams(lat=0.001, lon=0.0, alt_m=10))
    assert moved["ok"] and moved["state"]["lat"] == 0.001


def test_drive_beyond_radius_from_origin_home_refused(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="rover", home_lat=0.0, home_lon=0.0, geofence_radius_m=10.0)
    tools.arm(services, tools.ArmParams(arm=True, confirm=True))
    tools.set_mode(services, tools.ModeParams(mode="MANUAL"))
    # 1.0 speed x 10 s = 50 m from (0,0), outside the 10 m fence
    assert _reason(tools.drive(services, tools.DriveParams(direction="forward", speed=1.0, duration_s=10))) == "geofence"
    state = tools.status(services)["state"]
    assert state["lat"] == 0.0 and state["lon"] == 0.0
    moved = tools.drive(services, tools.DriveParams(direction="forward", speed=0.2, duration_s=1))
    assert moved["distance_m"] == 1.0


def test_goto_unrestricted_when_geofence_radius_unset(tmp_path):
    tools = submodule("tools")
    services = _services_no_geofence(tmp_path, vehicle="copter")
    _armed_guided(tools, services)
    moved = tools.goto(services, tools.GotoParams(lat=1.0, lon=1.0, alt_m=10))
    assert moved["ok"] and moved["state"]["lat"] == 1.0


@pytest.mark.parametrize("radius", [0.0, -10.0])
def test_goto_unrestricted_when_geofence_radius_nonpositive(tmp_path, radius):
    tools = submodule("tools")
    services = _services(tmp_path / f"r{radius}", vehicle="copter", home_lat=0.0, home_lon=0.0,
                         geofence_radius_m=radius)
    _armed_guided(tools, services)
    moved = tools.goto(services, tools.GotoParams(lat=1.0, lon=1.0, alt_m=10))
    assert moved["ok"] and moved["state"]["lat"] == 1.0


def test_bogus_transport_refused_at_tool_layer(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, vehicle="copter", transport="bogus")
    assert _reason(tools.arm(services, tools.ArmParams(arm=True, confirm=True))) == "bad_transport"
    assert _reason(tools.set_mode(services, tools.ModeParams(mode="GUIDED"))) == "bad_transport"
    assert _reason(tools.takeoff(services, tools.TakeoffParams(altitude_m=10, confirm=True))) == "bad_transport"
    assert _reason(tools.goto(services, tools.GotoParams(lat=43.0, lon=-79.0))) == "bad_transport"
    assert _reason(tools.land(services, tools.LandParams(confirm=True))) == "bad_transport"
    assert _reason(tools.rtl(services)) == "bad_transport"
    # read-only status still reports honestly instead of raising
    status = tools.status(services)
    assert status["ok"] is True and status["transport"] == "bogus"


