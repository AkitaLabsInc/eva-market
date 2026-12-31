"""Tests for the Playwright-compatible browser adapter.

The offline tests cover selection, discovery and serialization helpers without any browser.
The live tests at the bottom drive a real headless Chromium through the Selenium backend against a
local ``file://`` page (and a loopback HTTP server for cookie injection): they run on a host with
``selenium`` + Chromium + ChromeDriver (NetBSD/FreeBSD in CI) and skip cleanly anywhere else.
"""

from __future__ import annotations

import http.server
import importlib.util
import json
import os
import re
import socketserver
import threading
import time

import pytest

# ── offline: backend selection / discovery ────────────────────────────────────

@pytest.mark.parametrize("system, expected", [
    ("Linux", True), ("Darwin", True), ("Windows", True), ("NetBSD", True), ("FreeBSD", True),
    ("Plan9", False), ("CYGWIN_NT-10.0", False),
])
def test_platform_supported_matrix(plugin_module, monkeypatch, system, expected):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd.platform, "system", lambda: system)
    assert bd.platform_supported() is expected


def test_backend_name_prefers_playwright_then_selenium(plugin_module, monkeypatch):
    bd = plugin_module.browser_driver
    monkeypatch.delenv("EVA_MEET_BROWSER_BACKEND", raising=False)
    monkeypatch.setattr(bd, "playwright_available", lambda: True)
    monkeypatch.setattr(bd, "selenium_available", lambda: True)
    assert bd.backend_name() == "playwright"
    monkeypatch.setattr(bd, "playwright_available", lambda: False)
    assert bd.backend_name() == "selenium"
    assert bd.backend_available() is True
    monkeypatch.setattr(bd, "selenium_available", lambda: False)
    assert bd.backend_name() is None and bd.backend_available() is False


def test_backend_name_env_override(plugin_module, monkeypatch):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd, "playwright_available", lambda: True)
    monkeypatch.setattr(bd, "selenium_available", lambda: True)
    monkeypatch.setenv("EVA_MEET_BROWSER_BACKEND", "selenium")
    assert bd.backend_name() == "selenium"
    monkeypatch.setenv("EVA_MEET_BROWSER_BACKEND", "playwright")
    assert bd.backend_name() == "playwright"
    monkeypatch.setattr(bd, "selenium_available", lambda: False)
    monkeypatch.setenv("EVA_MEET_BROWSER_BACKEND", "selenium")
    assert bd.backend_name() is None  # forced backend not usable → unavailable, not a silent fallback
    monkeypatch.setenv("EVA_MEET_BROWSER_BACKEND", "nonsense")
    assert bd.backend_name() == "playwright"  # unknown value is ignored


def test_playwright_available_requires_a_playwright_platform(plugin_module, monkeypatch):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd, "_find_spec", lambda name: name == "playwright")
    for system, expected in (("Linux", True), ("Darwin", True), ("Windows", True),
                             ("NetBSD", False), ("FreeBSD", False)):
        monkeypatch.setattr(bd.platform, "system", lambda system=system: system)
        assert bd.playwright_available() is expected


def test_selenium_available_requires_package_browser_and_driver(plugin_module, monkeypatch):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd, "_find_spec", lambda name: name == "selenium")
    monkeypatch.setattr(bd, "find_chromium", lambda: "/usr/pkg/bin/chromium")
    monkeypatch.setattr(bd, "find_chromedriver", lambda: "/usr/pkg/bin/chromedriver")
    assert bd.selenium_available() is True
    monkeypatch.setattr(bd, "find_chromedriver", lambda: None)
    assert bd.selenium_available() is False
    monkeypatch.setattr(bd, "find_chromedriver", lambda: "/usr/pkg/bin/chromedriver")
    monkeypatch.setattr(bd, "find_chromium", lambda: None)
    assert bd.selenium_available() is False
    monkeypatch.setattr(bd, "find_chromium", lambda: "/usr/pkg/bin/chromium")
    monkeypatch.setattr(bd, "_find_spec", lambda _name: False)
    assert bd.selenium_available() is False


