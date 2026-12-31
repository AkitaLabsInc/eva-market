"""Wire quirks: per-model api_mode, editor/initiator headers, max-tokens param, reasoning payloads."""

from __future__ import annotations

import pytest

GH_USER = "ghu_" + "u" * 36


# ── api_mode ──

@pytest.mark.parametrize("model, endpoints, expected", [
    ("grok-4.7", ["/responses"], "codex_responses"),
    ("new-vendor-model", ["/responses"], "codex_responses"),
    ("new-vendor-model", [" /V1/responses/ "], "codex_responses"),
    ("gpt-6-luna", ["/chat/completions"], "chat_completions"),
    ("grok-chat", ["/v1/chat/completions/"], "chat_completions"),
    ("gpt-5-mini", ["/responses"], "codex_responses"),
    ("gpt-6-luna", ["/responses", "/chat/completions"], "codex_responses"),
    ("gpt-5-mini", ["/responses", "/chat/completions"], "chat_completions"),
    ("mai-code-1.1-flash", ["/responses", "ws:/responses"], "codex_responses"),
    ("mai-code-2", ["/chat/completions", "/responses"], "codex_responses"),
    ("mai-code-2-flash", ["/chat/completions", "/responses"], "codex_responses"),
    ("mai-code-2", ["/chat/completions"], "chat_completions"),
    ("mai-code-2", [], "codex_responses"),
    ("mai-code-2", None, "codex_responses"),
    ("maifoo-1", ["/chat/completions", "/responses"], "chat_completions"),
    ("grok-dual", ["/responses", "/chat/completions"], "chat_completions"),
    ("new-vendor-model", ["/responses", "/chat/completions"], "chat_completions"),
    ("claude-opus-4.6", ["/v1/messages", "/chat/completions"], "chat_completions"),
    ("claude-opus-4.6", ["/v1/messages"], "chat_completions"),
    ("new-vendor-model", ["ws:/responses"], "chat_completions"),
    ("new-vendor-model", ["https://example.test/responses"], "chat_completions"),
    ("new-vendor-model", ["/responses", None, 7], "codex_responses"),
    ("grok-4.7", [], "codex_responses"),
    ("grok-4.7", None, "codex_responses"),
    ("grok-4.7", "/chat/completions", "codex_responses"),
    ("gpt-5-mini", [], "chat_completions"),
])
def test_catalog_http_endpoints_override_family_defaults(model, endpoints, expected, mods):
    wire = mods("copilot.wire")
    rows = [{"id": model, "supported_endpoints": endpoints}]
    assert wire.model_api_mode(model, catalog=rows) == expected


@pytest.mark.parametrize("model, expected", [
    ("grok-4.7", "codex_responses"),
    ("x-ai/grok-4.7", "codex_responses"),
    ("xai/grok-4.7", "codex_responses"),
    ("github-copilot/grok-4.7", "codex_responses"),
    ("grok-code-fast-1", "codex_responses"),
    ("grokfoo-1", "chat_completions"),
    ("tenant/custom/grok-4.7", "chat_completions"),
    ("mai-code-2", "codex_responses"),
    ("mai-code-2-flash", "codex_responses"),
    ("microsoft/mai-code-2", "codex_responses"),
    ("github-copilot/mai-code-2-flash", "codex_responses"),
    ("maifoo-1", "chat_completions"),
    ("tenant/custom/mai-code-2", "chat_completions"),
    ("openai/gpt-6-luna", "codex_responses"),
    ("gpt-5-mini", "chat_completions"),
    ("claude-opus-4.6", "chat_completions"),
    ("gemini-3.1-pro-preview", "chat_completions"),
    ("new-vendor-model", "chat_completions"),
    ("", "chat_completions"),
])
def test_keyless_hook_normalizes_ids_without_catalog_io(model, expected, copilot, http, mods, monkeypatch):
    """The pure hot path (no api_key) must answer offline: the autouse guard fails any request."""
    calls = http()
    assert copilot.api_mode_for_model(model) == expected
    assert copilot.api_mode_for_model(model, api_key="") == expected
    assert calls == []


def test_credentialed_hook_fetches_the_account_catalog_once(copilot, http):
    calls = http({"data": [{"id": "new-vendor-model", "supported_endpoints": ["/responses"], "capabilities": {"type": "chat"}}]})
    assert copilot.api_mode_for_model("x-vendor/new-vendor-model", api_key="tid=acct") == "codex_responses"
    assert len(calls) == 1
    assert calls[0]["headers"]["Authorization"] == "Bearer tid=acct"
    assert calls[0]["url"] == "https://api.githubcopilot.com/models"


def test_keyless_hook_never_borrows_another_accounts_cached_catalog(copilot, http, mods):
    catalog = mods("copilot.catalog")
    catalog._github_model_catalog_cache = [{"id": "grok-4.7", "supported_endpoints": ["/chat/completions"]}]
    catalog._github_model_catalog_cache_key = "other-account"
    catalog._github_model_catalog_cache_time = 0.0  # expired on the monotonic clock
    calls = http()
    assert copilot.api_mode_for_model("grok-4.7") == "codex_responses"
    assert calls == []


