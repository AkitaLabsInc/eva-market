"""Offline tests for the OctoPrint dialect, driven by documented response fixtures."""

from __future__ import annotations

import pytest

OCTO_KEY = "octo-key-for-tests"


def _services(sub, make_fakes, make_http, octoprint_printer, fake, **overrides):
    printer = {**octoprint_printer, **overrides}
    return make_fakes(http=fake, printers=[printer]).to_services()


def test_octoprint_status_printing(
    sub, make_fakes, make_http, octoprint_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("GET", "/api/job", 200, fixtures("octoprint_job_printing.json")),
            ("GET", "/api/printer", 200, fixtures("octoprint_printer_printing.json")),
        ]
    )
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    info = svc.status(services)
    assert info == {
        "printer": "mk3",
        "kind": "octoprint",
        "url": "http://octopi.local",
        "state": "printing",
        "raw_state": "Printing",
        "state_detail": None,
        "job": {
            "file": "Astronaut.gco",
            "name": "Astronaut.gco",
            "progress_pct": 42.5,
            "elapsed_seconds": 100,
            "remaining_seconds": 200,
            "estimated_seconds": 1100,
        },
        "temperatures": {
            "hotend": {"actual": 214.8821, "target": 220.0},
            "bed": {"actual": 50.221, "target": 70.0},
            "chamber": {"actual": 28.0, "target": 0.0},
        },
        "notes": [],
    }
    assert [call["url"] for call in fake.calls] == [
        "http://octopi.local/api/job",
        "http://octopi.local/api/printer",
    ]
    assert all(call["headers"]["X-Api-Key"] == OCTO_KEY for call in fake.calls)


def test_octoprint_status_handles_409_not_operational(
    sub, make_fakes, make_http, octoprint_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("GET", "/api/job", 200, fixtures("octoprint_job_operational.json")),
            ("GET", "/api/printer", 409, fixtures("octoprint_printer_409.json")),
        ]
    )
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    info = svc.status(services)
    assert info["state"] == "idle" and info["raw_state"] == "Operational"
    assert info["job"]["file"] is None and info["job"]["progress_pct"] is None
    assert info["temperatures"] == {"hotend": None, "bed": None, "chamber": None}
    assert info["notes"] == ["Printer is not operational"]


@pytest.mark.parametrize(
    ("raw_state", "expected"),
    [
        ("Paused", "paused"),
        ("Cancelling", "cancelling"),
        ("Error", "error"),
        ("Offline", "offline"),
        ("Closed", "offline"),
        ("Starting", "starting"),
        ("Something New", "unknown"),
    ],
)
def test_octoprint_state_normalisation(
    sub, make_fakes, make_http, octoprint_printer, raw_state, expected
):
    svc = sub("printers_service")
    fake = make_http(
        [
            (
                "GET",
                "/api/job",
                200,
                {"job": {}, "progress": {}, "state": raw_state, "error": None},
            ),
            ("GET", "/api/printer", 409, {"error": "Printer is not operational"}),
        ]
    )
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    info = svc.status(services)
    assert info["state"] == expected
    assert info["raw_state"] == raw_state


def test_octoprint_files_local(sub, make_fakes, make_http, octoprint_printer, fixtures):
    svc = sub("printers_service")
    fake = make_http([("GET", "/api/files/local", 200, fixtures("octoprint_files_local.json"))])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    info = svc.files(services)
    assert info["printer"] == "mk3" and info["kind"] == "octoprint"
    assert info["location"] == "local"
    assert info["count"] == 3
    assert info["free"] == 123456789 and info["total"] == 987654321
    assert [row["path"] for row in info["files"]] == [
        "some_folder",
        "some_folder/benchy.gcode",
        "whistle_v2.gcode",
    ]
    whistle = next(row for row in info["files"] if row["name"] == "whistle_v2.gcode")
    assert whistle == {
        "name": "whistle_v2.gcode",
        "path": "whistle_v2.gcode",
        "display": "whistle_v2.gcode",
        "size": 1468987,
        "modified": "2013-09-10T21:15:54Z",
        "type": "machinecode",
        "origin": "local",
    }
    folder = next(row for row in info["files"] if row["name"] == "some_folder")
    assert folder["type"] == "folder" and folder["size"] is None
    assert folder["display"] == "Some Folder" and folder["modified"] == "2013-09-10T21:15:54Z"
    benchy = next(row for row in info["files"] if row["name"] == "benchy.gcode")
    assert benchy["display"] == "3DBenchy" and benchy["origin"] == "local"
    assert fake.calls[0]["url"] == "http://octopi.local/api/files/local?recursive=true"


