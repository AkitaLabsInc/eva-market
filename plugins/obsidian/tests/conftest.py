"""Test bootstrap: load the plugin directory as a package and provide offline SDK fakes.

The plugin directory name has a hyphen, so tests load ``__init__.py`` by path as the package
``eva_obsidian_plugin`` and drive the SDK declarations through ``hermes_sdk.testing.TestHost``.
Nothing here touches the network or a real Eva home.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PACKAGE = "eva_obsidian_plugin"
ROOT = Path(__file__).resolve().parents[1]


def _load_plugin_package():
    if PACKAGE in sys.modules:
        return sys.modules[PACKAGE]
    spec = importlib.util.spec_from_file_location(
        PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
    return module


plugin_module = _load_plugin_package()


class _RepoRootIsNotATestPackage:
    """The plugin root is a package (it has an ``__init__.py``), so pytest would try to collect
    it as a test ``Package`` when pointed at the repo root. Collect it as a plain directory."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("obsidian-repo-root"):
        config.pluginmanager.register(_RepoRootIsNotATestPackage(), "obsidian-repo-root")


@pytest.fixture(scope="session")
def plugin_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def plugin():
    return plugin_module.plugin


@pytest.fixture
def host(plugin, tmp_path):
    from hermes_sdk.testing import FakeServices, TestHost

    services = FakeServices(profile_home=tmp_path, profile="default")
    with TestHost(plugin, services=services, plugin_id="obsidian") as running:
        yield running
