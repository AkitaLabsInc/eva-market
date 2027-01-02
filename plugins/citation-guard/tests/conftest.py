"""Test bootstrap: load the plugin package by path, keep the plugin root out of package
collection, and provide an offline ``services.http`` responder stub.

The plugin directory is a Python package (``__init__.py`` with relative imports) whose folder
name, ``citation-guard``, is not an importable module name. When pytest's rootdir is the plugin
directory it collects that folder as a Package and imports ``__init__.py`` standalone, where the
relative imports cannot resolve; collect it as a plain directory instead (registered globally,
because the root's collector is created through its parent's hook proxy, which never sees a
conftest inside the root).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "citation-guard"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("citation-guard-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "citation-guard-root")


def load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    name = "eva_citation_guard_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def text_response(text: str, status: int = 200, content_type: str = "text/html") -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": content_type},
        body=text.encode("utf-8"),
    )


def atom_response(text: str, status: int = 200) -> HttpResponse:
    return text_response(text, status=status, content_type="application/atom+xml")


class FakeHttp:
    """A ``services.http`` stand-in: first matching route wins, every request is recorded."""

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
                    return response()
                return response
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [r["url"] for r in self.requests]


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture(autouse=True)
def _fast_offline_transport(plugin_module, monkeypatch):
    """No real network, no rate-limit sleeps, and a cold client/cache for every test."""
    src = plugin_module.sources
    monkeypatch.setattr(src.time, "sleep", lambda seconds: None)
    pacers = {
        id(p): p for p in vars(src).values() if isinstance(p, src.Pacer)
    }
    for pool_name in ("_PACERS", "_POLITE_PACERS"):
        for pacer in getattr(src, pool_name, {}).values():
            pacers[id(pacer)] = pacer
    for pacer in pacers.values():
        monkeypatch.setattr(pacer, "min_gap_s", 0.0)
        pacer.next_free_at = 0.0
    src._REFUSED_UNTIL.clear()
    plugin_module._client = None
    plugin_module._client_key = None
    yield
    src._REFUSED_UNTIL.clear()
    plugin_module._client = None
    plugin_module._client_key = None
