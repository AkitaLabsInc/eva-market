"""Shared fixtures and helpers for the minutes plugin tests (100% offline).

The plugin directory is loaded by path under a unique package name, the plugin
root is kept out of pytest package collection, HTTP is served by an in-memory
``FakeHttp`` wired into ``FakeServices(http=...)``, and SMTP is a dependency-
injected fake installed over ``smtplib.SMTP`` / ``smtplib.SMTP_SSL`` (no sockets).
Time is frozen at 2027-01-01 03:00 UTC so ``generated_at`` is deterministic.
"""

from __future__ import annotations

import importlib
import importlib.util
import json as _json
import re
import smtplib
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_minutes_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PLUGIN_ID = "minutes"
CLOCK = datetime(2027, 1, 1, 3, 0, 0, tzinfo=timezone.utc).timestamp()
DEEPL_KEY = "EVA_MINUTES_DEEPL_API_KEY"
SMTP_PASSWORD = "EVA_MINUTES_SMTP_PASSWORD"

sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


def _load_package():
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE]


class _RootIsNotATestPackage:
    """Keep pytest from collecting the plugin root (__init__.py) as a Package."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("minutes-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "minutes-root")


@pytest.fixture(autouse=True)
def _clean_minutes_env(monkeypatch):
    """Keep host-level secrets and SMTP overrides out of the offline tests."""
    for name in (
        SMTP_PASSWORD,
        DEEPL_KEY,
        "EVA_MINUTES_SMTP_HOST",
        "EVA_MINUTES_SMTP_PORT",
        "EVA_MINUTES_SMTP_USER",
        "EVA_MINUTES_SMTP_FROM",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch):
    """Freeze time.time so generated_at and timestamps are deterministic."""
    monkeypatch.setattr(time, "time", lambda: CLOCK)


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package by name."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str):
    return _json.loads(fixture_text(name))


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=_json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def text_response(text: str, status: int = 200, content_type: str = "text/plain") -> HttpResponse:
    return HttpResponse(
        status=status, headers={"Content-Type": content_type}, body=text.encode("utf-8")
    )


class FakeHttp:
    """A ``services.http`` stand-in: first matching (method, url fragment) route wins.

    A route response may be an ``HttpResponse``, an exception instance to raise,
    or a callable (called with the request record, falling back to no arguments).
    Unmatched URLs raise AssertionError so unexpected traffic fails loudly.
    """

    def __init__(self, routes: list[tuple[str, str, Any]] | None = None) -> None:
        self.routes = list(routes or [])
        self.requests: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Any = None,
        json: Any = None,
        content: Any = None,
        auth: str | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        parsed = urlparse(url)
        record = {
            "method": method,
            "url": url,
            "path": parsed.path,
            "host": parsed.hostname or "",
            "query": parsed.query,
            "headers": dict(headers or {}),
            "json": _json.loads(_json.dumps(json)) if json is not None else None,
            "content": content,
            "auth": auth,
            "timeout": timeout,
        }
        self.requests.append(record)
        for want_method, fragment, response in self.routes:
            if method == want_method and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    try:
                        return response(record)
                    except TypeError:
                        return response()
                return response
        raise AssertionError(f"unexpected request: {method} {url}")

    def count(self, fragment: str = "") -> int:
        return sum(1 for item in self.requests if fragment in item["url"])


# ── SMTP fake (dependency-injected over smtplib) ─────────────────────────────


class FakeSMTPBase:
    """Records SMTP calls; class attributes let a test force failures."""

    instances: list["FakeSMTPBase"] = []
    fail_connect: BaseException | None = None
    fail_auth: BaseException | None = None
    fail_starttls: BaseException | None = None
    refused: dict[str, Any] = {}

    def __init__(self, host, port, timeout=None, context=None):
        if type(self).fail_connect is not None:
            raise type(self).fail_connect
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.is_ssl = type(self).__name__ == "FakeSMTP_SSL"
        self.calls: list[Any] = []
        self.sent: list[Any] = []
        type(self).instances.append(self)

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        if type(self).fail_starttls is not None:
            raise type(self).fail_starttls
        self.calls.append(("starttls", context is not None))

    def login(self, user, password):
        self.calls.append(("login", user, password))
        if type(self).fail_auth is not None:
            raise type(self).fail_auth
        return (235, b"ok")

    def send_message(self, message, from_addr=None, to_addrs=None):
        self.calls.append(("send", from_addr, list(to_addrs or [])))
        self.sent.append(message)
        return dict(type(self).refused)

    def quit(self):
        self.calls.append("quit")

    def close(self):
        self.calls.append("close")


@pytest.fixture
def fake_smtp(monkeypatch):
    """Install fake SMTP/SMTP_SSL classes and return the base class for inspection."""
    FakeSMTPBase.instances = []
    FakeSMTPBase.fail_connect = None
    FakeSMTPBase.fail_auth = None
    FakeSMTPBase.fail_starttls = None
    FakeSMTPBase.refused = {}

    class FakeSMTP(FakeSMTPBase):
        pass

    class FakeSMTP_SSL(FakeSMTPBase):
        pass

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP_SSL)
    yield FakeSMTPBase


# ── PDF text extraction helper ───────────────────────────────────────────────


def pdf_text_lines(pdf_bytes: bytes) -> list[str]:
    """Extract literal-string Tj text (in stream order) from a PDF written by pdf.py."""
    lines: list[str] = []
    for match in re.finditer(rb"stream\n(.*?)\nendstream", pdf_bytes, re.S):
        stream = match.group(1).decode("latin-1")
        for literal in re.finditer(r"\((?:\\.|[^\\()])*\) Tj", stream):
            token = literal.group(0)[:-3]  # strip " Tj"
            body = token[1:-1]
            body = re.sub(r"\\([()\\])", r"\1", body)
            lines.append(body.encode("latin-1").decode("cp1252", "replace"))
    return lines


def pdf_text(pdf_bytes: bytes) -> str:
    return "\n".join(pdf_text_lines(pdf_bytes))


# ── host / service factories ─────────────────────────────────────────────────


@pytest.fixture
def make_host(plugin_module):
    """Factory for a TestHost with the minutes plugin and caller-supplied fakes."""
    hosts: list[TestHost] = []

    def factory(
        *,
        secrets: dict[str, str] | None = None,
        settings: dict[str, object] | None = None,
        http: FakeHttp | None = None,
        policy: FakePolicy | None = None,
        services: FakeServices | None = None,
    ) -> TestHost:
        if services is None:
            services = FakeServices(
                secrets=secrets or {},
                settings=settings or {},
                http=http if http is not None else FakeHttp([]),
                policy=policy,
            )
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:  # noqa: BLE001
            pass


@pytest.fixture
def sample_spec():
    """The YAML fixture parsed into a meeting-spec dict."""
    return submodule("model").parse_document(fixture_text("sample_spec.yaml"), "spec")


@pytest.fixture
def built_minutes(sample_spec):
    """Canonical minutes built from the sample YAML spec (module-level, no services)."""
    return submodule("model").build_minutes(sample_spec)


@pytest.fixture
def smtp_settings():
    return {
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_user": "evabot",
        "smtp_from": "minutes@example.com",
        "smtp_use_tls": True,
        "smtp_use_ssl": False,
    }
