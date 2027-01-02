"""The Obsidian plugin's SDK declarations, bundled skill files and manifest."""

from __future__ import annotations

import re

import pytest

from conftest import ROOT, plugin_module

EXPECTED_SKILLS = (
    "obsidian-cli",
    "obsidian-markdown",
    "obsidian-bases",
    "json-canvas",
    "obsidian-headless",
    "defuddle",
    "knap",
)

REFERENCE_FILES = (
    "skills/obsidian-markdown/references/PROPERTIES.md",
    "skills/obsidian-markdown/references/EMBEDS.md",
    "skills/obsidian-markdown/references/CALLOUTS.md",
    "skills/obsidian-bases/references/FUNCTIONS_REFERENCE.md",
    "skills/json-canvas/references/EXAMPLES.md",
)


def _skills():
    return [ext for ext in plugin_module.plugin.extensions if type(ext).__name__ == "Skill"]


def _frontmatter(path):
    import hermes_yaml

    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path} has no frontmatter"
    end = text.find("\n---\n", 4)
    assert end != -1, f"{path} frontmatter is not closed"
    return hermes_yaml.safe_load(text[4:end])


def test_plugin_exposes_sdk_declarations_only():
    from hermes_sdk import Plugin

    assert isinstance(plugin_module.plugin, Plugin)
    assert not hasattr(plugin_module, "register")
    assert dict(plugin_module.plugin.declarations()) == {
        "provides_tools": [],
        "provides_middleware": [],
        "provides_hooks": [],
    }
    assert len(plugin_module.plugin.extensions) == len(EXPECTED_SKILLS)
    assert all(type(ext).__name__ == "Skill" for ext in plugin_module.plugin.extensions)


def test_all_seven_skills_registered_with_relative_paths(plugin_root):
    skills = _skills()
    assert [skill.name for skill in skills] == list(EXPECTED_SKILLS)
    assert len({skill.name for skill in skills}) == len(EXPECTED_SKILLS)
    assert all(":" not in skill.name for skill in skills)
    for skill in skills:
        assert not skill.path.is_absolute()
        assert skill.path.as_posix() == f"skills/{skill.name}/SKILL.md"
        resolved = skill.resolve(plugin_root)
        assert resolved.is_file()
        assert resolved.is_relative_to(plugin_root.resolve())
        frontmatter = _frontmatter(resolved)
        assert frontmatter["name"] == skill.name
        assert isinstance(frontmatter.get("description"), str)
        assert len(frontmatter["description"]) > 40


def test_reference_files_and_relative_links_exist(plugin_root):
    for relative in REFERENCE_FILES:
        path = plugin_root / relative
        assert path.is_file() and path.stat().st_size > 0, relative
    link = re.compile(r"\]\((references/[^)\s]+)\)")
    for name in EXPECTED_SKILLS:
        skill_dir = plugin_root / "skills" / name
        text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        for target in link.findall(text):
            assert (skill_dir / target).is_file(), f"{name}: broken link {target}"


def test_skill_files_have_no_host_agent_leftovers(plugin_root):
    bad = []
    for path in sorted((plugin_root / "skills").rglob("*")):
        if path.is_file() and re.search(r"(?i)hermes", path.read_text(encoding="utf-8")):
            bad.append(path.relative_to(plugin_root).as_posix())
    assert bad == []


def test_manifest_matches_sdk_declarations():
    import hermes_yaml

    manifest = hermes_yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    declarations = plugin_module.plugin.declarations()
    assert manifest["name"] == "obsidian"
    assert manifest["label"] == "Obsidian"
    assert str(manifest["version"]) == "1.3.1"
    assert manifest["author"] == "Akita Labs"
    assert manifest["license"] == "MIT"
    assert manifest["homepage"] == (
        "https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/obsidian"
    )
    assert manifest["requires_hermes"] == ">=1.1.0"
    for key in ("provides_tools", "provides_hooks", "provides_middleware"):
        assert manifest.get(key, []) == declarations[key] == []
    assert not manifest.get("requires_env")
    assert not manifest.get("optional_env")
    description = manifest["description"]
    assert description.startswith(
        "Notes, linked pages, and canvases in a local Obsidian vault"
    )
    for phrase in (
        "Obsidian Flavored Markdown",
        "JSON Canvas",
        "Obsidian CLI",
        "Obsidian Headless",
        "Defuddle",
        "Knap",
        "re-authored for Eva",
        "no upstream skill text or scripts are included",
        "controls the running Obsidian desktop app",
        "read, write, move and delete notes",
        "signs in to the Obsidian account",
        "syncs or publishes vaults",
        "fetches the web pages",
        "not bundled",
        "ask before installing them from npm",
    ):
        assert phrase in description, phrase
    # Clean-room rewrite: no adapted-from attribution remains in shipped text.
    assert "obsidianmd/obsidian-skills" not in description
    assert "Steph Ango" not in description
    for rel in [*(f"skills/{name}/SKILL.md" for name in EXPECTED_SKILLS), *REFERENCE_FILES, "README.md"]:
        shipped = (ROOT / rel).read_text(encoding="utf-8")
        assert "obsidianmd/obsidian-skills" not in shipped, rel
        assert "Steph Ango" not in shipped, rel
        assert "kepano" not in shipped, rel


def test_license_is_the_original_mit_license():
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert license_text.startswith("MIT License\n\nCopyright (c) 2026 Steph Ango (@kepano)\n")


def test_plugin_loads_in_offline_test_host(host, plugin):
    assert host.disposed is False
    assert host.plugin is plugin
    assert host.services.to_services().profile == "default"
    with pytest.raises(KeyError):
        host.run_command("obsidian")
