"""Test bootstrap for whatsapp-tools: package loader, TestHost factory, fixtures.

The plugin directory is loaded by path under a unique package name (a plugin root
is not an importable package name), the root is kept out of pytest package
collection, and every test runs offline against :class:`FakeServices` /
:class:`TestHost` with real fixture files under ``tests/fixtures``.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_whatsapp_tools_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PLUGIN_ID = "whatsapp-tools"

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
    if not config.pluginmanager.has_plugin("whatsapp-tools-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "whatsapp-tools-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (parser, stats, exporter, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_path(name: str) -> Path:
    return FIXTURES / name


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def make_host(plugin_module, tmp_path):
    """Factory for a TestHost with the whatsapp-tools plugin and caller-supplied fakes."""
    hosts: list[TestHost] = []

    def factory(
        *,
        settings: dict[str, Any] | None = None,
        policy: FakePolicy | None = None,
        profile_home: Path | None = None,
        services: FakeServices | None = None,
    ) -> TestHost:
        if services is None:
            services = FakeServices(
                profile_home=profile_home if profile_home is not None else tmp_path,
                settings=settings or {},
                policy=policy,
            )
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass