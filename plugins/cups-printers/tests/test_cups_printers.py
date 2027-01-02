"""cups-printers: fixture parsers, fake-runner service ops, tools and CLI (offline).

No real CUPS, printer or spooler is touched: every command goes through
FakeCupsRunner patched onto the cups_core module object the plugin uses.
"""
from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from cups_printers_test_support import (
    ROOT, FakeCupsRunner, fixture_text, load_package, submodule,
)

PLUGIN_ID = "cups-printers"
TOOL_NAMES = [
    "cups_cancel", "cups_disable", "cups_enable", "cups_info", "cups_jobs",
    "cups_list", "cups_print", "cups_set_default", "cups_status",
]
# The existing 3D-printer plugin's tool names — cups_* must never collide.
PRINTER_TOOL_NAMES = {
    "printer_cancel", "printer_files", "printer_gcode", "printer_pause",
    "printer_preheat", "printer_resume", "printer_start", "printer_status",
    "printers_list",
}


@pytest.fixture()
def core():
    return submodule("cups_core")


@pytest.fixture()
def fake(core, monkeypatch):
    runner = FakeCupsRunner()
    monkeypatch.setattr(core, "run", runner)
    monkeypatch.setattr(core, "_find_binary",
                        lambda name: f"/fake/bin/{name}")
    return runner


def _services(tmp_path):
    return FakeServices(profile_home=tmp_path).to_services()


def _print_file(tmp_path, name="report.pdf"):
    path = tmp_path / name
    path.write_bytes(b"%PDF-1.4 fake\n")
    return path


# -- manifest / declarations -------------------------------------------------


def test_manifest_and_tool_declarations():
    module = load_package()
    tools = {tool.name: tool for tool in module.plugin.tools}
    assert sorted(tools) == TOOL_NAMES
    assert all(tool.toolset == "cups" for tool in tools.values())
    assert not (set(tools) & PRINTER_TOOL_NAMES)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in TOOL_NAMES:
        assert f"  - {name}" in text
    assert "name: cups-printers" in text and "manifest_version: 2" in text


# -- pure parsers ------------------------------------------------------------


def test_parse_lpstat_p_fixture(core):
    rows = core.parse_lpstat_p(fixture_text("lpstat_p.txt"))
    assert [r["name"] for r in rows] == ["office-printer", "label-printer", "old-printer"]
    assert rows[0]["enabled"] is True and rows[0]["state"] == "idle"
    assert rows[0]["since"] == "Sat Jan  2 03:00:00 2027"
    assert rows[1]["state"] == "printing" and rows[1]["current_job"] == "label-printer-42"
    assert rows[2]["enabled"] is False and rows[2]["state"] == "disabled"
    assert rows[2]["paused"] is True
    assert core.parse_lpstat_p("") == []
    assert core.parse_lpstat_p("no printers\n") == []


def test_parse_lpstat_d_and_r(core):
    assert core.parse_lpstat_d(fixture_text("lpstat_d.txt")) == "office-printer"
    assert core.parse_lpstat_d("no system default destination\n") is None
    assert core.parse_lpstat_d("") is None
    running = core.parse_lpstat_r(fixture_text("lpstat_r.txt"))
    assert running["scheduler_running"] is True and running["server_version"] is None
    stopped = core.parse_lpstat_r("scheduler is not running\n")
    assert stopped["scheduler_running"] is False
    versioned = core.parse_lpstat_r("scheduler is running, CUPS v2.4.2\n")
    assert versioned["scheduler_running"] is True and versioned["server_version"] == "2.4.2"


def test_parse_lpstat_l(core):
    parsed = core.parse_lpstat_l(fixture_text("lpstat_l_p.txt"))
    assert parsed["printer"]["name"] == "office-printer"
    assert parsed["details"]["description"] == "Office Printer"
    assert parsed["details"]["location"] == "Shelf 2"
    assert parsed["details"]["connection"] == "direct"


