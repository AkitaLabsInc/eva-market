"""Vision Sidecar tests: status, describe/detect normalization, errors and CLI (offline)."""

from __future__ import annotations

import base64
import io
import json
import types
import urllib.error
import urllib.request

import pytest
from hermes_sdk import HttpResponse, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from vision_sidecar_test_support import ROOT, load_package, submodule

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-image-payload"


def _services(tmp_path, *, settings=None, secrets=None):
    base = {
        "openrouter_api_key": "test-openrouter-key",
        "roboflow_api_key": "test-roboflow-key",
        "roboflow_model_id": "coco/4",
    }
    if settings:
        base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base, secrets=secrets or {}).to_services()


def _openrouter_reply(content: str) -> dict:
    return {
        "id": "gen-1",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20},
    }


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, *, headers=None, body=None, timeout=30, redact=()):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}),
             "body": body, "timeout": timeout, "redact": tuple(redact)}
        )
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url, body)
                return payload
        raise AssertionError(f"unexpected request: {method} {url}")


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["vision_describe", "vision_detect", "vision_sidecar_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "vision-sidecar"
        assert tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: vision-sidecar" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [line.strip()[2:].strip() for line in block.splitlines() if line.strip().startswith("- ")]
    assert sorted(declared) == names
    assert "openrouter_api_key:" in text and "roboflow_model_id:" in text
    assert "OPENROUTER_API_KEY" in text and "ROBOFLOW_API_KEY" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "vision-sidecar",
        "vision-sidecar status",
        "vision-sidecar describe",
        "vision-sidecar detect",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_without_keys_reports_unconfigured(tmp_path):
    store = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings={}).to_services()
    result = store.status(services)
    assert result["ok"] is True
    assert result["configured"] is False
    assert result["configured_backends"] == []
    assert result["backends"]["openrouter"]["key_source"] is None
    assert result["backends"]["roboflow"]["key_source"] is None


