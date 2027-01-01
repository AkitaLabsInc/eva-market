"""Offline tests for the model tools and the ``eva printers`` CLI through TestHost."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import TestHost
from hermes_sdk.tools import ArgumentError

PLUGIN_ID = "printers"
OCTO_KEY = "octo-key-for-tests"
TOOL_NAMES = [
    "printer_cancel",
    "printer_files",
    "printer_gcode",
    "printer_pause",
    "printer_preheat",
    "printer_resume",
    "printer_start",
    "printer_status",
    "printers_list",
]


def test_plugin_declares_nine_tools_in_printers_toolset(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert sorted(tools) == TOOL_NAMES
    assert all(tool.toolset == "printers" for tool in tools.values())


def test_list_and_status_tools(
    plugin_module, make_fakes, make_http, octoprint_printer, fixtures
):
    fake = make_http(
        [
            ("GET", "/api/job", 200, fixtures("octoprint_job_printing.json")),
            ("GET", "/api/printer", 200, fixtures("octoprint_printer_printing.json")),
        ]
    )
    fakes = make_fakes(http=fake, printers=[octoprint_printer])
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        listed = host.call_tool("printers_list", {})
        assert listed["count"] == 1 and listed["source"] == "file"
        assert listed["printers"][0] == {
            "name": "mk3",
            "kind": "octoprint",
            "url": "http://octopi.local",
            "api_key_set": True,
            "verify_tls": True,
        }
        status = host.call_tool("printer_status", {"printer": "mk3"})
        assert isinstance(status, dict)
        assert status["state"] == "printing"
        assert status["job"]["progress_pct"] == 42.5
        assert status["temperatures"]["hotend"] == {"actual": 214.8821, "target": 220.0}


def test_control_and_file_tools(
    plugin_module, make_fakes, make_http, moonraker_printer, fixtures
):
    fake = make_http(
        [
            ("GET", "/server/files/list", 200, fixtures("moonraker_files_gcodes.json")),
            ("POST", "/printer/print/start", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/print/pause", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/print/resume", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/print/cancel", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/gcode/script", 200, fixtures("moonraker_ok.json")),
        ]
    )
    fakes = make_fakes(http=fake, printers=[moonraker_printer])
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        files = host.call_tool("printer_files", {})
        assert files["count"] == 3 and files["root"] == "gcodes"
        started = host.call_tool("printer_start", {"file": "3DBenchy.gcode"})
        assert started["ok"] is True and started["action"] == "start"
        paused = host.call_tool("printer_pause", {})
        assert paused["action"] == "pause"
        resumed = host.call_tool("printer_resume", {})
        assert resumed["action"] == "resume"
        cancelled = host.call_tool("printer_cancel", {})
        assert cancelled["action"] == "cancel"
        heated = host.call_tool("printer_preheat", {"hotend": 210, "bed": 60})
        assert heated["targets"] == {"hotend": 210, "bed": 60}
        gcode = host.call_tool("printer_gcode", {"gcode": "G28\nM114"})
        assert gcode["lines"] == ["G28", "M114"]
    assert len(fake.calls) == 7
    assert all(call["headers"]["X-Api-Key"] == "moon-key-for-tests" for call in fake.calls)


def test_tool_errors_and_schema_validation(
    plugin_module, make_fakes, make_http, octoprint_printer
):
    fakes = make_fakes(http=make_http([]), printers=[octoprint_printer])
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        unknown = host.call_tool("printer_status", {"printer": "nope"})
        assert isinstance(unknown, ToolError)
        assert unknown.details["reason"] == "not_found" and "mk3" in unknown.message

        no_heat = host.call_tool("printer_preheat", {})
        assert isinstance(no_heat, ToolError)
        assert no_heat.details["reason"] == "invalid_arguments"

        with pytest.raises(ArgumentError):
            host.call_tool("printer_status", {"bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("printer_start", {})  # file is required
        with pytest.raises(ArgumentError):
            host.call_tool("printer_preheat", {"hotend": "hot"})


def test_tool_without_printers_returns_toolerror(plugin_module, make_fakes, make_http):
    fakes = make_fakes(http=make_http([]))
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        result = host.call_tool("printer_status", {})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "config"
        assert "No printers are configured" in result.message
        listed = host.call_tool("printers_list", {})
        assert listed == {"printers": [], "count": 0, "source": "none"}


def test_tool_error_redacts_api_key(
    plugin_module, make_fakes, make_http, octoprint_printer
):
    fake = make_http(
        [
            (
                "POST",
                "/api/job",
                409,
                {"error": f"Printer is not operational for key {OCTO_KEY}"},
            )
        ]
    )
    fakes = make_fakes(http=fake, printers=[octoprint_printer])
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        result = host.call_tool("printer_pause", {})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "http"
        assert OCTO_KEY not in result.message
        assert "[redacted]" in result.message


def test_cli_list_and_status_json_and_human(
    plugin_module, make_fakes, make_http, octoprint_printer, fixtures
):
    fake = make_http(
        [
            ("GET", "/api/job", 200, fixtures("octoprint_job_printing.json")),
            ("GET", "/api/printer", 200, fixtures("octoprint_printer_printing.json")),
        ]
    )
    fakes = make_fakes(http=fake, printers=[octoprint_printer])
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        root = host.run_command("printers", {})
        assert root.status == 0 and "Use: eva printers list" in root.text

        listed = host.run_command("printers list", {"json": True})
        assert listed.status == 0
        payload = json.loads(listed.text)
        assert payload["count"] == 1 and payload["source"] == "file"

        human_list = host.run_command("printers list", {})
        assert "Printers (1, source: file)" in human_list.text
        assert "mk3  octoprint  http://octopi.local" in human_list.text
        assert OCTO_KEY not in human_list.text

        status_json = host.run_command("printers status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["state"] == "printing"

        status_text = host.run_command("printers status", {})
        assert status_text.status == 0
        assert "Printer mk3 (octoprint) — printing" in status_text.text
        assert "job:     Astronaut.gco — 42.5%" in status_text.text
        assert "hotend:  214.882 / 220 °C (actual / target)" in status_text.text
        assert "bed:     50.221 / 70 °C (actual / target)" in status_text.text


def test_cli_actions_json(
    plugin_module, make_fakes, make_http, moonraker_printer, fixtures
):
    fake = make_http(
        [
            ("GET", "/server/files/list", 200, fixtures("moonraker_files_gcodes.json")),
            ("POST", "/printer/print/start", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/print/pause", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/print/resume", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/print/cancel", 200, fixtures("moonraker_ok.json")),
            ("POST", "/printer/gcode/script", 200, fixtures("moonraker_ok.json")),
        ]
    )
    fakes = make_fakes(http=fake, printers=[moonraker_printer])
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        files = host.run_command("printers files", {"json": True})
        assert files.status == 0 and json.loads(files.text)["count"] == 3

        files_human = host.run_command("printers files", {})
        assert "Files on voron (moonraker, root gcodes) — 3" in files_human.text
        assert "3DBenchy.gcode" in files_human.text

        start = host.run_command("printers start", {"file": "3DBenchy.gcode", "json": True})
        assert start.status == 0 and json.loads(start.text)["action"] == "start"

        for verb in ("pause", "resume", "cancel"):
            result = host.run_command(f"printers {verb}", {"json": True})
            assert result.status == 0
            assert json.loads(result.text)["action"] == verb

        preheat = host.run_command(
            "printers preheat", {"hotend": 215, "bed": 60, "json": True}
        )
        assert preheat.status == 0
        assert json.loads(preheat.text)["targets"] == {"hotend": 215, "bed": 60}

        preheat_text = host.run_command("printers preheat", {"hotend": 215})
        assert preheat_text.status == 0
        assert "Preheat sent to voron (moonraker): hotend 215 °C" in preheat_text.text

        gcode = host.run_command("printers gcode", {"code": "G28\nM114", "json": True})
        assert gcode.status == 0 and json.loads(gcode.text)["lines"] == ["G28", "M114"]

        gcode_text = host.run_command("printers gcode", {"code": "G28"})
        assert gcode_text.status == 0 and "Sent 1 G-code line(s) to voron" in gcode_text.text


def test_cli_add_list_remove_roundtrip(plugin_module, make_fakes, make_http):
    fakes = make_fakes(http=make_http([]))
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        added = host.run_command(
            "printers add",
            {
                "name": "ender",
                "kind": "octoprint",
                "url": "https://abc999.octoeverywhere.com/",
                "api_key": OCTO_KEY,
                "json": True,
            },
        )
        assert added.status == 0
        payload = json.loads(added.text)
        assert payload["printer"]["name"] == "ender"
        assert payload["printer"]["api_key_set"] is True
        assert OCTO_KEY not in added.text
        path = Path(fakes.data_dir) / "printers.json"
        assert Path(payload["path"]) == path
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert stored == [
            {
                "name": "ender",
                "kind": "octoprint",
                "url": "https://abc999.octoeverywhere.com/",
                "api_key": OCTO_KEY,
                "verify_tls": True,
            }
        ]

        listed = json.loads(host.run_command("printers list", {"json": True}).text)
        assert listed["count"] == 1 and listed["printers"][0]["name"] == "ender"

        replaced = host.run_command(
            "printers add",
            {
                "name": "ender",
                "kind": "moonraker",
                "url": "http://voron.local:7125",
                "no_verify_tls": True,
                "json": True,
            },
        )
        assert replaced.status == 0 and json.loads(replaced.text)["replaced"] is True
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert stored[0]["kind"] == "moonraker" and stored[0]["verify_tls"] is False

        removed = host.run_command("printers remove", {"name": "ender", "json": True})
        assert removed.status == 0 and json.loads(removed.text)["count"] == 0
        assert json.loads(path.read_text(encoding="utf-8")) == []

        missing = host.run_command("printers remove", {"name": "ender"})
        assert missing.status == 1 and "No printer named 'ender'" in missing.text


def test_cli_add_reads_api_key_from_stdin(plugin_module, make_fakes, make_http, monkeypatch):
    fakes = make_fakes(http=make_http([]))
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("stdin-secret-key\n"))
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        added = host.run_command(
            "printers add",
            {
                "name": "voron",
                "kind": "moonraker",
                "url": "http://voron.local:7125",
                "api_key_stdin": True,
                "json": True,
            },
        )
        assert added.status == 0
        assert "stdin-secret-key" not in added.text
        stored = json.loads((Path(fakes.data_dir) / "printers.json").read_text(encoding="utf-8"))
        assert stored[0]["api_key"] == "stdin-secret-key"

        conflict = host.run_command(
            "printers add",
            {
                "name": "other",
                "kind": "moonraker",
                "url": "http://other.local:7125",
                "api_key": "one",
                "api_key_stdin": True,
            },
        )
        assert conflict.status == 1 and "not both" in conflict.text


def test_cli_add_and_remove_refuse_when_setting_overrides(
    plugin_module, make_fakes, make_http
):
    fakes = make_fakes(
        http=make_http([]),
        settings={
            "printers": json.dumps(
                [{"name": "setting-one", "kind": "moonraker", "url": "http://voron.local:7125"}]
            )
        },
    )
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        added = host.run_command(
            "printers add",
            {"name": "mk3", "kind": "octoprint", "url": "http://octopi.local"},
        )
        assert added.status == 1 and "overrides printers.json" in added.text
        removed = host.run_command("printers remove", {"name": "setting-one"})
        assert removed.status == 1 and "overrides printers.json" in removed.text


def test_cli_add_argument_errors(plugin_module, make_fakes, make_http):
    fakes = make_fakes(http=make_http([]))
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        no_kind = host.run_command("printers add", {"name": "mk3"})
        assert no_kind.status == 1 and "--kind must be" in no_kind.text
        no_url = host.run_command("printers add", {"name": "mk3", "kind": "octoprint"})
        assert no_url.status == 1 and "--url is required" in no_url.text
        bad_kind = host.run_command(
            "printers add", {"name": "mk3", "kind": "klipper", "url": "http://x.local"}
        )
        assert bad_kind.status == 1 and "--kind must be" in bad_kind.text


def test_cli_failure_paths_report_errors_without_traceback(
    plugin_module, make_fakes, make_http, octoprint_printer
):
    fake = make_http([("GET", "/api/job", 401, {"error": "Invalid API key"})])
    fakes = make_fakes(http=fake, printers=[octoprint_printer])
    with TestHost(plugin_module.plugin, services=fakes, plugin_id=PLUGIN_ID) as host:
        result = host.run_command("printers status", {})
        assert result.status == 1
        assert "✗ Authentication failed for printer 'mk3' (HTTP 401)" in result.text
        assert OCTO_KEY not in result.text
