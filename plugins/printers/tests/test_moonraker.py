"""Offline tests for the Moonraker/Klipper dialect, driven by documented response fixtures."""

from __future__ import annotations

import urllib.parse

import pytest

MOON_KEY = "moon-key-for-tests"


def _services(make_fakes, moonraker_printer, fake, **overrides):
    printer = {**moonraker_printer, **overrides}
    return make_fakes(http=fake, printers=[printer]).to_services()


def test_moonraker_status_printing(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("GET", "/printer/info", 200, fixtures("moonraker_info_ready.json")),
            (
                "GET",
                "/printer/objects/query",
                200,
                fixtures("moonraker_objects_printing.json"),
            ),
        ]
    )
    services = _services(make_fakes, moonraker_printer, fake)
    info = svc.status(services)
    assert info == {
        "printer": "voron",
        "kind": "moonraker",
        "url": "http://voron.local:7125",
        "state": "printing",
        "raw_state": "printing",
        "state_detail": None,
        "job": {
            "file": "3DBenchy.gcode",
            "name": "3DBenchy.gcode",
            "progress_pct": 42.5,
            "elapsed_seconds": 500.0,
            "remaining_seconds": None,
            "estimated_seconds": None,
        },
        "temperatures": {
            "hotend": {"actual": 210.5, "target": 210.0},
            "bed": {"actual": 60.1, "target": 60.0},
            "chamber": None,
        },
        "notes": [],
    }
    assert fake.calls[0]["url"] == "http://voron.local:7125/printer/info"
    query = "webhooks&print_stats&virtual_sdcard&display_status&extruder&heater_bed"
    assert fake.calls[1]["url"] == f"http://voron.local:7125/printer/objects/query?{query}"
    assert all(call["headers"]["X-Api-Key"] == MOON_KEY for call in fake.calls)


def test_moonraker_status_paused(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("GET", "/printer/info", 200, fixtures("moonraker_info_ready.json")),
            ("GET", "/printer/objects/query", 200, fixtures("moonraker_objects_paused.json")),
        ]
    )
    info = svc.status(_services(make_fakes, moonraker_printer, fake))
    assert info["state"] == "paused" and info["raw_state"] == "paused"
    assert info["job"]["progress_pct"] == 50.0
    assert info["job"]["elapsed_seconds"] == 600.0
    assert info["temperatures"]["hotend"] == {"actual": 205.0, "target": 205.0}


def test_moonraker_status_idle(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("GET", "/printer/info", 200, fixtures("moonraker_info_ready.json")),
            ("GET", "/printer/objects/query", 200, fixtures("moonraker_objects_idle.json")),
        ]
    )
    info = svc.status(_services(make_fakes, moonraker_printer, fake))
    assert info["state"] == "idle" and info["raw_state"] == "standby"
    assert info["job"]["file"] is None and info["job"]["name"] is None
    assert info["job"]["progress_pct"] == 0.0 and info["job"]["elapsed_seconds"] == 0.0
    assert info["temperatures"]["hotend"] == {"actual": 25.0, "target": 0.0}
    assert info["temperatures"]["bed"] == {"actual": 23.5, "target": 0.0}