def test_status_reports_sources_and_never_key_values(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-openrouter-secret")
    services = FakeServices(
        profile_home=tmp_path,
        settings={"vision_model": "google/gemini-2.5-flash", "roboflow_model_id": "proj/2"},
        secrets={"ROBOFLOW_API_KEY": "secret-roboflow-value"},
    ).to_services()
    result = store.status(services)
    assert result["configured_backends"] == ["openrouter", "roboflow"]
    assert result["backends"]["openrouter"]["key_source"] == "env:OPENROUTER_API_KEY"
    assert result["backends"]["openrouter"]["model"] == "google/gemini-2.5-flash"
    assert result["backends"]["openrouter"]["model_is_default"] is False
    assert result["backends"]["roboflow"]["key_source"] == "secrets:ROBOFLOW_API_KEY"
    assert result["backends"]["roboflow"]["configured"] is True
    dumped = json.dumps(result)
    assert "env-openrouter-secret" not in dumped
    assert "secret-roboflow-value" not in dumped


def test_status_setting_wins_over_env(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-secret")
    services = FakeServices(
        profile_home=tmp_path, settings={"openrouter_api_key": "setting-secret"},
    ).to_services()
    result = store.status(services)
    assert result["backends"]["openrouter"]["key_source"] == "settings.openrouter_api_key"
    assert "setting-secret" not in json.dumps(result)


def test_roboflow_needs_model_id_to_be_configured(tmp_path):
    store = submodule("store")
    services = FakeServices(
        profile_home=tmp_path,
        settings={"roboflow_api_key": "rf-secret", "roboflow_model_id": ""},
    ).to_services()
    result = store.status(services)
    assert result["backends"]["roboflow"]["key_present"] is True
    assert result["backends"]["roboflow"]["configured"] is False


# ── describe ─────────────────────────────────────────────────────────────────


def test_describe_local_file_builds_multimodal_request(tmp_path, monkeypatch):
    store = submodule("store")
    image = tmp_path / "frame.png"
    image.write_bytes(PNG_BYTES)
    model_content = json.dumps({
        "observation": "A person stands near the north gate.",
        "confidence": 0.92,
        "hazards": ["person near roadway"],
        "recommended_action": "Review the frame; no automatic action.",
    })
    fake = FakeFetcher([("openrouter.ai", _openrouter_reply(model_content))])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    result = store.describe(services, str(image))
    assert result["ok"] is True
    assert result["backend"] == "openrouter"
    assert result["model"] == "openai/gpt-4o-mini"
    assert result["observation"].startswith("A person stands")
    assert result["confidence"] == 0.92
    assert result["hazards"] == ["person near roadway"]
    assert result["recommended_action"].startswith("Review the frame")
    assert result["low_confidence"] is False
    assert result["prompt_used"] == "default"
    assert result["image"] == {"kind": "file", "mime": "image/png", "bytes": len(PNG_BYTES)}
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-openrouter-key"
    assert call["headers"]["X-Title"] == "Eva Vision Sidecar"
    assert call["timeout"] == 30
    body = json.loads(call["body"].decode("utf-8"))
    assert body["model"] == "openai/gpt-4o-mini"
    assert body["temperature"] == 0
    assert body["messages"][0]["role"] == "system"
    user_content = body["messages"][1]["content"]
    assert user_content[0]["type"] == "text"
    assert "strict JSON" in user_content[0]["text"]
    expected_data = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")
    assert user_content[1]["image_url"]["url"] == expected_data
    assert call["redact"] == ("test-openrouter-key",)


def test_describe_url_custom_prompt_model_and_fenced_json(tmp_path, monkeypatch):
    store = submodule("store")
    content = "```json\n" + json.dumps({
        "observation": "Delivery van at loading dock.",
        "confidence": 0.71,
        "hazards": [],
        "recommended_action": "Log the observation.",
    }) + "\n```"
    fake = FakeFetcher([("openrouter.ai", _openrouter_reply(content))])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    result = store.describe(
        services,
        "https://images.example.invalid/frame.jpg",
        prompt="Focus on vehicles.",
        model="anthropic/claude-3.5-sonnet",
    )
    assert result["model"] == "anthropic/claude-3.5-sonnet"
    assert result["prompt_used"] == "custom"
    assert result["observation"] == "Delivery van at loading dock."
    assert result["confidence"] == 0.71
    assert result["low_confidence"] is False
    assert result["image"] == {"kind": "url"}
    body = json.loads(fake.calls[0]["body"].decode("utf-8"))
    user_content = body["messages"][1]["content"]
    assert user_content[0]["text"] == "Focus on vehicles."
    assert user_content[1]["image_url"]["url"] == "https://images.example.invalid/frame.jpg"


def test_describe_low_or_missing_confidence_flags_low_confidence(tmp_path, monkeypatch):
    store = submodule("store")
    image = tmp_path / "frame.jpg"
    image.write_bytes(b"jpeg-bytes")
    for payload, expected_conf in [
        ({"observation": "x", "confidence": 0.2, "hazards": [], "recommended_action": "y"}, 0.2),
        ({"observation": "x", "hazards": "maybe", "recommended_action": "y"}, None),
    ]:
        fake = FakeFetcher([("openrouter.ai", _openrouter_reply(json.dumps(payload)))])
        monkeypatch.setattr(store, "fetch_json", fake)
        result = store.describe(_services(tmp_path), str(image))
        assert result["confidence"] == expected_conf
        assert result["low_confidence"] is True


def test_describe_missing_key_returns_tool_error(tmp_path):
    tools = submodule("tools")
    services = FakeServices(profile_home=tmp_path, settings={}).to_services()
    result = tools.handle_describe(services, tools.DescribeParams(image="x.png"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "missing_api_key"
    assert "OPENROUTER_API_KEY" in result.message


def test_describe_image_errors(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    missing = tools.handle_describe(services, tools.DescribeParams(image=str(tmp_path / "nope.png")))
    assert isinstance(missing, ToolError) and missing.details["reason"] == "image_not_found"
    bad_ext = tmp_path / "note.txt"
    bad_ext.write_text("hello")
    wrong = tools.handle_describe(services, tools.DescribeParams(image=str(bad_ext)))
    assert isinstance(wrong, ToolError) and wrong.details["reason"] == "unsupported_image_type"
    blank = tools.handle_describe(services, tools.DescribeParams(image="   "))
    assert isinstance(blank, ToolError) and blank.details["reason"] == "invalid_image"
    scheme = tools.handle_describe(services, tools.DescribeParams(image="ftp://example.invalid/a.png"))
    assert isinstance(scheme, ToolError) and scheme.details["reason"] == "invalid_image"
    creds = tools.handle_describe(
        services, tools.DescribeParams(image="https://user:pass@example.invalid/a.png")
    )
    assert isinstance(creds, ToolError) and creds.details["reason"] == "invalid_image"


def test_describe_size_cap(tmp_path):
    store = submodule("store")
    image = tmp_path / "big.png"
    image.write_bytes(b"x" * 5000)
    services = _services(tmp_path, settings={"max_image_bytes": 1024})
    with pytest.raises(store.VisionError) as info:
        store.describe(services, str(image))
    assert info.value.reason == "image_too_large"
    tools = submodule("tools")
    result = tools.handle_describe(services, tools.DescribeParams(image=str(image)))
    assert isinstance(result, ToolError) and result.details["reason"] == "image_too_large"


def test_describe_provider_and_model_json_errors_return_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    image = tmp_path / "frame.png"
    image.write_bytes(PNG_BYTES)
    services = _services(tmp_path)

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("openrouter.ai", store.VisionError(
            "Provider request failed (HTTP 401): unauthorized",
            reason="auth", status=401))]),
    )
    result = tools.handle_describe(services, tools.DescribeParams(image=str(image)))
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "auth", "status": 401}

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("openrouter.ai", _openrouter_reply("not json"))]))
    bad = tools.handle_describe(services, tools.DescribeParams(image=str(image)))
    assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_model_json"

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("openrouter.ai", _openrouter_reply(json.dumps({"unrelated": True}))) ]),
    )
    missing_fields = tools.handle_describe(services, tools.DescribeParams(image=str(image)))
    assert isinstance(missing_fields, ToolError)
    assert missing_fields.details["reason"] == "invalid_model_json"


