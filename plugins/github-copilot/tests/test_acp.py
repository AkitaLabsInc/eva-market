"""copilot-acp: env-token evidence, Accounts card status, shared catalog delegation and hints."""

from __future__ import annotations

import os
import stat
import time

GH_USER = "ghu_" + "u" * 36


def _fake_cli(tmp_path):
    path = tmp_path / "copilot"
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(path, stat.S_IRWXU)
    return str(path)


def test_missing_cli_reads_as_unconfigured_and_never_signed_out(acp):
    status = acp.account_status()
    assert status["logged_in"] is False
    assert status["configured"] is False
    assert status["source"] == "copilot_cli"
    assert status["source_label"] == "GitHub Copilot CLI not found on PATH"


def test_a_configured_cli_reads_as_managed_by_the_cli(make_profiles, tmp_path, monkeypatch):
    command = _fake_cli(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    _copilot, acp = make_profiles({"HERMES_COPILOT_ACP_COMMAND": command})
    status = acp.account_status()
    assert status["configured"] is True
    assert status["logged_in"] is False
    assert status["source_label"] == f"Managed by the GitHub Copilot CLI ({command})"


def test_default_command_resolves_from_path(make_profiles, tmp_path, monkeypatch):
    _fake_cli(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    _copilot, acp = make_profiles()
    assert acp.account_status()["configured"] is True


def test_env_token_evidence_is_reported_as_logged_in(make_profiles, tmp_path, monkeypatch):
    command = _fake_cli(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    _copilot, acp = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER, "COPILOT_CLI_PATH": command})
    assert acp.external_auth_evidence() == (True, "env: COPILOT_GITHUB_TOKEN")
    status = acp.account_status()
    assert status["logged_in"] is True
    assert status["source_label"] == "env: COPILOT_GITHUB_TOKEN"


def test_an_unsupported_token_is_not_evidence(make_profiles):
    _copilot, acp = make_profiles({"GH_TOKEN": "ghp_" + "x" * 36})
    assert acp.external_auth_evidence() == (False, None)


def test_acp_picker_catalog_is_gated_like_copilot(make_profiles, http):
    _copilot, acp = make_profiles({"GH_TOKEN": "gho_" + "o" * 36})
    calls = http()
    assert acp.picker_catalog() is None
    assert calls == []


def test_acp_picker_catalog_uses_the_shared_account_catalog(make_profiles, http):
    _copilot, acp = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http(
        {"token": "tid=acct", "expires_at": time.time() + 1800},
        {"data": [{"id": "gpt-5.4", "model_picker_enabled": True, "capabilities": {"type": "chat"},
                   "supported_endpoints": ["/chat/completions"]}]},
    )
    assert acp.picker_catalog() == ["gpt-5.4"]
    assert calls[-1]["url"] == "https://api.githubcopilot.com/models"


def test_acp_normalize_model_id_uses_the_copilot_catalog(make_profiles, http):
    _copilot, acp = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http({"data": [{"id": "gpt-6-luna", "capabilities": {"type": "chat"},
                            "supported_endpoints": ["/chat/completions"]}]})
    assert acp.normalize_model_id("openai/gpt-6-luna", api_key="tid=acct") == "gpt-6-luna"
    assert len(calls) == 1


def test_acp_live_context_length_uses_the_copilot_catalog(make_profiles, http):
    _copilot, acp = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http({"data": [{"id": "gpt-5.4", "capabilities": {"type": "chat", "limits": {"max_prompt_tokens": 200_000}}}]})
    assert acp.live_context_length("gpt-5.4", api_key="tid=acct") == 200_000
    assert len(calls) == 1


def test_acp_normalize_model_id_answers_offline_when_known(make_profiles):
    _copilot, acp = make_profiles()
    assert acp.normalize_model_id("claude-sonnet-4-5") == "claude-sonnet-4.5"
    assert acp.normalize_model_id("anthropic/claude-sonnet-4.5") == "claude-sonnet-4.5"


def test_acp_invalidate_catalog_cache_clears_the_shared_memos(acp, mods):
    catalog = mods("copilot.catalog")
    catalog._github_model_catalog_cache = [{"id": "x"}]
    catalog._copilot_context_cache = {"x": 1}
    acp.invalidate_catalog_cache()
    assert catalog._github_model_catalog_cache is None and catalog._copilot_context_cache == {}


def test_acp_hints_name_the_cli_and_its_login(acp):
    assert "HERMES_COPILOT_ACP_COMMAND" in acp.missing_command_hint()
    assert "copilot login" in acp.missing_credentials_hint()


def test_acp_account_card_points_at_the_cli_login(acp):
    assert acp.account_card["flow"] == "external"
    assert acp.account_card["cli_command"] == "copilot login"
    assert acp.account_card["name"] == "GitHub Copilot (ACP)"
