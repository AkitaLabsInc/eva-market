"""Offline test bootstrap: load the plugin by path and build SDK adapters."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from hermes_sdk.platform import PlatformSettings
from hermes_sdk.testing import FakeServices

PACKAGE = "eva_mqtt_plugin"
ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
DEFAULT_SETTINGS = {"url": "tcp://broker:1883", "username": "eva"}
DEFAULT_SECRETS = {"EVA_MQTT_PASSWORD": "secret"}

if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


def load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    module = sys.modules.get(PACKAGE)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(
        PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
    return module


load_plugin()


class _RootIsNotATestPackage:
    """The plugin root has an ``__init__.py`` with relative imports, so pytest would collect
    it as the tests' package and import it standalone. Collect that directory as a plain
    directory instead (registered globally because the root's collector is created through
    its parent's hook proxy, which never sees a conftest inside the root)."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("mqtt-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "mqtt-root")


@pytest.fixture(scope="session")
def mqtt_plugin():
    return load_plugin()


def new_adapter(
    plugin,
    *,
    settings: dict[str, Any] | None = None,
    secrets: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
    token: str | None = None,
    base: bool = True,
):
    """Build an adapter over disposable FakeServices; dispose via ``adapter._fake_services``."""
    merged = dict(DEFAULT_SETTINGS) if base else {}
    merged.update(settings or {})
    fake = FakeServices(
        settings=merged,
        secrets=dict(DEFAULT_SECRETS if secrets is None else secrets),
    )
    adapter = plugin.MqttAdapter(
        fake.to_services(), PlatformSettings(token=token, extra=extra or {})
    )
    adapter._fake_services = fake
    return adapter


@pytest.fixture()
def make_adapter(mqtt_plugin):
    fakes: list[FakeServices] = []

    def build(**kwargs: Any):
        adapter = new_adapter(mqtt_plugin, **kwargs)
        fakes.append(adapter._fake_services)
        return adapter

    yield build
    for fake in fakes:
        fake.dispose()


def collector():
    """Return ``(messages, async_dispatch)`` recording every Inbound message."""
    messages: list[Any] = []

    async def dispatch(message):
        messages.append(message)

    return messages, dispatch
