"""Test bootstrap: load the plugin package by path and keep the plugin root out of package collection.

The plugin directory is a Python package whose folder name (``holographic``) is importable as a
name, but loading it from its checkout path under a stable test package name matches how the
memory-provider loader imports user plugins. The root directory is collected as a plain Dir so
pytest never tries to import ``__init__.py`` as a standalone module (relative imports fail there).
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "hermes_plugin_holographic"


def _add_installed_eva_site():
    """Make ``hermes_sdk`` importable when the uv test env lacks pydantic.

    On this NetBSD host pydantic cannot be built by ``uv run --with pytest`` (pydantic-core has no
    NetBSD wheel); the installed Eva venv ships it. When a test env has no pydantic, append that
    profile venv's site-packages (test bootstrap only; production imports never do this).
    """
    try:
        import pydantic  # noqa: F401
        return
    except ImportError:
        pass
    for site in sorted(Path("/srv/eva-home/installs").glob("*/environments/*/venv/lib/python*/site-packages")):
        if (site / "pydantic").is_dir():
            sys.path.append(str(site))
            return


_add_installed_eva_site()

# ``python -m pytest`` from the plugin dir puts ROOT on sys.path, where its modules could shadow
# core's (``text``, ``store``, ...).
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    config.addinivalue_line("markers", "require_symlinks: skip when symbolic links cannot be created here")
    if not config.pluginmanager.has_plugin("holographic-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "holographic-root")


def pytest_runtest_setup(item):
    if item.get_closest_marker("require_symlinks"):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            target, link = Path(tmp) / "target", Path(tmp) / "link"
            target.write_text("x", encoding="utf-8")
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                pytest.skip("symbolic links are not supported here")


# SQLite synchronous=OFF on test connections: no test checks what survives a power cut, and
# fsync per commit on the test VM dominates runtime. Journal mode, locking and writes stay as-is.
_real_connect = sqlite3.connect


def _connect_without_fsync(*args, **kwargs):
    conn = _real_connect(*args, **kwargs)
    try:
        conn.execute("PRAGMA synchronous=OFF")
    except sqlite3.Error:
        pass
    return conn


sqlite3.connect = _connect_without_fsync


def load_plugin():
    """Import the plugin package from its checkout path (so relative imports work)."""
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


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


# Upstream tests import the package at module import time, so make it importable during collection.
load_plugin()


@pytest.fixture(autouse=True)
def _isolated_hermes_home(tmp_path, monkeypatch):
    """Every test gets its own HERMES_HOME; nothing touches the real home."""
    home = tmp_path / "hermes_test"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home
