"""Small Playwright-compatible browser adapter for the Google Meet bot.

``meet_bot.py`` only needs a narrow slice of Playwright: launch a headless Chromium, open a
context/page, find elements by ARIA role or text, click/fill them, evaluate JS and move the
mouse/keyboard.  This module exposes exactly that surface with two interchangeable backends:

* ``playwright`` — Playwright's sync API.  Used on Linux, macOS and Windows where Playwright
  publishes wheels (the historical behaviour, unchanged).
* ``selenium`` — Selenium WebDriver driving the *system* ChromeDriver + Chromium.  Used on
  NetBSD and FreeBSD (Playwright has no wheels there) and as a fallback when Playwright is not
  importable.  Role/text lookup is done in JavaScript in the page, so the selectors behave like
  Playwright's ``get_by_role`` / ``get_by_text`` (accessible name, implicit ARIA roles, smallest
  matching element).

The adapter is deliberately small and synchronous: one browser → one context → one page, which is
all the bot uses.  ``launch()`` is the only public entry point besides the availability helpers.

Environment overrides (all optional):

* ``EVA_MEET_BROWSER_BACKEND`` — ``playwright`` or ``selenium`` to force a backend.
* ``EVA_MEET_CHROME`` — Chromium/Chrome binary to drive (default: pkgsrc/ports path, then PATH).
* ``EVA_MEET_CHROMEDRIVER`` — ChromeDriver binary (default: pkgsrc/ports path, then PATH).
* ``EVA_MEET_CHROME_NO_SANDBOX`` — ``1`` to pass ``--no-sandbox`` even when not root.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import platform
import re
import shutil
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

__all__ = [
    "BackendUnavailable",
    "BrowserClosed",
    "BrowserTimeout",
    "SUPPORTED_PLATFORMS",
    "backend_available",
    "backend_name",
    "find_chromedriver",
    "find_chromium",
    "launch",
    "needs_no_sandbox",
    "platform_supported",
    "playwright_available",
    "selenium_available",
]

SUPPORTED_PLATFORMS = ("linux", "darwin", "netbsd", "freebsd", "windows")
_PLAYWRIGHT_PLATFORMS = ("linux", "darwin", "windows")

# System paths used by pkgsrc (NetBSD) and ports (FreeBSD), plus common Linux places.
_CHROMIUM_PATH_CANDIDATES = (
    "/usr/pkg/bin/chromium",
    "/usr/local/bin/chromium",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/snap/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
_CHROMIUM_NAMES = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")
_CHROMEDRIVER_PATH_CANDIDATES = (
    "/usr/pkg/bin/chromedriver",
    "/usr/local/bin/chromedriver",
    "/usr/bin/chromedriver",
    "/usr/local/bin/chromedriver",
)
_DEFAULT_TIMEOUT_MS = 30_000.0
_POLL_S = 0.1


class BackendUnavailable(RuntimeError):
    """No usable browser backend (neither Playwright nor Selenium + Chromium/ChromeDriver)."""


class BrowserTimeout(TimeoutError):
    """A Playwright-style actionability wait timed out on the Selenium backend."""


class BrowserClosed(RuntimeError):
    """The browser/page is gone (session closed or window dismissed)."""


class _NotAttached(Exception):
    """Internal: the locator currently matches no element."""


# ── availability / discovery ──────────────────────────────────────────────────


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _find_spec(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def platform_supported() -> bool:
    """True on every OS this plugin declares (Linux, macOS, Windows, NetBSD, FreeBSD)."""
    return platform.system().strip().lower() in SUPPORTED_PLATFORMS


def find_chromium() -> Optional[str]:
    """A system Chromium/Chrome binary, or None. ``EVA_MEET_CHROME`` wins when set."""
    override = _env("EVA_MEET_CHROME")
    if override and Path(override).is_file():
        return override
    for candidate in _CHROMIUM_PATH_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    for name in _CHROMIUM_NAMES:
        path = shutil.which(name)
        if path:
            return path
    return None


def find_chromedriver() -> Optional[str]:
    """A ChromeDriver binary matching the system Chromium, or None."""
    override = _env("EVA_MEET_CHROMEDRIVER")
    if override and Path(override).is_file():
        return override
    for candidate in _CHROMEDRIVER_PATH_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return shutil.which("chromedriver")


def is_adamantium() -> bool:
    """True on Akita Labs Adamantium: FreeBSD ABI (``sys.platform`` is ``freebsdXX``) plus its CLI.

    Adamantium is FreeBSD-based but ships its own signed app catalog and disables the general
    FreeBSD package repositories by default, so system packages normally come from
    ``sudo adam apps install <app>``.
    """
    if not sys.platform.startswith("freebsd"):
        return False
    return bool(shutil.which("adam") or shutil.which("adamantium"))


def system_package_hint(*packages: str) -> str:
    """Install-command hint for system packages: pkgin (NetBSD), pkg (FreeBSD), adam apps (Adamantium)."""
    system = platform.system().strip().lower()
    joined = " ".join(packages)
    if system == "netbsd":
        return f"pkgin install {joined}"
    if is_adamantium():
        return (f"sudo adam apps install {packages[0]}  (Adamantium app catalog; with FreeBSD "
                f"package repositories enabled: pkg install {joined})")
    return f"pkg install {joined}"


def playwright_available() -> bool:
    """Playwright is importable on an OS where its Chromium build is published."""
    return platform.system().strip().lower() in _PLAYWRIGHT_PLATFORMS and _find_spec("playwright")


def selenium_available() -> bool:
    """Selenium is importable and a system Chromium + ChromeDriver pair is present."""
    return bool(_find_spec("selenium") and find_chromium() and find_chromedriver())


def backend_name() -> Optional[str]:
    """The backend that will be used: ``playwright``, ``selenium``, or None when neither works.

    Playwright wins wherever it is supported; NetBSD/FreeBSD (and Playwright-less installs)
    fall back to Selenium. ``EVA_MEET_BROWSER_BACKEND`` forces one when it is usable.
    """
    forced = _env("EVA_MEET_BROWSER_BACKEND").lower()
    if forced == "playwright":
        return "playwright" if playwright_available() else None
    if forced == "selenium":
        return "selenium" if selenium_available() else None
    if playwright_available():
        return "playwright"
    if selenium_available():
        return "selenium"
    return None


def backend_available() -> bool:
    return backend_name() is not None


def unavailable_reason() -> str:
    """Human-readable explanation + fix for a missing backend (used in error messages)."""
    system = platform.system()
    if system.lower() in ("netbsd", "freebsd"):
        pkg = (system_package_hint("chromium") if system.lower() == "netbsd"
               else system_package_hint("chromium", "chromedriver"))
        missing = []
        if not _find_spec("selenium"):
            missing.append("selenium")
        if not find_chromium():
            missing.append("chromium")
        if not find_chromedriver():
            missing.append("chromedriver")
        detail = f" missing: {', '.join(missing)};" if missing else ""
        return (f"{system}: Selenium backend needs the selenium package, Chromium and ChromeDriver."
                f"{detail} install with `{pkg}` and `eva meet install`")
    return ("no browser backend available: install Playwright Chromium (`eva meet install`) "
            "or selenium with system Chromium + ChromeDriver")


# ── public launch ─────────────────────────────────────────────────────────────


def launch(*, headless: bool = True, executable_path: Optional[str] = None,
           args: Optional[list[str]] = None, channel: Optional[str] = None,
           user_data_dir: Optional[str] = None) -> Any:
    """Start a browser driver for the active backend.

    Returns an object with ``new_context(**context_args)`` and ``close()`` (also a context
    manager).  ``new_context`` accepts the Playwright context kwargs the bot passes:
    ``viewport``, ``user_agent``, ``permissions``, ``storage_state``.  With *user_data_dir* the
    browser opens a persistent profile instead of a fresh incognito context (``eva meet auth``).
    """
    name = backend_name()
    if name is None:
        raise BackendUnavailable(unavailable_reason())
    if name == "playwright":
        if user_data_dir:
            return _PlaywrightPersistentBrowser.launch(
                user_data_dir=user_data_dir, executable_path=executable_path,
                headless=headless, args=list(args or []), channel=channel)
        return _PlaywrightBrowser.launch(executable_path=executable_path, headless=headless,
                                         args=list(args or []), channel=channel)
    return _SeleniumBrowser(headless=headless, executable_path=executable_path,
                            args=list(args or []), user_data_dir=user_data_dir)


# ── Playwright backend (thin wrapper, behaviour unchanged) ────────────────────


class _PlaywrightBrowser:
    """Playwright sync browser; new_context() returns Playwright's own BrowserContext."""

    def __init__(self, pw: Any, browser: Any) -> None:
        self._pw = pw
        self._browser = browser

    @classmethod
    def launch(cls, *, headless: bool, executable_path: Optional[str], args: list[str],
               channel: Optional[str]) -> "_PlaywrightBrowser":
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        try:
            browser = pw.chromium.launch(channel=channel, executable_path=executable_path,
                                         headless=headless, args=list(args))
        except BaseException:
            with contextlib.suppress(Exception):
                pw.stop()
            raise
        return cls(pw, browser)

    def new_context(self, **kwargs: Any) -> Any:
        return self._browser.new_context(**kwargs)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._browser.close()
        with contextlib.suppress(Exception):
            self._pw.stop()

    def __enter__(self) -> "_PlaywrightBrowser":
        return self

    def __exit__(self, *_exc: Any) -> bool:
        self.close()
        return False


