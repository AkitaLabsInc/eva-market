"""Bootstrap helpers for this plugin's offline tests.

The uv test env may lack pydantic; append the installed Eva venv site-packages when needed.
hermes_sdk is expected on sys.path (run pytest from the Eva checkout or set PYTHONPATH).
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = {
    "sentinel": "eva_sentinel_plugin",
    "meshtastic": "eva_meshtastic_plugin",
    "reticulum": "eva_reticulum_plugin",
    "camera-gateway": "eva_camera_gateway_plugin",
    "object-recognizer": "eva_object_recognizer_plugin",
    "tracker": "eva_tracker_plugin",
    "plate-reader": "eva_plate_reader_plugin",
    "face-recognizer": "eva_face_recognizer_plugin",
    "mavlink": "eva_mavlink_plugin",
    "sentinel-bridge": "eva_sentinel_bridge_plugin",
    "sports-desk": "eva_sports_desk_plugin",
}


def _add_site() -> None:
    try:
        import pydantic  # noqa: F401
        return
    except ImportError:
        pass
    for site in sorted(Path("/srv/eva-home/installs").glob("*/environments/*/venv/lib/python*/site-packages")):
        if (site / "pydantic").is_dir():
            sys.path.append(str(site))
            return


_add_site()


def load_package():
    name = PACKAGES[ROOT.name]
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def submodule(file_name: str):
    package = load_package()
    return importlib.import_module(f"{package.__name__}.{file_name}")


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("sports-desk-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "sports-desk-root")