def test_octoprint_files_location_and_validation(
    sub, make_fakes, make_http, octoprint_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http([("GET", "/api/files/sdcard", 200, fixtures("octoprint_files_local.json"))])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    info = svc.files(services, location="sdcard")
    assert info["location"] == "sdcard"
    assert fake.calls[0]["url"] == "http://octopi.local/api/files/sdcard?recursive=true"
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.files(services, location="../local")
    assert excinfo.value.reason == "invalid_arguments"


def test_octoprint_start_selects_and_prints(sub, make_fakes, make_http, octoprint_printer):
    svc = sub("printers_service")
    fake = make_http([("POST", "/api/files/local/Astronaut.gco", 204, None)])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    row = svc.start_print(services, "Astronaut.gco")
    assert row == {
        "ok": True,
        "printer": "mk3",
        "kind": "octoprint",
        "action": "start",
        "file": "Astronaut.gco",
        "location": "local",
    }
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "http://octopi.local/api/files/local/Astronaut.gco"
    assert call["json"] == {"command": "select", "print": True}


def test_octoprint_start_encodes_nested_path_and_location(
    sub, make_fakes, make_http, octoprint_printer
):
    svc = sub("printers_service")
    fake = make_http([("POST", "/api/files/sdcard/parts/my%20bracket.gcode", 204, None)])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    row = svc.start_print(services, "parts/my bracket.gcode", location="sdcard")
    assert row["file"] == "parts/my bracket.gcode" and row["location"] == "sdcard"
    assert (
        fake.calls[0]["url"]
        == "http://octopi.local/api/files/sdcard/parts/my%20bracket.gcode"
    )


@pytest.mark.parametrize(
    "bad_path",
    ["", "   ", "../secret.gcode", "/abs.gcode", "a//b.gcode", "a/./b.gcode", "a\\b.gcode", "x\ny"],
)
def test_octoprint_start_rejects_bad_paths(
    sub, make_fakes, make_http, octoprint_printer, bad_path
):
    svc = sub("printers_service")
    fake = make_http([])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.start_print(services, bad_path)
    assert excinfo.value.reason == "invalid_arguments"
    assert fake.calls == []


def test_octoprint_pause_resume_cancel(sub, make_fakes, make_http, octoprint_printer):
    svc = sub("printers_service")
    fake = make_http([("POST", "/api/job", 204, None)])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    for action in ("pause", "resume", "cancel"):
        row = svc.job_action(services, action)
        assert row == {"ok": True, "printer": "mk3", "kind": "octoprint", "action": action}
    assert [call["json"] for call in fake.calls] == [
        {"command": "pause", "action": "pause"},
        {"command": "pause", "action": "resume"},
        {"command": "cancel"},
    ]
    assert all(call["url"] == "http://octopi.local/api/job" for call in fake.calls)


def test_octoprint_preheat_both(sub, make_fakes, make_http, octoprint_printer):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("POST", "/api/printer/tool", 204, None),
            ("POST", "/api/printer/bed", 204, None),
        ]
    )
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    row = svc.preheat(services, hotend=215, bed=60)
    assert row == {
        "ok": True,
        "printer": "mk3",
        "kind": "octoprint",
        "action": "preheat",
        "targets": {"hotend": 215, "bed": 60},
    }
    assert [(call["url"], call["json"]) for call in fake.calls] == [
        (
            "http://octopi.local/api/printer/tool",
            {"command": "target", "targets": {"tool0": 215}},
        ),
        ("http://octopi.local/api/printer/bed", {"command": "target", "target": 60}),
    ]