def test_parse_lpoptions_defaults(core):
    options = core.parse_lpoptions(fixture_text("lpoptions_p.txt"))
    assert options["media"] == "iso_a4_210x297mm"
    assert options["sides"] == "one-sided"
    assert options["printer-make-and-model"] == "Example IPP Office Printer"
    assert options["printer-info"] == "Office Printer"
    assert options["device-uri"] == "ipp://printer.local/ipp/print"
    assert options["copies"] == "1"


def test_parse_lpoptions_list_choices(core):
    choices = core.parse_lpoptions_list(fixture_text("lpoptions_l.txt"))
    assert choices["media"] == {
        "default": "iso_a4_210x297mm",
        "choices": ["iso_a4_210x297mm", "iso_letter_8.5x11in", "na_letter_8.5x11in"],
    }
    assert choices["sides"]["default"] == "one-sided"
    assert choices["copies"]["choices"] == ["1", "2", "3"]


def test_parse_lpstat_o_and_lpq(core):
    rows = core.parse_lpstat_o(fixture_text("lpstat_o.txt"))
    assert rows[0] == {
        "job_id": "office-printer-12", "job_number": "12", "printer": "office-printer",
        "owner": "alice", "size_bytes": 102400, "submitted": "Sat Jan  2 03:00:00 2027",
        "status": None, "file": None, "rank": None,
        "raw": "office-printer-12    alice    102400   Sat Jan  2 03:00:00 2027",
    }
    assert rows[1]["printer"] == "label-printer" and rows[1]["owner"] == "bob"
    assert core.parse_lpstat_o("") == []

    lpq_rows = core.parse_lpq(fixture_text("lpq.txt"))
    assert lpq_rows[0]["rank"] == "active" and lpq_rows[0]["file"] == "report.pdf"
    assert lpq_rows[0]["size_bytes"] == 102400 and lpq_rows[0]["job_id"] == "12"
    assert lpq_rows[1]["file"] == "shipping label.png"
    assert lpq_rows[1]["printer"] == "label-printer"
    assert core.parse_lpq("no entries\n") == []


# -- read operations through the fake runner ---------------------------------


def test_status_reachable(core, fake, tmp_path):
    result = core.status(_services(tmp_path))
    assert result["server_reachable"] is True
    assert result["scheduler_running"] is True
    assert result["cups_client_present"] is True
    assert result["default_printer"] == "office-printer"
    assert result["printer_count"] == 3
    assert result["binaries"]["lpstat"] is True


def test_status_when_cups_client_missing(core, tmp_path, monkeypatch):
    runner = FakeCupsRunner(missing={"lpstat", "lp", "cancel", "cupsenable",
                                     "cupsdisable", "lpq", "lpoptions"})
    monkeypatch.setattr(core, "run", runner)
    monkeypatch.setattr(core, "_find_binary", lambda name: None)
    result = core.status(_services(tmp_path))
    assert result["cups_client_present"] is False
    assert result["server_reachable"] is False
    assert "cups-base" in result["detail"]
    with pytest.raises(core.CupsError) as excinfo:
        core.list_printers(_services(tmp_path))
    assert excinfo.value.reason == "cups_unavailable"


def test_list_marks_default(core, fake, tmp_path):
    result = core.list_printers(_services(tmp_path))
    assert result["count"] == 3 and result["default_printer"] == "office-printer"
    by_name = {p["name"]: p for p in result["printers"]}
    assert by_name["office-printer"]["is_default"] is True
    assert by_name["old-printer"]["is_default"] is False
    assert by_name["old-printer"]["enabled"] is False


def test_info_parses_model_and_defaults(core, fake, tmp_path):
    result = core.info(_services(tmp_path), "office-printer")
    assert result["model"] == "Example IPP Office Printer"
    assert result["paper_default"] == "iso_a4_210x297mm"
    assert result["sides_default"] == "one-sided"
    assert result["options_choices"]["sides"]["default"] == "one-sided"
    assert result["lpstat_long"]["details"]["description"] == "Office Printer"
    calls = [tuple(c) for c in fake.calls]
    assert ("lpstat", "-l", "-p", "office-printer") in calls
    assert ("lpoptions", "-p", "office-printer") in calls


