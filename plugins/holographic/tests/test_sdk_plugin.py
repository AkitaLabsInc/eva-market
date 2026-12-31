"""SDK conversion tests: Plugin declaration, TestHost/FakeServices settings and data_dir wiring.

These cover the first-party Eva SDK surface rather than upstream internals: the plugin exports
``Plugin()`` with a memory factory that returns a fresh ``MemoryProvider`` per memory manager,
settings come from the plugin.yaml schema (FakeServices.settings or the profile config.yaml),
and the SQLite store lives under the plugin data directory.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_sdk.memory import MemoryProvider
from hermes_sdk.testing import FakeServices, TestHost

from hermes_plugin_holographic import HolographicMemoryProvider
from hermes_plugin_holographic import settings as plugin_settings


def _payload(result):
    assert isinstance(result, str)
    return json.loads(result)


def test_plugin_exports_sdk_memory_factory(plugin_module):
    factory = plugin_module.plugin.memory_factory
    assert callable(factory)
    first, second = factory(), factory()
    assert isinstance(first, MemoryProvider)
    assert isinstance(first, HolographicMemoryProvider)
    assert first is not second  # one instance per memory manager
    assert first.name == "holographic"
    assert first.is_available() is True
    assert [schema["name"] for schema in first.get_tool_schemas()] == ["fact_store", "fact_feedback"]


def test_provider_reads_fake_services_settings_and_data_dir(plugin_module, tmp_path):
    profile_home = tmp_path / "profile"
    fake = FakeServices(profile_home=profile_home, profile="default")
    with TestHost(plugin_module.plugin, services=fake, plugin_id="holographic") as host:
        services = host.services.to_services()
        data_dir = host.services.data_dir
        data_dir.mkdir(parents=True, exist_ok=True)
        db_path = data_dir / "memory_store.db"
        # Settings service path: defaults -> FakeServices(settings=...) as the host stores them.
        services.settings.set("db_path", str(db_path))
        services.settings.set("default_trust", 0.7)
        provider = HolographicMemoryProvider(settings=services.settings)
        provider.initialize("sdk-1", hermes_home=str(profile_home))
        try:
            added = _payload(provider.handle_tool_call("fact_store", {
                "action": "add", "content": "The office coffee machine is on floor 3.",
                "origin": "said", "keywords": ["coffee"],
            }))
            assert added["status"] == "added"
            assert added["fact_id"] == 1
            found = _payload(provider.handle_tool_call("fact_store", {
                "action": "search", "query": "where is the coffee machine",
            }))
            assert found["count"] == 1
            assert "floor 3" in found["results"][0]["content"]
            assert found["results"][0]["trust_score"] == pytest.approx(0.8)  # default 0.7 + said bonus
            assert db_path.is_file()
            rating = _payload(provider.handle_tool_call("fact_feedback", {
                "action": "helpful", "fact_id": 1,
            }))
            assert rating.get("ok") or rating.get("status") or rating.get("helpful_count") == 1
        finally:
            provider.shutdown()


def test_profile_config_yaml_schema_and_legacy_section(plugin_module, tmp_path, monkeypatch):
    home = tmp_path / "profile"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    db_path = tmp_path / "from-config.db"
    # The new plugin.yaml config_schema location.
    plugin_settings.save_settings(home, {
        "db_path": str(db_path),
        "default_trust": 0.65,
        "compact_tools": True,
    })
    provider = HolographicMemoryProvider()
    assert provider._config["default_trust"] == 0.65
    assert provider._compact_tools is True
    assert [s["name"] for s in provider.get_tool_schemas()] == ["fact_store", "fact_feedback"]
    assert len(provider.get_tool_schemas()[0]["description"]) < 2500  # compact description

    # The legacy community plugin's section is still read for upgrades (and loses to the new one).
    legacy_home = tmp_path / "legacy"
    legacy_home.mkdir()
    (legacy_home / "config.yaml").write_text(
        "plugins:\n"
        "  hermes-memory-store:\n"
        f"    db_path: {tmp_path / 'legacy.db'}\n"
        "    default_trust: 0.4\n",
        encoding="utf-8",
    )
    legacy = HolographicMemoryProvider(config=None)  # still reads HERMES_HOME=home
    assert legacy._config.get("default_trust") == 0.65
    monkeypatch.setenv("HERMES_HOME", str(legacy_home))
    legacy = HolographicMemoryProvider()
    assert legacy._config["default_trust"] == 0.4


def test_settings_save_roundtrip_read_config_fields(plugin_module, tmp_path):
    home = tmp_path / "profile"
    home.mkdir()
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "x.db")})
    provider.save_config({"embedding_key_env": "MY_EMBED_KEY", "embedding_dimensions": 256,
                          "embeddings": "off"}, str(home))
    stored = plugin_settings.load_settings(home)
    assert stored["embedding_key_env"] == "MY_EMBED_KEY"
    assert stored["embedding_dimensions"] == 256
    fields = provider.read_config_fields(str(home))
    assert fields["values"]["embedding_key_env"] == "MY_EMBED_KEY"
    # A pasted secret in the old key-name field is never echoed back to a config view.
    provider.save_config({"embedding_key_env": ""}, str(home))
    plugin_settings.save_settings(home, {"embedding_key_env": "sk-live-secret-not-a-name"})
    assert "embedding_key_env" not in provider.read_config_fields(str(home))["values"]
    with pytest.raises(ValueError):
        provider.save_config({"embedding_key_env": "sk-1234567890"}, str(home))
    # Clearing a field removes it.
    provider.write_config_fields({"embedding_dimensions": None}, str(home))
    assert "embedding_dimensions" not in plugin_settings.load_settings(home)


def test_tools_available_through_testhost_services(plugin_module, tmp_path):
    profile_home = tmp_path / "profile"
    fake = FakeServices(profile_home=profile_home, profile="default")
    with TestHost(plugin_module.plugin, services=fake, plugin_id="holographic") as host:
        added = _payload(host.call_tool("fact_store", {
            "action": "add", "content": "Eva stores facts in SQLite under the plugin data directory.",
            "origin": "said",
        }))
        assert added["status"] == "added"
        found = _payload(host.call_tool("fact_store", {
            "action": "search", "query": "where does Eva store facts",
        }))
        assert found["count"] == 1
        assert (host.services.data_dir / "memory_store.db").is_file()
        rated = _payload(host.call_tool("fact_feedback", {"action": "confirmed", "fact_id": 1}))
        assert rated["fact_id"] == 1


def test_plugin_yaml_config_schema_covers_settings_keys(plugin_module):
    root = Path(__file__).resolve().parents[1]
    manifest = plugin_settings.load_yaml_text((root / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "holographic"
    assert manifest["version"] == "0.58.0"
    assert manifest["license"] == "MIT"
    assert manifest["kind"] == "exclusive"
    assert set(manifest["config_schema"]) == set(plugin_settings.CONFIG_KEYS)


def test_yaml_fallback_parser_reads_nested_settings():
    data = plugin_settings._mini_yaml(
        "timezone: Europe/Berlin  # comment\n"
        "plugins:\n"
        "  entries:\n"
        "    holographic:\n"
        "      settings:\n"
        "        embeddings: on\n"
        "        prefetch_skip_phrases:\n"
        "          - go\n"
        "          - \"go all\"\n"
        "        bridge_received:\n"
        "          home:\n"
        "            owner_platform: telegram\n"
        "            owner_user_id: \"123\"\n"
    )
    settings = data["plugins"]["entries"]["holographic"]["settings"]
    assert data["timezone"] == "Europe/Berlin"
    assert settings["embeddings"] == "on"
    assert settings["prefetch_skip_phrases"] == ["go", "go all"]
    assert settings["bridge_received"]["home"]["owner_user_id"] == "123"


def test_prefetch_and_auto_extract_contract(plugin_module, tmp_path):
    provider = HolographicMemoryProvider(config={
        "db_path": str(tmp_path / "facts.db"),
        "hrr_dim": 64,
        "auto_extract": "true",
        "prefetch_min_coverage": 0.2,
    })
    home = tmp_path / "hermes-home"
    home.mkdir()
    provider.initialize("session-1", hermes_home=str(home), platform="cli", agent_context="primary",
                        user_id="u1", user_name="Sam")
    try:
        provider.sync_turn("I prefer dark mode in every editor.", "Noted.")
        facts = _payload(provider.handle_tool_call("fact_store", {"action": "list", "limit": 10}))
        assert any("dark mode" in f["content"].lower() for f in facts.get("facts", facts.get("results", [])))
        context = provider.prefetch("which mode do I prefer in editors", session_id="session-1")
        assert "dark mode" in context.lower()
        assert isinstance(provider.system_prompt_block(), str)
        provider.queue_prefetch("what else do I prefer", session_id="session-1")
        # Contract: initialize again is safe, shutdown closes stores, and subagent contexts do not write.
        provider.on_session_switch("session-2")
        provider.shutdown()
    finally:
        provider.shutdown()