def test_find_chromium_and_chromedriver_env_overrides(plugin_module, tmp_path, monkeypatch):
    bd = plugin_module.browser_driver
    chrome = tmp_path / "my-chromium"
    chrome.write_text("#!/bin/sh\n", encoding="utf-8")
    chrome.chmod(0o755)
    driver = tmp_path / "my-chromedriver"
    driver.write_text("#!/bin/sh\n", encoding="utf-8")
    driver.chmod(0o755)
    monkeypatch.setenv("EVA_MEET_CHROME", str(chrome))
    monkeypatch.setenv("EVA_MEET_CHROMEDRIVER", str(driver))
    assert bd.find_chromium() == str(chrome)
    assert bd.find_chromedriver() == str(driver)
    # A stale/incorrect override is ignored rather than returned.
    missing = str(tmp_path / "not-a-binary")
    monkeypatch.setenv("EVA_MEET_CHROME", missing)
    monkeypatch.setenv("EVA_MEET_CHROMEDRIVER", missing)
    assert bd.find_chromium() != missing
    assert bd.find_chromedriver() != missing


def test_unavailable_reason_names_the_platform_package(plugin_module, monkeypatch):
    bd = plugin_module.browser_driver
    monkeypatch.setattr(bd.platform, "system", lambda: "NetBSD")
    assert "pkgin install chromium" in bd.unavailable_reason()
    monkeypatch.setattr(bd.platform, "system", lambda: "FreeBSD")
    assert "pkg install chromium chromedriver" in bd.unavailable_reason()
    monkeypatch.setattr(bd.platform, "system", lambda: "Linux")
    assert "Playwright" in bd.unavailable_reason()


def test_launch_raises_backend_unavailable_without_any_backend(plugin_module, monkeypatch):
    bd = plugin_module.browser_driver
    monkeypatch.delenv("EVA_MEET_BROWSER_BACKEND", raising=False)
    monkeypatch.setattr(bd, "playwright_available", lambda: False)
    monkeypatch.setattr(bd, "selenium_available", lambda: False)
    with pytest.raises(bd.BackendUnavailable):
        bd.launch(headless=True)


# ── offline: serialization helpers ────────────────────────────────────────────

def test_text_matcher_serializes_strings_and_patterns(plugin_module):
    bd = plugin_module.browser_driver
    assert bd._text_matcher("Join now") == {"text": "Join now", "exact": False}
    assert bd._text_matcher("Join now", exact=True) == {"text": "Join now", "exact": True}
    assert bd._text_matcher(None) is None
    matcher = bd._text_matcher(re.compile("Turn on captions", re.IGNORECASE | re.DOTALL))
    assert matcher["regex"] == "Turn on captions" and set(matcher["flags"]) == {"i", "s"}


@pytest.mark.parametrize("js, expected", [
    ("() => { const b = 1; }", True),
    ("el => (el.value ?? el.innerText).trim()", True),
    ("(el) => el.textContent", True),
    ("(a, b) => a + b", True),
    ("function () { return 1; }", True),
    ("async () => 1", True),
    ("(() => { window.x = 1; })();", False),
    ("(function(){ return 1; })()", False),
    ("window.__hermesMeetDrain && window.__hermesMeetDrain()", False),
    ("1 + 2", False),
])
def test_is_function_expr(plugin_module, js, expected):
    assert plugin_module.browser_driver._is_function_expr(js) is expected


def test_cookie_conversion_round_trip(plugin_module):
    bd = plugin_module.browser_driver
    cdp = bd._cdp_cookie({"name": "SID", "value": "v", "domain": ".google.com", "path": "/",
                          "secure": True, "httpOnly": True, "sameSite": "None", "expires": 1900000000})
    assert cdp["domain"] == ".google.com" and cdp["sameSite"] == "None"
    assert cdp["secure"] is True and cdp["httpOnly"] is True and cdp["expires"] == 1900000000.0
    assert bd._cdp_cookie({"name": "x", "value": "y"}) is None  # no domain or url
    assert bd._cdp_cookie({"value": "y", "domain": ".google.com"}) is None  # no name
    assert bd._cdp_cookie({"name": "x", "value": "y", "url": "https://meet.google.com/"})["url"] == (
        "https://meet.google.com/")

    back = bd._playwright_cookie({"name": "SID", "value": "v", "domain": ".google.com", "path": "/",
                                  "expiry": 1900000000, "httpOnly": True, "secure": True,
                                  "sameSite": "no_restriction"})
    assert back["sameSite"] == "None" and back["expires"] == 1900000000.0
    assert back["domain"] == ".google.com" and back["httpOnly"] is True and back["secure"] is True
    session_cookie = bd._playwright_cookie({"name": "s", "value": "v", "domain": ".google.com", "path": "/"})
    assert session_cookie["expires"] == -1.0 and session_cookie["sameSite"] == "Lax"


