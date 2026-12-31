"""Offline tests for the Soul Courier plugin (hermes_sdk TestHost, no subprocesses)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from hermes_sdk import CliResult
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]


def _plugin():
    spec = importlib.util.spec_from_file_location("soul_courier_plugin", ROOT / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _host(tmp_path):
    module = _plugin()
    services = FakeServices(profile_home=tmp_path, profile="default")
    return module, TestHost(module.plugin, services=services, plugin_id="soul-courier")


def test_status_starts_empty(tmp_path):
    _module, host = _host(tmp_path)
    with host:
        result = host.run_command("soul-courier status")
        assert isinstance(result, CliResult) and result.status == 0
        assert "Last export: none yet" in result.text
        assert "Targets: none" in result.text


def test_target_add_list_remove_round_trip(tmp_path):
    _module, host = _host(tmp_path)
    with host:
        added = host.run_command("soul-courier target add",
                                 ["nas", "rsync", "backup@nas:/srv/souls", "--port", "2222"])
        assert isinstance(added, CliResult) and added.status == 0
        listed = host.run_command("soul-courier target list")
        assert "nas\trsync\tbackup@nas:/srv/souls\tport 2222" in listed.text
        dup = host.run_command("soul-courier target add", ["nas", "local", "/tmp/x"])
        assert dup.status == 1
        removed = host.run_command("soul-courier target remove", ["nas"])
        assert removed.status == 0
        assert "No targets yet" in host.run_command("soul-courier target list").text


def test_unknown_target_errors(tmp_path):
    _module, host = _host(tmp_path)
    with host:
        assert host.run_command("soul-courier target remove", ["nope"]).status == 1
        assert host.run_command("soul-courier pull", ["nope"]).status == 1
        assert host.run_command("soul-courier send", ["nope"]).status == 1


def test_local_push_copies_the_archive(tmp_path):
    module, host = _host(tmp_path)
    folder = Path(host.services.data_dir) / "archives"
    folder.mkdir(parents=True)
    archive = folder / "eva-box-20260101-000000-soul.tar.gz"
    archive.write_bytes(b"sealed")
    dest = tmp_path / "usb"
    with host:
        host.run_command("soul-courier target add", ["usb", "local", str(dest)])
        result = host.run_command("soul-courier send", ["usb"])
        assert result.status == 0, result.text
        assert (dest / archive.name).read_bytes() == b"sealed"
        assert "copied to" in result.text


def test_key_command_shows_and_remembers_a_path_in_state(tmp_path):
    _module, host = _host(tmp_path)
    key = tmp_path / "my-seal.key"
    with host:
        assert host.run_command("soul-courier key").text.endswith("eva-soul.key")
        set_result = host.run_command("soul-courier key", [str(key)])
        assert set_result.status == 0 and str(key) in set_result.text
        assert host.services.state.get("key_file") == str(key)
        assert host.run_command("soul-courier key").text == f"Key file: {key}"


def test_settings_key_file_is_remembered_in_plugin_state(tmp_path):
    module = _plugin()
    services = FakeServices(profile_home=tmp_path, profile="default",
                            settings={"key_file": "/tmp/offbox.key"})
    host = TestHost(module.plugin, services=services, plugin_id="soul-courier")
    with host:
        shown = host.run_command("soul-courier key")
        assert shown.text == "Key file: /tmp/offbox.key"
        # remembered in state, which outlives `eva plugins remove`
        assert host.services.state.get("key_file") == "/tmp/offbox.key"
