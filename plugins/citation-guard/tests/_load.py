"""Load this plugin directory as a package the way Eva's loader does.

The directory name (``citation-guard``) is not a legal Python identifier, so
the package is imported from its ``__init__.py`` path with the directory
registered as the submodule search location.
"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_PACKAGE = "citation_guard"


def load():
    """Import (once) and return the loaded plugin package module."""
    if _PACKAGE in sys.modules:
        return sys.modules[_PACKAGE]
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = module
    spec.loader.exec_module(module)
    return module