def test_load_storage_state_accepts_dict_path_and_garbage(plugin_module, tmp_path):
    bd = plugin_module.browser_driver
    good = tmp_path / "auth.json"
    good.write_text(json.dumps({"cookies": [{"name": "SID"}], "origins": []}), encoding="utf-8")
    assert bd._load_storage_state(str(good)) == {"cookies": [{"name": "SID"}], "origins": []}
    assert bd._load_storage_state({"cookies": []}) == {"cookies": []}
    assert bd._load_storage_state(None) is None
    assert bd._load_storage_state("") is None
    assert bd._load_storage_state(str(tmp_path / "missing.json")) is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert bd._load_storage_state(str(bad)) is None
    bad.write_text("[1, 2, 3]", encoding="utf-8")
    assert bd._load_storage_state(str(bad)) is None


def test_key_spec_maps_playwright_names(plugin_module):
    bd = plugin_module.browser_driver
    pytest.importorskip("selenium")
    from selenium.webdriver.common.keys import Keys
    assert bd._key_spec("Enter") == Keys.ENTER
    assert bd._key_spec("Escape") == Keys.ESCAPE
    assert bd._key_spec("ArrowDown") == Keys.ARROW_DOWN
    assert bd._key_spec("a") == "a"


# ── live: Selenium backend against a local file:// page ───────────────────────

_LIVE_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Meet adapter test page</title></head>
<body>
  <h1 aria-label="Meeting">Standup</h1>

  <button id="captions-toggle" aria-label="Turn on captions" aria-pressed="false"
    onclick="const on = this.getAttribute('aria-pressed') === 'true';
             this.setAttribute('aria-pressed', on ? 'false' : 'true');
             this.setAttribute('aria-label', on ? 'Turn on captions' : 'Turn off captions');
             this.textContent = on ? 'Turn on captions' : 'Turn off captions';
             document.getElementById('state').innerText = on ? 'off' : 'on';
             document.getElementById('caption-region').style.display = on ? 'none' : 'block';
             window.__captionsOn = !on;">Turn on captions</button>
  <button id="leave" aria-label="Leave call" onclick="window.__left = true">Leave call</button>

  <div role="region" aria-label="Captions" id="caption-region" style="display:none">
    <div class="TBMuR"><div class="bh44bd" id="caption-text">Alice: hello from the caption</div></div>
  </div>

  <div role="button" aria-label="Join here too" id="join-here">Join here too</div>
  <div style="display:none"><button aria-label="Join here too">hidden copy</button></div>

  <div role="menuitem" id="settings-item"><span>Settings</span></div>
  <div role="combobox" aria-label="Meeting language">English</div>
  <div role="option" aria-label="French">French</div>
  <div role="tab" aria-label="Captions">Captions</div>

  <input aria-label="Your name" id="name-input" value="">
  <button role="button" aria-label="Chat with everyone" id="chat-toggle"
    onclick="window.__toggleChat()">Chat</button>
  <div id="chat-panel">
    <div id="chat-messages"></div>
    <div contenteditable="true" aria-label="Send a message" id="chat-box"></div>
  </div>

  <div id="state">off</div>
  <span id="hidden-text" style="display:none">hidden-copy-not-visible</span>
  <script>
    window.__probeValue = 41;
    window.__keys = [];
    window.__mouseMoves = 0;
    document.addEventListener('keydown', function (e) { window.__keys.push(e.key); });
    document.addEventListener('mousemove', function () { window.__mouseMoves++; });
    window.__toggleChat = function () {
      const panel = document.getElementById('chat-panel');
      panel.style.display = (panel.style.display === 'none') ? 'block' : 'none';
    };
    document.getElementById('chat-box').addEventListener('keydown', function (e) {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      const box = document.getElementById('chat-box');
      const text = box.innerText.trim();
      if (!text) return;
      const msg = document.createElement('div');
      msg.className = 'chat-message';
      msg.textContent = text;
      document.getElementById('chat-messages').appendChild(msg);
      box.innerText = '';
    });
  </script>
