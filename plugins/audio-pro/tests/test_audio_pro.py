"""Audio Pro: manifest, speech providers, Deepgram/ElevenLabs tools, CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from pathlib import Path

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakePolicy, FakeServices

from audio_pro_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000
DG_KEY = "dg-secret-key-123456"
EL_KEY = "el-secret-key-654321"

DEEPGRAM_RESPONSE = {
    "metadata": {"request_id": "req-123", "duration": 2.5},
    "results": {
        "channels": [
            {
                "detected_language": "en",
                "alternatives": [{"transcript": " Hello world. ", "confidence": 0.98}],
            }
        ]
    },
}
MP3_BYTES = b"ID3-fake-mp3-audio-bytes"


def _services(tmp_path, *, settings=None, secrets=None, policy=None):
    return FakeServices(
        profile_home=tmp_path,
        settings=settings or {},
        secrets=secrets or {},
        policy=policy,
    ).to_services()


def _store(services, routes=None, *, clock=lambda: NOW):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers, body, method):
        calls.append({"url": url, "headers": headers, "body": body, "method": method})
        for marker, value in (routes or {}).items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return store_mod.AudioStore(services, fetcher=fetch, clock=clock), calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        self._body = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload).encode()
        self.status = 200

    def read(self, size=-1):
        if size is None or size < 0:
            return self._body
        return self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_provider_registration():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["audio_status", "audio_transcribe", "audio_speak"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: audio-pro" in text and "manifest_version: 2" in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in (
        "deepgram_api_key",
        "elevenlabs_api_key",
        "deepgram_model",
        "elevenlabs_model",
        "elevenlabs_voice_id",
        "max_audio_bytes",
        "request_timeout_seconds",
    ):
        assert f"  {key}:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["audio", "audio speak", "audio status", "audio transcribe"]
    assert len(module.plugin.speech_factories) == 2


def test_speech_providers_registered_available_and_models(tmp_path):
    module = load_package()
    providers_mod = submodule("providers")
    from hermes_sdk.providers import TTSProvider, TranscriptionProvider, identity
    from speech.command_provider import BUILTIN_TTS_PROVIDERS
    from speech.transcription.settings import BUILTIN_STT_PROVIDERS

    services = _services(
        tmp_path,
        settings={"deepgram_api_key": DG_KEY, "elevenlabs_api_key": EL_KEY},
    )
    built = [factory(services) for factory in module.plugin.speech_factories]
    stt = next(p for p in built if isinstance(p, TranscriptionProvider))
    tts = next(p for p in built if isinstance(p, TTSProvider))
    assert isinstance(stt, providers_mod.DeepgramTranscriptionProvider)
    assert isinstance(tts, providers_mod.ElevenLabsTTSProvider)
    assert identity(stt) == (TranscriptionProvider, "deepgram")
    assert identity(tts) == (TTSProvider, "elevenlabs-pro")
    assert stt.name == "deepgram" and tts.name == "elevenlabs-pro"
    assert stt.name not in BUILTIN_STT_PROVIDERS
    assert tts.name not in BUILTIN_TTS_PROVIDERS
    assert stt.is_available() is True and tts.is_available() is True
    assert stt.default_model() == "nova-2"
    assert tts.default_model() == "eleven_multilingual_v2"
    assert stt.get_setup_schema()["env_vars"][0]["key"] == "DEEPGRAM_API_KEY"
    assert tts.get_setup_schema()["env_vars"][0]["key"] == "ELEVENLABS_API_KEY"

    empty = _services(tmp_path)
    built_empty = [factory(empty) for factory in module.plugin.speech_factories]
    assert all(not p.is_available() for p in built_empty)

    env_services = _services(
        tmp_path,
        secrets={"DEEPGRAM_API_KEY": DG_KEY, "ELEVENLABS_API_KEY": EL_KEY},
    )
    env_built = [factory(env_services) for factory in module.plugin.speech_factories]
    assert all(p.is_available() for p in env_built)


def test_status_reports_configuration_without_secrets(tmp_path):
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        settings={"deepgram_api_key": DG_KEY, "elevenlabs_model": "eleven_flash_v2_5"},
        secrets={"ELEVENLABS_API_KEY": EL_KEY},
    )
    store = store_mod.AudioStore(services)
    result = store.status()
    assert result["ok"] is True and result["plugin"] == "audio-pro"
    transcription = result["providers"]["transcription"]
    speech = result["providers"]["tts"]
    assert transcription["provider"] == "deepgram"
    assert transcription["configured"] is True and transcription["key_source"] == "settings"
    assert transcription["model"] == "nova-2"
    assert speech["provider"] == "elevenlabs-pro"
    assert speech["configured"] is True and speech["key_source"] == "environment"
    assert speech["model"] == "eleven_flash_v2_5"
    assert speech["voice_id"] == "21m00Tcm4TlvDq8ikWAM"
    payload = json.dumps(result)
    assert DG_KEY not in payload and EL_KEY not in payload
    assert "key" not in json.dumps(result["settings"]).lower()

    empty = store_mod.AudioStore(_services(tmp_path)).status()
    assert empty["providers"]["transcription"]["configured"] is False
    assert empty["providers"]["transcription"]["key_source"] is None
    assert empty["providers"]["tts"]["configured"] is False


def test_transcribe_request_parse_and_limits(tmp_path):
    store_mod = submodule("store")
    audio_file = tmp_path / "clip.wav"
    audio_file.write_bytes(b"RIFF-fake-wav-bytes")
    services = _services(tmp_path, settings={"deepgram_api_key": DG_KEY})
    store, calls = _store(services, {"api.deepgram.com": json.dumps(DEEPGRAM_RESPONSE).encode()})
    result = store.transcribe(str(audio_file), language="en-US")
    assert result["ok"] is True and result["provider"] == "deepgram"
    assert result["model"] == "nova-2"
    assert result["transcript"] == "Hello world." and result["characters"] == 12
    assert result["confidence"] == 0.98 and result["language"] == "en"
    assert result["duration_seconds"] == 2.5 and result["request_id"] == "req-123"
    assert DG_KEY not in json.dumps(result)
    call = calls[0]
    parsed = urllib.parse.urlsplit(call["url"])
    query = urllib.parse.parse_qs(parsed.query)
    assert parsed.scheme == "https" and parsed.netloc == "api.deepgram.com"
    assert parsed.path == "/v1/listen"
    assert query["model"] == ["nova-2"] and query["smart_format"] == ["true"]
    assert query["language"] == ["en-US"]
    assert call["method"] == "POST" and call["body"] == audio_file.read_bytes()
    assert call["headers"]["Authorization"] == f"Token {DG_KEY}"
    assert call["headers"]["Content-Type"] == "audio/wav"
    assert call["headers"]["User-Agent"].startswith("EvaAudioPro/0.1")

    # Top-level channels shape is accepted as well.
    top = {"channels": [{"alternatives": [{"transcript": "Top level"}]}]}
    store2, _ = _store(services, {"api.deepgram.com": json.dumps(top).encode()})
    assert store2.transcribe(str(audio_file))["transcript"] == "Top level"

    # Missing key, missing file, empty file, oversized file and bad language are ToolError via tools.
    tools_mod = submodule("tools")
    missing_key = tools_mod.transcribe(
        _services(tmp_path), tools_mod.TranscribeParams(path=str(audio_file))
    )
    assert isinstance(missing_key, ToolError) and missing_key.details["reason"] == "missing_key"
    assert "deepgram_api_key" in missing_key.message

    not_found = False
    with pytest.raises(store_mod.AudioError) as info:
        store.transcribe(str(tmp_path / "missing.wav"))
    assert info.value.reason == "file_not_found"
    empty_file = tmp_path / "empty.wav"
    empty_file.write_bytes(b"")
    with pytest.raises(store_mod.AudioError) as info:
        store.transcribe(str(empty_file))
    assert info.value.reason == "empty_file"
    small_services = _services(
        tmp_path, settings={"deepgram_api_key": DG_KEY, "max_audio_bytes": 4}
    )
    small_store, _ = _store(small_services, {"api.deepgram.com": json.dumps(DEEPGRAM_RESPONSE).encode()})
    with pytest.raises(store_mod.AudioError) as info:
        small_store.transcribe(str(audio_file))
    assert info.value.reason == "too_large"
    with pytest.raises(store_mod.AudioError) as info:
        store.transcribe(str(audio_file), language="not a language!")
    assert info.value.reason == "invalid_arguments"


def test_transcribe_policy_and_provider_envelope(tmp_path):
    providers_mod = submodule("providers")
    store_mod = submodule("store")
    audio_file = tmp_path / "voice.mp3"
    audio_file.write_bytes(b"fake-mp3")
    default = _services(tmp_path, settings={"deepgram_api_key": DG_KEY})
    fetch_routes = {"api.deepgram.com": json.dumps(DEEPGRAM_RESPONSE).encode()}
    store, calls = _store(default, fetch_routes)
    provider = providers_mod.DeepgramTranscriptionProvider(default, store=store)
    result = provider.transcribe(str(audio_file), language="fr")
    assert result["success"] is True and result["transcript"] == "Hello world."
    assert result["provider"] == "deepgram" and result["language"] == "en"
    assert "api.deepgram.com" in calls[0]["url"]

    no_key = _services(tmp_path)
    failed = providers_mod.DeepgramTranscriptionProvider(no_key).transcribe(str(audio_file))
    assert failed["success"] is False and failed["transcript"] == ""
    assert "Deepgram API key not configured" in failed["error"]
    assert failed["provider"] == "deepgram"

    class Boom:
        pass

    boom_store = store_mod.AudioStore(default, fetcher=lambda *a: (_ for _ in ()).throw(Boom()))
    failed = providers_mod.DeepgramTranscriptionProvider(default, store=boom_store).transcribe(
        str(audio_file)
    )
    assert failed["success"] is False and "Boom" in failed["error"]

    locked = FakePolicy(denied_reads={str(audio_file.resolve())})
    locked_services = _services(tmp_path, settings={"deepgram_api_key": DG_KEY}, policy=locked)
    with pytest.raises(store_mod.AudioError) as info:
        store_mod.AudioStore(locked_services, fetcher=lambda *a: b"{}").transcribe(str(audio_file))
    assert info.value.reason == "policy_denied"

    # Malformed upstream payloads are errors, not crashes.
    for bad in (
        b"not json",
        json.dumps({"results": {}}).encode(),
        json.dumps({"results": {"channels": [{"alternatives": []}]}}).encode(),
        json.dumps({"results": {"channels": [{"alternatives": [{}]}]}}).encode(),
    ):
        bad_store, _ = _store(default, {"api.deepgram.com": bad})
        with pytest.raises(store_mod.AudioError) as info:
            bad_store.transcribe(str(audio_file))
        assert info.value.reason == "bad_upstream_response"


def test_speak_request_file_and_validation(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, settings={"elevenlabs_api_key": EL_KEY})
    store, calls = _store(services, {"api.elevenlabs.io": MP3_BYTES})
    result = store.speak("Hello there", output_path="greeting")
    audio_dir = Path(services.data_dir) / "audio"
    target = audio_dir / "greeting.mp3"
    assert result["ok"] is True and result["provider"] == "elevenlabs-pro"
    assert result["voice_id"] == "21m00Tcm4TlvDq8ikWAM"
    assert result["model_id"] == "eleven_multilingual_v2"
    assert result["output_format"] == "mp3_44100_128"
    assert result["path"] == str(target) and target.read_bytes() == MP3_BYTES
    assert result["bytes"] == len(MP3_BYTES) and result["characters"] == 11
    assert EL_KEY not in json.dumps(result)
    call = calls[0]
    parsed = urllib.parse.urlsplit(call["url"])
    assert parsed.scheme == "https" and parsed.netloc == "api.elevenlabs.io"
    assert parsed.path == "/v1/text-to-speech/21m00Tcm4TlvDq8ikWAM"
    assert urllib.parse.parse_qs(parsed.query) == {"output_format": ["mp3_44100_128"]}
    assert call["method"] == "POST"
    assert call["headers"]["xi-api-key"] == EL_KEY
    assert call["headers"]["Content-Type"] == "application/json"
    body = json.loads(call["body"].decode("utf-8"))
    assert body == {"text": "Hello there", "model_id": "eleven_multilingual_v2"}

    generated = store.speak("Second", voice_id="customVoice_1", model_id="eleven_flash_v2_5")
    generated_path = Path(generated["path"])
    assert generated_path.parent == audio_dir and generated_path.name.startswith("speech-")
    assert generated_path.suffix == ".mp3" and generated_path.exists()
    assert generated["voice_id"] == "customVoice_1" and generated["model_id"] == "eleven_flash_v2_5"
    assert "/v1/text-to-speech/customVoice_1" in calls[1]["url"]

    # Existing explicit files are not overwritten.
    with pytest.raises(store_mod.AudioError) as info:
        store.speak("Again", output_path="greeting.mp3")
    assert info.value.reason == "file_exists"

    # Path escapes and non-mp3 extensions are rejected.
    for bad_name in ("../evil.mp3", "/tmp/evil.mp3", "sub/evil.mp3", "evil.wav", ".hidden.mp3"):
        with pytest.raises(store_mod.AudioError) as info:
            store.speak("Hello", output_path=bad_name)
        assert info.value.reason == "invalid_arguments", bad_name

    for bad_args in (
        {"text": ""},
        {"text": "x" * 5001},
    ):
        with pytest.raises(store_mod.AudioError) as info:
            store.speak(**bad_args)
        assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.AudioError) as info:
        store.speak("Hello", voice_id="../bad")
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.AudioError) as info:
        store.speak("Hello", model_id="bad model")
    assert info.value.reason == "invalid_arguments"

    tools_mod = submodule("tools")
    missing = tools_mod.speak(
        _services(tmp_path), tools_mod.SpeakParams(text="Hello")
    )
    assert isinstance(missing, ToolError) and missing.details["reason"] == "missing_key"
    assert "elevenlabs_api_key" in missing.message


def test_speak_policy_denied_and_provider_formats(tmp_path):
    providers_mod = submodule("providers")
    store_mod = submodule("store")
    services = _services(tmp_path, settings={"elevenlabs_api_key": EL_KEY})
    store, calls = _store(services, {"api.elevenlabs.io": MP3_BYTES})
    provider = providers_mod.ElevenLabsTTSProvider(services, store=store)
    out = tmp_path / "out"
    out.mkdir()
    written = provider.synthesize("Hello", str(out / "clip.mp3"))
    assert written == str(out / "clip.mp3") and (out / "clip.mp3").read_bytes() == MP3_BYTES
    assert calls[0]["headers"]["xi-api-key"] == EL_KEY
    written_ogg = provider.synthesize("Hello", str(out / "voice.ogg"), format="opus")
    assert written_ogg == str(out / "voice.ogg")
    assert "output_format=opus_48000_128" in calls[-1]["url"]
    written_wav = provider.synthesize("Hello", str(out / "voice.wav"), format="wav")
    assert written_wav == str(out / "voice.wav")
    assert "output_format=wav_24000" in calls[-1]["url"]
    # Unknown format falls back to MP3 and fixes the extension.
    written_fallback = provider.synthesize("Hello", str(out / "voice.flac"), format="flac")
    assert written_fallback.endswith(".mp3") and Path(written_fallback).exists()
    # Speed is only sent within ElevenLabs' supported range.
    provider.synthesize("Hello", str(out / "fast.mp3"), speed=1.1)
    assert json.loads(calls[-1]["body"])["voice_settings"] == {"speed": 1.1}
    provider.synthesize("Hello", str(out / "odd.mp3"), speed=9.0)
    assert "voice_settings" not in json.loads(calls[-1]["body"])
    # Missing key raises ValueError (configuration error for the host dispatcher).
    no_key = _services(tmp_path)
    no_key_provider = providers_mod.ElevenLabsTTSProvider(
        no_key, store=store_mod.AudioStore(no_key, fetcher=lambda *a: MP3_BYTES)
    )
    with pytest.raises(ValueError, match="ElevenLabs API key not configured"):
        no_key_provider.synthesize("Hello", str(out / "nope.mp3"))
    with pytest.raises(ValueError, match="5000"):
        provider.synthesize("x" * 5001, str(out / "long.mp3"))

    denied_path = out / "denied.mp3"
    locked = FakePolicy(denied_writes={str(denied_path)})
    locked_services = _services(tmp_path, settings={"elevenlabs_api_key": EL_KEY}, policy=locked)
    locked_provider = providers_mod.ElevenLabsTTSProvider(
        locked_services, store=store_mod.AudioStore(locked_services, fetcher=lambda *a: MP3_BYTES)
    )
    with pytest.raises(ValueError, match="Write denied"):
        locked_provider.synthesize("Hello", str(denied_path))


def test_errors_redact_keys(tmp_path):
    store_mod = submodule("store")
    store_tools = submodule("tools")
    audio_file = tmp_path / "clip.wav"
    audio_file.write_bytes(b"RIFF-data")
    services = _services(
        tmp_path,
        settings={"deepgram_api_key": DG_KEY, "elevenlabs_api_key": EL_KEY},
    )
    dg_store, _ = _store(services, {"api.deepgram.com": RuntimeError(f"boom {DG_KEY}")})
    with pytest.raises(store_mod.AudioError) as info:
        dg_store.transcribe(str(audio_file))
    assert DG_KEY not in str(info.value) and "[REDACTED]" in str(info.value)

    el_store, _ = _store(services, {"api.elevenlabs.io": RuntimeError(f"boom {EL_KEY}")})
    with pytest.raises(store_mod.AudioError) as info:
        el_store.speak("Hello", output_path="x.mp3")
    assert EL_KEY not in str(info.value) and "[REDACTED]" in str(info.value)

    # urllib HTTPError bodies are parsed for a short detail and redacted.
    def fake_urlopen(request, timeout=None):
        body = json.dumps({"err_msg": f"bad key {DG_KEY}"}).encode()
        raise urllib.error.HTTPError(
            request.full_url, 401, "Unauthorized", {"Content-Type": "application/json"}, io.BytesIO(body)
        )

    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
        store = store_mod.AudioStore(services)
        with pytest.raises(store_mod.AudioError) as info:
            store.transcribe(str(audio_file))
        assert info.value.reason == "auth" and "HTTP 401" in str(info.value)
        assert DG_KEY not in str(info.value) and "[REDACTED]" in str(info.value)
    finally:
        monkey.undo()


def test_default_urllib_paths_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(
            {
                "url": request.full_url,
                "headers": {k.lower(): v for k, v in request.header_items()},
                "body": request.data,
                "method": request.get_method(),
                "timeout": timeout,
            }
        )
        if "api.deepgram.com" in request.full_url:
            return _FakeResponse(DEEPGRAM_RESPONSE)
        return _FakeResponse(MP3_BYTES)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(
        tmp_path,
        settings={
            "deepgram_api_key": DG_KEY,
            "elevenlabs_api_key": EL_KEY,
            "request_timeout_seconds": 7,
        },
    )
    store = store_mod.AudioStore(services)
    audio_file = tmp_path / "clip.mp3"
    audio_file.write_bytes(b"mp3-bytes")
    transcript = store.transcribe(str(audio_file), language="en")
    assert transcript["transcript"] == "Hello world."
    assert captured[0]["method"] == "POST" and captured[0]["timeout"] == 7.0
    assert captured[0]["url"].startswith("https://api.deepgram.com/v1/listen?")
    assert captured[0]["headers"]["authorization"] == f"Token {DG_KEY}"
    assert captured[0]["body"] == b"mp3-bytes"
    spoken = store.speak("Hi", output_path="hi.mp3")
    assert Path(spoken["path"]).read_bytes() == MP3_BYTES
    assert captured[1]["method"] == "POST" and captured[1]["timeout"] == 7.0
    assert captured[1]["url"].startswith("https://api.elevenlabs.io/v1/text-to-speech/")
    assert captured[1]["headers"]["xi-api-key"] == EL_KEY
    assert json.loads(captured[1]["body"].decode())["text"] == "Hi"


def test_cli_status_transcribe_speak_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        settings={"deepgram_api_key": DG_KEY, "elevenlabs_api_key": EL_KEY},
    )
    ctx = CliContext(plugin_id="audio-pro", services=services)
    root = _cli_handler(module, "audio")
    assert root(ctx, {}).status == 0

    status_cmd = _cli_handler(module, "audio status")
    status_result = status_cmd(ctx, {"json": True})
    assert status_result.status == 0
    payload = json.loads(status_result.text)
    assert payload["providers"]["transcription"]["configured"] is True
    assert DG_KEY not in status_result.text and EL_KEY not in status_result.text
    assert status_cmd(ctx, {"json": False}).status == 0

    transcribe_cmd = _cli_handler(module, "audio transcribe")
    missing = transcribe_cmd(ctx, {"path": None, "language": None, "json": False})
    assert missing.status == 1 and missing.text.startswith("✗")
    monkeypatch.setattr(
        store_mod.AudioStore,
        "transcribe",
        lambda self, path, **kw: {
            "ok": True,
            "provider": "deepgram",
            "model": "nova-2",
            "transcript": "CLI words",
            "language": "en",
            "confidence": 0.9,
            "characters": 9,
        },
    )
    ok = transcribe_cmd(
        ctx, {"path": str(tmp_path / "clip.wav"), "language": "en", "json": False}
    )
    assert ok.status == 0 and "CLI words" in ok.text
    as_json = transcribe_cmd(
        ctx, {"path": str(tmp_path / "clip.wav"), "language": None, "json": True}
    )
    assert json.loads(as_json.text)["transcript"] == "CLI words"

    def fail_transcribe(self, path, **kw):
        raise store_mod.AudioError("deepgram: HTTP 401 — Invalid credentials.", reason="auth")

    monkeypatch.setattr(store_mod.AudioStore, "transcribe", fail_transcribe)
    failed = transcribe_cmd(
        ctx, {"path": str(tmp_path / "clip.wav"), "language": None, "json": False}
    )
    assert failed.status == 1 and failed.text == "✗ deepgram: HTTP 401 — Invalid credentials."

    speak_cmd = _cli_handler(module, "audio speak")
    empty = speak_cmd(ctx, {"text": " ", "output": None, "voice_id": None, "model_id": None, "json": False})
    assert empty.status == 1 and empty.text.startswith("✗")
    monkeypatch.setattr(
        store_mod.AudioStore,
        "speak",
        lambda self, text, **kw: {
            "ok": True,
            "provider": "elevenlabs-pro",
            "bytes": 12,
            "path": "/tmp/audio/out.mp3",
        },
    )
    spoken = speak_cmd(
        ctx,
        {"text": "Hello", "output": "out", "voice_id": None, "model_id": None, "json": False},
    )
    assert spoken.status == 0 and "elevenlabs-pro" in spoken.text and "out.mp3" in spoken.text

    def fail_speak(self, text, **kw):
        raise store_mod.AudioError("elevenlabs: HTTP 401 — Invalid API key", reason="auth")

    monkeypatch.setattr(store_mod.AudioStore, "speak", fail_speak)
    failed_speak = speak_cmd(
        ctx,
        {"text": "Hello", "output": None, "voice_id": None, "model_id": None, "json": False},
    )
    assert failed_speak.status == 1 and failed_speak.text.startswith("✗")


def test_tts_format_helper_and_generated_names(tmp_path):
    store_mod = submodule("store")
    assert store_mod.resolve_tts_format("mp3") == ("mp3_44100_128", ".mp3")
    assert store_mod.resolve_tts_format("OPUS") == ("opus_48000_128", ".ogg")
    assert store_mod.resolve_tts_format("wav") == ("wav_24000", ".wav")
    assert store_mod.resolve_tts_format("nonsense") == ("mp3_44100_128", ".mp3")
    services = _services(
        tmp_path,
        settings={"elevenlabs_api_key": EL_KEY, "max_audio_bytes": 0},
    )
    store = store_mod.AudioStore(services, fetcher=lambda *a: MP3_BYTES, clock=lambda: NOW)
    assert store._max_audio_bytes() == 1
    first = store.speak("One")
    second = store.speak("Two")
    assert first["path"] != second["path"]
    assert Path(first["path"]).parent == Path(services.data_dir) / "audio"


def test_testhost_tool_contract_returns_toolerror(tmp_path):
    from hermes_sdk.testing import TestHost

    module = load_package()
    services = FakeServices(profile_home=tmp_path)
    with TestHost(module.plugin, services=services) as host:
        status = host.call_tool("audio_status", {})
        assert status["ok"] is True
        assert status["providers"]["transcription"]["configured"] is False
        transcribe_error = host.call_tool(
            "audio_transcribe", {"path": str(tmp_path / "missing.wav")}
        )
        assert isinstance(transcribe_error, ToolError)
        assert transcribe_error.details["reason"] == "missing_key"
        speak_error = host.call_tool("audio_speak", {"text": "Hello"})
        assert isinstance(speak_error, ToolError)
        assert speak_error.details["reason"] == "missing_key"