@pytest.mark.parametrize("model, catalog_id", [
    ("x-ai/grok-4.7", "grok-4.7"),
    ("github-copilot/grok-4.7", "grok-4.7"),
    ("tenant/custom/model", "tenant/custom/model"),
])
def test_catalog_lookup_matches_the_normalized_id(model, catalog_id, mods):
    wire = mods("copilot.wire")
    rows = [{"id": catalog_id, "supported_endpoints": ["/responses"]}]
    assert wire.model_api_mode(model, catalog=rows) == "codex_responses"


# ── headers and params ──

@pytest.mark.parametrize("base_url", [
    "https://api.githubcopilot.com",
    "https://api.individual.githubcopilot.com",
    "https://api.business.githubcopilot.com",
    "https://copilot-api.acme.ghe.com",
])
def test_editor_headers_sent_to_copilot_hosts(base_url, copilot):
    headers = copilot.client_headers(base_url=base_url, api_key=GH_USER)
    assert headers["Editor-Version"] == "vscode/1.104.1"
    assert headers["Copilot-Integration-Id"] == "vscode-chat"
    assert headers["Editor-Plugin-Version"] == "copilot-chat/0.26.7"
    assert headers["X-GitHub-Api-Version"] == "2026-08-01"
    assert headers["x-initiator"] == "agent"
    assert "Copilot-Vision-Request" not in headers
    assert copilot.client_headers(base_url=base_url, api_key=GH_USER, has_images=True)["Copilot-Vision-Request"] == "true"


@pytest.mark.parametrize("base_url", [
    "https://api.openai.com/v1", "https://evil.example/githubcopilot.com",
    "https://githubcopilot.com.evil.example",
])
def test_no_editor_headers_for_other_hosts(base_url, copilot):
    assert copilot.client_headers(base_url=base_url, api_key=GH_USER) is None


def test_fine_grained_pat_uses_the_copilot_cli_attribution(copilot):
    headers = copilot.client_headers(base_url="https://api.githubcopilot.com", api_key="github_pat_" + "p" * 30)
    assert headers["Editor-Version"] == "copilot/1.0.99"
    assert headers["Copilot-Integration-Id"] == "copilot-developer-cli"
    assert "Editor-Plugin-Version" not in headers


def test_pat_attribution_falls_back_to_the_env_token(make_profiles):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": "github_pat_" + "p" * 30})
    headers = copilot.client_headers(base_url="https://api.githubcopilot.com", api_key="")
    assert headers["Editor-Version"] == "copilot/1.0.99"


@pytest.mark.parametrize("base_url, initiated, expected", [
    ("https://api.githubcopilot.com", True, {"x-initiator": "user"}),
    ("https://models.github.ai", True, {"x-initiator": "user"}),
    ("https://api.individual.githubcopilot.com", True, {}),
    ("https://api.githubcopilot.com", False, {}),
])
def test_request_headers_mark_only_the_first_user_call_on_core_hosts(base_url, initiated, expected, copilot):
    assert copilot.request_headers(base_url=base_url, user_initiated=initiated) == expected


@pytest.mark.parametrize("base_url, expected", [
    ("https://api.githubcopilot.com", "max_completion_tokens"),
    ("https://api.individual.githubcopilot.com", "max_completion_tokens"),
    ("https://api.openai.com/v1", None),
    ("https://copilot-api.acme.ghe.com", None),
])
def test_max_tokens_param(base_url, expected, copilot):
    assert copilot.max_tokens_param(base_url=base_url) == expected


# ── reasoning ──

def _patch_efforts(mods, monkeypatch, efforts):
    catalog = mods("copilot.catalog")
    monkeypatch.setattr(catalog, "github_model_reasoning_efforts", lambda model, **kw: list(efforts))


def test_supported_effort_is_forwarded_verbatim(copilot, mods, monkeypatch):
    _patch_efforts(mods, monkeypatch, ["minimal", "low", "medium", "high", "xhigh"])
    extra_body, top_level = copilot.build_api_kwargs_extras(
        model="gpt-5.5", reasoning_config={"effort": "xhigh"}, supports_reasoning=True)
    assert extra_body == {} and top_level == {"reasoning_effort": "xhigh"}


def test_unknown_effort_clamps_to_the_nearest_weaker_level(copilot, mods, monkeypatch):
    _patch_efforts(mods, monkeypatch, ["low", "medium", "high"])
    assert copilot.build_api_kwargs_extras(model="gemini-4-carbon", reasoning_config={"effort": "max"},
                                           supports_reasoning=True) == ({}, {"reasoning_effort": "high"})
    assert copilot.build_api_kwargs_extras(model="o-series-model", reasoning_config={"effort": "minimal"},
                                           supports_reasoning=True) == ({}, {"reasoning_effort": "low"})