class _PlaywrightPersistentBrowser:
    """Playwright persistent context (sign-in profile); new_context() returns that context."""

    def __init__(self, pw: Any, context: Any) -> None:
        self._pw = pw
        self._context = context

    @classmethod
    def launch(cls, *, user_data_dir: str, executable_path: Optional[str], headless: bool,
               args: list[str], channel: Optional[str]) -> "_PlaywrightPersistentBrowser":
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        try:
            context = pw.chromium.launch_persistent_context(
                user_data_dir, executable_path=executable_path, headless=headless, args=list(args))
        except BaseException:
            with contextlib.suppress(Exception):
                pw.stop()
            raise
        return cls(pw, context)

    def new_context(self, **_kwargs: Any) -> Any:
        return self._context

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._context.close()
        with contextlib.suppress(Exception):
            self._pw.stop()

    def __enter__(self) -> "_PlaywrightPersistentBrowser":
        return self

    def __exit__(self, *_exc: Any) -> bool:
        self.close()
        return False


# ── Selenium backend ──────────────────────────────────────────────────────────

try:  # optional: only installed on NetBSD/FreeBSD (and wherever the user adds it)
    from selenium.common.exceptions import (
        ElementClickInterceptedException,
        ElementNotInteractableException,
        InvalidElementStateException,
        NoSuchElementException,
        StaleElementReferenceException,
        TimeoutException as _SeleniumTimeout,
        WebDriverException,
    )
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
except ImportError:  # pragma: no cover - Playwright-only installs
    class _NeverRaised(Exception):
        pass

    ElementClickInterceptedException = ElementNotInteractableException = _NeverRaised
    InvalidElementStateException = NoSuchElementException = _NeverRaised
    StaleElementReferenceException = WebDriverException = _NeverRaised
    _SeleniumTimeout = _NeverRaised
    ActionChains = None  # type: ignore[assignment]
    By = None  # type: ignore[assignment]
    Keys = None  # type: ignore[assignment]


