"""SDK declarations and CLI behaviour, driven through TestHost with offline fakes."""

import json
from pathlib import Path

import pytest

from hermes_sdk import CliResult
from hermes_sdk.commands import CliCommand, Skill
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError
from zfixture import ZoteroFixture
from zotcore import tools
from zotcore.settings import Settings
from zotcore.skill import SKILL_DESCRIPTION, SKILL_NAME

TOOLS = {"zotero_status", "zotero_search", "zotero_read", "zotero_sync"}
CLI = {"zotero", "zotero doctor", "zotero snapshot", "zotero sync"}


def make_host(module, tmp_path, settings=None):
    services = FakeServices(profile_home=tmp_path, profile="default", settings=settings or {})
    return services, TestHost(module.plugin, services=services, plugin_id="zotero")


def test_declares_tools_cli_and_skill(plugin_module):
    assert {t.name for t in plugin_module.plugin.tools} == TOOLS
    assert {t.toolset for t in plugin_module.plugin.tools} == {"zotero"}
    assert {t.emoji for t in plugin_module.plugin.tools} == {"📚"}
    extensions = plugin_module.plugin.extensions
    assert {e.name for e in extensions if isinstance(e, CliCommand)} == CLI
    skills = [e for e in extensions if isinstance(e, Skill)]
    assert [(s.name, s.description) for s in skills] == [(SKILL_NAME, SKILL_DESCRIPTION)]
    assert skills[0].resolve(Path(__file__).resolve().parents[1]).name == "SKILL.md"


def test_sdk_tool_descriptions_match_the_core_specs(plugin_module):
    expected = {spec.name: spec.description for spec in tools.tool_specs(Settings)}
    assert {t.name: t.description for t in plugin_module.plugin.tools} == expected
    assert all("Zotero" in t.description[:60] and len(t.description) <= 1024 for t in plugin_module.plugin.tools)


def test_tool_setting_is_read_at_call_time(plugin_module, tmp_path):
    services, host = make_host(plugin_module, tmp_path)
    with host:
        data = json.loads(host.call_tool("zotero_status", {}))
        assert data["ok"] is True and data["settings"]["sync_batch_items"] == 200
        host.services.settings.set("sync_batch_items", 321)
        data = json.loads(host.call_tool("zotero_status", {}))
        assert data["settings"]["sync_batch_items"] == 321
        # zotero_status tolerates unknown arguments, like the original handler.
        assert json.loads(host.call_tool("zotero_status", {"junk": 1}))["ok"] is True


def test_tool_arguments_are_validated_by_the_sdk(plugin_module, tmp_path):
    _services, host = make_host(plugin_module, tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("zotero_read", {})  # key is required
        with pytest.raises(ArgumentError):
            host.call_tool("zotero_search", {"limit": {"bad": 1}})
        with pytest.raises(ArgumentError):
            host.call_tool("zotero_read", {"key": "ABC", "mode": "pdf"})
        # mode stays case-insensitive: it reaches the handler, which reports no_index.
        data = json.loads(host.call_tool("zotero_read", {"key": "ABC12345", "mode": "Annotations"}))
        assert data["ok"] is False and data["error"]["code"] == "no_index"


def test_cli_doctor(plugin_module, tmp_path):
    services, host = make_host(
        plugin_module, tmp_path, settings={"zotero_data_dir": str(tmp_path / "missing")}
    )
    with host:
        result = host.run_command("zotero doctor")
    assert isinstance(result, CliResult) and result.status == 0
    assert "zotero" in result.text and plugin_module.__version__ in result.text
    assert "Zotero data directory:" in result.text
    assert "plugins.entries.zotero.settings" in result.text


def test_cli_without_subcommand_prints_help(plugin_module, tmp_path):
    _services, host = make_host(plugin_module, tmp_path)
    with host:
        result = host.run_command("zotero")
    assert isinstance(result, CliResult) and result.status == 0
    assert {"doctor", "snapshot", "sync"} <= set(result.text.replace(",", " ").split())


def test_cli_snapshot_and_sync_through_sdk(plugin_module, tmp_path):
    z = ZoteroFixture(tmp_path / "Zotero")
    item = z.add_item("PAPER001", fields={"title": "Ferroptosis in adipocytes"})
    z.add_attachment(item, "PDFP0001", ft_text="Ferroptosis is an iron-dependent cell death.\n\n" * 8)
    z.close()
    services, host = make_host(
        plugin_module, tmp_path, settings={"zotero_data_dir": str(z.data_dir)}
    )
    data_dir = services.data_dir
    with host:
        snap = host.run_command("zotero snapshot")
        assert snap.status == 0 and "Snapshot written" in snap.text
        assert (data_dir / "snapshot" / "current" / "zotero.sqlite").is_file()

        result = host.run_command("zotero sync")
        assert result.status == 0
        assert "Sync: indexed 1," in result.text and "Index: 1 items" in result.text
        assert (data_dir / "index.sqlite").is_file()

        status = json.loads(host.call_tool("zotero_status", {}))
        assert status["ready"] is True and status["index"]["items"] == 1
        found = json.loads(host.call_tool("zotero_search", {"query": "ferroptosis adipocytes"}))
        assert found["ok"] is True
        assert [h["key"] for h in found["hits"]] == ["PAPER001"]
        read = json.loads(host.call_tool("zotero_read", {"key": "PAPER001", "mode": "text"}))
        assert read["ok"] is True and "iron-dependent" in read["text"]
        assert read["citation"]["source"] == "index"  # Zotero is not running here


def test_cli_reports_a_missing_zotero_directory(plugin_module, tmp_path):
    services, host = make_host(
        plugin_module, tmp_path, settings={"zotero_data_dir": str(tmp_path / "missing")}
    )
    with host:
        snap = host.run_command("zotero snapshot")
        sync = host.run_command("zotero sync")
    assert snap.status == 2 and "eva zotero doctor" in snap.text
    assert sync.status == 2 and "eva zotero doctor" in sync.text
