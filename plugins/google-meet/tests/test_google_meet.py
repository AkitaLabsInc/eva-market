"""Offline tests for the Google Meet plugin (hermes_sdk TestHost/FakeServices; no network/browser)."""

from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_sdk import ToolError, session
from hermes_sdk.hooks import SessionClosing
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

URL = "https://meet.google.com/abc-defg-hij"


# ── helpers ───────────────────────────────────────────────────────────────────

class _FakeSessions:
    """SessionReader stand-in answering ``lineage`` from a fixed chain map."""

    def __init__(self, chains: dict[str, tuple[str, ...]] | None = None, *, error: Exception | None = None):
        self._chains = chains or {}
        self._error = error

    def lineage(self, session_id: str) -> tuple[str, ...]:
        if self._error is not None:
            raise self._error
        return tuple(self._chains.get(session_id, (session_id,)))


class _StartRecorder:
    def __init__(self, result: dict | None = None):
        self.calls: list[dict] = []
        self.result = {"ok": True, "meeting_id": "abc-defg-hij"} if result is None else result

    def __call__(self, services, **kwargs):
        self.calls.append(kwargs)
        return dict(self.result)


def _host(plugin_module, tmp_path, *, settings=None, secrets=None, sessions=None, session_id="s1"):
    services = FakeServices(
        profile_home=tmp_path / "profile", profile="default",
        settings=settings or {}, secrets=secrets or {}, sessions=sessions, session_id=session_id,
    )
    return services, TestHost(plugin_module.plugin, services=services, plugin_id="google-meet")


def _active(services, **record):
    """Write .active.json for a meeting whose out dir is inside the plugin data dir."""
    meeting_dir = Path(services.data_dir) / "meetings" / "abc-defg-hij"
    meeting_dir.mkdir(parents=True, exist_ok=True)
    data = {"pid": 0, "meeting_id": "abc-defg-hij", "out_dir": str(meeting_dir),
            "url": URL, "started_at": 0, "session_id": None}
    data.update(record)
    services_module = sys.modules["eva_google_meet_plugin"].process_manager
    services_module._write_active(services, data)
    return meeting_dir


# ── registration and availability ─────────────────────────────────────────────

def test_declares_five_tools_toolset_hook_cli_and_skill(plugin_module):
    assert sorted(t.name for t in plugin_module.plugin.tools) == [
        "meet_join", "meet_leave", "meet_say", "meet_status", "meet_transcript",
    ]
    assert {t.toolset for t in plugin_module.plugin.tools} == {"google_meet"}
    assert [s.hook.name for s in plugin_module.plugin.subscriptions] == ["on_session_finalize"]
    names = {ext.name for ext in plugin_module.plugin.extensions}
    assert {
        "meet", "meet setup", "meet install", "meet auth", "meet join", "meet status",
        "meet transcript", "meet say", "meet stop", "meet node", "meet node run",
        "meet node list", "meet node approve", "meet node remove", "meet node status",
        "meet node ping", "google_meet",
    } <= names


def test_tools_unavailable_without_playwright(plugin_module, tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_module.tools, "check_meet_requirements", lambda: False)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        assert host.is_tool_available("meet_join") is False
        assert host.is_tool_available("meet_status") is False


def test_tools_available_with_prerequisites(plugin_module, tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_module.tools, "check_meet_requirements", lambda: True)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        for name in ("meet_join", "meet_status", "meet_transcript", "meet_leave", "meet_say"):
            assert host.is_tool_available(name) is True


