"""Manifest, packaging and documentation checks for comms-digest."""

from __future__ import annotations

from pathlib import Path

import yaml
from conftest import ROOT


def _manifest() -> dict:
    return yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))


def test_manifest_identity_and_disclosure():
    manifest = _manifest()
    assert manifest["name"] == "comms-digest"
    assert manifest["label"] == "Comms Digest"
    assert manifest["version"] == "0.1.1"
    assert manifest["author"] == "Akita Labs"
    assert manifest["license"] == "MIT"
    assert manifest["kind"] == "standalone"
    assert manifest["manifest_version"] == 2
    assert manifest["homepage"] == "https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/comms-digest"
    assert manifest["requires_hermes"] == ">=1.1.0"
    assert "platforms" not in manifest  # omitted means every supported OS
    description = manifest["description"]
    assert "digest_build" in description and "digest_write" in description
    assert "digest_latest" in description and "digest_sources" in description
    assert "export files" in description
    assert "network" in description and "subprocesses" in description
    assert "policy" in description and "data_dir" in description


def test_manifest_config_schema_defaults():
    manifest = _manifest()
    schema = manifest["config_schema"]
    assert set(schema) == {"lookback_days", "max_items", "title"}
    assert schema["lookback_days"]["type"] == "int" and schema["lookback_days"]["default"] == 1
    assert schema["max_items"]["type"] == "int" and schema["max_items"]["default"] == 200
    assert schema["title"]["type"] == "str" and schema["title"]["default"] == "Comms digest"
    for entry in schema.values():
        assert entry["label"] and entry["description"]
    assert "optional_env" not in manifest and "requires_env" not in manifest


def test_manifest_provides_tools_match_registrations(plugin_module):
    manifest = _manifest()
    tool_names = {tool.name for tool in plugin_module.plugin.tools}
    assert set(manifest["provides_tools"]) == tool_names
    assert set(tool_names) == {"digest_build", "digest_write", "digest_latest", "digest_sources"}
    assert manifest.get("provides_hooks") == []
    assert manifest.get("provides_middleware") == []
    assert set(manifest["tags"]) >= {"comms", "digest", "briefing", "meetings"}


def test_packaging_files_present():
    for name in ("README.md", "LICENSE", ".gitignore", "pyproject.toml", "__init__.py", "plugin.yaml"):
        path = ROOT / name
        assert path.is_file() and path.stat().st_size > 0, f"missing {name}"
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert license_text.startswith("MIT License")
    assert "Akita Labs" in license_text
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for pattern in ("__pycache__/", "*.pyc", ".pytest_cache/", "uv.lock", ".venv/"):
        assert pattern in gitignore
    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "eva-comms-digest"' in pyproject_text
    assert 'dependencies = []' in pyproject_text
    assert 'requires-python = ">=3.11"' in pyproject_text


def test_readme_documents_every_surface():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in (
        "comms-digest",
        "digest_build",
        "digest_write",
        "digest_latest",
        "digest_sources",
        "eva digest build",
        "eva digest show",
        "eva digest sources",
        "lookback_days",
        "max_items",
        "Disclosure",
        "MIT",
    ):
        assert needle in readme, f"README missing {needle!r}"


def test_no_nul_bytes_and_all_modules_parse():
    import ast

    for path in sorted(ROOT.rglob("*.py")):
        data = path.read_bytes()
        assert b"\x00" not in data, f"NUL bytes in {path}"
        ast.parse(data.decode("utf-8"), filename=str(path))