def _selenium_usable() -> bool:
    if ActionChains is None or By is None or Keys is None:
        raise BackendUnavailable("selenium is not installed — run `eva meet install`")
    return True


class _SeleniumBrowser:
    """Selenium WebDriver session created lazily at the first ``new_context`` call.

    Playwright separates ``launch`` (the process) from ``new_context`` (the profile); Selenium has
    a single session, so launch options given to ``new_context`` (viewport, user agent,
    permissions) are merged into the ChromeOptions used to start the session here.
    """

    def __init__(self, *, headless: bool, executable_path: Optional[str], args: list[str],
                 user_data_dir: Optional[str] = None) -> None:
        self._headless = headless
        self._executable_path = executable_path
        self._args = list(args)
        self._user_data_dir = user_data_dir
        self._context: Optional[_SeleniumContext] = None
        self._driver: Any = None
        self._closed = False

    def _build_driver(self, context_args: dict[str, Any]) -> Any:
        _selenium_usable()
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service

        chrome = self._executable_path or find_chromium()
        if not chrome:
            raise BackendUnavailable("Chromium/Chrome not found — install it or set EVA_MEET_CHROME")
        chromedriver = find_chromedriver()
        if not chromedriver:
            raise BackendUnavailable(
                "chromedriver not found — install it or set EVA_MEET_CHROMEDRIVER")

        opts = Options()
        opts.binary_location = chrome
        # DOMContentLoaded, like the bot's wait_until="domcontentloaded".
        opts.page_load_strategy = "eager"
        opts.add_argument("--disable-gpu")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--no-first-run")
        opts.add_argument("--no-default-browser-check")
        if self._headless:
            opts.add_argument("--headless=new")
        if needs_no_sandbox():
            opts.add_argument("--no-sandbox")
        viewport = context_args.get("viewport") or {}
        if isinstance(viewport, dict) and viewport.get("width") and viewport.get("height"):
            opts.add_argument(f"--window-size={int(viewport['width'])},{int(viewport['height'])}")
        user_agent = context_args.get("user_agent")
        if user_agent:
            opts.add_argument(f"--user-agent={user_agent}")
        if self._user_data_dir:
            opts.add_argument(f"--user-data-dir={self._user_data_dir}")
        for arg in self._args:
            if arg not in {
                "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run",
                "--no-default-browser-check", "--no-sandbox", "--headless=new",
            }:
                opts.add_argument(arg)
        prefs: dict[str, Any] = {}
        for permission, pref in (("microphone", "media_stream_mic"), ("camera", "media_stream_camera"),
                                 ("notifications", "notifications")):
            if permission in (context_args.get("permissions") or []):
                prefs[f"profile.default_content_setting_values.{pref}"] = 1
        if prefs:
            opts.add_experimental_option("prefs", prefs)
        opts.add_experimental_option("excludeSwitches", ["enable-automation"])

        service = Service(executable_path=chromedriver)
        driver = webdriver.Chrome(service=service, options=opts)
        try:
            if isinstance(viewport, dict) and viewport.get("width") and viewport.get("height"):
                driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                    "width": int(viewport["width"]), "height": int(viewport["height"]),
                    "deviceScaleFactor": 1, "mobile": False})
        except Exception:
            pass  # window-size still gives a close-enough viewport
        return driver

    def new_context(self, **kwargs: Any) -> "_SeleniumContext":
        if self._closed:
            raise BrowserClosed("browser is closed")
        if self._context is not None:
            raise RuntimeError("the selenium backend supports one context per browser")
        self._driver = self._build_driver(kwargs)
        self._context = _SeleniumContext(self._driver, storage_state=kwargs.get("storage_state"))
        return self._context

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._context is not None:
            self._context.close()
        elif self._driver is not None:
            with contextlib.suppress(Exception):
                self._driver.quit()

    def __enter__(self) -> "_SeleniumBrowser":
        return self

    def __exit__(self, *_exc: Any) -> bool:
        self.close()
        return False


def needs_no_sandbox() -> bool:
    """Root cannot use Chromium's SUID sandbox; mirror Playwright's automatic --no-sandbox."""
    if _env("EVA_MEET_CHROME_NO_SANDBOX") in ("1", "true", "yes"):
        return True
    try:
        return os.geteuid() == 0
    except AttributeError:  # pragma: no cover - non-POSIX
        return False


