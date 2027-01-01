"""Shared fixtures and helpers for the strategy-lab plugin tests (offline; stubbed HTTP).

The plugin directory is loaded by path under a unique package name, the plugin root is
kept out of pytest package collection, and every network call is served by an in-memory
``FakeHttp`` responder wired into ``FakeServices(http=...)``. Time is frozen at
2027-01-01 02:30 UTC so "incomplete last candle" logic and cache TTLs are deterministic.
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
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_strategy_lab_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PLUGIN_ID = "strategy-lab"
CLOCK = datetime(2027, 1, 1, 2, 30, 0, tzinfo=timezone.utc).timestamp()

KEY_TWELVE = "EVA_FINANCE_TWELVE_DATA_API_KEY"
KEY_FMP = "EVA_FINANCE_FMP_API_KEY"
KEY_ALPHA = "EVA_FINANCE_ALPHA_VANTAGE_API_KEY"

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
    if not config.pluginmanager.has_plugin("strategy-lab-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "strategy-lab-root")


@pytest.fixture(autouse=True)
def _no_ambient_finance_keys(monkeypatch):
    """Keep host-level finance keys from leaking into the offline tests."""
    for name in (KEY_TWELVE, KEY_FMP, KEY_ALPHA):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch):
    """Freeze time.time so services constructed by handlers use the fixture date."""
    monkeypatch.setattr(time, "time", lambda: CLOCK)


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (engine, service, data, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text())


def fixture_path(name: str) -> str:
    return str(FIXTURES / name)


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def text_response(text: str, status: int = 200, content_type: str = "text/plain") -> HttpResponse:
    return HttpResponse(
        status=status, headers={"Content-Type": content_type}, body=text.encode("utf-8")
    )


class _PolicyBase:
    """Minimal policy double compatible with FakeServices' guard binding."""

    def _bind_guard(self, check) -> None:  # noqa: D401 - test double
        self._check = check


class DenyWritePolicy(_PolicyBase):
    def check_read(self, path):
        return None

    def check_write(self, path):
        return f"Write denied: {path}"


class DenyReadPolicy(_PolicyBase):
    def check_read(self, path):
        return f"Read denied: {path}"

    def check_write(self, path):
        return None


class FakeHttp:
    """A ``services.http`` stand-in: first matching (method, url fragment) route wins.

    A route's response may be an ``HttpResponse``, an exception instance (raised), or a
    callable receiving the recorded request dict (method, url, path, query, params, ...).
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
            "query": parsed.query,
            "params": parse_qs(parsed.query),
            "headers": dict(headers or {}),
            "json": json,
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
                    return response(record)
                return response
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [item["url"] for item in self.requests]

    def count(self, fragment: str = "") -> int:
        return sum(1 for item in self.requests if fragment in item["url"])


@pytest.fixture
def make_host(plugin_module):
    """Factory for a TestHost with the strategy-lab plugin and caller-supplied fakes."""
    hosts = []

    def factory(
        *,
        services: FakeServices | None = None,
        secrets: dict[str, str] | None = None,
        settings: dict[str, object] | None = None,
        http: FakeHttp | None = None,
        policy: Any = None,
    ) -> TestHost:
        if services is None:
            merged = {"request_interval_ms": 0}
            merged.update(settings or {})
            services = FakeServices(
                secrets=secrets or {},
                settings=merged,
                http=http or FakeHttp([]),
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
def build_service(plugin_module, tmp_path):
    """Factory: build a StrategyLabService with a FakeHttp responder and FakeServices."""
    service_mod = submodule("service")
    created: list[FakeServices] = []

    def _build(
        routes=(),
        *,
        secrets=None,
        settings=None,
        policy=None,
        http: FakeHttp | None = None,
        data_dir: Path | None = None,
    ):
        fake_http = http if http is not None else FakeHttp(routes)
        merged_settings: dict[str, object] = {"request_interval_ms": 0}
        merged_settings.update(settings or {})
        fake_services = FakeServices(
            profile_home=tmp_path,
            secrets=secrets or {},
            settings=merged_settings,
            http=fake_http,
            policy=policy,
        )
        created.append(fake_services)
        services = fake_services.to_services()
        service = service_mod.StrategyLabService(services, clock=lambda: CLOCK)
        return service, fake_http, fake_services

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:  # noqa: BLE001
            pass


# ── Route builders for the real fixtures ──────────────────────────────────────


def coinbase_route(fixture_name: str = "coinbase_btc_daily.json", *, status: int = 200):
    return ("GET", "/products/BTC-USD/candles", json_response(fixture_json(fixture_name), status))


def kraken_route(fixture_name: str = "kraken_xbtusd_daily.json"):
    return ("GET", "/0/public/OHLC", json_response(fixture_json(fixture_name)))


def coinbase_paged_route(fixture_name: str = "coinbase_btc_daily.json"):
    """Serve a paged Coinbase response from the real 150-bar fixture by start/end.

    The fixture is newest-first (as the API returns it); each request gets the subset
    whose timestamps fall inside [start, end], newest first, like the live endpoint.
    """
    rows = fixture_json(fixture_name)

    def responder(record: dict[str, Any]) -> HttpResponse:
        params = record["params"]
        start = params.get("start", [""])[0]
        end = params.get("end", [""])[0]
        start_ts = _iso_to_ts(start)
        end_ts = _iso_to_ts(end)
        page = [row for row in rows if start_ts <= row[0] <= end_ts]
        page = list(reversed(page))  # API returns newest first
        return json_response(page)

    return ("GET", "/products/BTC-USD/candles", responder)


def _iso_to_ts(text: str) -> int:
    value = text.strip().replace("Z", "+00:00")
    return int(datetime.fromisoformat(value).timestamp())


def equity_route(provider: str, fixture_name: str):
    fragments = {
        "twelvedata": ("/time_series", "synthetic_twelvedata_aapl.json"),
        "fmp": ("/stable/historical-price-eod/full", "synthetic_fmp_aapl.json"),
        "alphavantage": ("/query", "synthetic_alphavantage_aapl.json"),
    }
    fragment, default_fixture = fragments[provider]
    return ("GET", fragment, json_response(fixture_json(fixture_name or default_fixture)))
