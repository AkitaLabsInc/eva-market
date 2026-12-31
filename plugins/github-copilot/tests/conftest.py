"""Offline fixtures for the github-copilot model-provider plugin (hermes_sdk only: no network, no
subprocess, no core imports).

Model-provider packages are loaded by Eva through their ``plugin.model_provider`` factories, which
receive ``ModelServices``. These fixtures build that SDK object from ``FakeServices``/``FakeSecrets``
(described secrets enforce the names declared in ``plugin.yaml``) and a minimal host stub, then run
the factories exactly as Eva does at activation. Every test starts with cold caches and a ``get_json``
that fails loudly, so a hook that would reach GitHub has to be pointed at an explicit stub.
"""

from __future__ import annotations

import importlib
import importlib.util
import re
import sys
from pathlib import Path

import pytest

from hermes_sdk import ModelServices
from hermes_sdk.testing import FakeSecrets, FakeServices

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "github-copilot"
PACKAGE = "eva_github_copilot_plugin"


def _declared_env_names() -> set[str]:
    """Every env name ``plugin.yaml`` declares (its ``optional_env`` entries)."""
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    return set(re.findall(r"^\s*-\s*name:\s*([A-Z0-9_]+)\s*$", text, flags=re.MULTILINE))


DECLARED_ENV = _declared_env_names()


class LocalHost:
    """The ``ModelHost`` facts a model package reads (login dir, CLI prefix, owner settings, child env)."""

    def __init__(self, profile_home: Path) -> None:
        self._login = profile_home / "cli-logins" / PLUGIN_ID

    def login_dir(self) -> Path:
        return self._login

    def cli_prefix(self) -> str:
        return "eva"

    def owner_setting(self, key: str) -> tuple:
        return ()

    def process_env(self, keep: tuple[str, ...] = ()) -> dict[str, str]:
        return {"PATH": "/usr/bin"}


@pytest.fixture
def pkg():
    """The plugin package, loaded by path under a stable name (a plugin repo root is no package name)."""
    if PACKAGE in sys.modules:
        return sys.modules[PACKAGE]
    spec = importlib.util.spec_from_file_location(
        PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def mods(pkg):
    """The plugin's submodules, keyed by short name: ``mods["credentials"]`` etc."""
    def load(name: str):
        return importlib.import_module(f"{PACKAGE}.{name}")
    return load


@pytest.fixture(autouse=True)
def _isolated(pkg, mods, monkeypatch):
    """Cold process caches and a network guard for every test."""
    credentials = mods("copilot.credentials")
    catalog = mods("copilot.catalog")
    helpers = mods("copilot.helpers")

    def reset() -> None:
        credentials._jwt_cache.clear()
        credentials._exchange_failure_cache.clear()
        credentials._exchange_locks.clear()
        credentials._reset_raw_degradation_warned()
        catalog.clear_catalog_cache()

    reset()
    monkeypatch.setattr(credentials.time, "sleep", lambda _seconds: None)

    def forbidden(url, **kwargs):
        raise AssertionError(f"unexpected GitHub request: {url}")

    monkeypatch.setattr(helpers, "get_json", forbidden)
    yield
    reset()


@pytest.fixture
def http(mods, monkeypatch):
    """Stub ``helpers.get_json``: returns the queued payloads (or raises the queued exception) and
    records every request as ``(url, headers, timeout, max_bytes)``."""
    helpers = mods("copilot.helpers")
    calls: list[dict] = []

    def install(*responses):
        queue = list(responses)

        def fake_get_json(url, *, timeout, headers=None, max_bytes=None):
            calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout, "max_bytes": max_bytes})
            if not queue:
                raise AssertionError(f"unexpected extra GitHub request: {url}")
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item() if callable(item) else item

        monkeypatch.setattr(helpers, "get_json", fake_get_json)
        return calls

    return install


@pytest.fixture
def declared_env() -> set[str]:
    """The env names ``plugin.yaml`` declares (every secret a hook may read)."""
    return set(DECLARED_ENV)


@pytest.fixture
def host_cls():
    """The ``ModelHost`` stub class (constructed with the profile home)."""
    return LocalHost


@pytest.fixture
def make_services(tmp_path):
    """Build ``ModelServices`` over ``FakeServices`` + ``FakeSecrets`` (declared names enforced)."""
    def build(secrets: dict | None = None, *, declared: set[str] | None = None) -> ModelServices:
        reader = FakeSecrets(dict(secrets or {}), declared=DECLARED_ENV if declared is None else declared)
        fakes = FakeServices(profile_home=tmp_path, profile="default", secrets=reader)
        return ModelServices(lambda: fakes.data_dir, fakes.secrets, "1.1.0", LocalHost(tmp_path))

    return build


@pytest.fixture
def make_profiles(pkg, make_services):
    """Run the declared model-provider factories, as Eva does at activation."""
    def build(secrets: dict | None = None, *, declared: set[str] | None = None):
        services = make_services(secrets, declared=declared)
        built = [factory(services) for factory in pkg.plugin.model_factories]
        return built[0], built[1]

    return build


@pytest.fixture
def profiles(make_profiles):
    return make_profiles()


@pytest.fixture
def copilot(profiles):
    return profiles[0]


@pytest.fixture
def acp(profiles):
    return profiles[1]