def test_bespoke_effort_falls_back_to_medium_or_the_first_level(copilot, mods, monkeypatch):
    _patch_efforts(mods, monkeypatch, ["low", "medium", "high"])
    assert copilot.build_api_kwargs_extras(model="some-model", reasoning_config={"effort": "garbage"},
                                           supports_reasoning=True) == ({}, {"reasoning_effort": "medium"})
    _patch_efforts(mods, monkeypatch, ["low", "high"])
    assert copilot.build_api_kwargs_extras(model="weird-model", reasoning_config={"effort": "garbage"},
                                           supports_reasoning=True) == ({}, {"reasoning_effort": "low"})


def test_disabled_reasoning_emits_none_only_when_supported(copilot, mods, monkeypatch):
    _patch_efforts(mods, monkeypatch, ["low", "medium", "high"])
    assert copilot.build_api_kwargs_extras(
        model="gemini-4-carbon", reasoning_config={"enabled": False, "effort": "high"},
        supports_reasoning=True) == ({}, {})
    _patch_efforts(mods, monkeypatch, ["none", "low", "medium"])
    assert copilot.build_api_kwargs_extras(
        model="some-model", reasoning_config={"enabled": False}, supports_reasoning=True) == (
        {}, {"reasoning_effort": "none"})


def test_no_reasoning_extras_when_unsupported_or_unasked(copilot, mods, monkeypatch):
    _patch_efforts(mods, monkeypatch, [])
    assert copilot.build_api_kwargs_extras(model="gpt-5.4", reasoning_config={"effort": "high"},
                                           supports_reasoning=True) == ({}, {})
    _patch_efforts(mods, monkeypatch, ["low", "medium", "high"])
    assert copilot.build_api_kwargs_extras(model="gpt-5.4", reasoning_config={"effort": "high"},
                                           supports_reasoning=False) == ({}, {})
    assert copilot.build_api_kwargs_extras(model="gpt-5.4", reasoning_config={"effort": "high"},
                                           supports_reasoning=True) == ({}, {"reasoning_effort": "high"})
    assert copilot.build_api_kwargs_extras(model="", reasoning_config={"effort": "high"},
                                           supports_reasoning=True) == ({}, {})


def test_reasoning_payload_comes_from_the_catalog_clamp(copilot, mods, monkeypatch):
    patched = []
    catalog = mods("copilot.catalog")
    monkeypatch.setattr(catalog, "github_model_reasoning_efforts", lambda model, **kw: patched.append(model) or ["low", "high"])
    assert copilot.reasoning_payload("gpt-5.5", {"effort": "medium"}, base_url="https://api.githubcopilot.com") == {"effort": "low"}
    assert copilot.reasoning_payload("gpt-5.5", {"enabled": False}, base_url="https://api.githubcopilot.com") is None
    assert patched == ["gpt-5.5", "gpt-5.5"]


def test_reasoning_payload_is_none_when_the_model_takes_none(copilot, mods, monkeypatch):
    catalog = mods("copilot.catalog")
    monkeypatch.setattr(catalog, "github_model_reasoning_efforts", lambda model, **kw: [])
    assert copilot.reasoning_payload("plain-model", {"effort": "high"}, base_url="https://api.githubcopilot.com") is None


# ── Responses-route carriers and error classification ──

def test_replay_carriers_only_on_copilot_host_and_with_an_opaque_blob(copilot):
    values = {"reasoning_opaque": "blob", "reasoning_text": "why"}
    assert copilot.replay_message_carriers(values, model="gpt-5.4", base_url="https://api.githubcopilot.com") == values
    assert copilot.replay_message_carriers({"reasoning_text": "why"}, model="gpt-5.4",
                                           base_url="https://api.githubcopilot.com") == {}
    assert copilot.replay_message_carriers(values, model="gpt-5.4", base_url="https://example.test") == {}
    assert copilot.replay_message_carriers({"reasoning_opaque": "blob"}, model="gpt-5.4",
                                           base_url="https://api.individual.githubcopilot.com") == {"reasoning_opaque": "blob"}


def test_thought_signatures_replay_only_on_copilot_hosts(copilot):
    assert copilot.replays_function_thought_signature(model="gemini-3", base_url="https://api.githubcopilot.com") is True
    assert copilot.replays_function_thought_signature(model="gemini-3", base_url="https://example.test") is False


def test_connection_bound_replay_error_is_classified_as_invalid_encrypted_content(copilot):
    body = {"error": {"message": "Input item does not belong to this connection"}}
    verdict = copilot.classify_api_error(
        RuntimeError("x"), status_code=401, error_code=None, message="y", body=body, model="gpt-5.4")
    assert verdict == {"reason": "invalid_encrypted_content", "retryable": False,
                       "should_rotate_credential": False, "should_fallback": False}


def test_unrelated_errors_are_left_to_the_generic_classifier(copilot):
    body = {"error": {"message": "rate limited"}}
    assert copilot.classify_api_error(
        RuntimeError("x"), status_code=429, error_code=None, message="y", body=body, model="gpt-5.4") is None