class _SeleniumContext:
    """One Selenium session exposed with the Playwright context methods the plugin uses."""

    def __init__(self, driver: Any, *, storage_state: Any = None) -> None:
        self._driver = driver
        self._storage_state = _load_storage_state(storage_state)
        self._storage_injected = False
        self._cookies_injected = False
        self._selenium_cookies_added = False
        self._page: Optional[_SeleniumPage] = None
        self._closed = False

    # -- storage_state --------------------------------------------------------

    def _inject_cookies(self) -> None:
        """Set Playwright-shaped cookies on the WebDriver session through CDP (no navigation)."""
        self._storage_injected = True
        cookies = (self._storage_state or {}).get("cookies") or []
        if not cookies:
            self._cookies_injected = True
            return
        try:
            for cookie in cookies:
                params = _cdp_cookie(cookie)
                if params is None:
                    continue
                result = self._driver.execute_cdp_cmd("Network.setCookie", params)
                if isinstance(result, dict) and result.get("success") is False:
                    raise RuntimeError("Network.setCookie refused a cookie")
            self._cookies_injected = True
        except Exception:
            self._cookies_injected = False

    def _add_cookies_in_page(self, url: str) -> None:
        """Fallback when CDP is unavailable: add cookies for the current page and reload."""
        if self._selenium_cookies_added or self._cookies_injected:
            return
        self._selenium_cookies_added = True
        cookies = (self._storage_state or {}).get("cookies") or []
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        added = False
        for cookie in cookies:
            domain = str(cookie.get("domain") or "").lstrip(".").lower()
            if domain and host and not (host == domain or host.endswith("." + domain)):
                continue
            params = {"name": cookie.get("name", ""), "value": cookie.get("value", "")}
            for key in ("path", "domain", "secure", "httpOnly", "expiry"):
                if cookie.get(key) is not None:
                    params["expiry" if key == "expires" else key] = cookie[key]
            try:
                self._driver.add_cookie(params)
                added = True
            except Exception:
                continue
        if added:
            with contextlib.suppress(Exception):
                self._driver.refresh()

    def _apply_local_storage(self) -> None:
        origins = (self._storage_state or {}).get("origins") or []
        if not origins:
            return
        try:
            current = self._driver.execute_script("return window.location.origin")
        except Exception:
            return
        for entry in origins:
            if not isinstance(entry, dict) or entry.get("origin") != current:
                continue
            items = entry.get("localStorage") or []
            try:
                self._driver.execute_script(
                    "const items = arguments[0]; for (const it of items) window.localStorage.setItem(it.name, it.value);",
                    items)
            except Exception:
                pass

    def storage_state(self, path: Optional[str] = None) -> dict[str, Any]:
        """Playwright-shaped ``{cookies, origins}`` read from the live session (for ``eva meet auth``)."""
        cookies: list[dict[str, Any]] = []
        try:  # all cookies of the profile, whatever page is open (auth signs in on accounts.google.com)
            raw = self._driver.execute_cdp_cmd("Network.getAllCookies", {})
            if isinstance(raw, dict) and isinstance(raw.get("cookies"), list):
                cookies = [_playwright_cookie(c) for c in raw["cookies"]]
        except Exception:
            cookies = []
        if not cookies:
            cookies = [_playwright_cookie(c) for c in self._driver.get_cookies()]
        origins: list[dict[str, Any]] = []
        try:
            origin = self._driver.execute_script("return window.location.origin")
            if isinstance(origin, str) and origin.startswith("http"):
                items = self._driver.execute_script(
                    "return Object.keys(window.localStorage).map(k => ({name: k, value: window.localStorage.getItem(k)}))")
                if isinstance(items, list):
                    origins.append({"origin": origin, "localStorage": items})
        except Exception:
            pass
        state: dict[str, Any] = {"cookies": cookies, "origins": origins}
        if path:
            Path(path).write_text(json.dumps(state, indent=2), encoding="utf-8")
        return state

    # -- pages / closing -------------------------------------------------------

    def new_page(self) -> "_SeleniumPage":
        if self._closed:
            raise BrowserClosed("context is closed")
        if self._page is None:
            self._page = _SeleniumPage(self._driver, self)
        return self._page

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._page is not None:
            self._page._closed = True
        with contextlib.suppress(Exception):
            self._driver.quit()


