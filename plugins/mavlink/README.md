# MAVLink Vehicle Control

Vehicle control for PX4, ArduPilot (ArduCopter) and ArduRover-style vehicles through one app,
simulator-first with explicit safety gates. `transport: sim` runs a local simulated vehicle
(SQLite state + command log) so every rule can be tested without hardware; `transport:
pymavlink` connects to a real autopilot when the optional `pymavlink` package is installed.

## Install

```sh
eva plugins install mavlink
eva plugins enable mavlink
```

Requires Eva 1.1+; pure Python standard library for the simulator. Real transport requires the
optional `pymavlink` package (not bundled).

## Tools (toolset `mavlink`)

| Tool | Purpose |
|---|---|
| `mavlink_status` | Transport, connection, state (armed, mode, position, heading, battery, home) and limits |
| `mavlink_arm` | Arm or disarm; **arming requires `confirm=true`** and is blocked below battery failsafe |
| `mavlink_set_mode` | Copter: GUIDED/LOITER/RTL/AUTO/LAND/POSHOLD/ALT_HOLD · Rover: MANUAL/HOLD/AUTO/GUIDED/RTL/STEERING |
| `mavlink_takeoff` | Copter only, armed + `confirm=true`, capped by `max_altitude_m` |
| `mavlink_goto` | Armed + GUIDED; altitude cap and geofence radius enforced; rover `alt_m` must be 0 |
| `mavlink_drive` | Rover only: `direction` (forward/back/left/right), `speed` 0–1 (5 m/s at 1.0), `duration_s` 0.1–60; geofence checked |
| `mavlink_rtl` | RTL mode; returns simulator to home (rover disarms) |
| `mavlink_land` | Copter only, `confirm=true`, lands and disarms |
| `mavlink_commands` | Recent command log with arguments, results and timestamps |

CLI: `eva mavlink status | arm [--disarm] --confirm | mode MODE | takeoff ALT --confirm | goto LAT LON [--alt M] | drive DIR --speed F --duration S | rtl | land --confirm | commands`.

## Settings (`plugins.entries.mavlink.settings`)

| Key | Default | Notes |
|---|---|---|
| `transport` | `sim` | `sim` or `pymavlink` |
| `connection` | `udp:127.0.0.1:14550` | pymavlink connection string (UDP or serial) |
| `vehicle` | `copter` | Simulated vehicle type: `copter` or `rover` |
| `autopilot` | `ardupilot` | `ardupilot` or `px4` |
| `home_lat`, `home_lon` | `0.0`, `0.0` | Simulator home / geofence centre — **set before field use**; when a geofence radius is configured, home (0,0) is still enforced as the centre (fail closed) |
| `max_altitude_m` | `120` | Altitude cap for takeoff/goto |
| `geofence_radius_m` | `500` | Max distance from home for goto/drive; `0` or unset = no cap |
| `battery_failsafe_pct` | `20` | Arm/takeoff refused below this |

## Real Vehicles

`transport: pymavlink` requires `pymavlink`. Implemented real calls: arm/disarm, takeoff, goto
(global position target), RTL, land, and ArduPilot mode changes. Real PX4 mode changes are not
implemented (use the autopilot's own mode id); real hardware behavior has not been field-tested.
Never arm or fly without operator go-ahead, check `mavlink_status` first, and bench-test with
props off before trusting commands. Failed commands should be reported, not retried blindly.

## Tests

Offline simulator tests (flight safety gates, rover drive/turn/geofence, mode errors,
pymavlink-missing error):

```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/mavlink/tests -q
```

## Related

Skills: `mavlink-ops`, `uav-vision-ops`, `robotics-ops`. Apps: `camera-gateway`,
`vision-sidecar`, `sentinel-bridge`.
