# robotics

Eva Market plugin `robotics` — a general robot registry with safety-gated
control. Register robots of many kinds (`sim`, `ros2`, `serial`, `ble`, `gpio`,
`mavlink`, `other`), arm/disarm them under operator confirmation, move them
under capability caps, latch an e-stop instantly, and read back pose/telemetry
and recorded command outcomes. Simulator-first: the `sim` backend is fully
testable offline with no hardware.

## Architecture and backends

State lives in one SQLite database, `robots.db`, under the plugin data dir.
Each robot row carries: `id`, `name`, `kind`, generic connection `config` JSON
(host/port/serial device/topic namespace — references only, never secrets),
capability `caps` (`max_speed_mps`, `max_altitude_m`, `geofence_radius_m`, each
nullable), `enabled`, `live` (default false), `armed`, `estop_latched`,
`pose`/`telemetry` JSON and timestamps. A second `events` table records every
command outcome (including dry runs) for telemetry.

| Backend | v1 status | How it works |
| --- | --- | --- |
| `sim` | **Implemented** (default) | Deterministic local pose advance in SQLite. Heading 0° = +x; forward/back/left/right strafe along/against the heading axes. Geofence cap checked against config `home_x_m`/`home_y_m`. |
| `ros2` | Implemented, gated | Publishes a one-shot `geometry_msgs/msg/Twist` with `ros2 topic pub --once <topic>` (argv-list, topic from config `topic_cmd`/`cmd_topic`/`topic`, default `/cmd_vel`). Transmits only when `live=true` **and** confirmed; otherwise a recorded dry run with zero subprocess calls. One-shot telemetry echo (`robot_telemetry` with `echo=true`) when config names `topic_telemetry`/`telemetry_topic`/`topic`, hard 3 s timeout. |
| `serial` | Implemented, gated | JSON-lines over pyserial (`move_json` → `{"cmd":"move",…}`, `stop`, `ping`) to config `device`/`port` at config `baudrate` (default 115200). Requires pyserial importable; same live+confirm gate. |
| `mavlink` | **Delegated** | Never driven here. Motion/command calls return an honest error pointing at the separate `mavlink` plugin (`mavlink_status`, `mavlink_arm`, `mavlink_takeoff`, `mavlink_goto`, `mavlink_drive`, … / `eva mavlink`). Registering a mavlink robot in this registry is fine as an inventory record. |
| `ble`, `gpio`, `other` | Future | Registry only in v1. Motion/command calls return an honest not-implemented error. |

Per-kind `robot_command` allowlist (anything else is rejected):

- `sim`: `ping`, `stop`, `move` (needs `direction`/`speed_mps`/`duration_s`)
- `ros2`: `publish_twist` (needs `direction`; one-shot), `publish_stop` (zero Twist)
- `serial`: `ping`, `stop`, `move_json` (needs `direction`)

## Safety model

- **Confirm every motion.** `robot_arm`, `robot_move`, `robot_command` and
  `robot_estop_clear` require `confirm=true` (`--confirm` on the CLI). A missing
  confirmation is refused before any backend is touched.
- **Motion gates.** Move/command require the robot to exist, be `enabled`, be
  `armed`, and have no latched e-stop. `robot_arm` is blocked by a latched
  e-stop or a disabled robot. Disabling a robot via `robot_configure` disarms it.
- **Caps clamping.** Requested speed is clamped to `caps.max_speed_mps` when a
  cap is set (`clamped: true` in the result, with the requested/effective values
  reported). Duration is capped at 60 s (`duration_capped: true`). The sim
  backend refuses a move that would leave the `geofence_radius_m` cap around
  home. `max_altitude_m` is stored for future altitude motion; v1 motion is planar.
  Never edit caps to bypass a safety refusal without explicit operator instruction.
- **E-stop first, always.** `robot_estop` needs no confirmation and is allowed
  immediately in every state: it latches the e-stop and disarms. Clearing the
  latch (`robot_estop_clear`) requires confirmation and leaves the robot
  disarmed — re-arm explicitly afterwards.
- **Live flag + dry-run default.** Real backends (`ros2`, `serial`) transmit
  only when the robot's `live=true` **and** the call is confirmed. Otherwise the
  intent is recorded as a `dry_run` outcome with zero subprocess/device calls.
  New robots default to `live=false`. The `sim` backend never touches hardware.
- **Honest degradation.** Missing backends never raise raw errors on read paths:
  `robot_status` reports ros2 CLI presence and pyserial importability, telemetry
  echo soft-fails with an `echo.error` note, and live motion against a missing
  backend returns a `backend_missing` ToolError with zero calls made.
