"""Shared fixtures for the RSS Reader plugin tests (offline, no network)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path, package: bool = False):
    if name in sys.modules:
        return sys.modules[name]
    kwargs = {"submodule_search_locations": [str(ROOT)]} if package else {}
    spec = importlib.util.spec_from_file_location(name, path, **kwargs)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def plugin_module():
    return _load("eva_rss_reader_plugin", ROOT / "__init__.py", package=True)


@pytest.fixture(scope="session")
def dashboard_api():
    return _load("rss_reader_dashboard_api", ROOT / "dashboard" / "plugin_api.py")


@pytest.fixture(autouse=True)
def _clear_reddit_cache(dashboard_api):
    dashboard_api._REDDIT_CACHE.clear()
    yield
    dashboard_api._REDDIT_CACHE.clear()
