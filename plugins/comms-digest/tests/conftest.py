"""Test bootstrap for comms-digest: package loader, TestHost factory and fixture helpers.

The plugin directory is loaded by path under a unique package name; the plugin root is kept
out of pytest package collection (it has ``__init__.py`` with relative imports). Everything
is offline: the plugin has no network access at all, so tests only use local fixture files
and FakeServices/TestHost.
"""

from __future__ import annotations

import importlib
import importlib.util
import json as jsonlib
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_comms_digest_plugin"
PLUGIN_ID = "comms-digest"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
INBOX_FIXTURES = FIXTURES / "inbox"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could
# shadow core's; keep the plugin root out.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    """Keep pytest from collecting the plugin root (__init__.py) as a Package."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("comms-digest-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "comms-digest-root")


def load_plugin():
    """Import the plugin package from its checkout path."""
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE]


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (parsers, digest, render, store)."""
    load_plugin()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_path(name: str) -> Path:
    return FIXTURES / name


def fixture_text(name: str) -> str:
    return fixture_path(name).read_text(encoding="utf-8")


def fixture_json(name: str):
    return jsonlib.loads(fixture_text(name))


def inbox_file(name: str) -> Path:
    return INBOX_FIXTURES / name


def copy_inbox(dest: Path) -> Path:
    """Copy the sample inbox fixtures into *dest* and return it."""
    dest.mkdir(parents=True, exist_ok=True)
    for item in sorted(INBOX_FIXTURES.iterdir()):
        if item.is_file():
            shutil.copy(item, dest / item.name)
    return dest


@pytest.fixture
def make_host(plugin_module, tmp_path):
    """Factory for a TestHost with the comms-digest plugin and caller-supplied fakes."""
    hosts: list[TestHost] = []

    def factory(
        *,
        settings: dict[str, Any] | None = None,
        policy: FakePolicy | None = None,
        fake: FakeServices | None = None,
    ) -> TestHost:
        services = fake or FakeServices(
            profile_home=tmp_path,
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