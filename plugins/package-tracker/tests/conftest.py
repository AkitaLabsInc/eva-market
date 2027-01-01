"""Shared fixtures and helpers for the package-tracker tests (offline; stubbed HTTP).

Every request the plugin would make goes to ``FakeHttp`` passed as ``services.http``.
Fixtures under ``tests/fixtures`` follow the documented response shapes of Canada Post,
USPS, UPS, FedEx, DHL, Dragonfly's public JSON endpoint and Shipment Tracking API.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACKAGE = "eva_package_tracker_plugin"
PLUGIN_ID = "package-tracker"

# Fixed epoch for injected clocks: 2027-01-01T22:30:00Z.
CLOCK = 1798842600.0
CLOCK_ISO = "2027-01-01T22:30:00Z"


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
    if not config.pluginmanager.has_plugin("package-tracker-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "package-tracker-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


@pytest.fixture(autouse=True)
def _clear_oauth_tokens():
    """OAuth tokens live in module memory; never let one test see another's token."""
    try:
        providers_mod = submodule("providers")
    except Exception:  # pragma: no cover - package load failure is reported by the test
        yield
        return
    providers_mod.clear_token_cache()
    yield
    providers_mod.clear_token_cache()


# ── fixture files ─────────────────────────────────────────────────────────────


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str) -> Any:
    return json.loads(fixture_bytes(name).decode("utf-8"))


# ── fakes ─────────────────────────────────────────────────────────────────────


def json_response(
    payload: Any,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> HttpResponse:
    merged = {"Content-Type": "application/json"}
    if headers:
        merged.update(headers)
    return HttpResponse(
        status=status,
        headers=merged,
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def token_json(access_token: str, expires_in: int | str = 3600) -> dict[str, Any]:
    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": expires_in,
    }


class FakeHttp:
    """``services.http`` stand-in: longest matching route wins, every request recorded."""

    def __init__(self, routes: list[tuple[str, str, Any]] | None = None) -> None:
        self.routes = sorted(routes or [], key=lambda item: -len(item[1]))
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
            "query": parse_qs(parsed.query),
            "headers": dict(headers or {}),
            "json": json,
            "content": content,
            "auth": auth,
            "timeout": timeout,
        }
        self.requests.append(record)
        for want_method, fragment, response in self.routes:
            if method.upper() == want_method.upper() and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    response = response(record)
                return response
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [row["url"] for row in self.requests]

    def calls(self, fragment: str = "") -> list[dict[str, Any]]:
        return [row for row in self.requests if fragment in row["url"]]


def header(record: dict[str, Any], name: str) -> str:
    wanted = name.lower()
    for key, value in (record.get("headers") or {}).items():
        if str(key).lower() == wanted:
            return str(value)
    return ""


class FakeClock:
    """Controllable clock for cache tests."""

    def __init__(self, now: float = CLOCK) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


# ── services / host builders ──────────────────────────────────────────────────


def make_services(
    tmp_path: Path | None = None,
    *,
    routes: list[tuple[str, str, Any]] | None = None,
    secrets: dict[str, str] | None = None,
    settings: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
):
    """Build real Services bound to a FakeHttp stub."""
    fake = FakeHttp(routes)
    services = FakeServices(
        profile_home=tmp_path,
        secrets=secrets or {},
        settings=settings or {},
        state=state or {},
        http=fake,
    ).to_services()
    return services, fake


def make_host(
    plugin_module: Any,
    tmp_path: Path | None = None,
    *,
    routes: list[tuple[str, str, Any]] | None = None,
    secrets: dict[str, str] | None = None,
    settings: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
):
    """TestHost wired to a FakeHttp stub, plus the stub for request assertions."""
    fake = FakeHttp(routes)
    services = FakeServices(
        profile_home=tmp_path,
        secrets=secrets or {},
        settings=settings or {},
        state=state or {},
        http=fake,
    )
    host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
    return host, fake


@pytest.fixture()
def service_factory(tmp_path):
    """Factory: ParcelService + FakeHttp with an injectable clock."""

    def _build(
        routes: list[tuple[str, str, Any]] | None = None,
        *,
        secrets: dict[str, str] | None = None,
        settings: dict[str, Any] | None = None,
        state: dict[str, Any] | None = None,
        clock_now: float = CLOCK,
    ):
        service_mod = submodule("service")
        services, fake = make_services(
            tmp_path, routes=routes, secrets=secrets, settings=settings, state=state
        )
        clock = FakeClock(clock_now)
        return service_mod.ParcelService(services, clock=clock), fake, clock, services

    return _build


ALL_CARRIER_SECRETS = {
    "CANADAPOST_CLIENT_ID": "cp-client-id",
    "CANADAPOST_CLIENT_SECRET": "cp-client-secret",
    "USPS_CLIENT_ID": "usps-client-id",
    "USPS_CLIENT_SECRET": "usps-client-secret",
    "UPS_CLIENT_ID": "ups-client-id",
    "UPS_CLIENT_SECRET": "ups-client-secret",
    "FEDEX_CLIENT_ID": "fedex-client-id",
    "FEDEX_CLIENT_SECRET": "fedex-client-secret",
    "DHL_API_KEY": "dhl-api-key",
    "TRACKING_API_KEY": "sta_test_key",
}

DIRECT_SECRETS = {
    key: value for key, value in ALL_CARRIER_SECRETS.items() if key != "TRACKING_API_KEY"
}