def test_info_unknown_printer_rejected_before_detail_calls(core, fake, tmp_path):
    with pytest.raises(core.CupsError) as excinfo:
        core.info(_services(tmp_path), "nope-printer")
    assert excinfo.value.reason == "unknown_printer"
    assert fake.mutating_calls() == []
    assert not any("-l" in c or "lpoptions" in c[0] for c in fake.calls)


def test_jobs_via_lpstat_o(core, fake, tmp_path):
    result = core.jobs(_services(tmp_path))
    assert result["source"] == "lpstat -o" and result["count"] == 2
    assert result["jobs"][0]["job_id"] == "office-printer-12"
    one = core.jobs(_services(tmp_path), printer="label-printer")
    assert one["count"] == 1 and one["jobs"][0]["owner"] == "bob"


def test_jobs_fall_back_to_lpq(core, tmp_path, monkeypatch):
    runner = FakeCupsRunner(lpstat_o_fail=True)
    monkeypatch.setattr(core, "run", runner)
    monkeypatch.setattr(core, "_find_binary", lambda name: f"/fake/bin/{name}")
    result = core.jobs(_services(tmp_path))
    assert result["source"] == "lpq -a" and result["count"] == 2
    assert result["jobs"][1]["file"] == "shipping label.png"


# -- print: confirm gate, validation, argv construction ----------------------


def test_print_requires_confirm_and_runs_nothing(core, fake, tmp_path):
    path = _print_file(tmp_path)
    with pytest.raises(core.CupsError) as excinfo:
        core.print_file(_services(tmp_path), file=str(path), printer="office-printer")
    assert excinfo.value.reason == "confirm_required"
    assert fake.calls == []


def test_print_builds_lp_argv(core, fake, tmp_path):
    path = _print_file(tmp_path)
    result = core.print_file(
        _services(tmp_path), file=str(path), printer="office-printer", copies=2,
        options={"media": "iso_a4_210x297mm", "sides": "two-sided-long-edge",
                 "fit-to-page": "true"},
        confirm=True)
    assert result["job_id"] == "office-printer-77"
    assert result["printer"] == "office-printer" and result["copies"] == 2
    lp_calls = [c for c in fake.calls if c[0] == "lp"]
    assert lp_calls == [["lp", "-d", "office-printer", "-n", "2",
                         "-o", "media=iso_a4_210x297mm",
                         "-o", "sides=two-sided-long-edge",
                         "-o", "fit-to-page=true", str(path)]]


def test_print_default_printer_omits_dash_d(core, fake, tmp_path):
    path = _print_file(tmp_path)
    result = core.print_file(_services(tmp_path), file=str(path), confirm=True)
    assert result["printer"] == "default"
    assert [c for c in fake.calls if c[0] == "lp"] == [["lp", str(path)]]


@pytest.mark.parametrize("copies", [0, 100, -1, True, "many"])
def test_print_copies_validation(core, fake, tmp_path, copies):
    path = _print_file(tmp_path)
    with pytest.raises(core.CupsError) as excinfo:
        core.print_file(_services(tmp_path), file=str(path), copies=copies, confirm=True)
    assert excinfo.value.reason == "bad_request"
    assert not [c for c in fake.calls if c[0] == "lp"]


@pytest.mark.parametrize("options", [
    {"unknown-option": "x"},
    {"media": "a4; rm -rf /"},
    {"media": "a4 $(evil)"},
    {"fit-to-page": "yes please"},
])
def test_print_options_allowlist(core, fake, tmp_path, options):
    path = _print_file(tmp_path)
    with pytest.raises(core.CupsError) as excinfo:
        core.print_file(_services(tmp_path), file=str(path), options=options, confirm=True)
    assert excinfo.value.reason == "bad_request"
    assert not [c for c in fake.calls if c[0] == "lp"]


