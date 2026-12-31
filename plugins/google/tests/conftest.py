"""Pytest bootstrap for the Eva ``google`` model-provider plugin."""

from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]

_PKG_NAME = "eva_google_plugin_testpkg"


def load_plugin_module(submodule: str = ""):
    """Load the plugin package (or one of its submodules) directly from ``PLUGIN_ROOT``."""
    if _PKG_NAME not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            _PKG_NAME,
            PLUGIN_ROOT / "__init__.py",
            submodule_search_locations=[str(PLUGIN_ROOT)],
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[_PKG_NAME] = module
        spec.loader.exec_module(module)
    if not submodule:
        return sys.modules[_PKG_NAME]
    return importlib.import_module(f"{_PKG_NAME}.{submodule}")


def model_profile(tmp_path, secrets: dict | None = None):
    """Build the plugin's Gemini profile through its SDK model-provider factory.

    Uses ``hermes_sdk.testing.FakeServices`` behind ``ModelServices`` so declared
    secrets and the data directory behave like a real profile without touching disk
    outside the test.
    """
    from contextlib import contextmanager

    from hermes_sdk.services import ModelServices
    from hermes_sdk.testing import FakeSecrets, FakeServices, TestHost

    class _Host:
        def login_dir(self):
            return tmp_path / "cli-logins"

        def cli_prefix(self):
            return "eva"

        def owner_setting(self, key):
            return ()

        def process_env(self, keep):
            return {}

    module = load_plugin_module()

    @contextmanager
    def built():
        values = secrets or {}
        fakes = FakeServices(
            profile_home=tmp_path,
            profile="default",
            secrets=FakeSecrets(values, declared={"GOOGLE_API_KEY", "GEMINI_API_KEY", "GEMINI_BASE_URL"}),
        )
        with TestHost(module.plugin, services=fakes, plugin_id="google") as host:
            services = ModelServices(
                lambda: fakes.data_dir, fakes.secrets, "1.1.0", _host=_Host()
            )
            profile = module.plugin.model_factories[0](services)
            yield module, profile, fakes, host

    return built()
