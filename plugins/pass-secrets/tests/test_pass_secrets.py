"""Behavioural tests for pass-secrets, all offline.

A shell stand-in for ``pass`` (see conftest) serves a throwaway store of
plaintext ``.gpg`` fixtures, so no GPG setup, real store or network is
involved. Handlers run through the SDK's TestHost/FakeServices exactly
as activation would run them.
"""

from __future__ import annotations

import sys

import pytest

from hermes_sdk import ModelOutput
from hermes_sdk.commands import SlashCommand
from hermes_sdk.hooks import model
from hermes_sdk.providers import ErrorKind, SecretSource
from hermes_sdk.surface import PromptSession, SystemPromptSection
from hermes_sdk.testing import FakeRedaction, FakeServices, TestHost

from conftest import PLUGIN_NAME, write_entry


def _submodule(name: str):
    return sys.modules[f"{PLUGIN_NAME}.{name}"]


def _activate_source(plugin_module, services):
    """Construct the source the way plugin activation does, via its factory."""
    assert len(plugin_module.plugin.provider_factories) == 1
    return plugin_module.plugin.provider_factories[0](services)


def _prompt_section(plugin_module) -> SystemPromptSection:
    matches = [
        entry
        for entry in plugin_module.plugin.surfaces
        if isinstance(entry, SystemPromptSection)
    ]
    assert [entry.id for entry in matches] == ["pass-secrets-resolution"]
    return matches[0]


# ── what the plugin declares ────────────────────────────────────────────────


def test_sdk_declarations(plugin_module):
    plugin = plugin_module.plugin
    assert plugin.providers == ()
    assert len(plugin.provider_factories) == 1

    commands = [entry for entry in plugin.extensions if isinstance(entry, SlashCommand)]
    assert [entry.name for entry in commands] == ["secret"]
    assert "never echoed" in commands[0].description

    assert [
        (subscription.hook.name, subscription.hold_stream)
        for subscription in plugin.subscriptions
    ] == [("transform_llm_output", True)]

    assert _prompt_section(plugin_module).max_chars == 1600


def test_provider_factory_returns_secret_source(plugin_module):
    services = FakeServices().to_services()
    source = _activate_source(plugin_module, services)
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
    assert schema["subdirs"]["default"] == ["shared"]
    assert schema["override_existing"]["default"] is True


# ── reading secrets from the store ──────────────────────────────────────────


def test_fetch_resolves_env_vars_from_subdirs(
    plugin_module, vault_module, passcli_module, fake_pass, tmp_path
):
    store = fake_pass.store
    write_entry(store, "shared/API_KEY", "alpha-value-7890\n")
    write_entry(store, "shared/nested/DB_PASSWORD", "db-pass-value-abcdef\n")
    write_entry(store, "work/WORK_TOKEN", "work-token-value-xyz\n")
    write_entry(store, "shared/bad-name", "ignored-value-123\n")
    write_entry(store, "shared/EMPTY", "\n")
    # Same leaf twice: the first path in sorted order (shared/API_KEY) wins.
    write_entry(store, "shared/zz/API_KEY", "second-value-should-lose\n")

    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        source = _activate_source(plugin_module, host.services.to_services())
        result = source.fetch(
            {
                "enabled": True,
                "store_path": str(store),
                "subdirs": ["shared", "work", "missing"],
            },
            host.services.profile_home,
        )

        assert result.ok, result.error
        assert result.error_kind is None
        assert result.binary_path is not None and result.binary_path.name == "pass"
        assert result.secrets == {
            "API_KEY": "alpha-value-7890",
            "DB_PASSWORD": "db-pass-value-abcdef",
            "WORK_TOKEN": "work-token-value-xyz",
        }
        joined_warnings = "\n".join(result.warnings)
        assert "not a valid env-var name" in joined_warnings
        assert "returned empty value" in joined_warnings
        assert "Duplicate env var 'API_KEY'" in joined_warnings
        assert "subdirectory 'missing' not found" in joined_warnings

        # argv list with the `--` terminator, the 10-second ceiling, and the
        # store pinned through the child environment.
        calls = fake_pass.trace.read_text(encoding="utf-8")
        assert "argv=show -- shared/API_KEY" in calls
        assert "argv=show -- work/WORK_TOKEN" in calls
        assert f"store={store}" in calls
        assert passcli_module.SHOW_SECONDS == 10.0

        # The audit line lives in the plugin data dir and names names only.
        audit = (host.services.data_dir / "audit.log").read_text(encoding="utf-8")
        assert "event=resolved" in audit
        assert "entries=3" in audit
        assert "names=API_KEY,DB_PASSWORD,WORK_TOKEN" in audit
        assert "warnings=4" in audit
        for plaintext in result.secrets.values():
            assert plaintext not in audit

        # Long-enough fetched values are remembered for reply scrubbing.
        assert vault_module._fetched_values.get("API_KEY") == "alpha-value-7890"