class _SeleniumPage:
    """Playwright-style page over a Selenium WebDriver session."""

    def __init__(self, driver: Any, context: _SeleniumContext) -> None:
        self._driver = driver
        self._context = context
        self._closed = False
        self.keyboard = _SeleniumKeyboard(driver)
        self.mouse = _SeleniumMouse(driver)

    # -- navigation ------------------------------------------------------------

    def goto(self, url: str, *, wait_until: str = "load", timeout: Optional[float] = None) -> None:
        del wait_until  # the session is started with page_load_strategy "eager" (DOMContentLoaded)
        timeout_ms = _timeout_ms(timeout)
        if not self._context._storage_injected:
            self._context._inject_cookies()
        self._driver.set_page_load_timeout(max(timeout_ms / 1000.0, 0.1))
        try:
            self._driver.get(url)
        except _SeleniumTimeout as exc:
            raise BrowserTimeout(f"page.goto timeout after {timeout_ms:.0f}ms: {url}") from exc
        self._context._add_cookies_in_page(url)
        self._context._apply_local_storage()

    @property
    def url(self) -> str:
        try:
            return self._driver.current_url or ""
        except Exception:
            return ""

    def is_closed(self) -> bool:
        if self._closed or self._context._closed:
            return True
        try:
            return not self._driver.window_handles
        except Exception:
            return True

    def wait_for_timeout(self, timeout_ms: float) -> None:
        time.sleep(max(float(timeout_ms), 0.0) / 1000.0)

    # -- locators --------------------------------------------------------------

    def get_by_role(self, role: str, name: Any = None, *, exact: bool = False) -> "_SeleniumLocator":
        return _SeleniumLocator(self, {
            "kind": "role", "role": str(role).strip().lower(),
            "name": _text_matcher(name, exact=exact),
        })

    def get_by_text(self, text: Any, *, exact: bool = False) -> "_SeleniumLocator":
        return _SeleniumLocator(self, {"kind": "text", "text": _text_matcher(text, exact=exact)})

    def locator(self, selector: str) -> "_SeleniumLocator":
        return _SeleniumLocator(self, {"kind": "selector", "selector": str(selector)})

    def evaluate(self, expression: str, arg: Any = None) -> Any:
        return _eval_js(self._driver, str(expression), arg=arg)

    # -- internals used by locators -------------------------------------------

    def _find(self, spec: dict[str, Any]) -> list[Any]:
        kind = spec["kind"]
        if kind == "selector":
            return self._find_by_selector(spec["selector"])
        if kind == "role":
            return self._driver.execute_script(_ROLE_FIND_JS, spec["role"], spec.get("name")) or []
        return self._driver.execute_script(_TEXT_FIND_JS, spec.get("text")) or []

    def _find_by_selector(self, selector: str) -> list[Any]:
        sel = selector.strip()
        if sel.startswith("xpath="):
            return self._driver.find_elements(By.XPATH, sel[len("xpath="):])
        if sel.startswith("css="):
            return self._driver.find_elements(By.CSS_SELECTOR, sel[len("css="):])
        if sel.startswith("//") or sel.startswith("(//") or sel.startswith("./"):
            return self._driver.find_elements(By.XPATH, sel)
        return self._driver.find_elements(By.CSS_SELECTOR, sel)

    def _is_element_visible(self, element: Any) -> bool:
        try:
            return bool(self._driver.execute_script(_VISIBLE_JS, element))
        except StaleElementReferenceException:
            return False

    def _scroll_into_view(self, element: Any) -> None:
        with contextlib.suppress(Exception):
            self._driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center', inline: 'center'});", element)


