"""Offline test bootstrap: load the plugin by path, build SDK adapters and fake servers."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from hermes_sdk.platform import PlatformSettings
from hermes_sdk.testing import FakeServices

PACKAGE = "eva_irc_plugin"
ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent

DEFAULT_SETTINGS: dict[str, Any] = {
    "server": "127.0.0.1",
    "nick": "eva",
    "channels": ["#test"],
    "connect_timeout": 3.0,
    "ping_interval": 0.0,
}
DEFAULT_SECRETS: dict[str, str] = {"EVA_IRC_ALLOWED_USERS": "alice,bob"}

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
    if not config.pluginmanager.has_plugin("irc-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "irc-root")


@pytest.fixture(scope="session")
def irc_plugin():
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
    secret_values = dict(DEFAULT_SECRETS)
    if secrets is not None:
        secret_values.update(secrets)
    fake = FakeServices(settings=merged, secrets=secret_values)
    adapter = plugin.IrcAdapter(
        fake.to_services(), PlatformSettings(token=token, extra=extra or {})
    )
    adapter._fake_services = fake
    return adapter


@pytest.fixture()
def make_adapter(irc_plugin):
    fakes: list[FakeServices] = []

    def build(**kwargs: Any):
        adapter = new_adapter(irc_plugin, **kwargs)
        fakes.append(adapter._fake_services)
        return adapter

    yield build
    for fake in fakes:
        fake.dispose()


def collector():
    """Return ``(messages, dispatch)`` recording every Inbound message."""
    messages: list[Any] = []

    async def dispatch(message):
        messages.append(message)

    return messages, dispatch


def reporter():
    """Return ``(failures, statuses, callbacks)`` recording gateway reports."""
    failures: list[tuple[str, bool]] = []
    statuses: list[tuple[str, str | None]] = []

    async def report_failure(reason: str, *, retryable: bool = True) -> None:
        failures.append((reason, retryable))

    async def report_status(status: str, reason: str | None = None) -> None:
        statuses.append((status, reason))

    return failures, statuses, {"report_failure": report_failure, "report_status": report_status}


@pytest.fixture()
def ircd():
    """Factory for FakeIrcd servers; every server is stopped when the test ends."""
    from fake_ircd import FakeIrcd

    servers: list[FakeIrcd] = []

    def make(**kwargs: Any) -> FakeIrcd:
        server = FakeIrcd(**kwargs)
        servers.append(server)
        return server

    yield make
    for server in servers:
        server.stop()
