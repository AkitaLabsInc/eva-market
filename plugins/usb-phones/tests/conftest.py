"""Pytest collection guard for the hyphenated plugin root (see usb_phones_test_support)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Make the uniquely named support module importable without colliding with
# other plugins' conftest modules when several suites share one interpreter.
sys.path.insert(0, str(Path(__file__).resolve().parent))


class _RootIsNotATestPackage:
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            import pytest
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("usb-phones-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "usb-phones-root")
