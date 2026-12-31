"""Offline tests for the realtime OpenAI client, say-queue speaker, audio bridge and file lock.

Uses a scripted fake WebSocket module in ``sys.modules`` and mocked subprocess calls — no network.
"""

from __future__ import annotations

import base64
import json
import sys
import types
from unittest.mock import MagicMock, patch

import pytest


# ── fake websockets ───────────────────────────────────────────────────────────

class _FakeWS:
    """Scripted WS: send() records frames, recv() pops a queue."""

    def __init__(self, recv_frames: list):
        self.sent: list[dict] = []
        self._recv_q: list = list(recv_frames)
        self.closed = False

    def send(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode()
        self.sent.append(json.loads(payload))

    def recv(self, timeout=None):
        if not self._recv_q:
            raise RuntimeError("fake ws: no more frames")
        frame = self._recv_q.pop(0)
        if isinstance(frame, BaseException):
            raise frame
        if isinstance(frame, dict):
            return json.dumps(frame)
        return frame

    def close(self):
        self.closed = True


def _install_fake_websockets(monkeypatch, fake_ws):
    mod_websockets = types.ModuleType("websockets")
    mod_sync = types.ModuleType("websockets.sync")
    mod_sync_client = types.ModuleType("websockets.sync.client")
    captured = {"url": None, "headers": None, "kwargs": None}

    def _connect(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        captured["headers"] = kwargs.get("additional_headers") or kwargs.get("extra_headers")
        return fake_ws

    mod_sync_client.connect = _connect
    mod_sync.client = mod_sync_client
    mod_websockets.sync = mod_sync
    monkeypatch.setitem(sys.modules, "websockets", mod_websockets)
    monkeypatch.setitem(sys.modules, "websockets.sync", mod_sync)
    monkeypatch.setitem(sys.modules, "websockets.sync.client", mod_sync_client)
    return captured


def _client_module(plugin_module):
    return plugin_module.realtime.openai_client


# ── RealtimeSession ───────────────────────────────────────────────────────────

def test_connect_sends_ga_session_update_with_voice_and_instructions(plugin_module, monkeypatch):
    oc = _client_module(plugin_module)
    ws = _FakeWS(recv_frames=[])
    captured = _install_fake_websockets(monkeypatch, ws)

    session = oc.RealtimeSession(api_key="sk-test", model="gpt-realtime", voice="verse",
                                 instructions="Be brief.")
    session.connect()

    assert captured["url"].startswith("wss://api.openai.com/v1/realtime")
    assert "model=gpt-realtime" in captured["url"]
    assert dict(captured["headers"] or []).get("Authorization") == "Bearer sk-test"
    assert len(ws.sent) == 1
    update = ws.sent[0]
    assert update["type"] == "session.update"
    body = update["session"]
    assert body["type"] == "realtime" and body["instructions"] == "Be brief."
    assert "modalities" not in body and body["output_modalities"] == ["audio"]
    out = body["audio"]["output"]
    assert out["voice"] == "verse" and out["format"]["type"] == "audio/pcm"


def test_speak_sends_create_and_response_and_writes_pcm(plugin_module, monkeypatch, tmp_path):
    oc = _client_module(plugin_module)
    audio_bytes = b"\x01\x02\x03\x04PCM!"
    recv_frames = [
        {"type": "response.created"},
        {"type": "response.output_audio.delta", "delta": base64.b64encode(audio_bytes).decode()},
        {"type": "response.output_audio.delta", "delta": base64.b64encode(b"more").decode()},
        {"type": "response.done"},
    ]
    ws = _FakeWS(recv_frames=recv_frames)
    _install_fake_websockets(monkeypatch, ws)

    sink = tmp_path / "out.pcm"
    session = oc.RealtimeSession(api_key="sk-test", audio_sink_path=sink)
    session.connect()
    result = session.speak("Hello everyone.")

    assert [f["type"] for f in ws.sent] == ["session.update", "conversation.item.create", "response.create"]
    item = ws.sent[1]["item"]
    assert item["role"] == "user" and item["content"][0]["text"] == "Hello everyone."
    assert ws.sent[2]["response"]["output_modalities"] == ["audio"]
    assert sink.read_bytes() == audio_bytes + b"more"
    assert result["ok"] is True
    assert result["bytes_written"] == len(audio_bytes) + len(b"more")


@pytest.mark.parametrize("status", ["failed", "incomplete", "cancelled"])
def test_speak_reports_unsuccessful_terminal_status(plugin_module, monkeypatch, tmp_path, status):
    oc = _client_module(plugin_module)
    ws = _FakeWS(recv_frames=[
        {"type": "response.output_audio.delta", "delta": base64.b64encode(b"part").decode()},
        {"type": "response.done", "response": {"status": status, "status_details": {"reason": "stopped"}}},
    ])
    _install_fake_websockets(monkeypatch, ws)
    session = oc.RealtimeSession(api_key="sk-test", audio_sink_path=tmp_path / "out.pcm")
    session.connect()
    result = session.speak("Hello")
    assert result["ok"] is False
    assert result["status"] == status
    assert status in result["error"] and "stopped" in result["error"]
    assert result["bytes_written"] == 4


def test_close_is_idempotent(plugin_module, monkeypatch):
    oc = _client_module(plugin_module)
    ws = _FakeWS(recv_frames=[])
    _install_fake_websockets(monkeypatch, ws)
    session = oc.RealtimeSession(api_key="sk-test")
    session.connect()
    session.close()
    assert ws.closed is True
    session.close()


# ── RealtimeSpeaker ───────────────────────────────────────────────────────────

class _StubSession:
    def __init__(self):
        self.spoken: list[str] = []

    def speak(self, text, timeout=30.0):
        self.spoken.append(text)
        return {"ok": True, "bytes_written": len(text), "duration_ms": 1.0}


def test_speaker_run_until_stopped_processes_queue(plugin_module, tmp_path):
    oc = _client_module(plugin_module)
    queue = tmp_path / "queue.jsonl"
    processed = tmp_path / "processed.jsonl"
    queue.write_text(
        json.dumps({"id": "a", "text": "hello one"}) + "\n" + json.dumps({"id": "b", "text": "hello two"}) + "\n"
    )
    stub = _StubSession()
    speaker = oc.RealtimeSpeaker(stub, queue_path=queue, processed_path=processed)

    speaker.run_until_stopped(lambda: queue.exists() and queue.read_text().strip() == "", poll_interval=0.01)

    assert stub.spoken == ["hello one", "hello two"]
    lines = [json.loads(line) for line in processed.read_text().splitlines() if line.strip()]
    assert [l["id"] for l in lines] == ["a", "b"]
    assert all(l["result"]["ok"] for l in lines)
    assert queue.read_text().strip() == ""  # drained


def test_say_enqueued_during_rewrite_survives(plugin_module, tmp_path):
    """A meet_say append landing between the speaker's post-speak re-read and its queue rewrite must
    survive the rewrite and be spoken."""
    import threading
    import time
    from types import SimpleNamespace

    pm = plugin_module.process_manager
    oc = _client_module(plugin_module)
    queue = tmp_path / "say_queue.jsonl"
    queue.write_text(json.dumps({"id": "a", "text": "first"}) + "\n")
    services = SimpleNamespace(data_dir=tmp_path / "data", profile_home=tmp_path / "profile")
    meetings_root = tmp_path / "data" / "meetings"
    pm._write_active(services, {"pid": 0, "meeting_id": "abc-defg-hij", "out_dir": str(tmp_path),
                                "mode": "realtime", "url": "https://meet.google.com/abc-defg-hij",
                                "started_at": 0})
    stub = _StubSession()
    speaker = oc.RealtimeSpeaker(stub, queue_path=queue)
    real_read = speaker._read_queue
    reads = {"n": 0}
    peer_error: list[BaseException] = []

    def read_then_peer_appends():
        out = real_read()
        reads["n"] += 1
        if reads["n"] == 2:
            def peer():
                try:
                    pm.enqueue_say(services, "second")
                except BaseException as exc:  # pragma: no cover - surfaced below
                    peer_error.append(exc)

            thread = threading.Thread(target=peer, daemon=True)
            thread.start()
            time.sleep(0.2)  # let the append land between our re-read and the locked rewrite
            thread.join(5)
        return out

    speaker._read_queue = read_then_peer_appends
    assert meetings_root  # active record lives under the data dir
    speaker.run_until_stopped(lambda: len(stub.spoken) >= 2, poll_interval=0.01)
    assert peer_error == []
    assert stub.spoken == ["first", "second"]


# ── AudioBridge ───────────────────────────────────────────────────────────────

def _pactl_result(stdout: str) -> MagicMock:
    m = MagicMock()
    m.stdout, m.stderr, m.returncode = stdout, "", 0
    return m


def test_audio_bridge_linux_setup_and_teardown(plugin_module):
    ab = plugin_module.audio_bridge
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if "module-null-sink" in argv:
            return _pactl_result("42\n")
        if "module-virtual-source" in argv:
            return _pactl_result("43\n")
        return _pactl_result("")

    with patch.object(ab.platform, "system", return_value="Linux"), patch.object(ab.subprocess, "run", side_effect=fake_run):
        bridge = ab.AudioBridge()
        info = bridge.setup()

    assert calls[0][:2] == ["pactl", "load-module"] and "module-null-sink" in calls[0]
    assert any(a.startswith("sink_name=hermes_meet_sink") for a in calls[0])
    assert any("device.description=EvaMeetSink" in a for a in calls[0])
    assert "module-virtual-source" in calls[1] and any("master=hermes_meet_sink.monitor" in a for a in calls[1])
    assert info["device_name"] == "hermes_meet_src" and info["write_target"] == "hermes_meet_sink"
    assert info["module_ids"] == [42, 43] and info["sample_rate"] == 48000

    unload: list[list[str]] = []
    with patch.object(ab.subprocess, "run", side_effect=lambda argv, **kw: unload.append(list(argv)) or _pactl_result("")):
        bridge.teardown()
    assert [c[2] for c in unload] == ["43", "42"]

    with patch.object(ab.subprocess, "run") as run_mock:
        bridge.teardown()
    run_mock.assert_not_called()


def test_audio_bridge_rolls_back_sink_when_virtual_source_fails(plugin_module):
    import subprocess

    ab = plugin_module.audio_bridge
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if "module-null-sink" in argv:
            return _pactl_result("42\n")
        raise subprocess.TimeoutExpired(cmd=argv, timeout=15)

    with patch.object(ab.platform, "system", return_value="Linux"), patch.object(ab.subprocess, "run", side_effect=fake_run):
        with pytest.raises(RuntimeError, match="virtual-source"):
            ab.AudioBridge().setup()
    assert any(c[1:3] == ["unload-module", "42"] for c in calls)


def test_audio_bridge_properties_before_setup_raise(plugin_module):
    bridge = plugin_module.audio_bridge.AudioBridge()
    with pytest.raises(RuntimeError):
        _ = bridge.device_name
    with pytest.raises(RuntimeError):
        _ = bridge.write_target


# ── say-queue lock ────────────────────────────────────────────────────────────

def test_say_queue_lock_serializes_threads(plugin_module, tmp_path):
    import threading
    import time

    jf = plugin_module._jsonfile
    queue = tmp_path / "say_queue.jsonl"
    held = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def holder():
        with jf.say_queue_lock(queue):
            order.append("holder-in")
            held.set()
            release.wait(5)
            order.append("holder-out")

    def waiter():
        held.wait(5)
        with jf.say_queue_lock(queue):
            order.append("waiter-in")

    a = threading.Thread(target=holder)
    b = threading.Thread(target=waiter)
    a.start()
    b.start()
    assert held.wait(5)
    time.sleep(0.15)
    assert order == ["holder-in"]  # waiter is blocked by the lock
    release.set()
    a.join(5)
    b.join(5)
    assert order == ["holder-in", "holder-out", "waiter-in"]