</body></html>"""


def _selenium_ready(bd) -> bool:
    if importlib.util.find_spec("selenium") is None:
        return False
    return bool(bd.find_chromium() and bd.find_chromedriver())


@pytest.fixture(scope="module")
def live_session(plugin_module, tmp_path_factory):
    """One headless Selenium browser on a real temporary HTML page (skipped when unavailable)."""
    bd = plugin_module.browser_driver
    if not _selenium_ready(bd):
        pytest.skip("selenium + Chromium + ChromeDriver not available on this host — live adapter tests skipped")
    folder = tmp_path_factory.mktemp("meet_live")
    page_path = folder / "page.html"
    page_path.write_text(_LIVE_HTML, encoding="utf-8")
    previous = os.environ.get("EVA_MEET_BROWSER_BACKEND")
    os.environ["EVA_MEET_BROWSER_BACKEND"] = "selenium"  # exercise this backend even where Playwright exists
    browser = context = None
    try:
        browser = bd.launch(
            headless=True, executable_path=bd.find_chromium(),
            args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                  "--disable-blink-features=AutomationControlled", "--disable-background-networking"])
        context = browser.new_context(viewport={"width": 1280, "height": 800},
                                      user_agent="EvaAdapterTest/1.0",
                                      permissions=["microphone", "camera"])
        page = context.new_page()
        yield browser, context, page, page_path
    finally:
        if context is not None:
            context.close()
        if browser is not None:
            browser.close()
        if previous is None:
            os.environ.pop("EVA_MEET_BROWSER_BACKEND", None)
        else:
            os.environ["EVA_MEET_BROWSER_BACKEND"] = previous


@pytest.fixture
def live_page(live_session):
    _browser, _context, page, page_path = live_session
    page.goto(page_path.as_uri(), wait_until="domcontentloaded", timeout=30_000)
    return page


def test_live_role_and_text_locators_click_and_visibility(live_session, live_page):
    page = live_page
    assert page.url.startswith("file://") and page.url.endswith("page.html")
    assert page.is_closed() is False

    # role + accessible name, click flips Meet's caption toggle label (like the real toolbar)
    toggle = page.get_by_role("button", name="Turn on captions", exact=True)
    assert toggle.count() == 1
    assert toggle.first.is_visible() is True
    toggle.click(timeout=5_000)
    assert page.evaluate("window.__captionsOn") is True
    assert page.evaluate("document.getElementById('state').innerText") == "on"
    assert page.get_by_role("button", name=re.compile("Turn off captions", re.IGNORECASE)).first.is_visible() is True
    assert toggle.first.is_visible() is False  # the label changed, so the old role name no longer matches

    # text matching: plain string, regex, and hidden text
    assert page.get_by_text("Alice: hello from the caption").first.is_visible() is True
    assert page.get_by_text(re.compile("hello from the caption", re.IGNORECASE)).first.is_visible() is True
    assert page.get_by_text("hidden-copy-not-visible").first.is_visible() is False
    assert page.get_by_text("Alice: hello from the caption").count() >= 1

    # CSS and XPath locators, including the :i attribute flag and aria-pressed
    region = page.locator('[role="region"][aria-label*="aption" i]')
    assert region.count() == 1 and region.is_visible() is True
    assert page.locator('button[aria-label*="caption" i][aria-pressed="true"]').is_visible() is True
    assert page.locator("#hidden-text").is_visible() is False
    assert page.locator("//button[@aria-label='Leave call']").is_visible() is True

    # role locators for non-native roles and implicit roles
    assert page.get_by_role("combobox", name=re.compile("Meeting language", re.IGNORECASE)).first.is_visible() is True
    assert page.get_by_role("option", name="French", exact=True).first.is_visible() is True
    assert page.get_by_role("tab", name=re.compile("Captions", re.IGNORECASE)).first.is_visible() is True
    assert page.get_by_role("heading", name="Meeting").first.is_visible() is True
    menuitems = page.get_by_role("menuitem").all()
    assert len(menuitems) == 1 and menuitems[0].inner_text() == "Settings"


def test_live_join_here_too_pattern_like_meet_bot(live_session, live_page):
    """The bot's `_visible_join_here_too` pattern: a hidden copy first, pick the visible one."""
    page = live_page
    locator = page.get_by_role("button", name="Join here too", exact=False)
    assert locator.count() == 2
    assert [el.is_visible() for el in locator.all()] == [True, False]
    target = next((el for el in locator.all() if el.is_visible()), None)
    assert target is not None
    target.click(timeout=3_000)


