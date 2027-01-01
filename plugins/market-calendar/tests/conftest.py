"""Shared fixtures and helpers for the market-calendar plugin tests (offline; stubbed HTTP).

The plugin directory is loaded by path under a unique package name, the plugin root is
kept out of pytest package collection, and every network call is served by an in-memory
``FakeHttp`` responder wired into ``FakeServices(http=...)``. Cron reminders are served
by a small ``FakeCron`` implementing the SDK's ``CronService`` shape.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from hermes_sdk import CronJob, HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_market_calendar_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2027, 1, 1, 15, 0, 0, tzinfo=timezone.utc).timestamp()  # 10:00 America/New_York
FRED_KEY = "EVA_FINANCE_FRED_API_KEY"
PLUGIN_ID = "market-calendar"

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
    if not config.pluginmanager.has_plugin("market-calendar-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "market-calendar-root")


@pytest.fixture(autouse=True)
def _no_ambient_fred_key(monkeypatch):
    """Keep a host-level FRED key from leaking into the offline tests."""
    monkeypatch.delenv(FRED_KEY, raising=False)


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (fomc, fred, nasdaq, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text())


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def text_response(
    text: str, status: int = 200, content_type: str = "text/plain"
) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": content_type},
        body=text.encode("utf-8"),
    )


def _query_value(url: str, key: str) -> str:
    values = parse_qs(urlparse(url).query).get(key) or [""]
    return values[0]


class FakeHttp:
    """A ``services.http`` stand-in: first matching (method, url fragment) route wins.

    A callable response is invoked with the request URL so date-keyed routes can answer
    per date. Unmatched requests raise AssertionError so unexpected traffic fails loud.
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
                    return response(url)
                return response
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [item["url"] for item in self.requests]

    def count(self, fragment: str = "") -> int:
        return sum(1 for item in self.requests if fragment in item["url"])


class FakeCron:
    """Minimal CronService recording creates/removes, optionally failing or empty previews."""

    def __init__(
        self,
        *,
        fail: BaseException | None = None,
        preview: Any = ...,
    ):
        self.fail = fail
        self.preview = preview
        self.jobs: dict[str, CronJob] = {}
        self.created: list[dict[str, Any]] = []
        self.removed: list[str] = []
        self._next = 0

    def create(
        self,
        schedule,
        prompt,
        *,
        name=None,
        deliver=None,
        skills=(),
        repeat=None,
        paused=False,
        paused_reason=None,
        timezone=None,
        enabled_toolsets=None,
    ):
        call = {
            "schedule": schedule,
            "prompt": prompt,
            "name": name,
            "deliver": deliver,
            "skills": tuple(skills),
            "repeat": repeat,
            "timezone": timezone,
        }
        self.created.append(call)
        if self.fail is not None:
            raise self.fail
        self._next += 1
        job_id = f"job{self._next:09d}"
        job = CronJob(
            id=job_id,
            name=name or "",
            prompt=prompt,
            schedule=schedule,
            skills=tuple(skills),
            deliver=deliver or "local",
            state="scheduled",
            next_run_at=schedule,
            last_run_at=None,
            last_status=None,
            timezone=timezone,
        )
        self.jobs[job_id] = job
        return job

    def remove(self, job_id):
        self.removed.append(job_id)
        if job_id not in self.jobs:
            raise LookupError(job_id)
        del self.jobs[job_id]

    def get(self, job_id):
        return self.jobs.get(job_id)

    def list(self):
        return tuple(self.jobs.values())

    def preview_next_run(self, schedule, *, timezone=None):
        if self.preview is ...:
            return schedule
        return self.preview

    def delivery_platforms(self, job_id=None):
        return None

    @property
    def agent_scheduling_allowed(self):
        return True


@pytest.fixture
def make_host(plugin_module, tmp_path):
    """Factory for a TestHost with the market-calendar plugin and caller-supplied fakes."""
    hosts = []

    def factory(*, services: FakeServices | None = None, **kwargs: Any) -> TestHost:
        if services is None:
            kwargs.setdefault("profile_home", tmp_path)
            services = FakeServices(**kwargs)
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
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
    """Factory: build a MarketCalendarService with a FakeHttp responder and FakeServices."""
    service_mod = submodule("calendar_service")
    created: list[FakeServices] = []

    def _build(
        routes=(),
        *,
        secrets=None,
        settings=None,
        clock=CLOCK,
        policy: FakePolicy | None = None,
        http: FakeHttp | None = None,
        cron=None,
    ):
        fake_http = http if http is not None else FakeHttp(routes)
        fake_services = FakeServices(
            profile_home=tmp_path,
            secrets=secrets or {},
            settings=settings or {},
            http=fake_http,
            policy=policy,
            cron=cron,
        )
        created.append(fake_services)
        services = fake_services.to_services()
        clock_fn = clock if callable(clock) else (lambda: clock)
        service = service_mod.MarketCalendarService(services, clock=clock_fn)
        return service, fake_http, fake_services

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:
            pass


# ── Common route builders ───────────────────────────────────────────────────────


def fomc_route(payload: str | None = None):
    return (
        "GET",
        "fomccalendars.htm",
        text_response(
            payload if payload is not None else fixture_text("fomc_calendars.html"),
            200,
            "text/html",
        ),
    )


def fred_route(payload: Any | None = None, status: int = 200):
    return (
        "GET",
        "releases/dates",
        json_response(
            payload if payload is not None else fixture_json("fred_releases_dates_2027.json"),
            status,
        ),
    )


def _empty_earnings(date: str) -> dict[str, Any]:
    return {
        "data": {"asOf": date, "headers": {}, "rows": []},
        "message": None,
        "status": {"rCode": 200, "bCodeMessage": None, "developerMessage": None},
    }


def _empty_dividends(date: str) -> dict[str, Any]:
    return {
        "data": {"calendar": {"asOf": date, "headers": {}, "rows": []}},
        "message": None,
        "status": {"rCode": 200, "bCodeMessage": None, "developerMessage": None},
    }


def earnings_route():
    def respond(url: str):
        date = _query_value(url, "date")
        if date == "2027-01-28":
            return json_response(fixture_json("nasdaq_earnings_2027-01-28.json"))
        if date == "2027-01-04":
            return json_response(fixture_json("nasdaq_earnings_2027-01-04.json"))
        return json_response(_empty_earnings(date))

    return ("GET", "api/calendar/earnings", respond)


def dividends_route():
    def respond(url: str):
        date = _query_value(url, "date")
        if date == "2027-01-14":
            return json_response(fixture_json("nasdaq_dividends_2027-01-14.json"))
        if date == "2027-01-04":
            return json_response(fixture_json("nasdaq_dividends_2027-01-04.json"))
        return json_response(_empty_dividends(date))

    return ("GET", "api/calendar/dividends", respond)


def quote_route(payload: Any | None = None):
    """Route every Nasdaq per-symbol quote-dividend request; only JOUT has a real fixture."""

    def respond(url: str):
        if payload is not None:
            return json_response(payload)
        if "/JOUT/dividends" in url:
            return json_response(fixture_json("nasdaq_quote_dividends_JOUT.json"))
        return json_response(
            {
                "data": {"yield": "N/A"},
                "message": None,
                "status": {"rCode": 200, "bCodeMessage": None, "developerMessage": None},
            }
        )

    return ("GET", "/quote/", respond)


def calendar_routes() -> list[tuple[str, str, Any]]:
    return [fomc_route(), fred_route(), earnings_route(), dividends_route(), quote_route()]
