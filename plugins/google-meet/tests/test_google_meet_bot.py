"""Offline tests for the Meet bot's pure logic and its drain loop with a fake Playwright page."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest


# ── pure helpers ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "https://meet.google.com/abc-defg-hij",
    "https://meet.google.com/abc-defg-hij?authuser=0",
    "https://meet.google.com/lookup/abcdefghij",
    "https://meet.google.com/new",
])
def test_is_safe_meet_url_accepts_meet_urls(plugin_module, url):
    assert plugin_module.meet_bot._is_safe_meet_url(url) is True


@pytest.mark.parametrize("url", [
    "http://meet.google.com/abc-defg-hij",
    "https://meet.google.com/",
    "https://meet.google.com/ab-cd-ef",
    "https://evil.example.com/abc-defg-hij",
    "https://meet.google.com.evil.example/abc-defg-hij",
    "",
])
def test_is_safe_meet_url_rejects_everything_else(plugin_module, url):
    assert plugin_module.meet_bot._is_safe_meet_url(url) is False


def test_force_english_ui_pins_hl_and_stays_a_meet_url(plugin_module):
    mb = plugin_module.meet_bot
    out = mb._force_english_ui("https://meet.google.com/abc-defg-hij?authuser=0&hl=fr")
    assert out.startswith("https://meet.google.com/abc-defg-hij?")
    assert "hl=en" in out and "authuser=0" in out and "hl=fr" not in out
    assert mb._is_safe_meet_url(out)


def test_meeting_id_extraction(plugin_module):
    mb = plugin_module.meet_bot
    assert mb._meeting_id_from_url("https://meet.google.com/abc-defg-hij?authuser=0") == "abc-defg-hij"
    assert mb._meeting_id_from_url("https://meet.google.com/lookup/abcdefghij").startswith("meet-")


@pytest.mark.parametrize("raw, expected", [
    ("30m", 1800.0), ("2h", 7200.0), ("90s", 90.0), ("90", 90.0),
    ("", None), (None, None), ("bogus", None),
])
def test_parse_duration(plugin_module, raw, expected):
    assert plugin_module.meet_bot._parse_duration(raw) == expected


def test_looks_like_human_speaker(plugin_module):
    mb = plugin_module.meet_bot
    assert mb._looks_like_human_speaker("Alice", "Eva Agent") is True
    assert mb._looks_like_human_speaker("eva agent", "Eva Agent") is False
    assert mb._looks_like_human_speaker("You", "Eva Agent") is False
    assert mb._looks_like_human_speaker("", "Eva Agent") is False


def test_bot_state_dedupes_captions_and_flushes_status(plugin_module, tmp_path):
    mb = plugin_module.meet_bot
    out = tmp_path / "abc-defg-hij"
    state = mb._BotState(out_dir=out, meeting_id="abc-defg-hij", url="https://meet.google.com/abc-defg-hij")
    state.record_caption("Alice", "Hey everyone")
    state.record_caption("Bob", "Let's start")
    state.record_caption("Alice", "Hey everyone")  # duplicate
    state.record_caption("", "   ")  # empty
    transcript = (out / "transcript.txt").read_text()
    assert "Alice: Hey everyone" in transcript and "Bob: Let's start" in transcript
    assert transcript.count("Alice: Hey everyone") == 1
    status = json.loads((out / "status.json").read_text())
    assert status["meetingId"] == "abc-defg-hij"
    assert status["transcriptLines"] == 2
    assert status["transcriptPath"].endswith("transcript.txt")


def test_config_from_env_reads_bot_settings(monkeypatch, tmp_path):
    import sys

    mb = sys.modules["eva_google_meet_plugin"].meet_bot
    monkeypatch.setenv("HERMES_MEET_URL", "https://meet.google.com/abc-defg-hij")
    monkeypatch.setenv("HERMES_MEET_OUT_DIR", str(tmp_path))
    monkeypatch.setenv("HERMES_MEET_MODE", "REALTIME")
    monkeypatch.setenv("HERMES_MEET_DURATION", "2h")
    monkeypatch.setenv("HERMES_MEET_GUEST_NAME", "")
    monkeypatch.setenv("_HERMES_MEET_CAPTION_LANGUAGE", "French")
    cfg = mb._config_from_env()
    assert cfg.url == "https://meet.google.com/abc-defg-hij"
    assert cfg.realtime is True
    assert cfg.duration_s == 7200.0
    assert cfg.guest_name == ""
    assert cfg.caption_language == "French"
    assert cfg.lobby_timeout == 300.0


def test_chromium_executable_prefers_path_then_chrome(monkeypatch):
    import sys

    mb = sys.modules["eva_google_meet_plugin"].meet_bot
    monkeypatch.setattr(mb.shutil, "which", lambda name: "/usr/bin/chromium" if name == "chromium" else None)
    assert mb.chromium_executable() == "/usr/bin/chromium"
    monkeypatch.setattr(mb.shutil, "which", lambda name: None)
    monkeypatch.setattr(mb.Path, "is_file", lambda self: str(self).endswith("Google Chrome"))
    assert mb.chromium_executable().endswith("Google Chrome")


def test_run_bot_refuses_unsafe_url_and_missing_out_dir(monkeypatch, capsys):
    import sys

    mb = sys.modules["eva_google_meet_plugin"].meet_bot
    monkeypatch.setenv("HERMES_MEET_URL", "https://evil.example.com/abc-defg-hij")
    monkeypatch.setenv("HERMES_MEET_OUT_DIR", "")
    assert mb.run_bot() == 2
    assert "refusing to launch" in capsys.readouterr().err

    monkeypatch.setenv("HERMES_MEET_URL", "https://meet.google.com/abc-defg-hij")
    assert mb.run_bot() == 2
    assert "HERMES_MEET_OUT_DIR is required" in capsys.readouterr().err


# ── fake Playwright page for `_drain_loop` ───────────────────────────────────

class _Locator:
    def __init__(self, page, kind, name, *, exact=False):
        self.page, self.kind, self.name, self.exact = page, kind, name, exact

    @property
    def first(self):
        return self

    def _labels(self):
        return self.page.texts if self.kind == "text" else self.page.buttons

    def count(self):
        return 1 if any(self._matches(label) for label in self._labels()) else 0

    def _matches(self, label: str) -> bool:
        name = self.name
        if isinstance(name, re.Pattern):
            return bool(name.search(label))
        if self.exact:
            return label == name
        return str(name).lower() in label.lower()

    def is_visible(self):
        return bool(self.count())

    def click(self, **_kw):
        self.page.clicked.append(self.name)
        return None

    def fill(self, text, **_kw):
        self.page.filled.append((self.name, text))

    def press(self, *_a, **_kw):
        return None

    def evaluate(self, *_a, **_kw):
        return ""

    def hover(self, **_kw):
        return None

    def all(self):
        return [self] if self.count() else []


class _FakePage:
    def __init__(self, *, admitted=True, texts=(), buttons=(), denied=False):
        self.admitted = admitted
        self.denied = denied
        self.texts = list(texts)
        self.buttons = list(buttons)
        self.drained: list[dict] = []
        self.drains = 0
        self.on_drain = None
        self.clicked: list = []
        self.filled: list = []
        self.mouse = SimpleNamespace(move=lambda *_a: None)
        self.keyboard = SimpleNamespace(press=lambda *_a: None)

    def get_by_text(self, pattern, **_kw):
        return _Locator(self, "text", pattern)

    def get_by_role(self, role, name=None, *, exact=False, **_kw):
        return _Locator(self, "role", name if name is not None else role, exact=exact)

    def locator(self, selector, **_kw):
        return _Locator(self, "selector", selector)

    def evaluate(self, js, *_a):
        if "hermesMeetDrain()" in js:  # window.__hermesMeetDrain && window.__hermesMeetDrain()
            self.drains += 1
            if self.on_drain is not None:
                self.on_drain(self)
            return list(self.drained) if self.drained else []
        if "__hermesMeetInstalled" in js and "return true" in js:  # admission probe
            return self.admitted
        if "You can" in js:  # denial probe
            return self.denied
        return None

    def is_closed(self):
        return False

    def wait_for_timeout(self, _ms):
        return None


class _Clock:
    def __init__(self):
        self.now = 1000.0
        self.steps = 0

    def time(self):
        return self.now

    def sleep(self, seconds, stop_flag):
        self.now += max(seconds, 0.0)
        self.steps += 1
        if self.steps > 500:  # a runaway loop fails the test instead of hanging pytest
            raise AssertionError("drain loop did not exit")
        return False


def _cfg(**overrides):
    base = SimpleNamespace(duration_s=None, lobby_timeout=300.0, guest_name="Eva Agent",
                           caption_language="", join_notice="")
    base.__dict__.update(overrides)
    return base


def test_drain_loop_records_captions_and_leaves_when_removed(plugin_module, tmp_path, monkeypatch):
    mb = plugin_module.meet_bot
    out = tmp_path / "abc-defg-hij"
    state = mb._BotState(out_dir=out, meeting_id="abc-defg-hij", url="https://meet.google.com/abc-defg-hij")
    page = _FakePage(admitted=True)
    page.drained = [{"speaker": "Alice", "text": "Hey everyone"}]
    clock = _Clock()
    stop_flag = {"stop": False}

    def on_drain(p):
        if p.drains >= 2:
            p.texts = ["You were removed from the meeting"]

    page.on_drain = on_drain
    monkeypatch.setattr(mb, "_enable_captions", lambda page: True)
    monkeypatch.setattr(mb.time, "time", clock.time)
    monkeypatch.setattr(mb.time, "sleep", lambda s: clock.sleep(s, stop_flag))

    mb._drain_loop(page, _cfg(), state, {"enabled": False, "session": None}, stop_flag)
    assert "Alice: Hey everyone" in (out / "transcript.txt").read_text()
    assert state.in_call is True
    assert state.captions_on is True
    assert state.leave_reason == "removed"


def test_drain_loop_lobby_timeout_reports_error(plugin_module, tmp_path, monkeypatch):
    mb = plugin_module.meet_bot
    out = tmp_path / "abc-defg-hij"
    state = mb._BotState(out_dir=out, meeting_id="abc-defg-hij", url="https://meet.google.com/abc-defg-hij")
    page = _FakePage(admitted=False, texts=["Asking to join..."])
    clock = _Clock()
    stop_flag = {"stop": False}
    monkeypatch.setattr(mb.time, "time", clock.time)
    monkeypatch.setattr(mb.time, "sleep", lambda s: clock.sleep(s, stop_flag))
    mb._drain_loop(page, _cfg(lobby_timeout=5.0), state, {"enabled": False, "session": None}, stop_flag)
    assert state.leave_reason == "lobby_timeout"
    assert "lobby timeout" in (state.error or "")
    assert state.in_call is False


def test_drain_loop_stops_on_duration_expiry(plugin_module, tmp_path, monkeypatch):
    mb = plugin_module.meet_bot
    out = tmp_path / "abc-defg-hij"
    state = mb._BotState(out_dir=out, meeting_id="abc-defg-hij", url="https://meet.google.com/abc-defg-hij")
    page = _FakePage(admitted=True)
    clock = _Clock()
    stop_flag = {"stop": False}
    monkeypatch.setattr(mb, "_enable_captions", lambda page: True)
    monkeypatch.setattr(mb.time, "time", clock.time)
    monkeypatch.setattr(mb.time, "sleep", lambda s: clock.sleep(s, stop_flag))
    mb._drain_loop(page, _cfg(duration_s=2.0), state, {"enabled": False, "session": None}, stop_flag)
    assert state.leave_reason == "duration_expired"


def test_drain_loop_posts_join_notice_once(plugin_module, tmp_path, monkeypatch):
    mb = plugin_module.meet_bot
    out = tmp_path / "abc-defg-hij"
    state = mb._BotState(out_dir=out, meeting_id="abc-defg-hij", url="https://meet.google.com/abc-defg-hij")
    page = _FakePage(admitted=True)
    clock = _Clock()
    stop_flag = {"stop": False}
    posts: list[str] = []

    def fake_enable(page):
        stop_flag["stop"] = True  # leave after the first captions check
        return True

    monkeypatch.setattr(mb, "_enable_captions", fake_enable)
    monkeypatch.setattr(mb, "_post_join_notice", lambda page, text: posts.append(text) or True)
    monkeypatch.setattr(mb.time, "time", clock.time)
    monkeypatch.setattr(mb.time, "sleep", lambda s: clock.sleep(s, stop_flag))
    mb._drain_loop(page, _cfg(join_notice="  Hi,   note-taking bot. "), state,
                   {"enabled": False, "session": None}, stop_flag)
    assert posts == ["Hi, note-taking bot."]
    assert state.join_notice_at is not None