class _SeleniumLocator:
    """Lazy locator: every call re-resolves against the live DOM (like a Playwright locator)."""

    def __init__(self, page: _SeleniumPage, spec: dict[str, Any], index: Optional[int] = None) -> None:
        self._page = page
        self._spec = spec
        self._index = index

    # -- structural ------------------------------------------------------------

    @property
    def first(self) -> "_SeleniumLocator":
        return _SeleniumLocator(self._page, self._spec, 0)

    def nth(self, index: int) -> "_SeleniumLocator":
        return _SeleniumLocator(self._page, self._spec, int(index))

    def all(self) -> list["_SeleniumLocator"]:
        return [_SeleniumLocator(self._page, self._spec, i)
                for i in range(len(self._elements()))]

    def count(self) -> int:
        elements = self._elements()
        if self._index is None:
            return len(elements)
        return 1 if 0 <= self._index < len(elements) else 0

    def _elements(self) -> list[Any]:
        if self._page.is_closed():
            return []
        try:
            return list(self._page._find(self._spec))
        except (WebDriverException, BackendUnavailable):
            return []

    def _element(self) -> Any:
        elements = self._elements()
        index = 0 if self._index is None else self._index
        if index < 0 or index >= len(elements):
            raise _NotAttached(self.describe())
        return elements[index]

    def _wait_attached(self, timeout: Optional[float]) -> Any:
        timeout_ms = _timeout_ms(timeout)
        deadline = time.monotonic() + timeout_ms / 1000.0
        last: Optional[BaseException] = None
        while True:
            try:
                return self._element()
            except _NotAttached as exc:
                last = exc
            if self._page.is_closed():
                raise BrowserClosed("page is closed")
            if time.monotonic() >= deadline:
                raise BrowserTimeout(
                    f"element not found within {timeout_ms:.0f}ms: {self.describe()}") from last
            time.sleep(_POLL_S)

    def describe(self) -> str:
        spec = self._spec
        if spec["kind"] == "selector":
            text = f"locator({spec['selector']!r})"
        elif spec["kind"] == "role":
            name = spec.get("name")
            text = f"get_by_role({spec['role']!r}, name={_describe_matcher(name)})"
        else:
            text = f"get_by_text({_describe_matcher(spec.get('text'))})"
        if self._index is not None:
            text += f".nth({self._index})"
        return text

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<SeleniumLocator {self.describe()}>"

    # -- queries ---------------------------------------------------------------

    def is_visible(self) -> bool:
        try:
            element = self._element()
        except _NotAttached:
            return False
        return bool(self._page._is_element_visible(element))

    def inner_text(self, *, timeout: Optional[float] = None) -> str:
        return self._with_retry(lambda el: el.text or "", timeout=timeout)

    def is_enabled(self) -> bool:
        try:
            return bool(self._element().is_enabled())
        except Exception:
            return False

    # -- actions ---------------------------------------------------------------

    def click(self, *, timeout: Optional[float] = None, force: bool = False, **_kwargs: Any) -> None:
        timeout_ms = _timeout_ms(timeout)
        deadline = time.monotonic() + timeout_ms / 1000.0
        last: Optional[BaseException] = None
        while True:
            if self._page.is_closed():
                raise BrowserClosed("page is closed")
            try:
                element = self._element()
            except _NotAttached as exc:
                element, last = None, exc
            if element is not None:
                if not force and not self._page._is_element_visible(element):
                    last = _NotAttached("element is not visible")
                else:
                    try:
                        self._page._scroll_into_view(element)
                        if force:
                            try:
                                element.click()
                                return None
                            except Exception as exc:  # force: a DOM click ignores overlays
                                last = exc
                                self._page._driver.execute_script("arguments[0].click();", element)
                                return None
                        element.click()
                        return None
                    except StaleElementReferenceException as exc:
                        last = exc
                    except (ElementClickInterceptedException, ElementNotInteractableException,
                            InvalidElementStateException, _SeleniumTimeout) as exc:
                        last = exc
                    except WebDriverException as exc:
                        if self._page.is_closed():
                            raise BrowserClosed("page is closed") from exc
                        last = exc
            if time.monotonic() >= deadline:
                detail = f" — {last}" if last else ""
                raise BrowserTimeout(
                    f"click timed out after {timeout_ms:.0f}ms: {self.describe()}{detail}")
            time.sleep(_POLL_S)

    def fill(self, value: Any, *, timeout: Optional[float] = None, **_kwargs: Any) -> None:
        text = str(value)

        def _fill(element: Any) -> None:
            self._page._scroll_into_view(element)
            tag = (element.tag_name or "").lower()
            if tag in ("input", "textarea"):
                element.clear()
                element.send_keys(text)
                return
            # contenteditable (Meet's chat box)
            element.click()
            modifier = Keys.COMMAND if sys.platform == "darwin" else Keys.CONTROL
            element.send_keys(modifier, "a")
            element.send_keys(Keys.DELETE)
            element.send_keys(text)

        self._with_retry(_fill, timeout=timeout)

    def press(self, key: str, *, timeout: Optional[float] = None, **_kwargs: Any) -> None:
        def _press(element: Any) -> None:
            with contextlib.suppress(Exception):
                self._page._driver.execute_script("arguments[0].focus();", element)
            element.send_keys(_key_spec(key))

        self._with_retry(_press, timeout=timeout)

    def hover(self, *, timeout: Optional[float] = None, **_kwargs: Any) -> None:
        def _hover(element: Any) -> None:
            ActionChains(self._page._driver).move_to_element(element).perform()

        self._with_retry(_hover, timeout=timeout)

    def focus(self, *, timeout: Optional[float] = None, **_kwargs: Any) -> None:
        def _focus(element: Any) -> None:
            self._page._driver.execute_script("arguments[0].focus();", element)

        self._with_retry(_focus, timeout=timeout)

    def scroll_into_view_if_needed(self, *, timeout: Optional[float] = None, **_kwargs: Any) -> None:
        self._with_retry(lambda element: self._page._scroll_into_view(element), timeout=timeout)

    def evaluate(self, expression: str, arg: Any = None, *, timeout: Optional[float] = None) -> Any:
        js = str(expression).strip()

        def _evaluate(element: Any) -> Any:
            if _is_function_expr(js):
                return self._page._driver.execute_script(
                    f"return ({js})(arguments[0], arguments[1]);", element, arg)
            return _eval_js(self._page._driver, js, element=element, arg=arg)

        return self._with_retry(_evaluate, timeout=timeout)

    # -- retry on stale elements ------------------------------------------------

    def _with_retry(self, action: Any, *, timeout: Optional[float]) -> Any:
        deadline = time.monotonic() + _timeout_ms(timeout) / 1000.0
        last: Optional[BaseException] = None
        while True:
            try:
                element = self._wait_attached(None if timeout is None else max(
                    0.0, (deadline - time.monotonic()) * 1000.0))
                return action(element)
            except StaleElementReferenceException as exc:
                last = exc
            except _NotAttached as exc:
                last = exc
            if self._page.is_closed():
                raise BrowserClosed("page is closed") from last
            if time.monotonic() >= deadline:
                raise BrowserTimeout(
                    f"action timed out after {_timeout_ms(timeout):.0f}ms: {self.describe()}") from last
            time.sleep(_POLL_S)


class _SeleniumKeyboard:
    def __init__(self, driver: Any) -> None:
        self._driver = driver

    def press(self, key: str) -> None:
        ActionChains(self._driver).send_keys(_key_spec(key)).perform()

    def type(self, text: str) -> None:
        ActionChains(self._driver).send_keys(str(text)).perform()


class _SeleniumMouse:
    def __init__(self, driver: Any) -> None:
        self._driver = driver

    def move(self, x: float, y: float) -> None:
        try:
            self._driver.execute_cdp_cmd(
                "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": float(x), "y": float(y)})
            return
        except Exception:
            pass
        with contextlib.suppress(Exception):
            body = self._driver.find_element(By.TAG_NAME, "body")
            ActionChains(self._driver).move_to_element_with_offset(body, 0, 0).perform()


# ── helpers ───────────────────────────────────────────────────────────────────


def _timeout_ms(timeout: Optional[float]) -> float:
    if timeout is None:
        return _DEFAULT_TIMEOUT_MS
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return _DEFAULT_TIMEOUT_MS
    return max(value, 0.0)


