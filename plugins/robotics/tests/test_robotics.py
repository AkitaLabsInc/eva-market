"""Robotics registry/control: safety gates, caps clamping, dry-run/live backends (offline, fake runners)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from robotics_test_support import ROOT, load_package, submodule

EXPECTED_TOOLS = [
    "robot_add", "robot_arm", "robot_command", "robot_configure", "robot_disarm",
    "robot_estop", "robot_estop_clear", "robot_list", "robot_move", "robot_remove",
    "robot_status", "robot_telemetry",
]


class FakeRunner:
    """Stand-in for store.run: records argv calls, returns a canned process result."""

    def __init__(self, *, returncode=0, stdout="{}", stderr=""):
        self.calls: list[list[str]] = []
        self.timeouts: list[float] = []
        self._result = SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    def __call__(self, argv, timeout=5.0):
        self.calls.append([str(item) for item in argv])
        self.timeouts.append(timeout)
        return self._result


def _services(tmp_path):
    return FakeServices(profile_home=tmp_path, settings={}).to_services()


def _add(tools, services, **kwargs):
    params = {"name": kwargs.pop("name", "example bot"), "kind": kwargs.pop("kind", "sim")}
    params.update(kwargs)
    result = tools.robot_add(services, tools.AddParams(**params))
    assert not isinstance(result, ToolError), result
    return result["robot"]


def _armed(tools, services, robot_id):
    result = tools.robot_arm(services, tools.ArmParams(robot_id=robot_id, confirm=True))
    assert not isinstance(result, ToolError), result
    return result


def _patch_backends(monkeypatch, runner=None, *, ros2="/fake/bin/ros2", serial_ok=True, serial_calls=None):
    store = submodule("store")
    fake_runner = runner or FakeRunner()
    monkeypatch.setattr(store, "run", fake_runner)
    monkeypatch.setattr(store, "ros2_available", lambda: ros2)
    monkeypatch.setattr(store, "pyserial_available", lambda: serial_ok)
    if serial_calls is not None:
        def fake_serial(device, baudrate, line, timeout=2.0):
            serial_calls.append({"device": device, "baudrate": baudrate, "line": line})
            return {"bytes_written": len(line) + 1}
        monkeypatch.setattr(store, "serial_write", fake_serial)
    return fake_runner


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(EXPECTED_TOOLS)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: robotics" in text and "manifest_version: 2" in text


def test_store_crud_configure_and_remove(tmp_path):
    tools = submodule("tools")
    store = submodule("store").RoboticsStore
    services = _services(tmp_path)
    robot = _add(tools, services, name="example bot", kind="sim",
                 config_json='{"home_x_m": 10}', max_speed_mps=2.0, enabled=True, live=False)
    assert robot["id"] == "example-bot"
    assert robot["armed"] is False and robot["live"] is False and robot["estop_latched"] is False
    assert robot["caps"] == {"max_speed_mps": 2.0}
    assert robot["pose"] == {"x_m": 0.0, "y_m": 0.0, "z_m": 0.0, "heading_deg": 0.0}

    duplicate = tools.robot_add(services, tools.AddParams(name="example bot", kind="sim"))
    assert isinstance(duplicate, ToolError) and "already exists" in duplicate.message

    listed = tools.robot_list(services)
    assert listed["count"] == 1 and listed["robots"][0]["id"] == "example-bot"

    configured = tools.robot_configure(services, tools.ConfigureParams(
        robot_id="example-bot", live=True, max_altitude_m=30.0,
        clear_max_speed_mps=True, config_json='{"topic": "/example/cmd", "home_x_m": null}'))
    assert not isinstance(configured, ToolError), configured
    robot = configured["robot"]
    assert robot["live"] is True and robot["armed"] is False
    assert robot["caps"] == {"max_altitude_m": 30.0}  # speed cap cleared, altitude patched
    assert robot["config"] == {"topic": "/example/cmd"}  # shallow merge; null deleted home_x_m

    status = tools.robot_status(services)
    assert status["robots"] == 1 and status["by_kind"] == {"sim": 1}
    assert status["backends"]["mavlink"]["delegated_to_plugin"] == "mavlink"
    assert status["backends"]["sim"]["available"] is True

    direct = store(services)
    assert direct.get_robot("example-bot")["name"] == "example bot"
    removed = tools.robot_remove(services, tools.RemoveParams(robot_id="example-bot"))
    assert removed == {"ok": True, "removed": "example-bot"}
    assert tools.robot_list(services)["count"] == 0
    missing = tools.robot_remove(services, tools.RemoveParams(robot_id="example-bot"))
    assert isinstance(missing, ToolError) and "no such robot" in missing.message


def test_caps_clamping_math():
    store = submodule("store")
    assert store.clamp_speed(5.0, 2.0) == (2.0, True)
    assert store.clamp_speed(1.0, 2.0) == (1.0, False)
    assert store.clamp_speed(9.0, None) == (9.0, False)
    assert store.clamp_duration(120.0) == (60.0, True)
    assert store.clamp_duration(10.0) == (10.0, False)
    pose = store.advance_pose(store.DEFAULT_POSE, "forward", 3.0)
    assert pose["x_m"] == 3.0 and pose["y_m"] == 0.0
    pose = store.advance_pose(pose, "left", 2.0)
    assert pose["x_m"] == 3.0 and pose["y_m"] == 2.0
    pose = store.advance_pose(pose, "back", 1.0)
    assert pose["x_m"] == 2.0 and pose["y_m"] == 2.0
    twist = store.twist_for("right", 1.5)
    assert twist["linear"] == {"x": 0.0, "y": -1.5, "z": 0.0}
    argv = store.ros2_publish_argv("/example/cmd_vel", twist)
    assert argv[:5] == ["ros2", "topic", "pub", "--once", "/example/cmd_vel"]
    assert json.loads(argv[6])["linear"]["y"] == -1.5


def test_sim_move_advances_pose_twice_deterministically(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _add(tools, services, name="sim bot", kind="sim", max_speed_mps=2.0)
    _armed(tools, services, "sim-bot")
    first = tools.robot_move(services, tools.MoveParams(
        robot_id="sim-bot", direction="forward", speed_mps=5.0, duration_s=2.0, confirm=True))
    assert first["clamped"] is True and first["speed_mps"] == 2.0
    assert first["distance_m"] == 4.0 and first["pose"]["x_m"] == 4.0
    assert first["dry_run"] is False and first["transmitted"] is False
    second = tools.robot_move(services, tools.MoveParams(
        robot_id="sim-bot", direction="forward", speed_mps=5.0, duration_s=2.0, confirm=True))
    assert second["pose"]["x_m"] == 8.0 and second["pose"]["y_m"] == 0.0
    telemetry = tools.robot_telemetry(services, tools.TelemetryParams(robot_id="sim-bot"))
    assert telemetry["source"] == "sim-stored" and telemetry["pose"]["x_m"] == 8.0
    assert any(event["name"] == "move" for event in telemetry["last_commands"])


def test_confirm_gates_fire_zero_backend_calls(tmp_path, monkeypatch):
    tools = submodule("tools")
    runner = _patch_backends(monkeypatch)
    services = _services(tmp_path)
    _add(tools, services, name="ros bot", kind="ros2", live=True,
         config_json='{"topic_cmd": "/example/cmd_vel"}')
    assert isinstance(tools.robot_arm(services, tools.ArmParams(
        robot_id="ros-bot", confirm=False)), ToolError)
    _armed(tools, services, "ros-bot")
    move = tools.robot_move(services, tools.MoveParams(
        robot_id="ros-bot", direction="forward", speed_mps=1.0, duration_s=1.0, confirm=False))
    assert isinstance(move, ToolError) and "confirm=true" in move.message
    command = tools.robot_command(services, tools.CommandParams(
        robot_id="ros-bot", command="publish_twist", direction="forward", confirm=False))
    assert isinstance(command, ToolError) and "confirm=true" in command.message
    assert runner.calls == [], "a missing confirm must reach no backend"
    # Armed gate also fires before any backend: disarm, then confirmed move again.
    tools.robot_disarm(services, tools.DisarmParams(robot_id="ros-bot"))
    move = tools.robot_move(services, tools.MoveParams(
        robot_id="ros-bot", direction="forward", speed_mps=1.0, duration_s=1.0, confirm=True))
    assert isinstance(move, ToolError) and "not armed" in move.message
    assert runner.calls == []


def test_dry_run_move_records_zero_subprocess(tmp_path, monkeypatch):
    tools = submodule("tools")
    runner = _patch_backends(monkeypatch)
    services = _services(tmp_path)
    _add(tools, services, name="ros bot", kind="ros2", live=False,
         config_json='{"topic_cmd": "/example/cmd_vel"}', max_speed_mps=1.0)
    _armed(tools, services, "ros-bot")
    result = tools.robot_move(services, tools.MoveParams(
        robot_id="ros-bot", direction="left", speed_mps=3.0, duration_s=90.0, confirm=True))
    assert result["dry_run"] is True and result["transmitted"] is False
    assert result["executed"] is False
    assert result["clamped"] is True and result["speed_mps"] == 1.0
    assert result["duration_capped"] is True and result["duration_s"] == 60.0
    assert runner.calls == [], "dry-run move must make zero subprocess calls"
    telemetry = tools.robot_telemetry(services, tools.TelemetryParams(robot_id="ros-bot"))
    assert telemetry["last_commands"][0]["name"] == "move"
    assert telemetry["last_commands"][0]["result"]["dry_run"] is True


def test_live_gate_blocks_transmit_even_with_confirm(tmp_path, monkeypatch):
    tools = submodule("tools")
    serial_calls: list[dict] = []
    runner = _patch_backends(monkeypatch, serial_calls=serial_calls)
    services = _services(tmp_path)
    _add(tools, services, name="serial bot", kind="serial", live=False,
         config_json='{"device": "/dev/example0", "baudrate": 115200}')
    _armed(tools, services, "serial-bot")
    result = tools.robot_command(services, tools.CommandParams(
        robot_id="serial-bot", command="move_json", direction="right",
        speed_mps=1.0, duration_s=1.0, confirm=True))
    assert result["dry_run"] is True and result["transmitted"] is False
    assert json.loads(result["intended_line"])["cmd"] == "move"
    assert serial_calls == [] and runner.calls == []
    # Flipping live on is the only way the same confirmed call transmits.
    tools.robot_configure(services, tools.ConfigureParams(robot_id="serial-bot", live=True))
    sent = tools.robot_command(services, tools.CommandParams(
        robot_id="serial-bot", command="move_json", direction="right",
        speed_mps=1.0, duration_s=1.0, confirm=True))
    assert sent["transmitted"] is True and len(serial_calls) == 1
    line = json.loads(serial_calls[0]["line"])
    assert line == {"cmd": "move", "direction": "right", "speed_mps": 1.0, "duration_s": 1.0}
    assert serial_calls[0]["device"] == "/dev/example0" and serial_calls[0]["baudrate"] == 115200


def test_ros2_live_move_transmits_argv_list(tmp_path, monkeypatch):
    tools = submodule("tools")
    runner = _patch_backends(monkeypatch)
    services = _services(tmp_path)
    _add(tools, services, name="ros bot", kind="ros2", live=True,
         config_json='{"topic_cmd": "/example/cmd_vel"}')
    _armed(tools, services, "ros-bot")
    result = tools.robot_move(services, tools.MoveParams(
        robot_id="ros-bot", direction="forward", speed_mps=1.25, duration_s=2.0, confirm=True))
    assert result["transmitted"] is True and result["distance_m"] == 2.5
    assert len(runner.calls) == 1
    argv = runner.calls[0]
    assert argv[:5] == ["ros2", "topic", "pub", "--once", "/example/cmd_vel"]
    assert argv[5] == "geometry_msgs/msg/Twist"
    assert json.loads(argv[6])["linear"]["x"] == 1.25
    stopped = tools.robot_command(services, tools.CommandParams(
        robot_id="ros-bot", command="publish_stop", confirm=True))
    assert stopped["transmitted"] is True
    assert json.loads(runner.calls[1][6])["linear"]["x"] == 0.0


def test_estop_latch_blocks_arm_and_move(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _add(tools, services, name="sim bot", kind="sim")
    _armed(tools, services, "sim-bot")
    # E-stop needs no confirm and fires even right after arming.
    stopped = tools.robot_estop(services, tools.EstopParams(robot_id="sim-bot"))
    assert stopped["estop_latched"] is True and stopped["armed"] is False
    assert stopped["robot"]["estop_latched"] is True
    arm = tools.robot_arm(services, tools.ArmParams(robot_id="sim-bot", confirm=True))
    assert isinstance(arm, ToolError) and "e-stop" in arm.message
    move = tools.robot_move(services, tools.MoveParams(
        robot_id="sim-bot", direction="forward", speed_mps=1.0, confirm=True))
    assert isinstance(move, ToolError) and "e-stop" in move.message
    clear = tools.robot_estop_clear(services, tools.EstopClearParams(robot_id="sim-bot"))
    assert isinstance(clear, ToolError) and "confirm=true" in clear.message
    assert tools.robot_status(services)["estop_count"] == 1
    cleared = tools.robot_estop_clear(
        services, tools.EstopClearParams(robot_id="sim-bot", confirm=True))
    assert cleared["estop_latched"] is False and cleared["armed"] is False
    _armed(tools, services, "sim-bot")
    moved = tools.robot_move(services, tools.MoveParams(
        robot_id="sim-bot", direction="forward", speed_mps=1.0, duration_s=1.0, confirm=True))
    assert moved["pose"]["x_m"] == 1.0
    # E-stop is allowed even on a disabled, never-armed robot.
    _add(tools, services, name="off bot", kind="sim", enabled=False)
    off = tools.robot_estop(services, tools.EstopParams(robot_id="off-bot"))
    assert off["estop_latched"] is True


def test_arm_blocked_when_disabled_and_geofence_refuses(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _add(tools, services, name="off bot", kind="sim", enabled=False)
    arm = tools.robot_arm(services, tools.ArmParams(robot_id="off-bot", confirm=True))
    assert isinstance(arm, ToolError) and "disabled" in arm.message
    _add(tools, services, name="fenced bot", kind="sim", geofence_radius_m=5.0)
    _armed(tools, services, "fenced-bot")
    far = tools.robot_move(services, tools.MoveParams(
        robot_id="fenced-bot", direction="forward", speed_mps=10.0, duration_s=5.0, confirm=True))
    assert isinstance(far, ToolError) and "geofence" in far.message
    telemetry = tools.robot_telemetry(services, tools.TelemetryParams(robot_id="fenced-bot"))
    assert telemetry["pose"] == {"x_m": 0.0, "y_m": 0.0, "z_m": 0.0, "heading_deg": 0.0}


def test_mavlink_kind_move_points_to_mavlink_tools(tmp_path, monkeypatch):
    tools = submodule("tools")
    runner = _patch_backends(monkeypatch)
    services = _services(tmp_path)
    _add(tools, services, name="drone bot", kind="mavlink")
    _armed(tools, services, "drone-bot")
    move = tools.robot_move(services, tools.MoveParams(
        robot_id="drone-bot", direction="forward", speed_mps=1.0, confirm=True))
    assert isinstance(move, ToolError)
    assert "mavlink_status" in move.message and "mavlink_arm" in move.message
    assert move.details["reason"] == "mavlink_delegated"
    command = tools.robot_command(services, tools.CommandParams(
        robot_id="drone-bot", command="ping", confirm=True))
    assert isinstance(command, ToolError) and "mavlink_" in command.message
    assert runner.calls == []


def test_unknown_command_and_future_kinds_rejected(tmp_path, monkeypatch):
    tools = submodule("tools")
    runner = _patch_backends(monkeypatch)
    services = _services(tmp_path)
    _add(tools, services, name="ros bot", kind="ros2", live=True)
    _armed(tools, services, "ros-bot")
    bad = tools.robot_command(services, tools.CommandParams(
        robot_id="ros-bot", command="launch_missiles", confirm=True))
    assert isinstance(bad, ToolError) and "unknown command" in bad.message
    assert "publish_twist" in bad.message
    _add(tools, services, name="gpio bot", kind="gpio")
    _armed(tools, services, "gpio-bot")
    future = tools.robot_command(services, tools.CommandParams(
        robot_id="gpio-bot", command="ping", confirm=True))
    assert isinstance(future, ToolError) and "registry-only" in future.message
    move = tools.robot_move(services, tools.MoveParams(
        robot_id="gpio-bot", direction="forward", speed_mps=1.0, confirm=True))
    assert isinstance(move, ToolError) and "registry-only" in move.message
    assert runner.calls == []


def test_missing_backend_degradation(tmp_path, monkeypatch):
    tools = submodule("tools")
    runner = _patch_backends(monkeypatch, ros2=None, serial_ok=False)
    services = _services(tmp_path)
    _add(tools, services, name="ros bot", kind="ros2", live=True,
         config_json='{"topic_telemetry": "/example/odom"}')
    _armed(tools, services, "ros-bot")
    status = tools.robot_status(services)  # read path must not raise
    assert status["backends"]["ros2"]["cli_present"] is False
    assert status["backends"]["ros2"]["available"] is False
    assert status["backends"]["serial"]["pyserial_importable"] is False
    telemetry = tools.robot_telemetry(
        services, tools.TelemetryParams(robot_id="ros-bot", echo=True))
    assert not isinstance(telemetry, ToolError)
    assert telemetry["echo"]["ok"] is False and "ros2 CLI" in telemetry["echo"]["error"]
    move = tools.robot_move(services, tools.MoveParams(
        robot_id="ros-bot", direction="forward", speed_mps=1.0, confirm=True))
    assert isinstance(move, ToolError) and "ros2 CLI is not present" in move.message
    assert runner.calls == []


def test_ros2_telemetry_echo_hard_timeout(tmp_path, monkeypatch):
    tools = submodule("tools")
    runner = _patch_backends(monkeypatch, runner=FakeRunner(stdout='{"pose": {}}'))
    services = _services(tmp_path)
    _add(tools, services, name="ros bot", kind="ros2",
         config_json='{"topic_telemetry": "/example/odom"}')
    telemetry = tools.robot_telemetry(
        services, tools.TelemetryParams(robot_id="ros-bot", echo=True))
    assert telemetry["echo"]["ok"] is True and telemetry["echo"]["topic"] == "/example/odom"
    assert runner.calls == [["ros2", "topic", "echo", "--once", "/example/odom"]]
    assert runner.timeouts == [3.0]
    # No topic configured -> honest soft failure, zero calls.
    _add(tools, services, name="bare bot", kind="ros2")
    bare = tools.robot_telemetry(services, tools.TelemetryParams(robot_id="bare-bot", echo=True))
    assert bare["echo"]["ok"] is False and "no telemetry topic" in bare["echo"]["error"]
    assert len(runner.calls) == 1


def test_secret_in_config_rejected_env_ref_allowed(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    bad = tools.robot_add(services, tools.AddParams(
        name="bad bot", kind="serial", config_json='{"password": "hunter2"}'))
    assert isinstance(bad, ToolError) and "secret" in bad.message
    assert bad.details["reason"] == "secret_in_config"
    ok = tools.robot_add(services, tools.AddParams(
        name="env bot", kind="serial",
        config_json='{"device": "/dev/example0", "token_env": "EVA_EXAMPLE_TOKEN"}'))
    assert not isinstance(ok, ToolError), ok
    assert ok["robot"]["config"]["token_env"] == "EVA_EXAMPLE_TOKEN"


def test_cli_end_to_end_sim(tmp_path):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings={})
    host = TestHost(module.plugin, services=services, plugin_id="robotics")
    with host:
        added = host.run_command("robot add", {"name": "cli bot", "kind": "sim", "max_speed": 1.0})
        assert added.status == 0, added.text
        listed = host.run_command("robot list", {"json": True})
        assert listed.status == 0 and "cli-bot" in listed.text
        unconfirmed = host.run_command("robot arm", {"robot_id": "cli-bot"})
        assert unconfirmed.status == 1 and "confirm" in unconfirmed.text
        armed = host.run_command("robot arm", {"robot_id": "cli-bot", "confirm": True})
        assert armed.status == 0, armed.text
        moved = host.run_command("robot move", {
            "robot_id": "cli-bot", "direction": "forward", "speed": 5.0,
            "duration": 2.0, "confirm": True, "json": True})
        assert moved.status == 0, moved.text
        payload = json.loads(moved.text)
        assert payload["clamped"] is True and payload["pose"]["x_m"] == 2.0
        stopped = host.run_command("robot estop", {"robot_id": "cli-bot"})
        assert stopped.status == 0 and "e-stop latched" in stopped.text
        status = host.run_command("robot status", {"json": True})
        assert status.status == 0 and json.loads(status.text)["estop_count"] == 1
        cleared = host.run_command(
            "robot estop-clear", {"robot_id": "cli-bot", "confirm": True})
        assert cleared.status == 0, cleared.text
        removed = host.run_command("robot remove", {"robot_id": "cli-bot"})
        assert removed.status == 0, removed.text