def test_moonraker_status_shutdown_skips_objects_query(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http([("GET", "/printer/info", 200, fixtures("moonraker_info_shutdown.json"))])
    info = svc.status(_services(make_fakes, moonraker_printer, fake))
    assert info["state"] == "error"
    assert info["raw_state"] == "shutdown"
    assert info["state_detail"] == "Klipper state: Shutdown"
    assert info["job"]["file"] is None and info["job"]["progress_pct"] is None
    assert info["temperatures"] == {"hotend": None, "bed": None, "chamber": None}
    assert len(fake.calls) == 1  # no /printer/objects/query while Klipper is down


@pytest.mark.parametrize(
    ("info_payload", "expected_state", "detail_part"),
    [
        (
            {"result": {"state": "ready", "klippy_connected": False, "klippy_state": "disconnected"}},
            "offline",
            "Klipper state: disconnected",
        ),
        (
            {"result": {"state": "ready", "klippy_connected": True, "klippy_state": "startup"}},
            "starting",
            "Klipper state: startup",
        ),
        (
            {
                "result": {
                    "state": "ready",
                    "klippy_connected": True,
                    "klippy_state": "shutdown",
                    "state_message": "MCU 'mcu' shutdown: Heater extruder not heating",
                }
            },
            "error",
            "Heater extruder not heating",
        ),
    ],
)
def test_moonraker_klippy_state_variants(
    sub, make_fakes, make_http, moonraker_printer, info_payload, expected_state, detail_part
):
    svc = sub("printers_service")
    fake = make_http([("GET", "/printer/info", 200, info_payload)])
    info = svc.status(_services(make_fakes, moonraker_printer, fake))
    assert info["state"] == expected_state
    assert detail_part in (info["state_detail"] or "")
    assert len(fake.calls) == 1


def test_moonraker_files(sub, make_fakes, make_http, moonraker_printer, fixtures):
    svc = sub("printers_service")
    fake = make_http(
        [("GET", "/server/files/list", 200, fixtures("moonraker_files_gcodes.json"))]
    )
    info = svc.files(_services(make_fakes, moonraker_printer, fake))
    assert info["printer"] == "voron" and info["kind"] == "moonraker"
    assert info["root"] == "gcodes" and info["count"] == 3
    assert [row["path"] for row in info["files"]] == [
        "3DBenchy.gcode",
        "calibration",
        "calibration/flow_tower.gcode",
    ]
    benchy = info["files"][0]
    assert benchy == {
        "name": "3DBenchy.gcode",
        "path": "3DBenchy.gcode",
        "size": 293943,
        "modified": "2021-07-23T19:40:33Z",
        "type": "file",
    }
    calibration = info["files"][1]
    assert calibration["type"] == "directory" and calibration["size"] == 0
    nested = info["files"][2]
    assert nested["name"] == "flow_tower.gcode"
    assert nested["modified"] == "2021-07-23T19:41:40Z"
    assert fake.calls[0]["url"] == "http://voron.local:7125/server/files/list?root=gcodes"


def test_moonraker_start(sub, make_fakes, make_http, moonraker_printer, fixtures):
    svc = sub("printers_service")
    fake = make_http([("POST", "/printer/print/start", 200, fixtures("moonraker_ok.json"))])
    row = svc.start_print(_services(make_fakes, moonraker_printer, fake), "3DBenchy.gcode")
    assert row == {
        "ok": True,
        "printer": "voron",
        "kind": "moonraker",
        "action": "start",
        "file": "3DBenchy.gcode",
        "root": "gcodes",
    }
    call = fake.calls[0]
    assert call["method"] == "POST" and call["json"] is None
    parsed = urllib.parse.urlsplit(call["url"])
    assert parsed.path == "/printer/print/start"
    assert urllib.parse.parse_qs(parsed.query) == {"filename": ["3DBenchy.gcode"]}


def test_moonraker_start_encodes_nested_filename(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http([("POST", "/printer/print/start", 200, fixtures("moonraker_ok.json"))])
    row = svc.start_print(
        _services(make_fakes, moonraker_printer, fake), "calibration/flow tower.gcode"
    )
    assert row["file"] == "calibration/flow tower.gcode"
    parsed = urllib.parse.urlsplit(fake.calls[0]["url"])
    assert urllib.parse.parse_qs(parsed.query) == {"filename": ["calibration/flow tower.gcode"]}


def test_moonraker_start_error_from_error_object(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [("POST", "/printer/print/start", 404, fixtures("moonraker_error_not_found.json"))]
    )
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.start_print(_services(make_fakes, moonraker_printer, fake), "missing.gcode")
    message = str(excinfo.value)
    assert excinfo.value.reason == "http"
    assert "Printer 'voron' (http://voron.local:7125) returned HTTP 404" in message
    assert "File [missing.gcode] not found" in message


def test_moonraker_pause_resume_cancel(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("POST", "/printer/print/pause", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/print/resume", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/print/cancel", 200, fixtures("moonraker_ok.json")),
        ]
    )
    services = _services(make_fakes, moonraker_printer, fake)
    for action in ("pause", "resume", "cancel"):
        row = svc.job_action(services, action)
        assert row == {"ok": True, "printer": "voron", "kind": "moonraker", "action": action}
    assert [call["url"] for call in fake.calls] == [
        "http://voron.local:7125/printer/print/pause",
        "http://voron.local:7125/printer/print/resume",
        "http://voron.local:7125/printer/print/cancel",
    ]
    assert all(call["json"] is None for call in fake.calls)


def test_moonraker_preheat_both(sub, make_fakes, make_http, moonraker_printer, fixtures):
    svc = sub("printers_service")
    fake = make_http(
        [("POST", "/printer/gcode/script", 200, fixtures("moonraker_ok.json"))]
    )
    services = _services(make_fakes, moonraker_printer, fake)
    row = svc.preheat(services, hotend=215, bed=60)
    assert row == {
        "ok": True,
        "printer": "voron",
        "kind": "moonraker",
        "action": "preheat",
        "targets": {"hotend": 215, "bed": 60},
    }
    assert fake.calls[0]["url"] == "http://voron.local:7125/printer/gcode/script"
    assert fake.calls[0]["json"] == {"script": "M104 S215\nM140 S60"}


def test_moonraker_preheat_single_heater(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [("POST", "/printer/gcode/script", 200, fixtures("moonraker_ok.json"))]
    )
    services = _services(make_fakes, moonraker_printer, fake)
    assert svc.preheat(services, hotend=200)["targets"] == {"hotend": 200}
    assert svc.preheat(services, bed=0)["targets"] == {"bed": 0}
    assert [call["json"] for call in fake.calls] == [
        {"script": "M104 S200"},
        {"script": "M140 S0"},
    ]


def test_moonraker_gcode(sub, make_fakes, make_http, moonraker_printer, fixtures):
    svc = sub("printers_service")
    fake = make_http(
        [("POST", "/printer/gcode/script", 200, fixtures("moonraker_ok.json"))]
    )
    row = svc.send_gcode(
        _services(make_fakes, moonraker_printer, fake), "G28\n\nM114\n"
    )
    assert row == {
        "ok": True,
        "printer": "voron",
        "kind": "moonraker",
        "action": "gcode",
        "lines": ["G28", "M114"],
    }
    assert fake.calls[0]["json"] == {"script": "G28\nM114"}


def test_moonraker_unauthenticated_printer_omits_header(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("GET", "/printer/info", 200, fixtures("moonraker_info_ready.json")),
            ("GET", "/printer/objects/query", 200, fixtures("moonraker_objects_idle.json")),
        ]
    )
    services = _services(make_fakes, moonraker_printer, fake, api_key="")
    assert svc.status(services)["state"] == "idle"
    assert all("X-Api-Key" not in call["headers"] for call in fake.calls)


def test_moonraker_invalid_state_is_unknown(
    sub, make_fakes, make_http, moonraker_printer, fixtures
):
    svc = sub("printers_service")
    objects = fixtures("moonraker_objects_idle.json")
    objects["result"]["status"]["print_stats"]["state"] = "homing"
    fake = make_http(
        [
            ("GET", "/printer/info", 200, fixtures("moonraker_info_ready.json")),
            ("GET", "/printer/objects/query", 200, objects),
        ]
    )
    info = svc.status(_services(make_fakes, moonraker_printer, fake))
    assert info["state"] == "unknown" and info["raw_state"] == "homing"