- **Arming transmits nothing in v1.** Arm/disarm only record local gate state;
  no backend call is made for any kind.

## NetBSD reality

There is no ROS 2 and no robot hardware on this VM, so the sim path is the
testable one and is what the test suite exercises end to end (fake runners stand
in for ros2/serial — no real subprocesses, devices or network in tests). On a
host with ROS 2 sourced, a `live=true` ros2 robot publishes for real. Serial
robots need pyserial (optional lazy import; install it plus device passthrough
on hosts that drive real hardware). `ble`/`gpio` are future backends.

## Disclosure

- **Subprocesses:** the `ros2` CLI only (argv-list, never a shell), and only on
  live+confirmed calls, plus the hard-timeout one-shot topic echo when telemetry
  `echo=true` is requested for a ros2 robot with a configured topic.
- **Optional imports:** `pyserial`, lazily, only for serial robots.
- **Files written:** the local SQLite `robots.db` in the plugin data dir (plus
  SQLite journal files transiently). Robot `config` must never hold secrets —
  secret-looking keys are rejected; store env-var *references* only (keys ending
  `_env`, e.g. `{"token_env": "EVA_EXAMPLE_TOKEN"}`).
- **Network:** none by default. No network except configured robot endpoints on
  instructed (live + confirmed) calls — endpoints are just config strings handed
  to the local ros2 CLI / serial device, never fetched by this plugin itself.
- **MAVLink:** this plugin never speaks MAVLink; mavlink-kind robots are refused
  with a pointer to the `mavlink` plugin's tools.

## Tools (toolset `robotics`)

| Tool | Arguments | Returns |
| --- | --- | --- |
| `robot_list` | — | `{count, robots}` |
| `robot_status` | — | registry counts (`robots`, `by_kind`, `enabled`, `live`, `armed`, `estop_latched`/`estop_count`, `events`), per-backend availability, db path |
| `robot_add` | `name`, `kind`, `robot_id?`, `config_json?`, `max_speed_mps?`, `max_altitude_m?`, `geofence_radius_m?`, `enabled`, `live` | `{ok, robot}` |
| `robot_remove` | `robot_id` | `{ok, removed}` |
| `robot_configure` | `robot_id` + patches (`name`, `enabled`, `live`, caps, `clear_*`, `config_json` merge) | `{ok, robot}` |
| `robot_arm` | `robot_id`, `confirm` (required) | `{ok, armed, robot}` |
| `robot_disarm` | `robot_id` | `{ok, armed: false, robot}` |
| `robot_move` | `robot_id`, `direction`, `speed_mps`, `duration_s`, `confirm` (required) | clamped speed/duration, `distance_m`, `dry_run`/`transmitted`, pose (sim), robot |
| `robot_command` | `robot_id`, `command`, `confirm` (required), `direction?`, `speed_mps?`, `duration_s?` | allowlisted command outcome, `dry_run`/`transmitted`, robot |
| `robot_estop` | `robot_id` (no confirm, ever) | `{ok, estop_latched: true, armed: false, robot}` |
| `robot_estop_clear` | `robot_id`, `confirm` (required) | `{ok, estop_latched: false, armed: false, robot}` |
| `robot_telemetry` | `robot_id`, `echo?` | pose/telemetry, `last_commands`, backend availability, optional echo result |

Failures are returned as `ToolError` with a scalar `reason` detail
(`confirm_required`, `estop_latched`, `robot_disabled`, `not_armed`,
`not_found`, `mavlink_delegated`, `backend_missing`, `geofence`, …) — handlers
never raise for expected failures.

## CLI

```bash
eva robot add "example bot" --kind sim --max-speed 2 --geofence 50
eva robot list
eva robot status
eva robot configure example-bot --live
eva robot arm example-bot --confirm
eva robot move example-bot forward --speed 5 --duration 2 --confirm   # clamped to 2 m/s
eva robot command example-bot ping --confirm
eva robot estop example-bot                 # immediate, no --confirm needed
eva robot estop-clear example-bot --confirm
eva robot telemetry example-bot --json
eva robot disarm example-bot
eva robot remove example-bot
```

Every subcommand accepts `--json`; motion/arming subcommands accept `--confirm`.

## Tests

Offline only (fake ros2/serial runners, no hardware, no real `ros2`):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python /srv/eva-home/installs/c4b83665aad36203/environments/287b8834ab3840bbada057fcf608c3c9/venv/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/robotics/tests -q
```

(If that venv vanished, pick another populated
`/srv/eva-home/installs/*/environments/*/venv/bin/python3.14` — one whose
site-packages holds pydantic.)
