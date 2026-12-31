"""SDK-style tests for the Eva ``google`` model-provider plugin (offline, fake HTTP only)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from conftest import PLUGIN_ROOT, load_plugin_module, model_profile

api_key_mod = load_plugin_module("api_key")
native_mod = load_plugin_module("native_adapter")
client_mod = load_plugin_module("client")


def _mock_http(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)


def test_manifest_and_profile_are_sdk_only_gemini_api_key(tmp_path):
    manifest = (PLUGIN_ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: google" in manifest
    assert "kind: model-provider" in manifest
    assert "version: 1.4.0" in manifest
    assert 'requires_hermes: ">=1.1.0"' in manifest
    assert "author: Akita Labs" in manifest
    assert "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/google" in manifest
    assert "GOOGLE_API_KEY" in manifest and "GEMINI_API_KEY" in manifest and "GEMINI_BASE_URL" in manifest
    assert "oauth:" not in manifest and "oauth" not in manifest.lower()

    with model_profile(tmp_path, {"GEMINI_API_KEY": "test-key"}) as (module, profile, _fakes, _host):
        assert len(module.plugin.model_factories) == 1
        assert profile.name == "gemini"
        assert profile.aliases == ("google", "google-gemini", "google-ai-studio")
        assert profile.env_vars == ("GOOGLE_API_KEY", "GEMINI_API_KEY")
        assert profile.base_url == "https://generativelanguage.googleapis.com/v1beta"
        assert profile.base_url_env_var == "GEMINI_BASE_URL"
        assert profile.auth_type == "api_key"
        assert profile.default_aux_model == "gemini-3.6-flash"
        assert profile.models_dev_id == "google"
        assert profile.static_models[0] == "gemini-3.8-flash"
        assert "gemini-4-neon" in profile.static_models
        assert profile.hostnames == ("generativelanguage.googleapis.com",)


def test_declared_secret_resolution_and_create_client_fallback(tmp_path, monkeypatch):
    with model_profile(tmp_path, {"GEMINI_API_KEY": "gem-key"}) as (_module, profile, _fakes, _host):
        assert profile.resolve_api_key_secret() == ("gem-key", "GEMINI_API_KEY")

    with model_profile(tmp_path, {"GOOGLE_API_KEY": "goog-key", "GEMINI_API_KEY": "gem-key"}) as (
        _module, profile, _fakes, _host
    ):
        assert profile.resolve_api_key_secret() == ("goog-key", "GOOGLE_API_KEY")

    with model_profile(tmp_path, {}) as (_module, profile, _fakes, _host):
        assert profile.resolve_api_key_secret() is None

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("x-goog-api-key"))
        return httpx.Response(200, json={"id": "int_1", "status": "completed",
                                         "steps": [{"type": "model_output", "content": [{"type": "text", "text": "ok"}]}],
                                         "usage": {}})

    with model_profile(tmp_path, {"GEMINI_API_KEY": "fallback-key"}) as (_module, profile, _fakes, _host):
        monkeypatch.setattr(api_key_mod, "provider_http_client", lambda _base: _mock_http(handler))
        client = profile.create_client(api_key="", base_url=profile.base_url)
        try:
            result = client.chat.completions.create(
                model="gemini-3.6-flash", messages=[{"role": "user", "content": "hi"}]
            )
        finally:
            client.close()
    assert result.choices[0].message.content == "ok"
    assert seen == ["fallback-key"]


def test_thinking_config_translation_native_openai_compat_and_long_decode(tmp_path):
    with model_profile(tmp_path, {}) as (_module, profile, _fakes, _host):
        assert profile.build_extra_body(
            model="gemini-3.6-flash", reasoning_config={"enabled": True, "effort": "high"}
        ) == {"thinking_config": {"includeThoughts": True, "thinkingLevel": "high"}}
        assert profile.build_extra_body(model="gemini-3.6-flash", reasoning_config=None) == {}
        assert profile.build_extra_body(model="gemini-2.5-flash", reasoning_config={"effort": "medium"}) == {
            "thinking_config": {"includeThoughts": True}
        }
        assert profile.build_extra_body(
            model="gemini-4-argon", reasoning_config={"effort": "xhigh"}
        ) == {
            "thinking_config": {"includeThoughts": True, "thinkingLevel": "high"},
            "max_output_tokens": 262144,
        }
        assert profile.build_extra_body(
            model="gemini-3.6-flash", reasoning_config={"effort": "high"},
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        ) == {"extra_body": {"google": {"thinking_config": {
            "include_thoughts": True, "thinking_level": "high"
        }}}}
        assert profile.implicit_max_output_tokens() == 65535


def test_create_client_selects_native_or_openai_compat(tmp_path, monkeypatch):
    monkeypatch.setattr(api_key_mod, "provider_http_client", lambda _base: _mock_http(
        lambda _request: httpx.Response(200, json={})
    ))
    with model_profile(tmp_path, {"GEMINI_API_KEY": "key"}) as (_module, profile, _fakes, _host):
        native = profile.create_client(api_key="key", base_url=profile.base_url)
        assert isinstance(native, client_mod.GeminiClient)
        native.close()

        compat = profile.create_client(
            api_key="key", base_url="https://generativelanguage.googleapis.com/v1beta/openai"
        )
        assert compat is None

        vertex = profile.create_client(
            api_key="key", base_url="https://aiplatform.googleapis.com/v1beta1"
        )
        assert isinstance(vertex, client_mod.GeminiClient)
        vertex.close()

        assert client_mod.uses_interactions("gemini-3.6-flash", profile.base_url) is True
        assert client_mod.uses_interactions("gemini-2.5-flash", profile.base_url) is False
        assert client_mod.uses_interactions("gemini-3.6-flash", "https://aiplatform.googleapis.com/v1beta1") is False


def test_fetch_models_uses_native_endpoint_and_api_key_header(tmp_path, monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["key"] = request.headers.get("x-goog-api-key")
        return httpx.Response(200, json={"models": [
            {"name": "models/gemini-3.6-flash"},
            {"name": "models/gemini-4-neon"},
        ]})

    monkeypatch.setattr(api_key_mod, "provider_http_client", lambda _base: _mock_http(handler))
    with model_profile(tmp_path, {"GEMINI_API_KEY": "list-key"}) as (_module, profile, _fakes, _host):
        assert profile.fetch_models(api_key="list-key", base_url=profile.base_url) == [
            "gemini-3.6-flash", "gemini-4-neon"
        ]
    assert "/v1beta/models" in captured["url"]
    assert "pageSize=1000" in captured["url"]
    assert captured["key"] == "list-key"


def test_generate_content_non_streaming_roundtrip_and_headers():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "hello"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2},
        })

    with _mock_http(handler) as http:
        client = client_mod.GeminiClient(api_key="api-key", http_client=http)
        response = client.chat.completions.create(
            model="gemini-2.5-flash", messages=[{"role": "user", "content": "hi"}]
        )
        client.close()

    assert captured["url"].endswith("/models/gemini-2.5-flash:generateContent")
    assert captured["headers"]["x-goog-api-key"] == "api-key"
    assert captured["body"]["contents"] == [{"role": "user", "parts": [{"text": "hi"}]}]
    assert response.choices[0].message.content == "hello"
    assert response.usage.prompt_tokens == 3 and response.usage.completion_tokens == 2


def test_interactions_non_streaming_roundtrip():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "int_1", "status": "completed",
            "steps": [{"type": "model_output", "content": [{"type": "text", "text": "ok"}]}],
            "usage": {},
        })

    with _mock_http(handler) as http:
        client = client_mod.GeminiClient(api_key="api-key", http_client=http)
        response = client.chat.completions.create(
            model="gemini-3.6-flash", messages=[{"role": "user", "content": "hi"}]
        )
        client.close()

    assert captured["url"].endswith("/v1beta/interactions")
    assert captured["body"]["model"] == "gemini-3.6-flash"
    assert response.choices[0].message.content == "ok"


def test_validate_setup_api_key_rejects_free_tier_and_accepts_paid(tmp_path, monkeypatch):
    with model_profile(tmp_path, {}) as (_module, profile, _fakes, _host):
        monkeypatch.setattr(native_mod, "probe_gemini_tier", lambda key, base: "free")
        assert profile.validate_setup_api_key("k") is False
        monkeypatch.setattr(native_mod, "probe_gemini_tier", lambda key, base: "paid")
        assert profile.validate_setup_api_key("k") is True
        monkeypatch.setattr(native_mod, "probe_gemini_tier", lambda key, base: "unknown")
        assert profile.validate_setup_api_key("k") is True
