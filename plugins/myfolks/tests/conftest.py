"""Shared helpers for the MyFolks SDK tests: load the plugin by path, fake services.

The plugin directory is a Python package (``__init__.py`` with relative imports) whose folder
name, ``myfolks``, is not a safe top-level module name here; load it under a private name and
keep pytest from collecting the root as a package.
"""

from __future__ import annotations

import importlib
import importlib.util
import io
import sys
from pathlib import Path

import pytest

from hermes_sdk import CommandContext, SessionOrigin
from hermes_sdk.commands import CliUI, SlashCommand
from hermes_sdk.testing import FakeServices, FakeSession

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "myfolks"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("myfolks-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "myfolks-root")


def load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    name = "eva_myfolks_plugin"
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


def local_session(session_id="s1"):
    return FakeSession(session_id=session_id, surface="cli", platform="cli", source="cli", key="cli:local")


def messaging_session(platform="telegram", user_id="111", chat_type="dm", chat_id="chat-1"):
    return FakeSession(
        session_id="s1",
        surface=platform,
        platform=platform,
        key=f"{platform}:{chat_id}",
        origin=SessionOrigin(
            platform=platform, chat_id=chat_id, chat_type=chat_type, user_id=str(user_id), user_name="Owner"
        ),
    )


def make_services(tmp_path, *, settings=None, session=None, oauth=None, secrets=None):
    return FakeServices(
        profile_home=Path(tmp_path),
        profile="default",
        settings=settings or {},
        session=session if session is not None else local_session(),
        oauth=oauth,
        secrets=secrets,
    )


class Terminal(io.StringIO):
    def isatty(self):
        return True


def cli_ui(answers=()):
    """A CliUI whose ask() returns queued answers (default empty)."""
    queue = list(answers)

    def ask(prompt, default="", secret=False):
        return queue.pop(0) if queue else ""

    return CliUI(
        lambda *a, **k: None,
        lambda *a, **k: None,
        ask,
        lambda *a, **k: False,
        lambda *a, **k: None,
        interactive=True,
    )


def command_context(services):
    session = services.session
    return CommandContext(
        session.session_id,
        session.key,
        session.surface,
        session.surface,
        _services=services.to_services(),
        _session=session.to_session_service(),
    )


def slash_handler(plugin_module, name="myfolks"):
    return next(
        ext for ext in plugin_module.plugin.extensions if isinstance(ext, SlashCommand) and ext.name == name
    )


def run_slash(plugin_module, services, raw_args, command="myfolks"):
    return slash_handler(plugin_module, command).callback(command_context(services), raw_args)


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture
def mod(plugin_module):
    def get(name):
        return importlib.import_module(f"{plugin_module.__name__}.{name}")

    return get


@pytest.fixture
def services(tmp_path):
    instance = make_services(tmp_path)
    yield instance
    instance.dispose()


@pytest.fixture
def vault(services, mod):
    instance = mod("vault").Vault(
        services.data_dir, keys=mod("device_key").DeviceKeys(services.data_dir, use_keychain=False)
    )
    instance.recovery_code = instance.setup()
    return instance


@pytest.fixture
def make_host(plugin_module, tmp_path):
    from hermes_sdk.testing import TestHost

    created = []

    def build(*, settings=None, session=None, oauth=None, secrets=None, ui=None):
        services = make_services(tmp_path, settings=settings, session=session, oauth=oauth, secrets=secrets)
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID, ui=ui)
        created.append(host)
        return host

    yield build

    for host in reversed(created):
        if not host.disposed:
            host.dispose()