def _text_matcher(value: Any, *, exact: bool = False) -> Optional[dict[str, Any]]:
    """Serialize a Playwright ``name``/``text`` argument (str, regex or None) for the JS finder."""
    if value is None:
        return None
    if isinstance(value, re.Pattern):
        flags = ""
        if value.flags & re.IGNORECASE:
            flags += "i"
        if value.flags & re.MULTILINE:
            flags += "m"
        if value.flags & re.DOTALL:
            flags += "s"
        return {"regex": value.pattern, "flags": flags}
    return {"text": str(value), "exact": bool(exact)}


def _describe_matcher(matcher: Optional[dict[str, Any]]) -> str:
    if not matcher:
        return "None"
    if "regex" in matcher:
        return f"/{matcher['regex']}/{matcher.get('flags', '')}"
    return repr(matcher.get("text", ""))


_FUNCTION_EXPR_RE = re.compile(
    r"""^\s*(?:
        async\s+function\b
      | function\b
      | async\s*\(\s*[^()]*\)\s*=>
      | async\s+[A-Za-z_$][\w$]*\s*=>
      | \(\s*[^()]*\)\s*=>
      | [A-Za-z_$][\w$]*\s*=>
    )""",
    re.VERBOSE,
)


def _is_function_expr(js: str) -> bool:
    """Whether a Playwright JS string is a function expression that should be called."""
    return bool(_FUNCTION_EXPR_RE.match(js))


def _expr(js: str) -> str:
    stripped = js.strip()
    while stripped.endswith(";"):
        stripped = stripped[:-1].rstrip()
    return stripped


def _eval_js(driver: Any, expression: str, *, element: Any = None, arg: Any = None) -> Any:
    """Evaluate a Playwright-style JS string: call function expressions, else evaluate the expression."""
    js = expression.strip()
    if _is_function_expr(js):
        if element is not None:
            return driver.execute_script(f"return ({js})(arguments[0], arguments[1]);", element, arg)
        return driver.execute_script(f"return ({js})(arguments[0]);", arg)
    return driver.execute_script(f"return ({_expr(js)});")


_KEY_NAMES = {
    "enter": "ENTER", "return": "ENTER", "escape": "ESCAPE", "esc": "ESCAPE", "tab": "TAB",
    "backspace": "BACK_SPACE", "delete": "DELETE", "space": "SPACE", " ": "SPACE",
    "arrowdown": "ARROW_DOWN", "arrowup": "ARROW_UP", "arrowleft": "ARROW_LEFT",
    "arrowright": "ARROW_RIGHT", "home": "HOME", "end": "END", "pageup": "PAGE_UP",
    "pagedown": "PAGE_DOWN", "insert": "INSERT",
}


def _key_spec(key: str) -> Any:
    """Map a Playwright key name (``Enter``, ``Escape``, ``a``) to a Selenium Keys value."""
    name = str(key).strip()
    mapped = _KEY_NAMES.get(name.lower())
    if mapped:
        return getattr(Keys, mapped)
    return name