def test_print_unknown_printer_and_bad_name_rejected(core, fake, tmp_path):
    path = _print_file(tmp_path)
    with pytest.raises(core.CupsError) as excinfo:
        core.print_file(_services(tmp_path), file=str(path), printer="nope-printer", confirm=True)
    assert excinfo.value.reason == "unknown_printer"
    with pytest.raises(core.CupsError) as excinfo:
        core.print_file(_services(tmp_path), file=str(path), printer="bad name!", confirm=True)
    assert excinfo.value.reason == "bad_request"
    assert not [c for c in fake.calls if c[0] == "lp"]


def test_print_file_outside_allowed_roots_and_missing(core, fake, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    services = _services(home)
    with pytest.raises(core.CupsError) as excinfo:
        core.print_file(services, file="/etc/hostname", confirm=True)
    assert excinfo.value.reason == "file_outside_allowed_roots"
    with pytest.raises(core.CupsError) as excinfo:
        core.print_file(services, file=str(home / "missing.pdf"), confirm=True)
    assert excinfo.value.reason == "file_not_found"
    assert not [c for c in fake.calls if c[0] == "lp"]


def test_print_relative_file_under_profile_home(core, fake, tmp_path, monkeypatch):
    path = _print_file(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = core.print_file(_services(tmp_path), file="report.pdf", confirm=True)
    assert result["file"] == str(path)


# -- cancel / enable / disable / set-default ---------------------------------


def test_cancel_requires_confirm(core, fake, tmp_path):
    with pytest.raises(core.CupsError) as excinfo:
        core.cancel_job(_services(tmp_path), job_id="office-printer-12")
    assert excinfo.value.reason == "confirm_required"
    assert fake.calls == []


def test_cancel_argv_shapes(core, fake, tmp_path):
    services = _services(tmp_path)
    one = core.cancel_job(services, job_id="office-printer-12", confirm=True)
    assert one["cancelled"] == "office-printer-12"
    numeric = core.cancel_job(services, job_id="12", printer="office-printer", confirm=True)
    assert numeric["cancelled"] == "12"
    every = core.cancel_job(services, printer="label-printer", all_jobs=True, confirm=True)
    assert every["cancelled"] == "all:label-printer"
    assert [c for c in fake.calls if c[0] == "cancel"] == [
        ["cancel", "office-printer-12"],
        ["cancel", "office-printer", "12"],
        ["cancel", "-a", "label-printer"],
    ]


def test_cancel_validation_and_verbatim_stderr(core, fake, tmp_path):
    services = _services(tmp_path)
    with pytest.raises(core.CupsError) as excinfo:
        core.cancel_job(services, job_id="12", confirm=True)
    assert excinfo.value.reason == "bad_request"
    with pytest.raises(core.CupsError) as excinfo:
        core.cancel_job(services, job_id="other-printer-99", confirm=True)
    assert "cancel: cancel-job failed: Forbidden" in str(excinfo.value)


def test_enable_disable_confirm_argv_and_verbatim_stderr(core, fake, tmp_path):
    services = _services(tmp_path)
    with pytest.raises(core.CupsError) as excinfo:
        core.set_enabled(services, printer="office-printer", enabled=True)
    assert excinfo.value.reason == "confirm_required"
    assert fake.calls == []
    on = core.set_enabled(services, printer="office-printer", enabled=True, confirm=True)
    off = core.set_enabled(services, printer="label-printer", enabled=False, confirm=True)
    assert on["enabled"] is True and off["enabled"] is False
    with pytest.raises(core.CupsError) as excinfo:
        core.set_enabled(services, printer="old-printer", enabled=True, confirm=True)
    assert "cupsenable: Forbidden (client-error-forbidden)" in str(excinfo.value)
    with pytest.raises(core.CupsError) as excinfo:
        core.set_enabled(services, printer="nope-printer", enabled=True, confirm=True)
    assert excinfo.value.reason == "unknown_printer"
    assert [c for c in fake.calls if c[0] in ("cupsenable", "cupsdisable")] == [
        ["cupsenable", "office-printer"],
        ["cupsdisable", "label-printer"],
        ["cupsenable", "old-printer"],
    ]


def test_set_default(core, fake, tmp_path):
    services = _services(tmp_path)
    with pytest.raises(core.CupsError) as excinfo:
        core.set_default(services, printer="label-printer")
    assert excinfo.value.reason == "confirm_required"
    result = core.set_default(services, printer="label-printer", confirm=True)
    assert result["default_printer"] == "label-printer"
    assert ["lpoptions", "-d", "label-printer"] in fake.calls


# -- model tools + CLI through TestHost --------------------------------------


def test_tools_via_testhost(core, fake, tmp_path):
    module = load_package()
    services = FakeServices(profile_home=tmp_path)
    with TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID) as host:
        status = host.call_tool("cups_status", {})
        assert status["server_reachable"] is True
        listed = host.call_tool("cups_list", {})
        assert listed["count"] == 3
        info = host.call_tool("cups_info", {"printer": "office-printer"})
        assert info["model"] == "Example IPP Office Printer"
        jobs = host.call_tool("cups_jobs", {})
        assert jobs["count"] == 2

        refused = host.call_tool("cups_print", {"file": str(_print_file(tmp_path))})
        assert isinstance(refused, ToolError)
        assert refused.details["reason"] == "confirm_required"

        cancelled = host.call_tool(
            "cups_cancel", {"job_id": "office-printer-12", "confirm": True})
        assert cancelled["cancelled"] == "office-printer-12"

        enabled = host.call_tool(
            "cups_enable", {"printer": "office-printer", "confirm": True})
        assert enabled["enabled"] is True

        # Schema rejections raise ArgumentError before the handler runs.
        with pytest.raises(ArgumentError):
            host.call_tool("cups_print", {"file": 123, "confirm": True})
        with pytest.raises(ArgumentError):
            host.call_tool("cups_info", {"printer": "office-printer", "bogus": 1})


def test_cli_via_testhost(core, fake, tmp_path):
    module = load_package()
    services = FakeServices(profile_home=tmp_path)
    path = _print_file(tmp_path)
    with TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID) as host:
        root = host.run_command("cups", {})
        assert root.status == 0 and "eva cups print" in root.text

        status = host.run_command("cups status", {"json": True})
        assert status.status == 0
        assert json.loads(status.text)["server_reachable"] is True

        listed = host.run_command("cups list", {})
        assert listed.status == 0 and "office-printer (default)" in listed.text

        info = host.run_command("cups info", {"printer": "office-printer", "json": True})
        assert info.status == 0
        assert json.loads(info.text)["paper_default"] == "iso_a4_210x297mm"

        refused = host.run_command("cups print", {"file": str(path)})
        assert refused.status == 1 and "confirm=true" in refused.text
        assert not [c for c in fake.calls if c[0] == "lp"]

        printed = host.run_command("cups print", {
            "file": str(path), "printer": "office-printer", "copies": 2,
            "options": "media=iso_a4_210x297mm,sides=one-sided",
            "confirm": True, "json": True})
        assert printed.status == 0
        assert json.loads(printed.text)["job_id"] == "office-printer-77"
        assert ["lp", "-d", "office-printer", "-n", "2",
                "-o", "media=iso_a4_210x297mm", "-o", "sides=one-sided",
                str(path)] in fake.calls

        bad_options = host.run_command("cups print", {
            "file": str(path), "options": "bogus", "confirm": True})
        assert bad_options.status == 1 and "key=value" in bad_options.text

        jobs = host.run_command("cups jobs", {"json": True})
        assert jobs.status == 0 and json.loads(jobs.text)["count"] == 2

        cancelled = host.run_command("cups cancel", {
            "job": "office-printer-12", "confirm": True, "json": True})
        assert cancelled.status == 0

        disabled = host.run_command("cups disable", {
            "printer": "old-printer", "confirm": True})
        assert disabled.status == 1 and "cupsdisable: Forbidden" in disabled.text

        defaulted = host.run_command("cups set-default", {
            "printer": "label-printer", "confirm": True, "json": True})
        assert defaulted.status == 0
        assert json.loads(defaulted.text)["default_printer"] == "label-printer"