def test_octoprint_preheat_single_heater(sub, make_fakes, make_http, octoprint_printer):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("POST", "/api/printer/tool", 204, None),
            ("POST", "/api/printer/bed", 204, None),
        ]
    )
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    hot_only = svc.preheat(services, hotend=200)
    assert hot_only["targets"] == {"hotend": 200}
    bed_only = svc.preheat(services, bed=0)
    assert bed_only["targets"] == {"bed": 0}
    assert [call["url"] for call in fake.calls] == [
        "http://octopi.local/api/printer/tool",
        "http://octopi.local/api/printer/bed",
    ]
    assert fake.calls[1]["json"] == {"command": "target", "target": 0}


@pytest.mark.parametrize(
    ("kwargs", "needle"),
    [
        ({}, "hotend temperature, a bed temperature"),
        ({"hotend": 400}, "between 0 and 350"),
        ({"bed": -1}, "between 0 and 150"),
        ({"hotend": True}, "integer temperature"),
    ],
)
def test_octoprint_preheat_validation(
    sub, make_fakes, make_http, octoprint_printer, kwargs, needle
):
    svc = sub("printers_service")
    fake = make_http([])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.preheat(services, **kwargs)
    assert excinfo.value.reason == "invalid_arguments"
    assert needle in str(excinfo.value)
    assert fake.calls == []


def test_octoprint_gcode(sub, make_fakes, make_http, octoprint_printer):
    svc = sub("printers_service")
    fake = make_http([("POST", "/api/printer/command", 204, None)])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    row = svc.send_gcode(services, "G28\n\nM114  ; position\n")
    assert row == {
        "ok": True,
        "printer": "mk3",
        "kind": "octoprint",
        "action": "gcode",
        "lines": ["G28", "M114  ; position"],
    }
    assert fake.calls[0]["url"] == "http://octopi.local/api/printer/command"
    assert fake.calls[0]["json"] == {"commands": ["G28", "M114  ; position"]}


@pytest.mark.parametrize(
    ("gcode", "needle"),
    [
        ("   \n\n", "gcode is empty"),
        ("\n".join(f"G1 X{i}" for i in range(101)), "101 lines"),
        ("G28 " + "X" * 9000, "characters"),
    ],
)
def test_octoprint_gcode_limits(
    sub, make_fakes, make_http, octoprint_printer, gcode, needle
):
    svc = sub("printers_service")
    fake = make_http([])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.send_gcode(services, gcode)
    assert excinfo.value.reason == "invalid_arguments"
    assert needle in str(excinfo.value)
    assert fake.calls == []


def test_octoprint_job_action_error_detail(
    sub, make_fakes, make_http, octoprint_printer
):
    svc = sub("printers_service")
    fake = make_http(
        [("POST", "/api/job", 409, {"error": "Printer is not operational"})]
    )
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.pause(services)
    message = str(excinfo.value)
    assert excinfo.value.reason == "http"
    assert "Printer 'mk3' (http://octopi.local) returned HTTP 409: Printer is not operational" in message


def test_octoprint_octoeverywhere_shared_url_as_base(
    sub, make_fakes, make_http, octoprint_printer, fixtures
):
    svc = sub("printers_service")
    fake = make_http(
        [
            ("GET", "/api/job", 200, fixtures("octoprint_job_printing.json")),
            ("GET", "/api/printer", 200, fixtures("octoprint_printer_printing.json")),
        ]
    )
    services = _services(
        sub,
        make_fakes,
        make_http,
        octoprint_printer,
        fake,
        url="https://abc123.octoeverywhere.com/",
    )
    info = svc.status(services)
    assert info["url"] == "https://abc123.octoeverywhere.com"
    assert [call["url"] for call in fake.calls] == [
        "https://abc123.octoeverywhere.com/api/job",
        "https://abc123.octoeverywhere.com/api/printer",
    ]
    assert all(call["headers"]["X-Api-Key"] == OCTO_KEY for call in fake.calls)


def test_octoprint_unexpected_files_payload(
    sub, make_fakes, make_http, octoprint_printer
):
    svc = sub("printers_service")
    fake = make_http([("GET", "/api/files/local", 200, {"unexpected": True})])
    services = _services(sub, make_fakes, make_http, octoprint_printer, fake)
    with pytest.raises(svc.PrinterError) as excinfo:
        svc.files(services)
    assert excinfo.value.reason == "http"
    assert "unexpected file list" in str(excinfo.value)