def _load_storage_state(storage_state: Any) -> Optional[dict[str, Any]]:
    if not storage_state:
        return None
    if isinstance(storage_state, dict):
        return storage_state
    try:
        data = json.loads(Path(str(storage_state)).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _cdp_cookie(cookie: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Playwright storage_state cookie → CDP Network.setCookie params."""
    if not isinstance(cookie, dict) or not cookie.get("name"):
        return None
    params: dict[str, Any] = {
        "name": str(cookie["name"]), "value": str(cookie.get("value", "")),
        "path": str(cookie.get("path") or "/"),
        "secure": bool(cookie.get("secure")), "httpOnly": bool(cookie.get("httpOnly")),
    }
    domain = cookie.get("domain")
    url = cookie.get("url")
    if domain:
        params["domain"] = str(domain)
    elif url:
        params["url"] = str(url)
    else:
        return None
    expires = cookie.get("expires")
    if isinstance(expires, (int, float)) and expires > 0:
        params["expires"] = float(expires)
    same_site = cookie.get("sameSite")
    if same_site in ("Strict", "Lax", "None"):
        params["sameSite"] = same_site
    return params


def _playwright_cookie(cookie: dict[str, Any]) -> dict[str, Any]:
    """Selenium get_cookies() entry → Playwright storage_state cookie."""
    same_site = {"strict": "Strict", "lax": "Lax", "no_restriction": "None", "none": "None"}.get(
        str(cookie.get("sameSite") or "").lower(), "Lax")
    out: dict[str, Any] = {
        "name": cookie.get("name", ""), "value": cookie.get("value", ""),
        "domain": cookie.get("domain", ""), "path": cookie.get("path", "/"),
        "expires": float(cookie.get("expiry") or cookie.get("expires") or -1),
        "httpOnly": bool(cookie.get("httpOnly")), "secure": bool(cookie.get("secure")),
        "sameSite": same_site,
    }
    return out


# ── in-page JavaScript finders (role / accessible name, text, visibility) ─────

_ROLE_FIND_JS = r"""
const role = arguments[0], name = arguments[1];
const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
function accName(el) {
  const label = el.getAttribute('aria-label');
  if (label && label.trim()) return norm(label);
  const labelledby = el.getAttribute('aria-labelledby');
  if (labelledby) {
    const t = labelledby.trim().split(/\s+/).map(id => {
      const n = document.getElementById(id);
      return n ? (n.innerText || n.textContent || '') : '';
    }).join(' ');
    if (t.trim()) return norm(t);
  }
  const tag = el.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
    if (el.id) {
      const lab = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (lab) return norm(lab.innerText || lab.textContent || '');
    }
    const wrap = el.closest('label');
    if (wrap) return norm(wrap.innerText || wrap.textContent || '');
    if (tag === 'INPUT' && ['button', 'submit', 'reset', 'image'].includes((el.type || '').toLowerCase()))
      return norm(el.value || el.getAttribute('alt') || '');
    const ph = el.getAttribute('placeholder');
    if (ph && ph.trim()) return norm(ph);
    return '';
  }
  return norm(el.innerText !== undefined ? el.innerText : el.textContent);
}
function implicitRole(el) {
  const tag = el.tagName.toLowerCase();
  if (tag === 'button') return 'button';
  if (tag === 'a' && el.hasAttribute('href')) return 'link';
  if (/^h[1-6]$/.test(tag)) return 'heading';
  if (tag === 'option') return 'option';
  if (tag === 'select') return (el.multiple || el.size > 1) ? 'listbox' : 'combobox';
  if (tag === 'textarea') return 'textbox';
  if (tag === 'input') {
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    if (['button', 'submit', 'reset', 'image'].includes(t)) return 'button';
    if (t === 'checkbox') return 'checkbox';
    if (t === 'radio') return 'radio';
    if (t === 'range') return 'slider';
    if (t === 'number') return 'spinbutton';
    if (t === 'search') return 'searchbox';
    if (t === 'hidden') return 'none';
    return 'textbox';
  }
  if (tag === 'dialog') return 'dialog';
  if (tag === 'section' && (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby'))) return 'region';
  if (tag === 'nav') return 'navigation';
  if (tag === 'main') return 'main';
  if (tag === 'img' && el.getAttribute('alt')) return 'img';
  if (tag === 'li') return 'listitem';
  if (tag === 'ul' || tag === 'ol') return 'list';
  if (tag === 'table') return 'table';
  if (tag === 'fieldset') return 'group';
  if (tag === 'summary') return 'button';
  return '';
}
const IMPLICIT = {
  button: 'button, input[type=button], input[type=submit], input[type=reset], input[type=image]',
  link: 'a[href]',
  heading: 'h1,h2,h3,h4,h5,h6',
  option: 'option',
  combobox: 'select, input[list]',
  textbox: 'textarea, input:not([type]), input[type=text], input[type=email], input[type=tel], input[type=url], input[type=password]',
  checkbox: 'input[type=checkbox]',
  radio: 'input[type=radio]',
  slider: 'input[type=range]',
  spinbutton: 'input[type=number]',
  searchbox: 'input[type=search]',
  region: 'section[aria-label], section[aria-labelledby]',
  dialog: 'dialog',
  navigation: 'nav',
  main: 'main',
  img: 'img[alt]',
  listitem: 'li',
  list: 'ul, ol',
  table: 'table',
  group: 'fieldset'
};
const selector = (IMPLICIT[role] ? IMPLICIT[role] + ', ' : '') + '[role]';
let candidates = Array.from(document.querySelectorAll(selector));
candidates = candidates.filter(el => {
  const attr = el.getAttribute('role');
  const effective = (attr && attr.trim()) ? attr.trim().split(/\s+/)[0].toLowerCase() : implicitRole(el);
  return effective === role;
});
if (name !== null && name !== undefined) {
  if (name.regex !== undefined) {
    const re = new RegExp(name.regex, name.flags || '');
    candidates = candidates.filter(el => re.test(accName(el)));
  } else if (name.exact) {
    candidates = candidates.filter(el => accName(el) === norm(name.text));
  } else {
    const needle = norm(name.text).toLowerCase();
    candidates = candidates.filter(el => accName(el).toLowerCase().includes(needle));
  }
}
return candidates;
"""


_TEXT_FIND_JS = r"""
const spec = arguments[0];
const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
const skip = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE']);
function textOf(el) {
  const tag = el.tagName;
  if (tag === 'INPUT' && ['button', 'submit', 'reset'].includes((el.type || '').toLowerCase()))
    return norm(el.value || '');
  return norm(el.textContent || '');
}
const all = Array.from(document.querySelectorAll('body, body *')).filter(el => !skip.has(el.tagName));
let matches;
if (spec.regex !== undefined) {
  const re = new RegExp(spec.regex, spec.flags || '');
  matches = all.filter(el => re.test(textOf(el)));
} else if (spec.exact) {
  matches = all.filter(el => textOf(el) === norm(spec.text));
} else {
  const needle = norm(spec.text).toLowerCase();
  matches = all.filter(el => textOf(el).toLowerCase().includes(needle));
}
// Playwright matches the smallest element containing the text: drop ancestors of other matches.
matches = matches.filter(el => !matches.some(other => other !== el && el.contains(other)));
return matches;
"""


_VISIBLE_JS = r"""
const el = arguments[0];
if (!el || !el.isConnected) return false;
const style = window.getComputedStyle(el);
if (!style || style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse')
  return false;
const rect = el.getBoundingClientRect();
return rect.width > 0 && rect.height > 0;
"""
