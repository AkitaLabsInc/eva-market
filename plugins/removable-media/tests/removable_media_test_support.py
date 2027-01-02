"""Bootstrap helpers for this plugin's offline tests (unique module name on purpose)."""
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_NAME = "eva_removable_media_plugin"


def _add_site() -> None:
    try:
        import pydantic  # noqa: F401
        return
    except ImportError:
        pass
    for site in sorted(Path("/srv/eva-home/installs").glob(
            "*/environments/*/venv/lib/python*/site-packages")):
        if (site / "pydantic").is_dir():
            sys.path.append(str(site))
            return


_add_site()


def load_package():
    if PKG_NAME not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PKG_NAME, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[PKG_NAME] = module
        spec.loader.exec_module(module)
    return sys.modules[PKG_NAME]


def submodule(file_name: str):
    load_package()
    return importlib.import_module(f"{PKG_NAME}.{file_name}")
