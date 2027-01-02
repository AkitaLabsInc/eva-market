"""Make the hyphenated plugin directory importable for the test suite.

pytest insists on treating a directory containing ``__init__.py`` as a
package even when its name (``offline-mail``) cannot be imported, which
breaks the plugin's relative imports at collection time.  Claiming the root
as a plain directory avoids that; loading the plugin then happens by file
path under a synthetic package name.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "offline-mail"
_PACKAGE_NAME = "offline_mail_under_test"

# A plugin checkout must never shadow top-level names while running here.
sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != PLUGIN_ROOT]


class _TreatRootAsPlainDirectory:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == PLUGIN_ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("offline-mail-plain-root"):
        config.pluginmanager.register(
            _TreatRootAsPlainDirectory(), "offline-mail-plain-root"
        )


def import_plugin():
    if _PACKAGE_NAME in sys.modules:
        return sys.modules[_PACKAGE_NAME]
    spec = importlib.util.spec_from_file_location(
        _PACKAGE_NAME,
        PLUGIN_ROOT / "__init__.py",
        submodule_search_locations=[str(PLUGIN_ROOT)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE_NAME] = module
    spec.loader.exec_module(module)
    return module


def import_submodule(short_name: str):
    return importlib.import_module(f"{_PACKAGE_NAME}.{short_name}")


@pytest.fixture(scope="session")
def plugin_package():
    return import_plugin()


@pytest.fixture(scope="session")
def store_module(plugin_package):
    return import_submodule("archive_store")


@pytest.fixture(scope="session")
def operations_module(plugin_package):
    return import_submodule("operations")
