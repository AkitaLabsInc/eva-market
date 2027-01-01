"""Offline fixtures and helpers for the Printers plugin tests.

No network is used: HTTP is a hand-rolled ``FakeHttp`` that serves the JSON fixtures in
``tests/fixtures`` and raises on any unexpected request.  ``pytest.ini`` uses importlib
mode, so helpers are exposed as fixtures rather than imported from this module.
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import json as _json
import sys
from pathlib import Path
from typing import Any

import pytest
from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACKAGE = "eva_printers_plugin"

OCTO_KEY = "octo-key-for-tests"
MOON_KEY = "moon-key-for-tests"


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
    """Keep pytest from collecting the plugin root (which has __init__.py) as a package."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("printers-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "printers-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


@pytest.fixture(scope="session")
def sub():
    """Import a submodule of the loaded plugin package: ``sub('printers_service')``."""

    def _sub(name: str):
        _load_package()
        return importlib.import_module(f"{PACKAGE}.{name}")

    return _sub


@pytest.fixture(scope="session")
def fixtures():
    """Load a JSON fixture by file name from tests/fixtures."""

    def _fixture(name: str) -> Any:
        return _json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    return _fixture


class FakeHttp:
    """In-memory ``HttpService.request`` serving canned responses.

    ``routes`` entries are ``(method, url_substring, status, payload)``.  ``payload`` may
    be a dict/list (JSON encoded), bytes, None (empty body), or an exception instance to
    raise.  When several routes match, the longest URL substring wins.  Any unmatched
    request fails the test loudly.
    """

    def __init__(self, routes=()):
        self.routes = list(routes)
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers=None,
        json=None,
        content=None,
        auth=None,
        timeout=30.0,
    ) -> HttpResponse:
        record = {
            "method": method.upper(),
            "url": url,
            "headers": dict(headers or {}),
            "json": copy.deepcopy(json),
            "content": content,
            "auth": auth,
            "timeout": timeout,
        }
        self.calls.append(record)
        matches = [
            (len(needle), status, payload)
            for route_method, needle, status, payload in self.routes
            if route_method.upper() == record["method"] and needle in url
        ]
        if not matches:
            raise AssertionError(f"unexpected HTTP request: {method} {url}")
        _length, status, payload = max(matches, key=lambda item: item[0])
        if isinstance(payload, BaseException):
            raise payload
        if isinstance(payload, bytes):
            body = payload
        elif payload is None:
            body = b""
        else:
            body = _json.dumps(payload).encode("utf-8")
        return HttpResponse(status=int(status), headers={}, body=body)


@pytest.fixture
def make_http():
    def _make(routes=()) -> FakeHttp:
        return FakeHttp(routes)

    return _make


@pytest.fixture
def octoprint_printer():
    return {
        "name": "mk3",
        "kind": "octoprint",
        "url": "http://octopi.local",
        "api_key": OCTO_KEY,
        "verify_tls": True,
    }


@pytest.fixture
def moonraker_printer():
    return {
        "name": "voron",
        "kind": "moonraker",
        "url": "http://voron.local:7125",
        "api_key": MOON_KEY,
        "verify_tls": True,
    }


@pytest.fixture
def make_fakes(tmp_path):
    """Factory for ``FakeServices`` with optional printers.json already written.

    ``FakeServices.data_dir`` is its own temp directory; writing there (not tmp_path)
    matches what production code reads.
    """
    created: list[FakeServices] = []

    def _make(*, http=None, printers=None, settings=None, policy=None) -> FakeServices:
        fakes = FakeServices(
            profile_home=tmp_path, settings=settings or {}, http=http, policy=policy
        )
        created.append(fakes)
        if printers is not None:
            data = Path(fakes.data_dir)
            data.mkdir(parents=True, exist_ok=True)
            (data / "printers.json").write_text(_json.dumps(printers), encoding="utf-8")
        return fakes

    yield _make
    for fakes in created:
        fakes.dispose()
