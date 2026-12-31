"""Offline tests for pass-secrets.

No real password store, no GPG, no network: a fake ``pass`` script on PATH
serves a throwaway ``.gpg`` fixture store, values are plain strings, and the
SDK's TestHost/FakeServices run the plugin handlers.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from hermes_sdk import ModelOutput
from hermes_sdk.commands import SlashCommand
from hermes_sdk.hooks import model
from hermes_sdk.providers import ErrorKind, SecretSource
from hermes_sdk.surface import PromptSession, SystemPromptSection
from hermes_sdk.testing import FakeRedaction, FakeServices, TestHost

from conftest import PLUGIN_NAME, write_entry


def _module(name: str):
    return sys.modules[f"{PLUGIN_NAME}.{name}"]


def _source_for_services(plugin_module, services):
    """Build the plugin's provider via its factory, as activation does."""
    assert len(plugin_module.plugin.provider_factories) == 1
    return plugin_module.plugin.provider_factories[0](services)


def _section(plugin_module) -> SystemPromptSection:
    sections = [s for s in plugin_module.plugin.surfaces if isinstance(s, SystemPromptSection)]
    assert [s.id for s in sections] == ["pass-secrets-resolution"]
    return sections[0]


# ── declarations ────────────────────────────────────────────────────────────


def test_sdk_declarations(plugin_module):
    plugin = plugin_module.plugin
    assert plugin.providers == ()
    assert len(plugin.provider_factories) == 1

    commands = [e for e in plugin.extensions if isinstance(e, SlashCommand)]
    assert [c.name for c in commands] == ["secret"]
    assert "never echoed" in commands[0].description

    hooks = plugin.subscriptions
    assert [(s.hook.name, s.hold_stream) for s in hooks] == [("transform_llm_output", True)]

    section = _section(plugin_module)
    assert section.max_chars == 1600


def test_provider_factory_returns_secret_source(plugin_module):
    services = FakeServices().to_services()
    try:
        source = _source_for_services(plugin_module, services)
        assert isinstance(source, SecretSource)
        assert source.name == "pass"
        assert source.shape == "bulk"
        assert source.scheme == "pass"
        assert source.label == "pass (password-store)"
        assert source.is_enabled({"enabled": True}) is True
        assert source.is_enabled({}) is False
        assert source.override_existing({}) is True
        assert source.override_existing({"override_existing": False}) is False
        assert source.fetch_timeout_seconds({}) == 30.0
        assert source.fetch_timeout_seconds({"timeout_seconds": 5}) == 5.0
        assert source.fetch_timeout_seconds({"timeout_seconds": "bad"}) == 30.0
        assert source.remediation(ErrorKind.BINARY_MISSING, {})
        assert "pass init" in source.remediation(ErrorKind.NOT_CONFIGURED, {})
        schema = source.config_schema()
        assert schema["store_path"]["default"] == "~/.password-store"
        assert schema["override_existing"]["default"] is True
    finally:
        services  # FakeServices().to_services() has no disposal; nothing to clean up here


# ── read half: PassSource.fetch ─────────────────────────────────────────────


def test_fetch_resolves_env_vars_from_subdirs(plugin_module, source_module, fake_pass, tmp_path):
    store = fake_pass.store
    write_entry(store, "shared/API_KEY", "sk-test-value-1234567890\n")
    write_entry(store, "shared/nested/DB_PASSWORD", "db-pass-value-abcdef\n")
    write_entry(store, "work/WORK_TOKEN", "work-token-value-xyz\n")
    write_entry(store, "shared/bad-name", "ignored-value-123\n")
    write_entry(store, "shared/EMPTY", "\n")
    # Duplicate env var leaf: first sorted path wins (shared/API_KEY before shared/zz/API_KEY).
    write_entry(store, "shared/zz/API_KEY", "second-value-should-lose\n")

    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        bound = host.services.to_services()
        source = _source_for_services(plugin_module, bound)
        cfg = {
            "enabled": True,
            "store_path": str(store),
            "subdirs": ["shared", "work", "missing"],
        }
        result = source.fetch(cfg, host.services.profile_home)

        assert result.ok, result.error
        assert result.error_kind is None
        assert result.binary_path is not None and result.binary_path.name == "pass"
        assert result.secrets == {
            "API_KEY": "sk-test-value-1234567890",
            "DB_PASSWORD": "db-pass-value-abcdef",
            "WORK_TOKEN": "work-token-value-xyz",
        }
        joined = "\n".join(result.warnings)
        assert "not a valid env-var name" in joined
        assert "returned empty value" in joined
        assert "Duplicate env var 'API_KEY'" in joined
        assert "subdirectory 'missing' not found" in joined

        # argv list, `--` terminator, 10s constant and PASSWORD_STORE_DIR pinning.
        trace = fake_pass.trace.read_text(encoding="utf-8")
        assert "argv=show -- shared/API_KEY" in trace
        assert "argv=show -- work/WORK_TOKEN" in trace
        assert f"store={store}" in trace
        assert source_module.PASS_SHOW_TIMEOUT == 10.0

        # audit.log belongs in services.data_dir and carries names only.
        audit = (host.services.data_dir / "audit.log").read_text(encoding="utf-8")
        assert "event=resolved" in audit
        assert "entries=3" in audit
        assert "names=API_KEY,DB_PASSWORD,WORK_TOKEN" in audit
        assert "warnings=4" in audit
        for value in result.secrets.values():
            assert value not in audit

        # Fetched values are recorded for reply redaction (>= 8 chars only).
        assert "API_KEY" in source_module._REDACT_VALUES
        assert "sk-test-value-1234567890" in source_module._REDACT_VALUES.values()


