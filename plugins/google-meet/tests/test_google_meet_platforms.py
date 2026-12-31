"""Platform-gate tests: NetBSD/FreeBSD acceptance in tools, setup/install/auth CLI and the audio bridge."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

URL = "https://meet.google.com/abc-defg-hij"


def _host(plugin_module, tmp_path, **kwargs):
    services = FakeServices(profile_home=tmp_path / "profile", profile="default", **kwargs)
    return services, TestHost(plugin_module.plugin, services=services, plugin_id="google-meet")


def _patch_backend(plugin_module, monkeypatch, *, system, playwright=False, selenium=True,
                   chromium="/usr/pkg/bin/chromium", chromedriver="/usr/pkg/bin/chromedriver"):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd.platform, "system", lambda: system)
    monkeypatch.setattr(bd, "playwright_available", lambda: playwright)
    monkeypatch.setattr(bd, "selenium_available", lambda: selenium)
    monkeypatch.setattr(bd, "find_chromium", lambda: chromium)
    monkeypatch.setattr(bd, "find_chromedriver", lambda: chromedriver)


# ── tool availability ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("system", ["NetBSD", "FreeBSD"])
def test_tools_available_on_bsd_with_selenium_backend(plugin_module, tmp_path, monkeypatch, system):
    _patch_backend(plugin_module, monkeypatch, system=system, playwright=False, selenium=True)
    assert plugin_module.tools.check_meet_requirements() is True
    _services, host = _host(plugin_module, tmp_path)
    with host:
        for name in ("meet_join", "meet_status", "meet_transcript", "meet_leave", "meet_say"):
            assert host.is_tool_available(name) is True


def test_tools_unavailable_on_netbsd_without_selenium(plugin_module, tmp_path, monkeypatch):
    _patch_backend(plugin_module, monkeypatch, system="NetBSD", playwright=False, selenium=False)
    assert plugin_module.tools.check_meet_requirements() is False
    _services, host = _host(plugin_module, tmp_path)
    with host:
        assert host.is_tool_available("meet_join") is False


def test_tools_unavailable_on_netbsd_without_chromium(plugin_module, monkeypatch):
    _patch_backend(plugin_module, monkeypatch, system="NetBSD", chromium=None, chromedriver="/usr/pkg/bin/chromedriver")
    # selenium_available() is what actually checks the binaries; emulate its real rule here.
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd, "selenium_available", lambda: bool(bd.find_chromium() and bd.find_chromedriver()))
    assert plugin_module.tools.check_meet_requirements() is False


def test_join_prerequisites_error_names_the_netbsd_fix(plugin_module, tmp_path, monkeypatch):
    _patch_backend(plugin_module, monkeypatch, system="NetBSD", playwright=False, selenium=False)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_join", {"url": URL})
    assert isinstance(out, ToolError)
    assert "eva meet install" in out.message
    assert "pkgin install chromium" in out.message


def test_tools_available_on_linux_via_playwright(plugin_module, monkeypatch):
    _patch_backend(plugin_module, monkeypatch, system="Linux", playwright=True, selenium=False)
    assert plugin_module.tools.check_meet_requirements() is True


def test_tools_available_on_macos_windows_via_playwright(plugin_module, monkeypatch):
    for system in ("Darwin", "Windows"):
        _patch_backend(plugin_module, monkeypatch, system=system, playwright=True, selenium=False)
        assert plugin_module.tools.check_meet_requirements() is True


# ── `eva meet setup` ──────────────────────────────────────────────────────────

def test_meet_setup_reports_netbsd_selenium_backend(plugin_module, tmp_path, monkeypatch):
    _patch_backend(plugin_module, monkeypatch, system="NetBSD", playwright=False, selenium=True)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet setup", [])
    assert res.status == 0
    assert "platform       : NetBSD  [ok]" in res.text
    assert "browser backend: selenium" in res.text
    assert "chromium       : ok (/usr/pkg/bin/chromium; chromedriver /usr/pkg/bin/chromedriver)" in res.text
    assert "ready. Join a meeting" in res.text


def test_meet_setup_freebsd_missing_selenium_is_not_ready(plugin_module, tmp_path, monkeypatch):
    _patch_backend(plugin_module, monkeypatch, system="FreeBSD", playwright=False, selenium=False,
                   chromium=None, chromedriver=None)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet setup", [])
    assert res.status == 1
    assert "platform       : FreeBSD  [ok]" in res.text
    assert "browser backend: none available" in res.text
    assert "not ready yet" in res.text


# ── `eva meet install` (NetBSD/FreeBSD) ───────────────────────────────────────

def _patch_install_env(plugin_module, monkeypatch, *, system, chromium, chromedriver, calls):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd.platform, "system", lambda: system)
    monkeypatch.setattr(plugin_module.cli, "_root_prefix", lambda: [])
    monkeypatch.setattr(plugin_module.cli.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(bd, "find_chromium", lambda: chromium["path"])
    monkeypatch.setattr(bd, "find_chromedriver", lambda: chromedriver["path"])
    monkeypatch.setattr(plugin_module.cli.shutil, "which", lambda _name: None)

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if "chromium" in cmd:
            chromium["path"] = f"/usr/pkg/bin/{'chromium'}"
            chromedriver["path"] = f"/usr/pkg/bin/{'chromedriver'}"
        if "pulseaudio" in cmd:
            pass
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(plugin_module.cli.subprocess, "run", fake_run)


def test_meet_install_netbsd_installs_chromium_with_pkgin(plugin_module, tmp_path, monkeypatch):
    chromium, chromedriver = {"path": None}, {"path": None}
    calls: list[list[str]] = []
    _patch_install_env(plugin_module, monkeypatch, system="NetBSD", chromium=chromium,
                       chromedriver=chromedriver, calls=calls)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", ["--yes"])
    assert res.status == 0
    assert calls == [["pkgin", "install", "-y", "chromium"]]
    assert "pkgin install chromium" in res.text
    assert "ok (chromium: /usr/pkg/bin/chromium; chromedriver: /usr/pkg/bin/chromedriver)" in res.text
    assert "done. verify with: eva meet setup" in res.text


def test_meet_install_freebsd_installs_chromium_and_chromedriver_with_pkg(plugin_module, tmp_path, monkeypatch):
    chromium, chromedriver = {"path": None}, {"path": None}
    calls: list[list[str]] = []
    _patch_install_env(plugin_module, monkeypatch, system="FreeBSD", chromium=chromium,
                       chromedriver=chromedriver, calls=calls)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", ["--yes"])
    assert res.status == 0
    assert calls == [["pkg", "install", "-y", "chromium", "chromedriver"]]
    assert "pkg install chromium chromedriver" in res.text


def test_meet_install_netbsd_missing_python_dependencies(plugin_module, tmp_path, monkeypatch):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd.platform, "system", lambda: "NetBSD")
    monkeypatch.setattr(plugin_module.cli.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(plugin_module.cli.subprocess, "run",
                        lambda *a, **k: pytest.fail("no install before deps are present"))
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", [])
    assert res.status == 1
    assert "missing: selenium, websockets" in res.text


def test_meet_install_netbsd_with_browser_present_skips_package_manager(plugin_module, tmp_path, monkeypatch):
    calls: list[list[str]] = []
    _patch_install_env(plugin_module, monkeypatch, system="NetBSD", chromium={"path": "/usr/pkg/bin/chromium"},
                       chromedriver={"path": "/usr/pkg/bin/chromedriver"}, calls=calls)
    monkeypatch.setattr(plugin_module.cli.subprocess, "run",
                        lambda *a, **k: pytest.fail("package manager must not run when Chromium is present"))
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", [])
    assert res.status == 0
    assert "already installed" in res.text
    assert "skipped (pass --realtime" in res.text
    assert calls == []


def test_meet_install_netbsd_realtime_yes_installs_pulseaudio(plugin_module, tmp_path, monkeypatch):
    chromium = {"path": "/usr/pkg/bin/chromium"}
    chromedriver = {"path": "/usr/pkg/bin/chromedriver"}
    calls: list[list[str]] = []
    _patch_install_env(plugin_module, monkeypatch, system="NetBSD", chromium=chromium,
                       chromedriver=chromedriver, calls=calls)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", ["--realtime", "--yes"])
    assert res.status == 0
    assert calls == [["pkgin", "install", "-y", "pulseaudio"]]
    assert "pkgin install pulseaudio" in res.text
    assert "PulseAudio" in res.text


def test_meet_install_netbsd_realtime_without_yes_skips_when_not_interactive(plugin_module, tmp_path, monkeypatch):
    calls: list[list[str]] = []
    _patch_install_env(plugin_module, monkeypatch, system="NetBSD", chromium={"path": "/usr/pkg/bin/chromium"},
                       chromedriver={"path": "/usr/pkg/bin/chromedriver"}, calls=calls)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", ["--realtime"])
    assert res.status == 0
    assert calls == []
    assert "skipped (you can run it manually later)" in res.text


# ── `eva meet auth` with the Selenium backend ─────────────────────────────────

def test_meet_auth_saves_storage_state_via_selenium_backend(plugin_module, tmp_path, monkeypatch):
    bd = plugin_module.browser_driver
    _patch_backend(plugin_module, monkeypatch, system="NetBSD", playwright=False, selenium=True)
    monkeypatch.setattr(plugin_module.cli, "_sign_in_browser", lambda backend: "/usr/pkg/bin/chromium")
    monkeypatch.setattr(plugin_module.cli.time, "sleep", lambda _s: None)

    class _FakeContext:
        def storage_state(self):
            return {"cookies": [{"name": "SID", "value": "secret-cookie", "domain": ".google.com",
                                 "path": "/"}], "origins": []}

    class _FakeBrowser:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def new_context(self):
            return _FakeContext()

    launched: dict = {}

    def fake_launch(**kwargs):
        launched.update(kwargs)
        return _FakeBrowser()

    monkeypatch.setattr(bd, "launch", fake_launch)

    class _Window:
        def poll(self):
            return 0  # the window already closed

        def wait(self, timeout=None):
            return 0

    popen_calls: list[list[str]] = []
    monkeypatch.setattr(plugin_module.cli.subprocess, "Popen",
                        lambda argv, **kw: popen_calls.append(list(argv)) or _Window())
    services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet auth", [])
        auth_path = Path(services.data_dir) / "meetings" / "auth.json"
        data = json.loads(auth_path.read_text(encoding="utf-8"))
    assert res.status == 0 and "saved to" in res.text
    assert "secret-cookie" not in res.text
    assert launched["user_data_dir"] and launched["headless"] is True
    assert any(a.startswith("--user-data-dir=") for a in popen_calls[0])
    assert data["cookies"][0]["name"] == "SID" and data["cookies"][0]["domain"] == ".google.com"


def test_meet_auth_without_backend_reports_actionable_reason(plugin_module, tmp_path, monkeypatch):
    _patch_backend(plugin_module, monkeypatch, system="NetBSD", playwright=False, selenium=False,
                   chromium=None, chromedriver=None)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet auth", [])
    assert res.status == 1
    assert "pkgin install chromium" in res.text


# ── audio bridge + child env ──────────────────────────────────────────────────

@pytest.mark.parametrize("system, tag", [("NetBSD", "netbsd"), ("FreeBSD", "freebsd")])
def test_audio_bridge_uses_pactl_on_bsd(plugin_module, system, tag):
    ab = plugin_module.audio_bridge
    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        result = MagicMock()
        result.stdout = "42\n" if "module-null-sink" in argv else "43\n"
        result.stderr = ""
        result.returncode = 0
        return result

    with patch.object(ab.platform, "system", return_value=system), \
            patch.object(ab.subprocess, "run", side_effect=fake_run):
        info = ab.AudioBridge().setup()
    assert info["platform"] == tag
    assert info["device_name"] == "hermes_meet_src" and info["write_target"] == "hermes_meet_sink"
    assert info["module_ids"] == [42, 43]
    assert calls[0][:2] == ["pactl", "load-module"] and "module-null-sink" in calls[0]
    assert any(a.startswith("sink_name=hermes_meet_sink") for a in calls[0])


def test_child_env_keeps_browser_backend_overrides(plugin_module, tmp_path, monkeypatch):
    pm = plugin_module.process_manager
    for name in ("EVA_MEET_BROWSER_BACKEND", "EVA_MEET_CHROME", "EVA_MEET_CHROMEDRIVER",
                 "EVA_MEET_CHROME_NO_SANDBOX"):
        assert name in pm._CHILD_ENV_KEEP
    monkeypatch.setenv("EVA_MEET_CHROME", "/usr/pkg/bin/chromium")
    services = FakeServices(profile_home=tmp_path / "profile")
    try:
        env = pm._child_env(services)
    finally:
        services.dispose()
    assert env["EVA_MEET_CHROME"] == "/usr/pkg/bin/chromium"
    assert env["HERMES_HOME"] == str(tmp_path / "profile")


# ── Adamantium (FreeBSD-based, adam CLI, signed app catalog) ─────────────────

def test_adamantium_detection_and_system_package_hint(plugin_module, monkeypatch):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd.sys, "platform", "netbsd11")
    assert bd.is_adamantium() is False
    monkeypatch.setattr(bd.platform, "system", lambda: "FreeBSD")
    monkeypatch.setattr(bd.sys, "platform", "freebsd16")
    monkeypatch.setattr(bd.shutil, "which", lambda name: "/usr/local/bin/adam" if name == "adam" else None)
    assert bd.is_adamantium() is True
    hint = bd.system_package_hint("chromium", "chromedriver")
    assert hint.startswith("sudo adam apps install chromium")
    assert "pkg install chromium chromedriver" in hint
    monkeypatch.setattr(bd.shutil, "which", lambda _name: None)
    assert bd.is_adamantium() is False
    assert bd.system_package_hint("chromium", "chromedriver") == "pkg install chromium chromedriver"
    monkeypatch.setattr(bd.platform, "system", lambda: "NetBSD")
    assert bd.system_package_hint("chromium") == "pkgin install chromium"


def test_meet_install_on_adamantium_points_at_the_app_catalog(plugin_module, tmp_path, monkeypatch):
    chromium, chromedriver = {"path": None}, {"path": None}
    calls: list[list[str]] = []
    _patch_install_env(plugin_module, monkeypatch, system="FreeBSD", chromium=chromium,
                       chromedriver=chromedriver, calls=calls)
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd.sys, "platform", "freebsd16")
    monkeypatch.setattr(plugin_module.cli.shutil, "which",
                        lambda name: "/usr/local/bin/adam" if name == "adam" else None)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        res = host.run_command("meet install", ["--yes"])
    assert res.status == 1
    assert calls == []  # never runs the FreeBSD pkg manager on Adamantium
    assert "sudo adam apps install chromium" in res.text
    assert "still missing" in res.text


def test_join_prerequisites_on_adamantium_names_the_catalog_fix(plugin_module, tmp_path, monkeypatch):
    _patch_backend(plugin_module, monkeypatch, system="FreeBSD", playwright=False, selenium=False,
                   chromium=None, chromedriver=None)
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd.sys, "platform", "freebsd16")
    monkeypatch.setattr(bd.shutil, "which", lambda name: "/usr/local/bin/adam" if name == "adam" else None)
    _services, host = _host(plugin_module, tmp_path)
    with host:
        out = host.call_tool("meet_join", {"url": URL})
    assert isinstance(out, ToolError)
    assert "sudo adam apps install chromium" in out.message
    assert "pkg install chromium chromedriver" in out.message
