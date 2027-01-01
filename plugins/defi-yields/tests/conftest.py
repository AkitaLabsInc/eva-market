"""Test bootstrap: load the plugin package by path, keep the plugin root out of package
collection, and provide an offline ``services.http`` stand-in serving the real
DeFiLlama fixtures (including HEAD and HTTP byte ranges).

The plugin directory is a Python package (``__init__.py`` with relative imports) whose
folder name, ``defi-yields``, is not importable; collect it as a plain directory
instead (registered globally, because the root's collector is created through its
parent's hook proxy, which never sees a conftest inside the root).
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from hermes_sdk import HttpError, HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "defi-yields"
PACKAGE = "eva_defi_yields_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("defi-yields-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "defi-yields-root")


def load_plugin():
    """Import the plugin package from its checkout path."""
    if PACKAGE in sys.modules:
        return sys.modules[PACKAGE]
    spec = importlib.util.spec_from_file_location(
        PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
    return module


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> Any:
    return json.loads(fixture_text(name))


#: Default URL route table: first matching needle wins.
DEFAULT_ROUTES: tuple[tuple[str, str], ...] = (
    ("api.llama.fi/protocol/uniswap-v3", "protocol_history_uniswap_v3.json"),
    ("api.llama.fi/protocols", "protocols_list.json"),
    ("yields.llama.fi/pools", "yields_pools.json"),
    ("stablecoins.llama.fi/stablecoins", "stablecoins.json"),
)


class FakeHttp:
    """A ``services.http`` stand-in: serves fixture bodies, honours HEAD and Range.

    Every request is recorded in ``calls`` as ``{method, url, headers, timeout}``.
    A route payload may be an Exception instance (raised), a callable taking the
    URL, bytes, str, or a JSON-serialisable object.
    """

    def __init__(self, routes: list[tuple[str, Any]] | None = None, *, serve_ranges: bool = True) -> None:
        self.routes: list[tuple[str, Any]] = []
        if routes is None:
            self.routes = [(needle, fixture_bytes(name)) for needle, name in DEFAULT_ROUTES]
        else:
            self.routes = list(routes)
        self.advertise_ranges = serve_ranges
        self.honour_ranges = serve_ranges
        self.calls: list[dict[str, Any]] = []
        self.etag = '"fixture-v1"'
        self.etags: list[str] | None = None

    # ── route helpers ──────────────────────────────────────────────────────────
    def set_route(self, needle: str, payload: Any) -> None:
        self.routes = [(n, p) for n, p in self.routes if n != needle]
        self.routes.insert(0, (needle, payload))

    def fail(self, needle: str, message: str = "The request failed (ConnectError)") -> None:
        self.set_route(needle, HttpError(message, "failed"))

    def _payload(self, url: str) -> bytes:
        for needle, payload in self.routes:
            if needle in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                if isinstance(payload, (dict, list)):
                    return json.dumps(payload).encode("utf-8")
                if isinstance(payload, str):
                    return payload.encode("utf-8")
                return bytes(payload)
        raise AssertionError(f"FakeHttp: no route for {url}")

    def _etag(self) -> str:
        if self.etags:
            index = min(len(self.calls) - 1, len(self.etags) - 1)
            return self.etags[index]
        return self.etag

    # ── HttpService protocol ───────────────────────────────────────────────────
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
        del json, content, auth
        low = {str(k).lower(): str(v) for k, v in dict(headers or {}).items()}
        self.calls.append(
            {"method": method.upper(), "url": url, "headers": low, "timeout": timeout}
        )
        body = self._payload(url)
        etag = self._etag()
        if method.upper() == "HEAD":
            return HttpResponse(
                200,
                {
                    "content-type": "application/json",
                    "content-length": str(len(body)),
                    "accept-ranges": "bytes" if self.advertise_ranges else "none",
                    "etag": etag,
                },
                b"",
            )
        rng = low.get("range", "")
        if rng.startswith("bytes=") and self.honour_ranges:
            first, _, last = rng[6:].partition("-")
            try:
                start = int(first)
                end = int(last) if last else len(body) - 1
            except ValueError:
                raise AssertionError(f"FakeHttp: bad Range header {rng!r}")
            end = min(end, len(body) - 1)
            chunk = body[start : end + 1]
            return HttpResponse(
                206,
                {
                    "content-type": "application/json",
                    "content-length": str(len(chunk)),
                    "content-range": f"bytes {start}-{end}/{len(body)}",
                    "etag": etag,
                },
                chunk,
            )
        if rng:
            # Server does not honour ranges: full 200 response.
            return HttpResponse(
                200,
                {
                    "content-type": "application/json",
                    "content-length": str(len(body)),
                    "etag": etag,
                },
                body,
            )
        return HttpResponse(
            200,
            {
                "content-type": "application/json",
                "content-length": str(len(body)),
                "etag": etag,
            },
            body,
        )

    # ── inspection helpers ─────────────────────────────────────────────────────
    def gets(self, needle: str = "") -> list[dict[str, Any]]:
        return [
            call
            for call in self.calls
            if call["method"] == "GET" and (not needle or needle in call["url"])
        ]

    def heads(self, needle: str = "") -> list[dict[str, Any]]:
        return [
            call
            for call in self.calls
            if call["method"] == "HEAD" and (not needle or needle in call["url"])
        ]


class FakeCron:
    """Minimal CronService recording creates/removes; optionally fails creates."""

    def __init__(self, *, fail: BaseException | None = None, jobs: list | None = None) -> None:
        self.fail = fail
        self.jobs: dict[str, Any] = {}
        self.created: list[dict] = []
        self.removed: list[str] = []
        self._next = 0
        for job in jobs or []:
            self.jobs[job.id] = job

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
        from hermes_sdk import CronJob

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
        return None

    def delivery_platforms(self, job_id=None):
        return None

    @property
    def agent_scheduling_allowed(self):
        return True


def make_host(plugin_module, *, settings: dict | None = None, http: FakeHttp | None = None, cron=None):
    cfg = dict(settings or {})
    services = FakeServices(
        settings=cfg,
        http=http if http is not None else FakeHttp(),
        cron=cron,
        session_id="defi-test",
    )
    return TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture(scope="session")
def defillama_module(plugin_module):
    return importlib.import_module(f"{PACKAGE}.defillama")


@pytest.fixture(scope="session")
def store_module(plugin_module):
    return importlib.import_module(f"{PACKAGE}.store")


@pytest.fixture
def fake_http():
    return FakeHttp()