def test_fetch_bad_cfg_never_raises(plugin_module, fake_pass, tmp_path):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _activate_source(plugin_module, host.services.to_services())
        for cfg in (None, [], "nope", {"store_path": 123}, {"store_path": "~/does-not-exist-xyz"}):
            result = source.fetch(cfg, host.services.profile_home)
            assert not result.ok
            assert result.error_kind is ErrorKind.NOT_CONFIGURED
        audit = (host.services.data_dir / "audit.log").read_text(encoding="utf-8")
        assert audit.count("event=store_missing") == 5


def test_fetch_missing_pass_binary(plugin_module, tmp_path, monkeypatch):
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _activate_source(plugin_module, host.services.to_services())
        result = source.fetch(
            {"enabled": True, "store_path": str(tmp_path / "store")},
            host.services.profile_home,
        )
        assert not result.ok
        assert result.error_kind is ErrorKind.BINARY_MISSING
        assert "`pass` is not on PATH" in result.error
        assert "gnupg" in result.error and "bash" in result.error
        audit = (host.services.data_dir / "audit.log").read_text(encoding="utf-8")
        assert "event=binary_missing" in audit


def test_fetch_missing_bash(plugin_module, fake_pass, tmp_path, monkeypatch):
    # Only the fake pass is on PATH. fetch must stop at the bash check and
    # never invoke it (its /bin/sh shebang is a red herring here).
    lone_bin = tmp_path / "only-pass"
    lone_bin.mkdir()
    lone_pass = lone_bin / "pass"
    lone_pass.write_text(fake_pass.script.read_text(encoding="utf-8"), encoding="utf-8")
    lone_pass.chmod(0o755)
    monkeypatch.setenv("PATH", str(lone_bin))
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _activate_source(plugin_module, host.services.to_services())
        result = source.fetch(
            {"enabled": True, "store_path": str(fake_pass.store)},
            host.services.profile_home,
        )
        assert not result.ok
        assert result.error_kind is ErrorKind.BINARY_MISSING
        assert "bash" in result.error
        assert not fake_pass.trace.exists()


def test_fetch_store_missing(plugin_module, fake_pass, tmp_path):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _activate_source(plugin_module, host.services.to_services())
        result = source.fetch(
            {"enabled": True, "store_path": str(tmp_path / "nope")},
            host.services.profile_home,
        )
        assert not result.ok
        assert result.error_kind is ErrorKind.NOT_CONFIGURED
        assert "pass init" in result.error
        audit = (host.services.data_dir / "audit.log").read_text(encoding="utf-8")
        assert "event=store_missing" in audit
        assert "error=" in audit


def test_fetch_show_failure_is_warning_not_error(plugin_module, fake_pass, tmp_path):
    store = fake_pass.store
    write_entry(store, "shared/GOOD_KEY", "good-value-123456\n")
    write_entry(store, "shared/BAD_KEY", "bad-value-123456\n")
    fake_pass.set_control(fail_show=True)
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _activate_source(plugin_module, host.services.to_services())
        result = source.fetch(
            {"enabled": True, "store_path": str(store), "subdirs": ["shared"]},
            host.services.profile_home,
        )
        assert result.ok
        assert result.secrets == {}
        assert len(result.warnings) == 2
        assert all("failed" in warning for warning in result.warnings)


