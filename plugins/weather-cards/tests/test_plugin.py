"""Offline SDK checks for the native weather-cards plugin (no network, no real Eva home)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from hermes_sdk import Plugin
from hermes_sdk.commands import Skill
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "weather-cards" / "SKILL.md"
SCRIPTS = ROOT / "skills" / "weather-cards" / "scripts"
SCRIPT = SCRIPTS / "weather_card.py"
TEMPLATE = SCRIPTS / "card.html"
SCRIPT_MODULES = {"weather_card.py", "open_meteo_client.py", "forecast_model.py", "card_renderer.py"}
STDLIB_IMPORTS = {
    "__future__",
    "argparse",
    "dataclasses",
    "datetime",
    "html",
    "json",
    "math",
    "pathlib",
    "sys",
    "urllib",
}
SIBLING_IMPORTS = {"card_renderer", "forecast_model", "open_meteo_client"}


def _manifest_text() -> str:
    return (ROOT / "plugin.yaml").read_text(encoding="utf-8")


def _field(name: str) -> str:
    match = re.search(rf"(?m)^{re.escape(name)}:[ \t]*(.+)$", _manifest_text())
    assert match, f"plugin.yaml is missing {name}"
    return match.group(1).strip().strip('"').strip("'")


def test_plugin_exports_an_sdk_plugin_with_only_a_skill(plugin_module):
    plugin = plugin_module.plugin
    assert isinstance(plugin, Plugin)
    assert plugin.tools == ()
    assert plugin.subscriptions == ()
    assert plugin.wrappers == ()
    assert plugin.platforms == ()
    assert plugin.endpoints == ()
    assert plugin.surfaces == ()
    assert plugin.blueprints == ()
    assert plugin.providers == ()
    assert plugin.provider_factories == ()
    assert plugin.model_factories == ()
    assert plugin.speech_factories == ()
    assert plugin.initializer is None
    assert plugin.declarations() == {
        "provides_tools": [],
        "provides_middleware": [],
        "provides_hooks": [],
    }
    assert len(plugin.extensions) == 1
    assert isinstance(plugin.extensions[0], Skill)


def test_skill_registered_with_expected_name_path_and_files(plugin_module):
    skills = [extension for extension in plugin_module.plugin.extensions if isinstance(extension, Skill)]
    assert len(skills) == 1
    skill = skills[0]
    assert skill.name == "weather-cards"
    assert skill.path == Path("skills/weather-cards/SKILL.md")
    assert "Open-Meteo" in skill.description and "card" in skill.description
    assert skill.resolve(ROOT) == SKILL.resolve()
    assert SKILL.is_file()
    assert SCRIPT.is_file()
    assert TEMPLATE.is_file()
    for module_name in SCRIPT_MODULES:
        assert (SCRIPTS / module_name).is_file()


def test_skill_md_is_rebranded_for_eva_and_keeps_the_procedure():
    text = SKILL.read_text(encoding="utf-8")
    assert text.startswith("---\nname: weather-cards\n")
    assert "hermes" not in text.lower()
    assert "not a native Eva-enforced tool" in text
    assert "python3 scripts/weather_card.py" in text
    assert "::preview{file=" in text
    assert "geocoding-api.open-meteo.com/v1/search" in text
    assert "api.open-meteo.com/v1/forecast" in text
    assert "Do not remove Open-Meteo attribution." in text


def test_scripts_are_plain_python3_stdlib_with_eva_wording():
    imported = set()
    for module_name in sorted(SCRIPT_MODULES):
        source = (SCRIPTS / module_name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
        assert "hermes" not in source.lower(), module_name
        compile(source, str(SCRIPTS / module_name), "exec")
    assert imported <= STDLIB_IMPORTS | SIBLING_IMPORTS, (
        f"unexpected imports: {sorted(imported - STDLIB_IMPORTS - SIBLING_IMPORTS)}"
    )
    client_source = (SCRIPTS / "open_meteo_client.py").read_text(encoding="utf-8")
    assert "eva-weather-cards/1.1.1" in client_source


def test_manifest_matches_plugin_declarations_and_disclosure():
    text = _manifest_text()
    assert _field("name") == "weather-cards"
    assert _field("label") == "Weather Cards"
    assert _field("version") == "1.1.1"
    assert _field("author") == "Akita Labs"
    assert _field("license") == "MIT"
    assert _field("homepage") == "https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/weather-cards"
    assert _field("requires_hermes") == ">=1.1.0"
    assert _field("kind") == "standalone"
    assert "provides_tools: []" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "requires_env:" not in text
    assert "optional_env:" not in text
    normalized = " ".join(text.lower().split())
    for phrase in (
        "real open-meteo forecasts",
        "skills only",
        "geocoding-api.open-meteo.com",
        "api.open-meteo.com",
        "reads its bundled template",
        "writes chosen html and optional raw json",
        "no credential stores, telemetry, uploads, subprocesses",
        "not a native eva-enforced weather tool",
        "forecasts are not guarantees or severe-weather alerts",
    ):
        assert phrase in normalized, f"description is missing disclosure: {phrase!r}"


def test_testhost_loads_plugin_offline(plugin_module, tmp_path):
    host = TestHost(
        plugin_module.plugin,
        services=FakeServices(profile_home=tmp_path, profile="default"),
        plugin_id="weather-cards",
    )
    with host:
        assert not host.disposed
        assert host.echoed == []
        assert isinstance(plugin_module.plugin, Plugin)
        assert host.services.profile_home == tmp_path
    assert host.disposed