def test_live_evaluate_fill_keyboard_mouse_and_wait(live_session, live_page):
    page = live_page

    # evaluate: plain expression, arrow function (Playwright's "() => ..." form), boolean probe
    assert page.evaluate("1 + 2") == 3
    assert page.evaluate("() => window.__probeValue + 1") == 42
    assert page.evaluate("window.__probeValue === 41") is True

    # fill on an input and evaluate("el => el.value")
    name_box = page.get_by_role("textbox", name="Your name")
    assert page.locator('input[aria-label*="name" i]').is_visible() is True
    name_box.fill("Eva Agent")
    assert name_box.evaluate("el => el.value") == "Eva Agent"

    # fill on Meet's contenteditable chat box, then inner_text and press
    chat = page.locator('div[contenteditable="true"][aria-label*="message" i]')
    chat.fill("hello chat")
    assert "hello chat" in chat.inner_text()
    assert chat.evaluate("el => (el.value ?? el.innerText).trim()") == "hello chat"
    chat.press("Enter")
    assert "Enter" in page.evaluate("window.__keys")

    # keyboard.press for the keys the bot uses (Escape after caption language, Enter in the chat box)
    page.keyboard.press("Escape")
    assert "Escape" in page.evaluate("window.__keys")

    # mouse.move does not crash and produces a real mousemove event
    page.mouse.move(640, 360)
    assert page.evaluate("window.__mouseMoves") >= 1

    # wait_for_timeout really sleeps
    started = time.monotonic()
    page.wait_for_timeout(150)
    elapsed = time.monotonic() - started
    assert elapsed >= 0.1
    assert elapsed < 5.0


def test_live_missing_element_and_click_timeout(plugin_module, live_page):
    page = live_page
    missing = page.get_by_role("button", name="Does not exist")
    assert missing.count() == 0
    assert missing.first.is_visible() is False
    assert page.get_by_text("no such text anywhere").count() == 0
    started = time.monotonic()
    with pytest.raises(plugin_module.browser_driver.BrowserTimeout):
        missing.first.click(timeout=400)
    assert time.monotonic() - started >= 0.3  # it waited for the timeout instead of failing instantly


def test_live_caption_observer_and_probes_run_through_the_adapter(live_session, live_page):
    """The real JS the bot injects works when evaluated through the Selenium page adapter."""
    import sys
    mb = sys.modules["eva_google_meet_plugin"].meet_bot
    page = live_page

    page.evaluate(mb._CAPTION_OBSERVER_JS)
    first = page.evaluate("window.__hermesMeetDrain && window.__hermesMeetDrain()")
    assert isinstance(first, list) and first
    assert first[0]["text"] == "Alice: hello from the caption"

    page.evaluate("document.getElementById('caption-text').textContent = 'Bob: second line'")
    page.wait_for_timeout(100)  # let the MutationObserver fire
    second = page.evaluate("window.__hermesMeetDrain && window.__hermesMeetDrain()")
    assert any(entry.get("text") == "Bob: second line" for entry in second)

    # admission probe sees the "Leave call" button; the denial probe reads page text
    assert page.evaluate(mb._ADMISSION_PROBE_JS) is True
    assert page.evaluate(mb._DENIED_PROBE_JS) is False
    page.evaluate(mb._LEAVE_CALL_JS)
    assert page.evaluate("window.__left") is True


