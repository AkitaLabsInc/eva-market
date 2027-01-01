# Printer response fixtures

These JSON files are hand-written from the documented response shapes of the two APIs the
plugin speaks. They are deterministic (fixed timestamps, values and file sizes), trimmed of
fields the plugin does not read, and contain no data captured from a real printer. No test
contacts the network: `tests/conftest.py`'s `FakeHttp` serves these payloads.

API references:

- OctoPrint REST API: <https://docs.octoprint.org/en/master/api/> — pages
  [`job.html`](https://docs.octoprint.org/en/master/api/job.html),
  [`printer.html`](https://docs.octoprint.org/en/master/api/printer.html),
  [`files.html`](https://docs.octoprint.org/en/master/api/files.html) and
  [`general.html`](https://docs.octoprint.org/en/master/api/general.html) (authorization,
  errors, 204 responses).
- Moonraker Web API: <https://moonraker.readthedocs.io/en/latest/web_api/> — `/printer/info`,
  `/printer/objects/query`, `/server/files/list`, `/printer/print/*`, `/printer/gcode/script`
  and the `{"error": {"code", "message", "traceback"}}` error envelope.

## OctoPrint

| Fixture | Endpoint | Notes |
|---|---|---|
| `octoprint_job_printing.json` | `GET /api/job` | Printing job: `job.file` (`Astronaut.gco`, origin `local`, size 1234), `estimatedPrintTime` 1100, `progress` completion 42.5 % with `printTime` 100 s and `printTimeLeft` 200 s, `state: "Printing"`, `error: null`. Matches the response documented for the job endpoint. |
| `octoprint_printer_printing.json` | `GET /api/printer` | Temperature readings for `tool0` (214.8821 / 220.0), `tool1`, `bed` (50.221 / 70.0) and `chamber` (28.0 / 0.0), plus `sd.ready`. The plugin takes `tool0` as the hotend, so `tool1` proves it picks the first tool. |
| `octoprint_job_operational.json` | `GET /api/job` | Idle printer: `job.file: null`, `progress` fields null, `state: "Operational"`. Used with the 409 fixture below. |
| `octoprint_printer_409.json` | `GET /api/printer` | HTTP 409 body `{"error": "Printer is not operational"}`, the documented answer when the printer's serial connection is closed. Status must still succeed from `/api/job` and note that temperatures are unavailable. |
| `octoprint_files_local.json` | `GET /api/files/local?recursive=true` | Flat recursive listing: `whistle_v2.gcode` (machinecode, 1468987 bytes, date 1378847754), folder `some_folder`, and nested `some_folder/benchy.gcode` (display `3DBenchy`), with `free`/`total` bytes. Includes the documented `permissions`, `typePath`, `hash` and `prints`/`statistics` fields on the first entry. |
| `octoprint_error_invalid_key.json` | Any endpoint (401) | `{"error": "Invalid API key"}`; verifies 401 maps to an auth error naming the printer and `api_key`. |

Upload/command successes in OctoPrint are `204 No Content` with an empty body (documented in
`general.html`); tests return that inline rather than as a fixture.

## Moonraker

| Fixture | Endpoint | Notes |
|---|---|---|
| `moonraker_info_ready.json` | `GET /printer/info` | Ready printer: `state: "ready"`, `state_message: "Printer is ready"`, `klippy_connected: true`, `klippy_state: "ready"`, components, directories, `moonraker_version` and `api_version`. |
| `moonraker_info_shutdown.json` | `GET /printer/info` | Klipper stopped: `klippy_state: "shutdown"` while Moonraker itself is `"ready"`, with `warnings: ["Klipper state: Shutdown"]`. The plugin must map this to `error`, report the warning and not call `/printer/objects/query`. |
| `moonraker_objects_printing.json` | `GET /printer/objects/query?webhooks&print_stats&virtual_sdcard&display_status&extruder&heater_bed` | `webhooks.state: "ready"`; `print_stats` (`3DBenchy.gcode`, `state: "printing"`, `print_duration: 500.0`, `total_duration: 510.0`, `filament_used: 1234.56`); `virtual_sdcard` progress `0.425`; `display_status` progress `0.425`; `extruder` 210.5 / 210.0; `heater_bed` 60.1 / 60.0. |
| `moonraker_objects_paused.json` | Same objects query | `print_stats.state: "paused"`, `print_duration: 600.0`, `virtual_sdcard.progress: 0.5`, temperatures at 205 / 60. Used to normalise to `paused` and 50 %. |
| `moonraker_objects_idle.json` | Same objects query | `print_stats.state: "standby"`, empty filename, zero progress/durations, `virtual_sdcard.file_path: null`, temperatures 25.0 / 0.0 and 23.5 / 0.0. Normalises to `idle` with no active job. |
| `moonraker_files_gcodes.json` | `GET /server/files/list?root=gcodes` | Three entries: `3DBenchy.gcode` (file, 293943 bytes, modified 1627069233.123), directory `calibration`, and `calibration/flow_tower.gcode` (file, 154321 bytes). Includes `permissions`, `print_start_time` and `job_id`. |
| `moonraker_error_not_found.json` | Any endpoint (404) | Documented error envelope `{"error": {"code": 404, "message": "File [missing.gcode] not found", "traceback": "..."}}`; verifies the message is extracted for the user. |
| `moonraker_ok.json` | `POST /printer/print/start`, `/printer/print/pause`, `/printer/print/resume`, `/printer/print/cancel`, `/printer/gcode/script` | `{"result": "ok"}` success body. |

## Not fixture-backed (returned inline by tests)

Small synthetic payloads built inline in test functions: state-normalisation loops
(`{"job": {}, "progress": {}, "state": "Paused"}` etc.), Klipper `disconnected`/`startup` info
responses, and the `204`/`{"result": "ok"}` action responses noted above. They follow the same
documented shapes but exist only to vary one field at a time.