def test_fetch_show_timeout(plugin_module, passcli_module, fake_pass, tmp_path, monkeypatch):
    write_entry(fake_pass.store, "shared/SLOW_KEY", "slow-value-123456\n")
    fake_pass.set_control(sleep=1)
    monkeypatch.setattr(passcli_module, "SHOW_SECONDS", 0.2)
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _activate_source(plugin_module, host.services.to_services())
        result = source.fetch(
            {"enabled": True, "store_path": str(fake_pass.store), "subdirs": ["shared"]},
            host.services.profile_home,
        )
        assert result.ok
        assert result.secrets == {}
        assert any("timed out" in warning for warning in result.warnings)


def test_fetch_defaults_and_string_subdir(plugin_module, fake_pass, tmp_path):
    write_entry(fake_pass.store, "shared/ONLY_KEY", "only-value-123456\n")
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        source = _activate_source(plugin_module, host.services.to_services())
        # A bare string subdir is accepted as a one-element list.
        result = source.fetch(
            {"store_path": str(fake_pass.store), "subdirs": "shared"},
            host.services.profile_home,
        )
        assert result.ok
        assert result.secrets == {"ONLY_KEY": "only-value-123456"}


# ── writing secrets with /secret ────────────────────────────────────────────


def test_secret_command_usage_and_validation(plugin_module, fake_pass, tmp_path):
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        assert "/secret <name> <value>" in host.run_command("secret", "")
        missing = host.run_command("secret", "shared/KEY")
        assert "missing value" in missing and "/secret <name> <value>" in missing

        for bad in (
            "get shared/X v",
            "../etc/passwd v",
            "shared/../X v",
            "breakglass/K v",
            "shared/ v",
            "/leading v",
            "shared/K\x00 v",
        ):
            reply = host.run_command("secret", bad)
            assert "bad name" in reply or "NUL" in reply, (bad, reply)
        # None of the rejected forms reached the pass binary or the store.
        assert not fake_pass.trace.exists() or "argv=insert" not in fake_pass.trace.read_text()
        assert not (fake_pass.store / "shared").exists()


def test_secret_command_stores_via_stdin_and_persists_setting(plugin_module, fake_pass, tmp_path):
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        result = host.run_command("secret", "shared/NEW_API_KEY sample-value-123")
        assert result == "stored `shared/NEW_API_KEY`", result
        assert "sample-value-123" not in result

        written = (fake_pass.store / "shared" / "NEW_API_KEY.gpg").read_text(encoding="utf-8")
        assert written.strip() == "sample-value-123"
        # The value arrived on stdin, not in argv.
        assert fake_pass.stdin_capture.read_text(encoding="utf-8") == "sample-value-123"

        calls = fake_pass.trace.read_text(encoding="utf-8")
        assert "argv=insert -m -f shared/NEW_API_KEY" in calls
        assert f"store={fake_pass.store}" in calls

        # The explicit setting is remembered in plugin state across reinstalls.
        assert host.services.state.get("store_path") == str(fake_pass.store)

        # Everything after the first space is the value, spaces included.
        result = host.run_command("secret", "shared/SPACED_KEY one two three")
        assert result == "stored `shared/SPACED_KEY`"
        assert (
            fake_pass.store / "shared" / "SPACED_KEY.gpg"
        ).read_text(encoding="utf-8").strip() == "one two three"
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


def test_secret_command_failure_scrubs_value(plugin_module, fake_pass, tmp_path):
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


def test_secret_command_uses_redaction_service(plugin_module, slash_module):
    services = FakeServices(
        redaction=FakeRedaction(secrets=["other-secret-value"])
    ).to_services()
    text = slash_module.clean_reply(
        "failed: other-secret-value and inline-value-123", "inline-value-123", services
    )
    assert "other-secret-value" not in text
    assert "inline-value-123" not in text
    assert "[REDACTED]" in text


def test_secret_command_missing_binaries(plugin_module, tmp_path, monkeypatch):
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services) as host:
        reply = host.run_command("secret", "shared/KEY value-123456")
        assert "`pass` binary not found" in reply
        assert "value-123456" not in reply


