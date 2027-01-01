"""Shared fixtures for the market-alerts plugin tests (100% offline; stubbed HTTP).

The plugin package is loaded by path under a unique package name, the plugin root is kept
out of pytest package collection, all network calls are served by an in-memory
``FakeHttp`` wired into ``FakeServices(http=...)``, and the service clock is frozen at
CLOCK (2026-12-31 20:46:30 UTC) so the saved fixtures are "fresh".
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_market_alerts_plugin"
PLUGIN_ID = "market-alerts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2026, 12, 31, 20, 46, 30, tzinfo=timezone.utc).timestamp()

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
    if not config.pluginmanager.has_plugin("market-alerts-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "market-alerts-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (providers, engine, service, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str):
    return json.loads(fixture_text(name))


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


class FakeHttp:
    """A ``services.http`` stand-in: first matching (method, url fragment) route wins.

    A route payload may be an ``HttpResponse``, an exception instance (raised), a
    callable (given the URL, or no arguments), a dict/list (JSON) or a string (text).
    Unmatched URLs raise AssertionError so unexpected network traffic fails loudly.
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
        self.requests.append(
            {
                "method": method,
                "url": url,
                "path": parsed.path,
                "query": parsed.query,
                "headers": dict(headers or {}),
                "json": json,
                "content": content,
                "auth": auth,
                "timeout": timeout,
            }
        )
        for want_method, fragment, response in self.routes:
            if method == want_method and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    try:
                        return response(url)
                    except TypeError:
                        return response()
                if isinstance(response, HttpResponse):
                    return response
                if isinstance(response, (dict, list)):
                    return json_response(response)
                if isinstance(response, str):
                    return text_response(response)
                raise AssertionError(f"FakeHttp: unsupported route payload {type(response)!r}")
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [item["url"] for item in self.requests]

    def count(self, fragment: str = "") -> int:
        return sum(1 for item in self.requests if fragment in item["url"])


# ── route builders ─────────────────────────────────────────────────────────────

COINBASE_TICKER = "api.exchange.coinbase.com/products/BTC-USD/ticker"
COINBASE_CANDLES = "api.exchange.coinbase.com/products/BTC-USD/candles"
KRAKEN_TICKER = "api.kraken.com/0/public/Ticker"
KRAKEN_OHLC = "api.kraken.com/0/public/OHLC"
FRANKFURTER = "api.frankfurter.dev/v1/latest"
ECB = "www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
FINNHUB_QUOTE = "finnhub.io/api/v1/quote"
TWELVEDATA_QUOTE = "api.twelvedata.com/quote"
TWELVEDATA_HISTORY = "api.twelvedata.com/time_series"
FMP_QUOTE = "financialmodelingprep.com/stable/quote"
FMP_HISTORY = "financialmodelingprep.com/stable/historical-price-eod/full"
AV_QUOTE = "www.alphavantage.co/query?function=GLOBAL_QUOTE"
AV_HISTORY = "www.alphavantage.co/query?function=TIME_SERIES_DAILY"


def route_json(fragment: str, fixture_name: str) -> tuple[str, str, Any]:
    return ("GET", fragment, json_response(fixture_json(fixture_name)))


def route_text(fragment: str, fixture_name: str, content_type: str = "application/xml") -> tuple[str, str, Any]:
    return ("GET", fragment, text_response(fixture_text(fixture_name), 200, content_type))


def coinbase_ticker_route(
    payload: Any = None,
    *,
    fixture: str = "coinbase_ticker_btc_usd.json",
    fragment: str = COINBASE_TICKER,
) -> tuple[str, str, Any]:
    return ("GET", fragment, json_response(payload if payload is not None else fixture_json(fixture)))


def coinbase_candles_route(
    fixture_name: str, *, fragment: str = COINBASE_CANDLES
) -> tuple[str, str, Any]:
    return route_json(fragment, fixture_name)


def kraken_ticker_route(fixture: str = "kraken_ticker_xbtusd.json") -> tuple[str, str, Any]:
    return route_json(KRAKEN_TICKER, fixture)


def kraken_ohlc_route(fixture: str = "kraken_ohlc_xbtusd.json") -> tuple[str, str, Any]:
    return route_json(KRAKEN_OHLC, fixture)


def default_crypto_routes(*, candles: str | None = None) -> list[tuple[str, str, Any]]:
    routes: list[tuple[str, str, Any]] = [coinbase_ticker_route()]
    if candles:
        routes.append(coinbase_candles_route(candles))
    return routes


# ── service / host factories ───────────────────────────────────────────────────


class Clock:
    def __init__(self, now: float = CLOCK) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now

    def set(self, timestamp: float) -> float:
        self.now = float(timestamp)
        return self.now


@pytest.fixture
def clock(monkeypatch):
    """Freeze the service clock at CLOCK (2026-12-31 20:46:30 UTC); advance via .advance()."""
    service_mod = submodule("service")
    frozen = Clock(CLOCK)
    monkeypatch.setattr(service_mod.time, "time", lambda: frozen.now)
    return frozen


@pytest.fixture
def build_service(plugin_module, tmp_path):
    """Factory: AlertsService with FakeHttp + FakeServices and caches disabled by default."""
    service_mod = submodule("service")
    created: list[FakeServices] = []

    def _build(
        routes=(),
        *,
        secrets=None,
        settings=None,
        clock=CLOCK,
        policy=None,
        http=None,
    ):
        fake_http = http if http is not None else FakeHttp(routes)
        cfg = {"quote_cache_minutes": 0, "history_cache_minutes": 0, "fx_cache_minutes": 0}
        if settings:
            cfg.update(settings)
        fake_services = FakeServices(
            profile_home=tmp_path,
            settings=cfg,
            secrets=secrets or {},
            http=fake_http,
            policy=policy,
        )
        created.append(fake_services)
        clock_fn = clock if callable(clock) else (lambda: clock)
        service = service_mod.AlertsService(fake_services.to_services(), clock=clock_fn)
        return service, fake_http, fake_services

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:
            pass


@pytest.fixture
def make_host(plugin_module, tmp_path, clock):
    """Factory: ``(TestHost, FakeHttp)`` with the plugin and caller-supplied fakes."""
    hosts: list[TestHost] = []

    def factory(*, routes=(), settings=None, secrets=None, policy=None, http=None):
        fake_http = http if http is not None else FakeHttp(routes)
        cfg = {"quote_cache_minutes": 0, "history_cache_minutes": 0, "fx_cache_minutes": 0}
        if settings:
            cfg.update(settings)
        fake_services = FakeServices(
            profile_home=tmp_path,
            settings=cfg,
            secrets=secrets or {},
            http=fake_http,
            policy=policy,
        )
        host = TestHost(plugin_module.plugin, services=fake_services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host, fake_http

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass


class DenyDbPolicy(FakePolicy):
    """FakePolicy that refuses read/write for the plugin database path."""

    def check_read(self, path):
        super().check_read(path)
        return "Read denied: test policy" if str(path).endswith("market-alerts.sqlite3") else None

    def check_write(self, path):
        super().check_write(path)
        return "Write denied: test policy" if str(path).endswith("market-alerts.sqlite3") else None
