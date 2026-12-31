"""Copilot catalog: live /models fetch, picker gate, context windows, id normalization, reasoning sets."""

from __future__ import annotations

import time

import pytest

GH_USER = "ghu_" + "u" * 36


def _exchange_reply():
    return {"token": "tid=acct", "expires_at": time.time() + 1800}


def _catalog_payload(*rows):
    return {"data": list(rows)}


def _model_row(model_id: str, **over):
    row = {"id": model_id, "model_picker_enabled": True, "capabilities": {"type": "chat"},
           "supported_endpoints": ["/chat/completions"], "source": "test"}
    row.update(over)
    return row


# ── picker catalog ──

def test_picker_catalog_is_gated_on_the_copilot_only_env_token(make_profiles, http):
    copilot, _ = make_profiles({"GH_TOKEN": "gho_" + "o" * 36})
    calls = http()
    assert copilot.picker_catalog() is None
    assert calls == []


def test_picker_catalog_lists_chat_models_for_a_chosen_account(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http(
        _exchange_reply(),
        _catalog_payload(
            _model_row("gpt-5.4"),
            _model_row("gpt-5.4-mini"),
            _model_row("image-model", capabilities={"type": "image"}),
            _model_row("hidden-model", model_picker_enabled=False),
            _model_row("embedding-only", supported_endpoints=["/embeddings"]),
        ),
    )
    assert copilot.picker_catalog() == ["gpt-5.4", "gpt-5.4-mini"]
    assert calls[-1]["url"] == "https://api.githubcopilot.com/models"
    assert calls[-1]["headers"]["Authorization"] == "Bearer tid=acct"
    assert calls[-1]["headers"]["Editor-Version"] == "vscode/1.104.1"


def test_picker_catalog_retries_without_the_picker_flag_when_every_model_hides(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http(_exchange_reply(), _catalog_payload(
        _model_row("gpt-5.4", model_picker_enabled=False), _model_row("gpt-5-mini", model_picker_enabled=False)))
    assert copilot.picker_catalog() == ["gpt-5.4", "gpt-5-mini"]
    assert len(calls) == 2  # exchange + one catalog GET


def test_picker_catalog_degrades_to_none_when_the_fetch_fails(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    http(_exchange_reply(), OSError("offline"), OSError("offline"))
    assert copilot.picker_catalog() is None


def test_picker_catalog_force_refresh_drops_the_memo(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http(
        _exchange_reply(), _catalog_payload(_model_row("gpt-5.4")),
        _catalog_payload(_model_row("gpt-5.4"), _model_row("gpt-6-luna")),
    )
    assert copilot.picker_catalog() == ["gpt-5.4"]
    assert copilot.picker_catalog() == ["gpt-5.4"]  # cached
    assert len(calls) == 2
    assert copilot.picker_catalog(force_refresh=True) == ["gpt-5.4", "gpt-6-luna"]
    assert len(calls) == 3


def test_invalidate_catalog_cache_clears_copilot_memos(copilot, mods):
    catalog = mods("copilot.catalog")
    catalog._github_model_catalog_cache = [{"id": "x"}]
    catalog._copilot_context_cache = {"x": 1}
    copilot.invalidate_catalog_cache()
    assert catalog._github_model_catalog_cache is None
    assert catalog._copilot_context_cache == {}


# ── context windows ──

def test_live_context_length_prefers_max_context_window_tokens(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http(_catalog_payload(
        _model_row("gpt-5.4", capabilities={"type": "chat", "limits": {
            "max_context_window_tokens": 400_000, "max_prompt_tokens": 272_000}}),
        _model_row("old-model", capabilities={"type": "chat", "limits": {"max_prompt_tokens": 128_000}}),
    ))
    assert copilot.live_context_length("gpt-5.4") == 400_000
    assert copilot.live_context_length("old-model") == 128_000
    assert copilot.live_context_length("missing-model") is None
    assert len(calls) == 1  # one account catalog warms every model's window


def test_live_context_length_is_cached_per_credential(make_profiles, http, mods):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    catalog = mods("copilot.catalog")
    row = _model_row("gpt-5.4", capabilities={"type": "chat", "limits": {"max_prompt_tokens": 200_000}})
    calls = http(_catalog_payload(row))
    assert copilot.live_context_length("gpt-5.4", api_key="tid=acct") == 200_000
    assert copilot.live_context_length("gpt-5.4", api_key="tid=acct") == 200_000
    assert len(calls) == 1
    assert catalog._copilot_context_cache_key is not None


# ── id normalization ──

@pytest.mark.parametrize("given, expected", [
    ("openai/gpt-4o", "gpt-4o"),
    ("anthropic/claude-sonnet-4.5", "claude-sonnet-4.5"),
    ("claude-sonnet-4-5", "claude-sonnet-4.5"),
    ("claude-opus-4-6", "claude-opus-4.6"),
    ("x-ai/grok-4.7", "grok-4.7"),
    ("tenant/custom/model", "tenant/custom/model"),
    ("", ""),
])
def test_normalize_model_id(given, expected, copilot):
    assert copilot.normalize_model_id(given) == expected


def test_normalize_model_id_keeps_a_catalog_id_verbatim(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http(_catalog_payload(_model_row("gpt-6-luna")))
    assert copilot.normalize_model_id("openai/gpt-6-luna", api_key="tid=acct") == "gpt-6-luna"
    assert len(calls) == 1


# ── reasoning efforts ──

def test_structured_catalog_reasoning_efforts_are_authoritative(mods):
    catalog = mods("copilot.catalog")
    rows = [{"id": "gpt-5.4", "capabilities": {"type": "chat", "supports": {"reasoning_effort": ["low", "high"]}}}]
    assert catalog.github_model_reasoning_efforts("gpt-5.4", catalog=rows) == ["low", "high"]
    rows = [{"id": "gpt-5.4", "capabilities": {"type": "chat", "supports": {}}}]
    assert catalog.github_model_reasoning_efforts("gpt-5.4", catalog=rows) == []


def test_legacy_capability_list_requires_the_reasoning_tag(mods):
    catalog = mods("copilot.catalog")
    rows = [{"id": "gpt-5.4", "capabilities": ["chat"]}]
    assert catalog.github_model_reasoning_efforts("gpt-5.4", catalog=rows) == []
    rows = [{"id": "gpt-5.4", "capabilities": ["chat", "reasoning"]}]
    assert catalog.github_model_reasoning_efforts("gpt-5.4", catalog=rows) == ["minimal", "low", "medium", "high"]


@pytest.mark.parametrize("model, expected", [
    ("gpt-5.4", ["minimal", "low", "medium", "high"]),
    ("gpt-6-astra", ["low", "medium", "high", "xhigh", "max"]),
    ("claude-sonnet-5", ["low", "medium", "high", "xhigh", "max"]),
    ("gemini-3.8-pro", ["low", "medium", "high"]),
    ("o3-mini", ["low", "medium", "high"]),
    ("gpt-4.1", []),
])
def test_offline_reasoning_effort_patterns(model, expected, mods):
    catalog = mods("copilot.catalog")
    assert catalog.github_model_reasoning_efforts(model, catalog=[]) == expected


# ── /models probe and static list ──

def test_probe_models_answers_only_for_copilot_hosts(copilot, http):
    calls = http(_catalog_payload(_model_row("gpt-5.4")))
    assert copilot.probe_models(base_url="https://api.openai.com/v1") is None
    assert calls == []
    ids, probed_url, resolved = copilot.probe_models(base_url="https://models.github.ai")
    assert ids == ["gpt-5.4"]
    assert probed_url == "https://api.githubcopilot.com/models"
    assert resolved == "https://api.githubcopilot.com"


def test_curated_list_is_the_profile_static_fallback(copilot):
    assert "gpt-5.4" in copilot.static_models
    assert "claude-sonnet-4.5" in copilot.static_models
