"""Test bootstrap for a hyphenated plugin directory.

The plugin root has an ``__init__.py`` with relative imports, so pytest would try
to collect it as a test ``Package`` when this ``pyproject.toml`` makes the root
the rootdir. Collect it as a plain directory instead; the tests load the package
by path under a valid, stable module name.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


class _RepoRootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == _ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("pdf-shrink-repo-root"):
        config.pluginmanager.register(_RepoRootIsNotATestPackage(), "pdf-shrink-repo-root")