def test_fetch_bad_cfg_never_raises(plugin_module, fake_pass, tmp_path):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _source_for_services(plugin_module, host.services.to_services())
        for cfg in (None, [], "nope", {"store_path": 123}, {"store_path": "~/does-not-exist-xyz"}):
            result = source.fetch(cfg, host.services.profile_home)
            assert not result.ok
            assert result.error_kind is ErrorKind.NOT_CONFIGURED
        audit = (host.services.data_dir / "audit.log").read_text(encoding="utf-8")
        assert audit.count("event=store_missing") == 5


def test_fetch_missing_pass_binary(plugin_module, tmp_path, monkeypatch):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _source_for_services(plugin_module, host.services.to_services())
        result = source.fetch({"enabled": True, "store_path": str(tmp_path / "store")},
                              host.services.profile_home)
        assert not result.ok
        assert result.error_kind is ErrorKind.BINARY_MISSING
        assert "`pass` is not on PATH" in result.error
        assert "gnupg" in result.error and "bash" in result.error
        audit = (host.services.data_dir / "audit.log").read_text(encoding="utf-8")
        assert "event=binary_missing" in audit


def test_fetch_missing_bash(plugin_module, fake_pass, tmp_path, monkeypatch):
    # PATH has the fake pass but no bash; the fake script's /bin/sh shebang is unused here
    # because fetch stops at the bash check before running pass.
    only_pass = tmp_path / "only-pass"
    only_pass.mkdir()
    target = only_pass / "pass"
    target.write_text(fake_pass.script.read_text(encoding="utf-8"), encoding="utf-8")
    target.chmod(0o755)
    monkeypatch.setenv("PATH", str(only_pass))
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _source_for_services(plugin_module, host.services.to_services())
        result = source.fetch({"enabled": True, "store_path": str(fake_pass.store)},
                              host.services.profile_home)
        assert not result.ok
        assert result.error_kind is ErrorKind.BINARY_MISSING
        assert "bash" in result.error
        assert not fake_pass.trace.exists()


def test_fetch_store_missing(plugin_module, source_module, fake_pass, tmp_path):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _source_for_services(plugin_module, host.services.to_services())
        result = source.fetch({"enabled": True, "store_path": str(tmp_path / "nope")},
                              host.services.profile_home)
        assert not result.ok
        assert result.error_kind is ErrorKind.NOT_CONFIGURED
        assert "pass init" in result.error
        audit = (host.services.data_dir / "audit.log").read_text(encoding="utf-8")
        assert "event=store_missing" in audit
        assert "error=" in audit


def test_fetch_show_failure_is_warning_not_error(plugin_module, fake_pass, tmp_path, monkeypatch):
    store = fake_pass.store
    write_entry(store, "shared/GOOD_KEY", "good-value-123456\n")
    write_entry(store, "shared/BAD_KEY", "bad-value-123456\n")
    fake_pass.set_control(fail_show=True)
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _source_for_services(plugin_module, host.services.to_services())
        result = source.fetch({"enabled": True, "store_path": str(store), "subdirs": ["shared"]},
                              host.services.profile_home)
        assert result.ok
        assert result.secrets == {}
        assert len(result.warnings) == 2
        assert all("failed" in warning for warning in result.warnings)


