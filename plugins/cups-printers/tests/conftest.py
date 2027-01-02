"""Pytest bootstrap for cups-printers tests (hyphenated plugin root guard)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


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


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("cups-printers-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "cups-printers-root")
