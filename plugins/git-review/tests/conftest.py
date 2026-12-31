"""Shared helpers for the git-review SDK tests: load the plugin by path, fake services."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

import pytest

from hermes_sdk.testing import FakeServices

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "git-review"


def _load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    name = "eva_git_review_plugin"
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


plugin_module = _load_plugin()
api = importlib.import_module(plugin_module.__name__ + ".git_review.api")
gitx = importlib.import_module(plugin_module.__name__ + ".git_review.gitx")
gitwrite = importlib.import_module(plugin_module.__name__ + ".git_review.gitwrite")
runtime = importlib.import_module(plugin_module.__name__ + ".git_review.runtime")
select_store = importlib.import_module(plugin_module.__name__ + ".git_review.select_store")
select_tool = importlib.import_module(plugin_module.__name__ + ".git_review.select_tool")


class HostSettings:
    """Minimal ``HostSettings`` for FakeServices: only ``terminal.cwd`` is read."""

    def __init__(self, cwd: str = "") -> None:
        self.cwd = cwd

    def get(self, key: str, default: object = None) -> object:
        if key == "terminal.cwd":
            return self.cwd or None
        return default


def make_services(home: Path, *, settings: dict | None = None, cwd: str = "",
                  host_settings: HostSettings | None = None) -> FakeServices:
    """A disposable profile with plugin settings and a terminal workspace.

    Pass a shared *host_settings* when the test changes ``terminal.cwd`` later.
    """
    return FakeServices(
        profile_home=home,
        profile="default",
        settings={"repos": "", "roots": "", **(settings or {})},
        host_settings=host_settings if host_settings is not None else HostSettings(cwd),
    )

class _RootIsNotATestPackage:
    """Keep pytest from collecting the plugin root (__init__.py with relative imports) as a Package."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("git-review-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "git-review-root")