def test_fetch_show_timeout(plugin_module, source_module, fake_pass, tmp_path, monkeypatch):
    write_entry(fake_pass.store, "shared/SLOW_KEY", "slow-value-123456\n")
    fake_pass.set_control(sleep=1)
    monkeypatch.setattr(source_module, "PASS_SHOW_TIMEOUT", 0.2)
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _source_for_services(plugin_module, host.services.to_services())
        result = source.fetch({"enabled": True, "store_path": str(fake_pass.store),
                               "subdirs": ["shared"]}, host.services.profile_home)
        assert result.ok
        assert result.secrets == {}
        assert any("timed out" in warning for warning in result.warnings)


def test_fetch_defaults_and_string_subdir(plugin_module, fake_pass, tmp_path):
    write_entry(fake_pass.store, "shared/ONLY_KEY", "only-value-123456\n")
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _source_for_services(plugin_module, host.services.to_services())
        result = source.fetch({"store_path": str(fake_pass.store), "subdirs": "shared"},
                              host.services.profile_home)
        assert result.ok
        assert result.secrets == {"ONLY_KEY": "only-value-123456"}


# ── write half: /secret ─────────────────────────────────────────────────────


def test_secret_command_usage_and_validation(plugin_module, fake_pass, tmp_path):
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        assert "/secret <name> <value>" in host.run_command("secret", "")
        missing = host.run_command("secret", "shared/KEY")
        assert "missing value" in missing and "/secret <name> <value>" in missing

        for bad in ("get shared/X v", "../etc/passwd v", "shared/../X v",
                    "breakglass/K v", "shared/ v", "/leading v", "shared/K\x00 v"):
            reply = host.run_command("secret", bad)
            assert "bad name" in reply or "NUL" in reply, (bad, reply)
        assert not fake_pass.trace.exists() or "argv=insert" not in fake_pass.trace.read_text()
        assert not (fake_pass.store / "shared").exists()


def test_secret_command_stores_via_stdin_and_persists_setting(plugin_module, fake_pass, tmp_path):
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        result = host.run_command("secret", "shared/NEW_API_KEY sk-abc123")
        assert result == "stored `shared/NEW_API_KEY`", result
        assert "sk-abc123" not in result

        written = (fake_pass.store / "shared" / "NEW_API_KEY.gpg").read_text(encoding="utf-8")
        assert written.strip() == "sk-abc123"
        assert fake_pass.stdin_capture.read_text(encoding="utf-8") == "sk-abc123"

        trace = fake_pass.trace.read_text(encoding="utf-8")
        assert "argv=insert -m -f shared/NEW_API_KEY" in trace
        assert f"store={fake_pass.store}" in trace

        # The explicit setting is remembered in plugin state for remove/reinstall.
        assert host.services.state.get("store_path") == str(fake_pass.store)

        # Value with spaces: everything after the first space, verbatim.
        result = host.run_command("secret", "shared/SPACED_KEY one two three")
        assert result == "stored `shared/SPACED_KEY`"
        assert (fake_pass.store / "shared" / "SPACED_KEY.gpg").read_text(
            encoding="utf-8").strip() == "one two three"
        assert "one two three" not in result


def test_secret_command_lowercase_leaf_warns_but_stores(plugin_module, fake_pass, tmp_path):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        host.services.state.set("store_path", str(fake_pass.store))
        result = host.run_command("secret", "shared/sc_lower value-123456")
        assert "will not be injected as an env var" in result
        assert "value-123456" not in result
        assert (fake_pass.store / "shared" / "sc_lower.gpg").is_file()

        result = host.run_command("secret", "shared/SC_UPPER value-123456")
        assert result == "stored `shared/SC_UPPER`"


def test_secret_command_failure_scrubs_value(plugin_module, fake_pass, tmp_path, monkeypatch):
    fake_pass.set_control(fail_insert=True)
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        reply = host.run_command("secret", "shared/FAIL_KEY super-secret-value-999")
        assert "failed to store shared/FAIL_KEY" in reply
        assert "super-secret-value-999" not in reply
        assert "[REDACTED]" in reply
        assert "fake insert failure" in reply


def test_secret_command_uses_redaction_service(plugin_module, chat_module):
    services = FakeServices(
        redaction=FakeRedaction(secrets=["other-secret-value"])
    ).to_services()
    text = chat_module._safe_text(
        "failed: other-secret-value and inline-value-123", "inline-value-123", services
    )
    assert "other-secret-value" not in text
    assert "inline-value-123" not in text
    assert "[REDACTED]" in text


