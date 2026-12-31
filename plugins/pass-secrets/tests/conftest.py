"""Test bootstrap for pass-secrets: load the package by path, keep the root out of collection.

The plugin directory is a Python package (``__init__.py`` with relative imports) whose folder
name, ``pass-secrets``, is not an importable module name. Collect it as a plain directory when
pytest's rootdir lands on it, and load the package through a spec with submodule search
locations (plus ``sys.modules`` registration, which relative imports need).
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_NAME = "eva_pass_secrets_plugin"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]

FAKE_PASS = r"""#!/bin/sh
# Minimal password-store stand-in for offline tests. Never touches a real store.
# The plugin runs pass with a minimal allowlisted env, so test controls live in a
# file next to the store (baked into this script) instead of FAKE_* env vars.
trace="@TRACE@"
stdin_file="@INPUT@"
ctrl="@CTRL@"
sleep_s=""
fail_show=0
fail_insert=0
if [ -f "$ctrl" ]; then
    while IFS='=' read -r key val; do
        case "$key" in
            sleep) sleep_s="$val" ;;
            fail_show) fail_show="$val" ;;
            fail_insert) fail_insert="$val" ;;
        esac
    done < "$ctrl"
fi
if [ -n "$trace" ]; then
    printf 'argv=%s\n' "$*" >> "$trace"
    printf 'store=%s\n' "${PASSWORD_STORE_DIR:-}" >> "$trace"
fi
store="${PASSWORD_STORE_DIR:-$HOME/.password-store}"
cmd="$1"
shift
case "$cmd" in
  show)
    if [ "$1" = "--" ]; then shift; fi
    path="$1"
    if [ -n "$sleep_s" ]; then sleep "$sleep_s"; fi
    if [ "$fail_show" = "1" ]; then
      echo "fake show failure" >&2
      exit 1
    fi
    file="$store/$path.gpg"
    if [ -f "$file" ]; then
      cat "$file"
      exit 0
    fi
    echo "Error: $path is not in the password store." >&2
    exit 1
    ;;
  insert)
    while [ $# -gt 0 ]; do
      case "$1" in
        -m|-f) shift ;;
        --) shift; break ;;
        *) break ;;
      esac
    done
    path="$1"
    content=$(cat)
    if [ -n "$stdin_file" ]; then
      printf '%s' "$content" > "$stdin_file"
    fi
    if [ -n "$sleep_s" ]; then sleep "$sleep_s"; fi
    if [ "$fail_insert" = "1" ]; then
      echo "fake insert failure for $path: $content" >&2
      exit 1
    fi
    mkdir -p "$(dirname "$store/$path.gpg")"
    printf '%s\n' "$content" > "$store/$path.gpg"
    exit 0
    ;;
  *)
    echo "unsupported fake pass command: $cmd" >&2
    exit 2
    ;;
esac
"""


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("pass-secrets-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "pass-secrets-root")


def load_plugin():
    if PLUGIN_NAME in sys.modules:
        return sys.modules[PLUGIN_NAME]
    spec = importlib.util.spec_from_file_location(
        PLUGIN_NAME, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[PLUGIN_NAME] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture(scope="session")
def source_module(plugin_module):
    return sys.modules[plugin_module.__name__ + ".source"]


@pytest.fixture(scope="session")
def chat_module(plugin_module):
    return sys.modules[plugin_module.__name__ + ".chat"]


@pytest.fixture(autouse=True)
def _fresh_module_state(plugin_module):
    """Each test starts with no fetched homes, no recorded values and no leaked env."""
    source = sys.modules[plugin_module.__name__ + ".source"]
    source._ENABLED_HOMES.clear()
    source._REDACT_VALUES.clear()
    for name in ("FAKE_PASS_TRACE", "FAKE_PASS_TRACE_INPUT", "FAKE_PASS_SLEEP",
                 "FAKE_PASS_FAIL_SHOW", "FAKE_PASS_FAIL_INSERT", "HERMES_CRON_SESSION",
                 "HERMES_SINGLE_QUERY_SESSION", "PASSWORD_STORE_DIR"):
        os.environ.pop(name, None)
    yield
    source._ENABLED_HOMES.clear()
    source._REDACT_VALUES.clear()


@pytest.fixture
def fake_pass(tmp_path, monkeypatch):
    """A fake ``pass`` executable on PATH and a throwaway store; returns paths + trace."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    store = tmp_path / "store"
    store.mkdir()
    trace = tmp_path / "trace.log"
    stdin_capture = tmp_path / "stdin.txt"
    control = tmp_path / "control.txt"

    script = bin_dir / "pass"
    script.write_text(
        FAKE_PASS.replace("@TRACE@", str(trace))
        .replace("@INPUT@", str(stdin_capture))
        .replace("@CTRL@", str(control)),
        encoding="utf-8",
    )
    script.chmod(0o755)

    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))

    def set_control(**values: object) -> None:
        lines = []
        for key, value in values.items():
            lines.append(f"{key}=1" if value is True else f"{key}={value}")
        control.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return SimpleNamespace(
        bin_dir=bin_dir, script=script, store=store, trace=trace,
        stdin_capture=stdin_capture, control=control, set_control=set_control,
    )


def write_entry(store: Path, name: str, value: str) -> Path:
    """Create one plaintext ``.gpg`` fixture file (the fake pass cats it verbatim)."""
    path = store / (name + ".gpg")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    return path