def test_live_bot_caption_and_join_helpers_run_through_the_adapter(plugin_module, live_page):
    """Exercise meet_bot's real caption/lobby/join-helper logic against the local page on Chromium."""
    mb = plugin_module.meet_bot
    page = live_page

    # captions are off: the region is hidden, the toggle reads "Turn on captions"
    assert mb._captions_are_on(page) is False
    assert mb._find_captions_on_toggle(page) is not None
    assert mb._enable_captions(page) is False  # clicked now; confirmation is expected on the next poll
    assert mb._captions_are_on(page) is True  # "Turn off captions" label + aria-pressed true + region visible
    assert mb._enable_captions(page) is True

    # "Join here too": Meet can render a hidden copy first; the visible one is picked
    target = mb._visible_join_here_too(page)
    assert target is not None
    target.click(timeout=2_000)

    # caption-language picker: combobox + exact option name
    assert mb._set_caption_language(page, "French") is True

    # lobby text and removed-from-meeting probes read the page text
    assert mb._in_lobby(page) is False
    page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div id=\"lobby\">Asking to join…</div>')")
    assert mb._in_lobby(page) is True
    page.evaluate("document.getElementById('lobby').remove()")
    page.evaluate(
        "document.body.insertAdjacentHTML('beforeend', "
        "'<div id=\"endcard\">You were removed from the meeting</div>')")
    assert mb._out_of_call(page) == "removed"
    page.evaluate("document.getElementById('endcard').remove()")
    assert mb._out_of_call(page) is None


def test_live_bot_join_notice_posts_to_the_fake_chat(plugin_module, live_page):
    """The join-notice flow: open the chat panel, fill the contenteditable box, press Enter, see it."""
    mb = plugin_module.meet_bot
    page = live_page
    chat_box = 'div[contenteditable="true"][aria-label*="message" i]'
    page.evaluate("document.getElementById('chat-panel').style.display = 'none'")
    assert page.locator(chat_box).is_visible() is False
    assert mb._post_join_notice(page, "hello from the adapter") is True
    messages = page.evaluate(
        "Array.from(document.querySelectorAll('#chat-messages .chat-message')).map(e => e.innerText)")
    assert messages == ["hello from the adapter"]
    assert page.locator(chat_box).is_visible() is False  # the panel was closed again


def test_live_storage_state_cookie_injection_into_a_loopback_page(plugin_module, tmp_path_factory, monkeypatch):
    """A saved auth.json (Playwright storage_state shape) is replayed into the Selenium session."""
    bd = plugin_module.browser_driver
    if not _selenium_ready(bd):
        pytest.skip("selenium + Chromium + ChromeDriver not available on this host — live adapter tests skipped")

    root = tmp_path_factory.mktemp("meet_cookie")
    (root / "index.html").write_text("<html><body><h1>cookie page</h1></body></html>", encoding="utf-8")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

        def log_message(self, *_args):  # keep pytest output quiet
            return None

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    auth = root / "auth.json"
    auth.write_text(json.dumps({"cookies": [
        {"name": "SID", "value": "local-cookie-value", "domain": "127.0.0.1", "path": "/",
         "secure": False, "httpOnly": False, "sameSite": "Lax", "expires": -1},
    ], "origins": []}), encoding="utf-8")
    monkeypatch.setenv("EVA_MEET_BROWSER_BACKEND", "selenium")
    browser = None
    try:
        browser = bd.launch(headless=True, executable_path=bd.find_chromium(),
                            args=["--disable-background-networking"])
        context = browser.new_context(viewport={"width": 1280, "height": 800}, storage_state=str(auth))
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="domcontentloaded", timeout=15_000)
        assert "SID=local-cookie-value" in page.evaluate("document.cookie")
        state = context.storage_state()
        assert any(c["name"] == "SID" and c["value"] == "local-cookie-value" for c in state["cookies"])
        context.close()
    finally:
        if browser is not None:
            browser.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_live_close_marks_page_closed(plugin_module, tmp_path_factory):
    bd = plugin_module.browser_driver
    if not _selenium_ready(bd):
        pytest.skip("selenium + Chromium + ChromeDriver not available on this host — live adapter tests skipped")
    page_path = tmp_path_factory.mktemp("meet_close") / "page.html"
    page_path.write_text("<html><body><p>bye</p></body></html>", encoding="utf-8")
    with bd.launch(headless=True, executable_path=bd.find_chromium(),
                   args=["--disable-background-networking"]) as browser:
        context = browser.new_context(viewport={"width": 800, "height": 600})
        page = context.new_page()
        page.goto(page_path.as_uri(), wait_until="domcontentloaded", timeout=15_000)
        assert page.is_closed() is False
        assert page.evaluate("document.body.innerText.trim()") == "bye"
        context.close()
        assert page.is_closed() is True
    assert page.is_closed() is True