def test_secret_command_missing_binaries(plugin_module, tmp_path, monkeypatch):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        reply = host.run_command("secret", "shared/KEY value-123456")
        assert "`pass` binary not found" in reply
        assert "value-123456" not in reply


def test_secret_command_missing_bash(plugin_module, fake_pass, tmp_path, monkeypatch):
    only_pass = tmp_path / "only-pass"
    only_pass.mkdir()
    target = only_pass / "pass"
    target.write_text(fake_pass.script.read_text(encoding="utf-8"), encoding="utf-8")
    target.chmod(0o755)
    monkeypatch.setenv("PATH", str(only_pass))
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        reply = host.run_command("secret", "shared/KEY value-123456")
        assert "bash" in reply and "is not on PATH" in reply
        assert "value-123456" not in reply
        assert not (fake_pass.store / "shared" / "KEY.gpg").exists()


def test_secret_command_insert_timeout(plugin_module, chat_module, fake_pass, tmp_path, monkeypatch):
    fake_pass.set_control(sleep=1)
    monkeypatch.setattr(chat_module, "INSERT_TIMEOUT", 0.2)
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        reply = host.run_command("secret", "shared/SLOW_KEY slow-secret-value-123")
        assert "timed out" in reply
        assert "slow-secret-value-123" not in reply


# ── prompt note ─────────────────────────────────────────────────────────────


def test_prompt_note_only_after_source_fetch(plugin_module, source_module, fake_pass, tmp_path,
                                             monkeypatch):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        bound = host.services.to_services()
        renderer = _section(plugin_module).content
        session = PromptSession()

        assert renderer(session, bound) == ""

        write_entry(fake_pass.store, "shared/API_KEY", "sk-test-value-123456\n")
        source = _source_for_services(plugin_module, bound)
        result = source.fetch({"enabled": True, "store_path": str(fake_pass.store),
                               "subdirs": ["shared"]}, host.services.profile_home)
        assert result.ok

        note = renderer(session, bound)
        assert "## Secrets: pass store, not raw env probes" in note
        assert "fail closed on missing secrets" not in note
        assert "Hermes" not in note

        monkeypatch.setenv("HERMES_CRON_SESSION", "1")
        unattended = renderer(session, bound)
        assert unattended.startswith(note)
        assert "fail closed on missing secrets" in unattended

        # Another profile home (not fetched) gets no note.
        other = FakeServices(profile_home=tmp_path / "other-profile").to_services()
        assert renderer(session, other) == ""


def test_prompt_note_after_failed_fetch_still_shows_for_enabled_source(
    plugin_module, fake_pass, tmp_path
):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        bound = host.services.to_services()
        renderer = _section(plugin_module).content
        source = _source_for_services(plugin_module, bound)
        result = source.fetch({"enabled": True, "store_path": str(tmp_path / "missing")},
                              host.services.profile_home)
        assert not result.ok
        assert "## Secrets: pass store" in renderer(PromptSession(), bound)


# ── reply redaction hook ────────────────────────────────────────────────────


def test_redaction_hook_scrubs_recorded_values(plugin_module, fake_pass, tmp_path):
    services = FakeServices(
        profile_home=tmp_path / "profile",
        redaction=FakeRedaction(secrets=["another-secret-value"]),
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        bound = host.services.to_services()
        source = _source_for_services(plugin_module, bound)
        write_entry(fake_pass.store, "shared/TOKEN_A", "s3cr3t-value-xyz\n")
        write_entry(fake_pass.store, "shared/SHORT", "abc\n")
        result = source.fetch({"enabled": True, "store_path": str(fake_pass.store),
                               "subdirs": ["shared"]}, host.services.profile_home)
        assert result.ok
        assert "SHORT" in result.secrets  # short-value entry still injected, just not redacted

        event = ModelOutput(
            response_text="key is s3cr3t-value-xyz and another-secret-value please rotate",
            session_id="s1", model="m", platform="test", turn_id=None,
        )
        results = host.fire_hook(model.output, event)
        assert results == ["key is [REDACTED:TOKEN_A] and [REDACTED] please rotate"]

        clean = ModelOutput(response_text="nothing here", session_id="s1", model="m",
                            platform="test", turn_id=None)
        assert host.fire_hook(model.output, clean) == [None]

        # A short fetched value is never registered for redaction.
        assert "SHORT" not in _module("source")._REDACT_VALUES