def test_secret_command_missing_bash(plugin_module, fake_pass, tmp_path, monkeypatch):
    lone_bin = tmp_path / "only-pass"
    lone_bin.mkdir()
    lone_pass = lone_bin / "pass"
    lone_pass.write_text(fake_pass.script.read_text(encoding="utf-8"), encoding="utf-8")
    lone_pass.chmod(0o755)
    monkeypatch.setenv("PATH", str(lone_bin))
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services) as host:
        reply = host.run_command("secret", "shared/KEY value-123456")
        assert "bash" in reply and "is not on PATH" in reply
        assert "value-123456" not in reply
        assert not (fake_pass.store / "shared" / "KEY.gpg").exists()


def test_secret_command_insert_timeout(
    plugin_module, passcli_module, fake_pass, tmp_path, monkeypatch
):
    fake_pass.set_control(sleep=1)
    monkeypatch.setattr(passcli_module, "INSERT_SECONDS", 0.2)
    services = FakeServices(
        settings={"store_path": str(fake_pass.store)},
        profile_home=tmp_path / "profile",
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        reply = host.run_command("secret", "shared/SLOW_KEY slow-secret-value-123")
        assert "timed out" in reply
        assert "slow-secret-value-123" not in reply


# ── the prompt note ─────────────────────────────────────────────────────────


def test_prompt_note_only_after_source_fetch(plugin_module, fake_pass, tmp_path, monkeypatch):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        bound = host.services.to_services()
        renderer = _prompt_section(plugin_module).content
        session = PromptSession()

        assert renderer(session, bound) == ""

        write_entry(fake_pass.store, "shared/API_KEY", "alpha-value-3456\n")
        source = _activate_source(plugin_module, bound)
        result = source.fetch(
            {"enabled": True, "store_path": str(fake_pass.store), "subdirs": ["shared"]},
            host.services.profile_home,
        )
        assert result.ok

        note = renderer(session, bound)
        assert "## Secrets: pass store, not raw env probes" in note
        assert "fail closed on missing secrets" not in note
        assert "Hermes" not in note

        monkeypatch.setenv("HERMES_CRON_SESSION", "1")
        unattended = renderer(session, bound)
        assert unattended.startswith(note)
        assert "fail closed on missing secrets" in unattended

        # A different profile home that never fetched gets no note.
        other = FakeServices(profile_home=tmp_path / "other-profile").to_services()
        assert renderer(session, other) == ""


def test_prompt_note_after_failed_fetch_still_shows_for_enabled_source(
    plugin_module, fake_pass, tmp_path
):
    services = FakeServices(profile_home=tmp_path / "profile")
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        bound = host.services.to_services()
        renderer = _prompt_section(plugin_module).content
        source = _activate_source(plugin_module, bound)
        result = source.fetch(
            {"enabled": True, "store_path": str(tmp_path / "missing")},
            host.services.profile_home,
        )
        assert not result.ok
        assert "## Secrets: pass store" in renderer(PromptSession(), bound)


# ── scrubbing fetched values out of replies ─────────────────────────────────


def test_redaction_hook_scrubs_recorded_values(plugin_module, fake_pass, tmp_path):
    services = FakeServices(
        profile_home=tmp_path / "profile",
        redaction=FakeRedaction(secrets=["another-secret-value"]),
    )
    with TestHost(plugin_module.plugin, services=services, plugin_id="pass-secrets") as host:
        bound = host.services.to_services()
        source = _activate_source(plugin_module, bound)
        write_entry(fake_pass.store, "shared/TOKEN_A", "s3cr3t-value-xyz\n")
        write_entry(fake_pass.store, "shared/SHORT", "abc\n")
        result = source.fetch(
            {"enabled": True, "store_path": str(fake_pass.store), "subdirs": ["shared"]},
            host.services.profile_home,
        )
        assert result.ok
        assert "SHORT" in result.secrets  # injected, just too short to scrub for

        event = ModelOutput(
            response_text="key is s3cr3t-value-xyz and another-secret-value please rotate",
            session_id="s1",
            model="m",
            platform="test",
            turn_id=None,
        )
        assert host.fire_hook(model.output, event) == [
            "key is [REDACTED:TOKEN_A] and [REDACTED] please rotate"
        ]

        clean = ModelOutput(
            response_text="nothing here", session_id="s1", model="m",
            platform="test", turn_id=None,
        )
        assert host.fire_hook(model.output, clean) == [None]

        # The short value was never registered for scrubbing.
        assert "SHORT" not in _submodule("vault")._fetched_values
