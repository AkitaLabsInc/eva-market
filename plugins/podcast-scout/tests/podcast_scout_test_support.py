"""Test support for the podcast-scout plugin (offline bootstrap helpers).

`conftest.py` is copied verbatim from sentinel-bridge; this module carries the
podcast-scout package mapping used by the tests.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = {
    "podcast-scout": "eva_podcast_scout_plugin",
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