# ── detect ───────────────────────────────────────────────────────────────────


def test_detect_local_file_normalizes_bboxes(tmp_path, monkeypatch):
    store = submodule("store")
    image = tmp_path / "frame.jpg"
    image.write_bytes(b"jpeg-bytes")
    roboflow_reply = {
        "predictions": [
            {"x": 100, "y": 50, "width": 40, "height": 20, "confidence": 0.6, "class": "car"},
            {"x": 200, "y": 100, "width": 80, "height": 40, "confidence": 0.95, "class": "person"},
            {"x": 10, "y": 10, "width": 4, "height": 4, "confidence": "0.4", "class_id": 0},
        ],
        "image": {"width": 400, "height": 200},
    }
    fake = FakeFetcher([("detect.roboflow.com", roboflow_reply)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detect(_services(tmp_path), str(image))
    assert result["ok"] is True
    assert result["backend"] == "roboflow"
    assert result["model_id"] == "coco/4"
    assert result["count"] == 3
    assert result["bbox_format"] == "xywh_normalized_top_left"
    assert result["image"] == {"width": 400, "height": 200}
    assert result["image_source"] == {"kind": "file", "mime": "image/jpeg", "bytes": 10}
    first = result["detections"][0]
    assert first == {
        "label": "person", "confidence": 0.95,
        "bbox": [round((200 - 40) / 400, 4), round((100 - 20) / 200, 4), 0.2, 0.2],
    }
    assert result["detections"][1]["label"] == "car"
    assert result["detections"][1]["confidence"] == 0.6
    assert result["detections"][2]["label"] == "unknown"
    assert result["detections"][2]["confidence"] == 0.4
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://detect.roboflow.com/coco/4?api_key=test-roboflow-key"
    assert call["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    assert call["body"] == base64.b64encode(b"jpeg-bytes")
    assert call["redact"] == ("test-roboflow-key",)


def test_detect_url_uses_image_query_param(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("detect.roboflow.com", {"predictions": [], "image": {"width": 10, "height": 10}})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detect(
        _services(tmp_path),
        "https://images.example.invalid/frame.jpg?x=1&y=2",
        model_id="my-project/3",
    )
    assert result["count"] == 0
    assert result["model_id"] == "my-project/3"
    url = fake.calls[0]["url"]
    assert url.startswith("https://detect.roboflow.com/my-project/3?")
    assert "image=https%3A%2F%2Fimages.example.invalid%2Fframe.jpg%3Fx%3D1%26y%3D2" in url
    assert fake.calls[0]["body"] == b""


def test_detect_without_image_dimensions_reports_pixels(tmp_path, monkeypatch):
    store = submodule("store")
    image = tmp_path / "frame.png"
    image.write_bytes(PNG_BYTES)
    fake = FakeFetcher([("detect.roboflow.com", {"predictions": [
        {"x": 50, "y": 40, "width": 20, "height": 10, "confidence": 0.8, "class": "box"}
    ]})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detect(_services(tmp_path), str(image))
    assert result["bbox_format"] == "xywh_pixels_top_left"
    assert result["image"] == {"width": None, "height": None}
    assert result["detections"][0]["bbox"] == [40.0, 35.0, 20.0, 10.0]


def test_detect_expected_errors_return_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    image = tmp_path / "frame.png"
    image.write_bytes(PNG_BYTES)

    no_key = FakeServices(profile_home=tmp_path, settings={"roboflow_model_id": "coco/4"}).to_services()
    result = tools.handle_detect(no_key, tools.DetectParams(image=str(image)))
    assert isinstance(result, ToolError) and result.details["reason"] == "missing_api_key"

    no_model = tools.handle_detect(
        _services(tmp_path, settings={"roboflow_model_id": ""}),
        tools.DetectParams(image=str(image)),
    )
    assert isinstance(no_model, ToolError) and no_model.details["reason"] == "missing_model_id"

    bad_model = tools.handle_detect(
        _services(tmp_path), tools.DetectParams(image=str(image), model_id="../evil")
    )
    assert isinstance(bad_model, ToolError) and bad_model.details["reason"] == "invalid_model_id"

    bad_response = FakeFetcher([("detect.roboflow.com", {"error": {"message": "bad request"}})])
    monkeypatch.setattr(store, "fetch_json", bad_response)
    result = tools.handle_detect(_services(tmp_path), tools.DetectParams(image=str(image)))
    assert isinstance(result, ToolError) and result.details["reason"] == "provider_error"

    missing = FakeFetcher([("detect.roboflow.com", {"image": {"width": 1, "height": 1}})])
    monkeypatch.setattr(store, "fetch_json", missing)
    result = tools.handle_detect(_services(tmp_path), tools.DetectParams(image=str(image)))
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_response"


# ── fetch_json and tool/CLI surfaces ────────────────────────────────────────────


class _FakeUrlResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._buffer = io.BytesIO(body)
        self.status = status
        self.headers = {"Content-Type": "application/json"}

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_json_refuses_http_and_posts_with_timeout(monkeypatch):
    store = submodule("store")
    with pytest.raises(store.VisionError) as info:
        store.fetch_json("GET", "http://openrouter.ai/api/v1/chat/completions")
    assert info.value.reason == "invalid_url"

    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["timeout"] = timeout
        seen["headers"] = dict(request.header_items())
        seen["method"] = request.get_method()
        return _FakeUrlResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert store.fetch_json(
        "POST", "https://openrouter.ai/api/v1/chat/completions",
        headers={"Authorization": "Bearer x"}, body=b"{}", timeout=7.5,
    ) == {"ok": True}
    assert seen["method"] == "POST"
    assert seen["timeout"] == 7.5
    assert seen["headers"]["Authorization"] == "Bearer x"


def test_fetch_json_http_error_redacts_secret(monkeypatch):
    store = submodule("store")
    error_body = json.dumps({"error": {"message": "invalid token secret-value"}}).encode()

    def fake_urlopen(request, timeout=0):
        raise urllib.error.HTTPError(
            request.full_url, 401, "Unauthorized", {}, io.BytesIO(error_body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.VisionError) as info:
        store.fetch_json(
            "POST", "https://openrouter.ai/api/v1/chat/completions",
            redact=("secret-value",),
        )
    assert info.value.reason == "auth"
    assert info.value.status == 401
    assert "secret-value" not in str(info.value)
    assert "[REDACTED]" in str(info.value)


def test_describe_http_error_redacts_key_in_tool_error(tmp_path, monkeypatch):
    tools = submodule("tools")
    image = tmp_path / "frame.png"
    image.write_bytes(PNG_BYTES)

    def fake_urlopen(request, timeout=0):
        body = json.dumps({"error": {"message": "bad key test-openrouter-key"}}).encode()
        raise urllib.error.HTTPError(
            request.full_url, 401, "Unauthorized", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = tools.handle_describe(
        _services(tmp_path), tools.DescribeParams(image=str(image))
    )
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "auth", "status": 401}
    assert "test-openrouter-key" not in result.message
    assert "[REDACTED]" in result.message


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    image = tmp_path / "frame.png"
    image.write_bytes(PNG_BYTES)
    reply = _openrouter_reply(json.dumps({
        "observation": "Clear yard.", "confidence": 0.9,
        "hazards": [], "recommended_action": "None.",
    }))
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("openrouter.ai", reply)]))
    services = FakeServices(
        profile_home=tmp_path,
        settings={
            "openrouter_api_key": "test-openrouter-key",
            "roboflow_api_key": "test-roboflow-key",
            "roboflow_model_id": "coco/4",
        },
    )
    with TestHost(module.plugin, services=services, plugin_id="vision-sidecar") as host:
        status_result = host.call_tool("vision_sidecar_status", {})
        assert status_result["configured_backends"] == ["openrouter", "roboflow"]
        described = host.call_tool("vision_describe", {"image": str(image)})
        assert described["observation"] == "Clear yard."
        with pytest.raises(ArgumentError):
            host.call_tool("vision_describe", {"image": 123})
        with pytest.raises(ArgumentError):
            host.call_tool("vision_describe", {"image": str(image), "extra": True})


def test_cli_status_describe_detect_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    image = tmp_path / "frame.png"
    image.write_bytes(PNG_BYTES)
    describe_reply = _openrouter_reply(json.dumps({
        "observation": "Package on step.", "confidence": 0.35,
        "hazards": ["wet step"], "recommended_action": "Check manually.",
    }))
    detect_reply = {"predictions": [
        {"x": 50, "y": 50, "width": 20, "height": 20, "confidence": 0.88, "class": "package"}
    ], "image": {"width": 100, "height": 100}}
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([
        ("openrouter.ai", describe_reply),
        ("detect.roboflow.com", detect_reply),
    ]))
    services = FakeServices(
        profile_home=tmp_path,
        settings={
            "openrouter_api_key": "test-openrouter-key",
            "roboflow_api_key": "test-roboflow-key",
            "roboflow_model_id": "coco/4",
        },
    )
    with TestHost(module.plugin, services=services, plugin_id="vision-sidecar") as host:
        root = host.run_command("vision-sidecar", {})
        assert root.status == 0 and "Usage:" in root.text
        status_result = host.run_command("vision-sidecar status", {"json": True})
        assert status_result.status == 0
        assert json.loads(status_result.text)["configured"] is True
        described = host.run_command(
            "vision-sidecar describe", {"image": str(image), "json": True}
        )
        assert described.status == 0
        payload = json.loads(described.text)
        assert payload["low_confidence"] is True
        text_out = host.run_command("vision-sidecar describe", {"image": str(image)})
        assert "low — do not auto-act" in text_out.text
        detected = host.run_command(
            "vision-sidecar detect", {"image": str(image), "model_id": "coco/4", "json": True}
        )
        assert detected.status == 0
        assert json.loads(detected.text)["detections"][0]["label"] == "package"
        detect_text = host.run_command("vision-sidecar detect", {"image": str(image)})
        assert "package" in detect_text.text
        failed = host.run_command("vision-sidecar describe", {"image": str(tmp_path / "missing.png")})
        assert failed.status == 1 and failed.text.startswith("✗")