def test_join_rejects_missing_url_and_bad_mode_as_schema_errors(plugin_module, tmp_path):
    _services, host = _host(plugin_module, tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("meet_join", {})
        with pytest.raises(ArgumentError):
            host.call_tool("meet_join", {"url": URL, "mode": "loud"})
        with pytest.raises(ArgumentError):
            host.call_tool("meet_join", {"url": URL, "use_saved_auth": "true"})


# ── meet_join ─────────────────────────────────────────────────────────────────

def test_meet_join_missing_url_returns_tool_error(plugin_module, tmp_path):
    _services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_join", {"url": "   "})
    assert isinstance(out, ToolError) and "url is required" in out.message


@pytest.mark.parametrize("duration", ["30min", "0", "-2h", "nan", "inf", "1e308h"])
def test_join_rejects_invalid_duration_before_start(plugin_module, tmp_path, monkeypatch, duration):
    start = _StartRecorder()
    monkeypatch.setattr(plugin_module.process_manager, "start", start)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_join", {"url": URL, "duration": duration})
    assert isinstance(out, ToolError) and "duration" in out.message
    assert start.calls == []


def test_join_forwards_valid_or_omitted_duration(plugin_module, tmp_path, monkeypatch):
    start = _StartRecorder()
    monkeypatch.setattr(plugin_module.process_manager, "start", start)
    monkeypatch.setattr(plugin_module.tools, "check_meet_requirements", lambda: True)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        for duration, expected in ((None, None), ("", None), ("1.5m", "1.5m"), ("90", "90")):
            args = {"url": URL}
            if duration is not None:
                args["duration"] = duration
            out = host.call_tool("meet_join", args)
            assert out["success"] is True
            assert start.calls[-1]["duration"] == expected


@pytest.mark.parametrize("settings, args, expected", [
    ({"guest_name": "Acme Notetaker"}, {}, "Acme Notetaker"),
    ({"guest_name": "Acme Notetaker"}, {"guest_name": "Custom Bot"}, "Custom Bot"),
    ({"guest_name": "Acme Notetaker"}, {"guest_name": "  "}, "Acme Notetaker"),
    ({"guest_name": ""}, {}, "Eva Agent"),
    ({}, {}, "Eva Agent"),
])
def test_guest_name_precedence(plugin_module, tmp_path, monkeypatch, settings, args, expected):
    start = _StartRecorder()
    monkeypatch.setattr(plugin_module.process_manager, "start", start)
    monkeypatch.setattr(plugin_module.tools, "check_meet_requirements", lambda: True)
    _services, host = _host(plugin_module, tmp_path, settings=settings)
    with host:
        out = host.call_tool("meet_join", {"url": URL, **args})
    assert out["success"] is True
    assert start.calls[0]["guest_name"] == expected


def test_join_forwards_session_id(plugin_module, tmp_path, monkeypatch):
    start = _StartRecorder()
    monkeypatch.setattr(plugin_module.process_manager, "start", start)
    monkeypatch.setattr(plugin_module.tools, "check_meet_requirements", lambda: True)
    _services, host = _host(plugin_module, tmp_path, session_id="sess-42")
    with host:
        host.call_tool("meet_join", {"url": URL})
    assert start.calls[0]["session_id"] == "sess-42"


def test_use_saved_auth_guards_and_passes_auth_path(plugin_module, tmp_path, monkeypatch):
    start = _StartRecorder()
    monkeypatch.setattr(plugin_module.process_manager, "start", start)
    monkeypatch.setattr(plugin_module.tools, "check_meet_requirements", lambda: True)
    services, host = _host(plugin_module, tmp_path)
    with host:
        # Remote nodes are refused before start; the auth path is opt-in only.
        out = host.call_tool("meet_join", {"url": URL, "use_saved_auth": True, "node": "my-mac"})
        assert isinstance(out, ToolError) and "remote" in out.message.lower()
        assert start.calls == []

        out = host.call_tool("meet_join", {"url": URL, "use_saved_auth": True})
        assert isinstance(out, ToolError) and "eva meet auth" in out.message
        assert start.calls == []

        auth_path = Path(services.data_dir) / "meetings" / "auth.json"
        auth_path.parent.mkdir(parents=True, exist_ok=True)
        sentinel = "synthetic-cookie-value-must-not-echo"
        auth_path.write_text(json.dumps({"cookies": [{"name": "SID", "value": sentinel}], "origins": []}),
                             encoding="utf-8")

        guest = host.call_tool("meet_join", {"url": URL})
        auth = host.call_tool("meet_join", {"url": URL, "use_saved_auth": True})
    assert guest["success"] is True and auth["success"] is True
    assert sentinel not in json.dumps(auth)
    assert start.calls[0]["auth_state"] is None
    assert start.calls[1]["auth_state"] == str(auth_path)


def test_legacy_auth_file_in_profile_home_is_read_as_fallback(plugin_module, tmp_path):
    services, _host_obj = _host(plugin_module, tmp_path)
    legacy = Path(services.profile_home) / "workspace" / "meetings" / "auth.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(json.dumps({"cookies": [{"name": "SID", "value": "x"}]}), encoding="utf-8")
    pm = plugin_module.process_manager
    assert pm.auth_state_path(services) == legacy
    new = Path(services.data_dir) / "meetings" / "auth.json"
    new.parent.mkdir(parents=True, exist_ok=True)
    new.write_text("{\"cookies\": []}", encoding="utf-8")
    assert pm.auth_state_path(services) == new


def test_join_on_a_node_sends_the_configured_name(plugin_module, tmp_path, monkeypatch):
    class _Client:
        def __init__(self):
            self.kwargs = None

        def start_bot(self, **kwargs):
            self.kwargs = kwargs
            return {"ok": True, **kwargs}

    client = _Client()
    monkeypatch.setattr(plugin_module.tools, "resolve_node", lambda services, node: (client, "mac"))
    _services, host = _host(plugin_module, tmp_path, settings={"guest_name": "Acme Notetaker"})
    with host:
        out = host.call_tool("meet_join", {"url": URL, "node": "mac"})
    assert out["success"] is True and out["node"] == "mac"
    assert client.kwargs["guest_name"] == "Acme Notetaker"


def test_join_unknown_node_is_a_tool_error(plugin_module, tmp_path):
    _services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_join", {"url": URL, "node": "ghost"})
    assert isinstance(out, ToolError) and "eva meet node approve" in out.message


def test_join_remote_failure_is_a_tool_error(plugin_module, tmp_path, monkeypatch):
    class _Client:
        def start_bot(self, **kwargs):
            raise RuntimeError("connection refused")

    monkeypatch.setattr(plugin_module.tools, "resolve_node", lambda services, node: (_Client(), "mac"))
    _services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_join", {"url": URL, "node": "mac"})
    assert isinstance(out, ToolError) and "remote node start_bot failed" in out.message


def test_join_reports_missing_local_prerequisites(plugin_module, tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_module.tools, "check_meet_requirements", lambda: False)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_join", {"url": URL})
    assert isinstance(out, ToolError) and "eva meet install" in out.message


# ── status / transcript / leave / say ─────────────────────────────────────────

def test_status_and_transcript_report_no_active_meeting(plugin_module, tmp_path):
    _services, host = _host(plugin_module, tmp_path)
    with host:
        status = host.call_tool("meet_status", {})
        transcript = host.call_tool("meet_transcript", {})
    for out in (status, transcript):
        assert isinstance(out, ToolError) and "no active meeting" in out.message
        assert out.details.get("reason") == "no active meeting"


def test_status_merges_bot_status_json(plugin_module, tmp_path):
    services, host = _host(plugin_module, tmp_path)
    with host:
        meeting_dir = _active(services, pid=0, session_id="s1")
        (meeting_dir / "status.json").write_text(json.dumps({
            "inCall": True, "transcriptLines": 4, "leaveReason": None,
        }), encoding="utf-8")
        out = host.call_tool("meet_status", {})
    assert out["success"] is True and out["ok"] is True
    assert out["alive"] is False and out["sessionId"] == "s1"
    assert out["inCall"] is True and out["transcriptLines"] == 4


def test_transcript_reads_last_n_lines(plugin_module, tmp_path):
    services, host = _host(plugin_module, tmp_path)
    with host:
        meeting_dir = _active(services)
        (meeting_dir / "transcript.txt").write_text(
            "[10:00:00] Alice: one\n[10:00:01] Bob: two\n[10:00:02] Alice: three\n",
            encoding="utf-8",
        )
        out = host.call_tool("meet_transcript", {"last": 2})
        everything = host.call_tool("meet_transcript", {})
    assert out["success"] is True and out["total"] == 3
    assert len(out["lines"]) == 2 and out["lines"][-1].endswith("Alice: three")
    assert len(everything["lines"]) == 3


def test_leave_when_no_meeting_is_a_tool_error(plugin_module, tmp_path):
    _services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_leave", {})
    assert isinstance(out, ToolError) and "no active meeting" in out.message


def test_leave_clears_active_pointer_when_bot_is_gone(plugin_module, tmp_path):
    services, host = _host(plugin_module, tmp_path)
    with host:
        _active(services, pid=0)
        out = host.call_tool("meet_leave", {})
        assert out["success"] is True and out["reason"] == "agent called meet_leave"
        assert not (Path(services.data_dir) / "meetings" / ".active.json").exists()


def test_say_requires_text_and_realtime_mode(plugin_module, tmp_path):
    services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_say", {"text": "   "})
        assert isinstance(out, ToolError) and "text is required" in out.message

        _active(services, pid=0, mode="transcribe")
        out = host.call_tool("meet_say", {"text": "hello"})
        assert isinstance(out, ToolError) and "transcribe mode" in out.message


def test_say_enqueues_in_realtime_mode(plugin_module, tmp_path):
    services, host = _host(plugin_module, tmp_path)
    with host:
        meeting_dir = _active(services, pid=0, mode="realtime")
        out = host.call_tool("meet_say", {"text": "  good morning  "})
        assert out["success"] is True and out["enqueued_id"]
        lines = [json.loads(line) for line in (meeting_dir / "say_queue.jsonl").read_text().splitlines() if line]
    assert lines[-1]["text"] == "good morning"


# ── session.close hook (on_session_finalize) ──────────────────────────────────

def test_close_hook_noop_when_nothing_active(plugin_module, tmp_path, monkeypatch):
    _services, host = _host(plugin_module, tmp_path)
    stopped = []
    monkeypatch.setattr(plugin_module.process_manager, "stop", lambda *a, **k: stopped.append(k) or {"ok": True})
    with host:
        assert host.fire_hook(session.close, SessionClosing(session_id="s1")) == [None]
    assert stopped == []


def test_close_hook_stops_only_the_conversation_that_joined(plugin_module, tmp_path, monkeypatch):
    sessions = _FakeSessions({"root": ("root",), "tip": ("root", "tip"), "other": ("other",)})
    _services, host = _host(plugin_module, tmp_path, sessions=sessions)
    stopped = []
    monkeypatch.setattr(plugin_module.process_manager, "status",
                        lambda services: {"ok": True, "alive": True, "sessionId": "root"})
    monkeypatch.setattr(plugin_module.process_manager, "stop",
                        lambda services, **kw: stopped.append(kw) or {"ok": True})
    with host:
        host.fire_hook(session.close, SessionClosing(session_id="other"))
        assert stopped == []
        host.fire_hook(session.close, SessionClosing(session_id="tip"))  # compression continuation
    assert stopped == [{"reason": "session ended"}]


def test_close_hook_stops_when_owner_unknown_and_keeps_bot_when_lookup_fails(plugin_module, tmp_path, monkeypatch):
    stopped = []
    monkeypatch.setattr(plugin_module.process_manager, "stop",
                        lambda services, **kw: stopped.append(kw) or {"ok": True})
    monkeypatch.setattr(plugin_module.process_manager, "status",
                        lambda services: {"ok": True, "alive": True, "sessionId": None})
    _services, host = _host(plugin_module, tmp_path)
    with host:
        host.fire_hook(session.close, SessionClosing(session_id="s1"))
    assert len(stopped) == 1

    # A failing lineage lookup must not stop the bot and must not raise.
    failing = _FakeSessions(error=RuntimeError("store offline"))
    _services, host = _host(plugin_module, tmp_path, sessions=failing)
    stopped.clear()
    monkeypatch.setattr(plugin_module.process_manager, "status",
                        lambda services: {"ok": True, "alive": True, "sessionId": "root"})
    with host:
        assert host.fire_hook(session.close, SessionClosing(session_id="tip")) == [None]
    assert stopped == []


# ── `eva meet ...` CLI ────────────────────────────────────────────────────────

def test_cli_meet_without_subcommand_prints_usage(plugin_module, tmp_path):
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet", [])
    assert res.status == 2 and res.text.startswith("usage: eva meet {")


def test_cli_setup_reports_auth_presence_without_claiming_validity(plugin_module, tmp_path, monkeypatch):
    import importlib.util as util

    monkeypatch.setattr(plugin_module.cli.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(util, "find_spec", lambda _name: None)  # playwright is absent in tests
    services, host = _host(plugin_module, tmp_path)
    auth_path = Path(services.data_dir) / "meetings" / "auth.json"
    with host:
        res = host.run_command("meet setup", [])
        assert res.status == 1
        assert "platform       : Darwin  [ok]" in res.text
        assert "playwright     : NOT installed" in res.text
        assert "google auth    : not saved" in res.text

        auth_path.parent.mkdir(parents=True, exist_ok=True)
        auth_path.write_text('{"cookies": []}', encoding="utf-8")
        res = host.run_command("meet setup", [])
        assert "google auth    : saved file missing cookies" in res.text

        sentinel = "synthetic-cookie-token-do-not-print"
        auth_path.write_text(json.dumps({"cookies": [{"name": "SID", "value": sentinel}], "origins": []}),
                             encoding="utf-8")
        res = host.run_command("meet setup", [])
        assert "google auth    : saved (" in res.text
        assert "validity not verified" in res.text
        assert sentinel not in res.text


def test_cli_install_downloads_playwright_chromium(plugin_module, tmp_path, monkeypatch):
    import importlib.util as util

    calls = []
    monkeypatch.setattr(plugin_module.cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(util, "find_spec", lambda _name: object())
    monkeypatch.setattr(plugin_module.cli.subprocess, "run",
                        lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(returncode=0))
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", [])
    assert res.status == 0
    assert calls == [[sys.executable, "-m", "playwright", "install", "chromium"]]
    assert "done. verify with: eva meet setup" in res.text


def test_cli_install_reports_missing_python_dependencies(plugin_module, tmp_path, monkeypatch):
    import importlib.util as util

    monkeypatch.setattr(plugin_module.cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(util, "find_spec", lambda _name: None)
    monkeypatch.setattr(plugin_module.cli.subprocess, "run",
                        lambda *a, **k: pytest.fail("no install before deps are present"))
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", [])
    assert res.status == 1 and "missing: playwright, websockets" in res.text


def test_cli_install_realtime_yes_installs_audio_tools(plugin_module, tmp_path, monkeypatch):
    import importlib.util as util

    calls = []
    monkeypatch.setattr(plugin_module.cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(util, "find_spec", lambda _name: object())
    monkeypatch.setattr(plugin_module.cli.shutil, "which", lambda _name: None)
    monkeypatch.setattr(plugin_module.cli.subprocess, "run",
                        lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(returncode=0))
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", ["--realtime", "--yes"])
    assert res.status == 0
    assert calls[-1] == ["sudo", "apt-get", "install", "-y", "pulseaudio-utils"]


def test_cli_install_realtime_without_yes_skips_when_not_interactive(plugin_module, tmp_path, monkeypatch):
    import importlib.util as util

    calls = []
    monkeypatch.setattr(plugin_module.cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(util, "find_spec", lambda _name: object())
    monkeypatch.setattr(plugin_module.cli.shutil, "which", lambda _name: None)
    monkeypatch.setattr(plugin_module.cli.subprocess, "run",
                        lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(returncode=0))
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", ["--realtime"])
    assert res.status == 0
    assert "skipped (you can run it manually later)" in res.text
    assert len(calls) == 1  # only the Playwright Chromium download


def test_cli_join_refuses_non_meet_urls_and_forwards_guest_name(plugin_module, tmp_path, monkeypatch):
    start = _StartRecorder()
    monkeypatch.setattr(plugin_module.process_manager, "start", start)
    _services, host = _host(plugin_module, tmp_path, settings={"guest_name": "Acme Notetaker"})
    with host:
        refused = host.run_command("meet join", ["https://evil.example.com/abc-defg-hij"])
        ok = host.run_command("meet join", [URL, "--duration", "30m", "--mode", "realtime"])
    assert refused.status == 2 and "refusing" in refused.text
    assert ok.status == 0 and json.loads(ok.text)["ok"] is True
    assert start.calls[0]["guest_name"] == "Acme Notetaker"
    assert start.calls[0]["duration"] == "30m" and start.calls[0]["mode"] == "realtime"


def test_cli_status_transcript_say_stop(plugin_module, tmp_path, monkeypatch):
    services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet status", [])
        assert res.status == 1 and json.loads(res.text)["ok"] is False

        meeting_dir = _active(services, pid=0, mode="realtime")
        (meeting_dir / "transcript.txt").write_text("[10:00:00] Alice: hello\n", encoding="utf-8")

        res = host.run_command("meet transcript", ["--last", "1"])
        assert res.status == 0 and res.text == "[10:00:00] Alice: hello"

        res = host.run_command("meet say", ["  "])
        assert res.status == 2 and "refusing: empty text" in res.text

        res = host.run_command("meet say", ["hello there"])
        assert res.status == 0 and json.loads(res.text)["ok"] is True

        res = host.run_command("meet stop", [])
        assert res.status == 0 and json.loads(res.text)["ok"] is True
        assert not (Path(services.data_dir) / "meetings" / ".active.json").exists()


# ── node CLI through the SDK host ─────────────────────────────────────────────

def test_cli_node_approve_list_remove(plugin_module, tmp_path):
    services, host = _host(plugin_module, tmp_path)
    token = "token1234567890abcdef"
    with host:
        res = host.run_command("meet node approve", ["mac", "ws://mac.local:18789", token])
        assert res.status == 0 and "approved node 'mac'" in res.text

        nodes_file = Path(services.data_dir) / "meetings" / "nodes.json"
        assert json.loads(nodes_file.read_text())["nodes"]["mac"]["token"] == token

        res = host.run_command("meet node list", [])
        assert res.status == 0 and "mac" in res.text and "ws://mac.local:18789" in res.text
        assert token not in res.text and "token=token1…" in res.text  # only a short prefix is shown

        res = host.run_command("meet node remove", ["mac"])
        assert res.status == 0 and "removed 'mac'" in res.text
        res = host.run_command("meet node remove", ["mac"])
        assert res.status == 1 and "no such node" in res.text


def test_cli_node_rejects_empty_fields_and_unknown_ping(plugin_module, tmp_path):
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet node approve", ["mac", "ws://mac:1", ""])
        assert res.status == 2 and "refusing" in res.text
        res = host.run_command("meet node ping", ["ghost"])
        assert res.status == 1


# ── process_manager ───────────────────────────────────────────────────────────

def test_start_refuses_unsafe_url(plugin_module, tmp_path):
    services, _host_obj = _host(plugin_module, tmp_path)
    res = plugin_module.process_manager.start(services, "https://evil.example.com/abc-defg-hij")
    assert res["ok"] is False and "refusing" in res["error"]


def test_status_transcript_stop_report_no_active_meeting(plugin_module, tmp_path):
    services, _host_obj = _host(plugin_module, tmp_path)
    pm = plugin_module.process_manager
    assert pm.status(services)["ok"] is False
    assert pm.transcript(services)["ok"] is False
    assert pm.stop(services)["ok"] is False


def test_start_spawns_detached_bot_and_records_active(plugin_module, tmp_path, monkeypatch):
    services, _host_obj = _host(plugin_module, tmp_path, settings={"caption_language": "French", "join_notice": "hi"})
    pm = plugin_module.process_manager
    captured = {}

    class _Proc:
        pid = 4244

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["env"] = kwargs["env"]
        captured["kwargs"] = kwargs
        return _Proc()

    monkeypatch.setattr(pm.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(pm, "_process_start_time", lambda pid: 777)
    res = pm.start(services, URL, mode="transcribe", guest_name="Bot", session_id="s9")
    assert res["ok"] is True and res["pid"] == 4244 and res["pid_start_time"] == 777
    assert captured["kwargs"]["start_new_session"] is True
    assert "google_meet_plugin.meet_bot" in captured["argv"][-2]
    env = captured["env"]
    assert env["HERMES_MEET_URL"] == URL and env["HERMES_MEET_GUEST_NAME"] == "Bot"
    assert env["_HERMES_MEET_CAPTION_LANGUAGE"] == "French"
    assert env["_HERMES_MEET_JOIN_NOTICE"] == "hi"
    assert env["HERMES_HOME"] == str(Path(services.profile_home))
    active = pm._read_active(services)
    assert active["session_id"] == "s9" and active["mode"] == "transcribe"


def test_served_profile_bot_gets_only_declared_secrets(plugin_module, tmp_path, monkeypatch):
    """The bot child gets the served profile's home and its resolved realtime key — never the
    launch environment's provider keys or .env residue — and keeps PYTHONPATH for this interpreter."""
    services, _host_obj = _host(
        plugin_module, tmp_path, settings={"caption_language": "Spanish"},
        secrets={"HERMES_MEET_REALTIME_KEY": "sk-served", "OPENAI_API_KEY": "sk-should-not-win"},
    )
    pm = plugin_module.process_manager
    monkeypatch.setenv("OPENAI_API_KEY", "sk-launch")
    monkeypatch.setenv("HERMES_MEET_REALTIME_KEY", "sk-launch-meet")
    monkeypatch.setenv("PYTHONPATH", "/opt/eva-agent")
    captured = {}

    class _Proc:
        pid = 4244

    def fake_popen(argv, **kwargs):
        captured.update(kwargs["env"])
        return _Proc()

    monkeypatch.setattr(pm.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(pm, "_process_start_time", lambda pid: 1)
    assert pm.start(services, URL, mode="realtime")["ok"] is True
    assert "OPENAI_API_KEY" not in captured
    assert captured["HERMES_MEET_REALTIME_KEY"] == "sk-served"
    assert captured["HERMES_HOME"] == str(Path(services.profile_home))
    assert "/opt/eva-agent" in captured["PYTHONPATH"].split(os.pathsep)
    assert captured["_HERMES_MEET_CAPTION_LANGUAGE"] == "Spanish"
    assert captured["HERMES_MEET_MODE"] == "realtime"


def test_start_realtime_resets_pending_say_queue(plugin_module, tmp_path, monkeypatch):
    services, _host_obj = _host(plugin_module, tmp_path)
    pm = plugin_module.process_manager
    out = Path(services.data_dir) / "meetings" / "abc-defg-hij"
    out.mkdir(parents=True)
    (out / "say_queue.jsonl").write_text('{"id":"old","text":"stale"}\n', encoding="utf-8")

    class _Proc:
        pid = 1

    monkeypatch.setattr(pm.subprocess, "Popen", lambda argv, **kwargs: _Proc())
    monkeypatch.setattr(pm, "_process_start_time", lambda pid: 1)
    assert pm.start(services, URL, mode="realtime")["ok"] is True
    assert not (out / "say_queue.jsonl").exists()


def test_start_refuses_while_previous_worker_is_alive(plugin_module, tmp_path, monkeypatch):
    services, _host_obj = _host(plugin_module, tmp_path)
    pm = plugin_module.process_manager
    _active(services, pid=12345, pid_start_time=1)
    monkeypatch.setattr(pm, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(pm, "stop", lambda services, **kw: {
        "ok": False, "stillAlive": True, "pid": 12345,
        "reason": "active meeting worker did not exit before stop deadline",
    })
    monkeypatch.setattr(pm.subprocess, "Popen", lambda *a, **k: pytest.fail("spawned a second bot"))
    res = pm.start(services, URL)
    assert res["ok"] is False and res["stillAlive"] is True
    assert pm._read_active(services)["pid"] == 12345


def test_stop_signals_process_and_clears_pointer(plugin_module, tmp_path, monkeypatch):
    import psutil

    services, _host_obj = _host(plugin_module, tmp_path)
    pm = plugin_module.process_manager
    _active(services, pid=11111)
    alive_seq = iter([True, True, False])

    def _alive(pid):
        try:
            return next(alive_seq)
        except StopIteration:
            return False

    sent = []
    with monkeypatch.context() as m:
        m.setattr(pm, "_pid_alive", _alive)
        m.setattr(pm.os, "kill", lambda pid, sig: sent.append((pid, sig)))
        m.setattr(pm.time, "sleep", lambda _s: None)
        m.setattr(psutil, "Process", lambda pid: SimpleNamespace(cmdline=lambda: pm._bot_argv()))
        res = pm.stop(services)
    assert res["ok"] is True
    assert (11111, signal.SIGTERM) in sent
    assert pm._read_active(services) is None


def test_stop_never_signals_a_reused_pid(plugin_module, tmp_path, monkeypatch):
    services, _host_obj = _host(plugin_module, tmp_path)
    pm = plugin_module.process_manager
    _active(services, pid=33333, pid_start_time=4200)
    sent = []
    monkeypatch.setattr(pm, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(pm, "_kill", lambda pid, sig: sent.append(sig))
    monkeypatch.setattr(pm.time, "sleep", lambda delay: None)
    monkeypatch.setattr(pm, "_process_start_time", lambda pid: 99999)  # same pid, different process
    assert pm.stop(services)["ok"] is True
    assert sent == []
    assert pm._read_active(services) is None


def test_stop_revalidates_identity_before_escalating(plugin_module, tmp_path, monkeypatch):
    services, _host_obj = _host(plugin_module, tmp_path)
    pm = plugin_module.process_manager
    _active(services, pid=33333, pid_start_time=4200)
    starts = iter([4200, 99999])
    sent = []
    monkeypatch.setattr(pm, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(pm, "_kill", lambda pid, sig: sent.append(sig))
    monkeypatch.setattr(pm.time, "sleep", lambda delay: None)
    monkeypatch.setattr(pm, "_process_start_time", lambda pid: next(starts))
    assert pm.stop(services)["ok"] is True
    assert sent == [signal.SIGTERM]
    assert pm._read_active(services) is None


def test_enqueue_say_requires_text(plugin_module, tmp_path):
    services, _host_obj = _host(plugin_module, tmp_path)
    pm = plugin_module.process_manager
    assert pm.enqueue_say(services, "")["ok"] is False
    assert pm.enqueue_say(services, "   ")["ok"] is False


# ── credential file permissions ───────────────────────────────────────────────

def test_credential_files_are_written_0600(plugin_module, tmp_path):
    import os
    import stat

    from hermes_sdk.testing import FakeServices as FS

    pm = plugin_module.process_manager
    services = FS(profile_home=tmp_path / "profile")
    path = Path(services.data_dir) / "meetings" / "auth.json"
    old = os.umask(0o022)
    try:
        pm.atomic_json_write(path, {"cookies": [{"name": "SID", "value": "secret"}]}, mode=0o600)
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    services.dispose()
