"""Test bootstrap: load the plugin directory as an importable package.

The plugin directory name has a hyphen, so tests load ``__init__.py`` by path as the package
``eva_google_meet_plugin`` (relative imports need it in ``sys.modules`` before exec).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_google_meet_plugin"


def load_plugin():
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


@pytest.fixture(scope="session")
def plugin_module():
    module = load_plugin()
    # Submodules the plugin imports lazily, loaded once so tests can reach them as attributes.
    import importlib

    for sub in (".realtime.openai_client", ".audio_bridge", ".node.protocol", ".node.registry",
                ".node.client", ".node.server", ".node.cli", ".meet_bot"):
        importlib.import_module(PACKAGE + sub)
    return module


class _RepoRootIsNotATestPackage:
    """The plugin root has an ``__init__.py``, so pytest would otherwise collect it as a test
    ``Package`` and import it standalone during setup. Collect the root as a plain directory.

    Registered as a global plugin (not a conftest hook) because the root directory's collector is
    created through its parent's hook proxy, which never sees a conftest inside the root."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("google-meet-repo-root"):
        config.pluginmanager.register(_RepoRootIsNotATestPackage(), "google-meet-repo-root")

