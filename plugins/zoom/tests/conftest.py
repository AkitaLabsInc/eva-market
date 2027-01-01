"""Shared fixtures and helpers for the zoom plugin tests (offline; stubbed HTTP).

The plugin directory is loaded by path under a unique package name, the plugin root
is kept out of pytest package collection, and every network call is served by an
in-memory ``FakeHttp`` responder wired into ``FakeServices(http=...)``. Time is
frozen at 2027-01-01 12:00 UTC so date defaults and fixture times are stable.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_zoom_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
PLUGIN_ID = "zoom"

ACCOUNT_ID_ENV = "EVA_ZOOM_ACCOUNT_ID"
CLIENT_ID_ENV = "EVA_ZOOM_CLIENT_ID"
CLIENT_SECRET_ENV = "EVA_ZOOM_CLIENT_SECRET"
CREDS = {
    ACCOUNT_ID_ENV: "acct-test-placeholder",
    CLIENT_ID_ENV: "client-test-placeholder",
    CLIENT_SECRET_ENV: "secret-test-placeholder",
}
TOKEN = "FAKE-ZOOM-ACCESS-TOKEN-PLACEHOLDER-NOT-REAL"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could
# shadow core's; keep the plugin root out.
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
    if not config.pluginmanager.has_plugin("zoom-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "zoom-root")


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch):
    """Freeze time.time so services constructed by tool/CLI handlers use CLOCK."""
    monkeypatch.setattr(time, "time", lambda: CLOCK)


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


@pytest.fixture(autouse=True)
def _reset_token_cache(plugin_module):
    service = load_submodule("service")
    service.clear_token_cache()
    yield
    service.clear_token_cache()


def load_submodule(name: str):
    """Import a submodule of the loaded plugin package (auth, client, service, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


@pytest.fixture
def submodule():
    """Fixture returning the submodule loader, for tests that take ``submodule``."""
    return load_submodule


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str):
    return json.loads(fixture_text(name))


def json_response(payload: Any, status: int = 200, headers: dict[str, str] | None = None) -> HttpResponse:
    merged = {"Content-Type": "application/json"}
    if headers:
        merged.update(headers)
    return HttpResponse(
        status=status,
        headers=merged,
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def text_response(text: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> HttpResponse:
    return HttpResponse(
        status=status, headers={"Content-Type": content_type}, body=text.encode("utf-8")
    )


def redirect_response(location: str, status: int = 302) -> HttpResponse:
    return HttpResponse(status=status, headers={"Location": location}, body=b"")


def empty_response(status: int = 204) -> HttpResponse:
    return HttpResponse(status=status, headers={}, body=b"")


class FakeHttp:
    """A ``services.http`` stand-in: first matching (method, url fragment) route wins."""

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
            "method": method.upper(),
            "url": url,
            "path": parsed.path,
            "query": parsed.query,
            "params": {key: values[0] for key, values in parse_qs(parsed.query).items()},
            "headers": {str(key).lower(): value for key, value in (headers or {}).items()},
            "json": json,
            "content": content,
            "auth": auth,
            "timeout": timeout,
        }
        self.requests.append(record)
        for want_method, fragment, response in self.routes:
            if record["method"] == want_method.upper() and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    return response(record)
                return response
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [item["url"] for item in self.requests]

    def count(self, fragment: str = "", method: str | None = None) -> int:
        return sum(
            1
            for item in self.requests
            if fragment in item["url"] and (method is None or item["method"] == method.upper())
        )


# Common route builders -------------------------------------------------------


def token_route(response: Any = None):
    payload = response if response is not None else json_response(fixture_json("oauth_token.json"))
    return ("POST", "https://zoom.us/oauth/token", payload)


def meetings_route(payload: Any = None):
    data = payload if payload is not None else json_response(fixture_json("meetings_list.json"))
    return ("GET", "/users/me/meetings", data)


def recordings_route(payload: Any = None):
    data = payload if payload is not None else json_response(fixture_json("recordings_list.json"))
    return ("GET", "/users/me/recordings", data)


def recording_detail_route(meeting_id: str, fixture_name: str = "recording_detail.json"):
    return ("GET", f"/meetings/{meeting_id}/recordings", json_response(fixture_json(fixture_name)))


def transcript_download_route(url_fragment: str = "/rec/download/placeholder-vtt"):
    return ("GET", url_fragment, text_response(fixture_text("transcript.vtt"), content_type="text/vtt"))


def participants_route(payload: Any = None):
    data = payload if payload is not None else json_response(fixture_json("participants_report.json"))
    return ("GET", "/report/meetings/", data)


@pytest.fixture
def make_host(plugin_module, tmp_path):
    """Factory for a TestHost with the zoom plugin and caller-supplied fakes."""
    hosts = []

    def factory(*, secrets=None, settings=None, http=None, policy=None):
        fake_services = FakeServices(
            profile_home=tmp_path,
            secrets=CREDS if secrets is None else secrets,
            settings=settings or {},
            http=http if http is not None else FakeHttp(),
            policy=policy,
        )
        host = TestHost(plugin_module.plugin, services=fake_services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass


@pytest.fixture
def build_service(plugin_module, tmp_path):
    """Factory: build a ZoomService with a FakeHttp responder and FakeServices.

    Returns ``(service, fake_http, fake_services, sleeps)`` where ``sleeps`` records
    the delays the client asked for instead of really sleeping.
    """
    service_mod = load_submodule("service")
    created: list[FakeServices] = []

    def _build(
        routes=(),
        *,
        secrets=None,
        settings=None,
        policy: FakePolicy | None = None,
        http: FakeHttp | None = None,
        clock: Any = CLOCK,
    ):
        fake_http = http if http is not None else FakeHttp(routes)
        fake_services = FakeServices(
            profile_home=tmp_path,
            secrets=CREDS if secrets is None else secrets,
            settings=settings or {},
            http=fake_http,
            policy=policy,
        )
        created.append(fake_services)
        services = fake_services.to_services()
        sleeps: list[float] = []
        clock_fn = clock if callable(clock) else (lambda: clock)
        service = service_mod.ZoomService(services, clock=clock_fn, sleep=sleeps.append)
        return service, fake_http, fake_services, sleeps

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:
            pass
