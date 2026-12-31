"""Test bootstrap: load the plugin package by path and keep the plugin root out of package collection.

The plugin directory is a Python package (``__init__.py`` with relative imports) whose folder name,
``data-lens``, is not an importable module name. When pytest's rootdir is the plugin directory it
collects that folder as a Package and imports ``__init__.py`` standalone, where the relative imports
cannot resolve; collect it as a plain directory instead.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "data-lens"
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]

from helpers import LocalHostSettings  # noqa: E402


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("data-lens-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "data-lens-root")


def load_plugin_module():
    name = "eva_data_lens_plugin"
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


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin_module()


@pytest.fixture(scope="session")
def L(plugin_module):
    name = plugin_module.__name__
    g = lambda sub: importlib.import_module(name + "." + sub)  # noqa: E731
    return SimpleNamespace(
        core=g("data_lens_core"),
        source=g("data_lens_source"),
        scan=g("data_lens_scan"),
        profile=g("data_lens_profile"),
        query=g("data_lens_query"),
        tools=g("data_lens_tools"),
        middleware=g("data_lens_middleware"),
        pkg=plugin_module,
    )


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Unit tests must never read a real Eva profile or the real HERMES_HOME."""
    hh = tmp_path / "hermes_home_unit"
    hh.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("HOME", str(tmp_path / "fakehome"))
    monkeypatch.delenv("TERMINAL_ENV", raising=False)


@pytest.fixture
def env(tmp_path, L):
    """Root dir + settings factory + query/profile helpers + TestHost helper."""
    from hermes_sdk.middleware import Forward, MiddlewareContext, ToolExecution
    from hermes_sdk.testing import FakePolicy, FakeServices, FakeSession, TestHost

    root = tmp_path / "root"
    root.mkdir()
    profile_home = tmp_path / "profile"

    class Env:
        pass

    e = Env()
    e.root = root
    e.L = L
    e.tmp_path = tmp_path
    e.profile_home = profile_home

    def settings(**limits):
        lim, _w = L.core.build_limits(limits) if limits else (L.core.Limits(), ())
        return L.core.Settings(
            roots=(str(root),), host_local=True, limits=lim,
            policy_check=lambda _path: None, profile_home=str(profile_home),
        )

    e.settings = settings
    e.query = lambda path, _s=None, **spec: L.tools.query_file(
        {"path": str(path), **spec}, _s or settings()
    )
    e.profile = lambda path, _s=None: L.tools.profile_file(str(path), _s or settings())

    def err(fn, *a, **k):
        try:
            fn(*a, **k)
        except L.core.LensError as ex:
            return ex
        raise AssertionError("expected LensError")

    e.err = err

    def services(*, roots=None, host_local=True, settings=None, limits=None, policy=None,
                 backend="local", profile_home_override=None):
        st = {
            "roots": [str(root)] if roots is None else [str(r) for r in roots],
            "host_local": host_local,
        }
        if settings:
            st.update(settings)
        if limits:
            st["limits"] = limits
        return FakeServices(
            settings=st,
            policy=policy if policy is not None else FakePolicy(),
            host_settings=LocalHostSettings(backend),
            profile_home=profile_home_override or profile_home,
        )

    e.services = services

    def host(**kw):
        return TestHost(L.pkg.plugin, services=services(**kw), plugin_id=PLUGIN_ID)

    e.host = host

    from contextlib import contextmanager

    @contextmanager
    def open_host(**kw):
        svc = services(**kw)
        with TestHost(L.pkg.plugin, services=svc, plugin_id=PLUGIN_ID) as h:
            yield h, svc

    e.open_host = open_host

    def call_middleware(bound_services, *, args, base, tool_name="read_file"):
        """Invoke the registered SDK tool_execution wrapper with a counting next_call."""
        wrappers = [w for w in L.pkg.plugin.wrappers if w.target.name == "tool_execution"]
        assert len(wrappers) == 1
        forward = base if isinstance(base, Forward) else Forward(base)
        calls = []
        ctx = MiddlewareContext(PLUGIN_ID, FakeSession("s1").to_session_service(), bound_services)
        event = ToolExecution(tool_name=tool_name, args=args, original_args=args)
        out = wrappers[0].callback(ctx, event, lambda: (calls.append(args), forward)[1])
        return out, calls, forward

    e.call_middleware = call_middleware
    return e
