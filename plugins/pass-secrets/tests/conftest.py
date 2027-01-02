"""Offline test harness for pass-secrets.

The plugin directory carries a hyphen in its name, so it cannot be
imported as a package by name; the loader below registers it under a
synthetic name with submodule search locations, which is also what its
relative imports need. A collection hook keeps pytest from treating the
plugin root itself as a test package when the rootdir lands there.

Instead of a real password store, the ``fake_pass`` fixture installs a
small shell stand-in for the ``pass`` command. It serves plaintext
``.gpg`` fixtures, records how it was called, and can be told (through a
control file, because the plugin deliberately strips the environment it
passes to children) to sleep or fail. Nothing here touches GPG, a real
store, or the network.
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

# The plugin root must never shadow stdlib/core modules on sys.path.
sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != ROOT]

FAKE_PASS_SCRIPT = r"""#!/bin/sh
# Stand-in for the password-store CLI, shaped by the real one's contract:
#   pass show -- <path>        prints the decrypted entry
#   pass insert -m -f <path>   reads the new value from stdin
# Placeholders are filled in by the fixture: where to log calls, where to
# park stdin, and where the control file lives.
log_file="@TRACE@"
captured_stdin="@INPUT@"
control_file="@CTRL@"

delay=""
break_show="no"
break_insert="no"
if [ -f "$control_file" ]; then
  while IFS='=' read -r name value; do
    case "$name" in
      sleep) delay="$value" ;;
      fail_show) break_show="$value" ;;
      fail_insert) break_insert="$value" ;;
    esac
  done < "$control_file"
fi

printf 'argv=%s\n' "$*" >> "$log_file"
printf 'store=%s\n' "${PASSWORD_STORE_DIR:-}" >> "$log_file"

vault_dir="${PASSWORD_STORE_DIR:-$HOME/.password-store}"
verb="$1"
shift

case "$verb" in
  show)
    [ "$1" = "--" ] && shift
    target="$1"
    [ -n "$delay" ] && sleep "$delay"
    if [ "$break_show" = "1" ]; then
      echo "fake show failure" >&2
      exit 1
    fi
    if [ -f "$vault_dir/$target.gpg" ]; then
      cat "$vault_dir/$target.gpg"
      exit 0
    fi
    echo "Error: $target is not in the password store." >&2
    exit 1
    ;;
  insert)
    while [ $# -gt 0 ]; do
      case "$1" in
        -m | -f) shift ;;
        --) shift; break ;;
        *) break ;;
      esac
    done
    target="$1"
    typed=$(cat)
    printf '%s' "$typed" > "$captured_stdin"
    [ -n "$delay" ] && sleep "$delay"
    if [ "$break_insert" = "1" ]; then
      echo "fake insert failure for $target: $typed" >&2
      exit 1
    fi
    mkdir -p "$(dirname "$vault_dir/$target.gpg")"
    printf '%s\n' "$typed" > "$vault_dir/$target.gpg"
    exit 0
    ;;
  *)
    echo "unsupported fake pass command: $verb" >&2
    exit 2
    ;;
esac
"""


class _PluginRootIsPlainDirectory:
    """Stop pytest from collecting the plugin root as a package."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("pass-secrets-root"):
        config.pluginmanager.register(_PluginRootIsPlainDirectory(), "pass-secrets-root")


def load_plugin():
    """Import the plugin package from its directory, once."""
    if PLUGIN_NAME in sys.modules:
        return sys.modules[PLUGIN_NAME]
    spec = importlib.util.spec_from_file_location(
        PLUGIN_NAME, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[PLUGIN_NAME] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture(scope="session")
def vault_module(plugin_module):
    return sys.modules[f"{plugin_module.__name__}.vault"]


@pytest.fixture(scope="session")
def slash_module(plugin_module):
    return sys.modules[f"{plugin_module.__name__}.slash"]


@pytest.fixture(scope="session")
def passcli_module(plugin_module):
    return sys.modules[f"{plugin_module.__name__}.passcli"]


@pytest.fixture(autouse=True)
def _reset_between_tests(plugin_module):
    """No fetched home, no remembered value, and no stray env may leak over."""
    vault = sys.modules[f"{plugin_module.__name__}.vault"]
    vault._profiles_that_fetched.clear()
    vault._fetched_values.clear()
    for var in (
        "HERMES_CRON_SESSION",
        "HERMES_SINGLE_QUERY_SESSION",
        "PASSWORD_STORE_DIR",
    ):
        os.environ.pop(var, None)
    yield
    vault._profiles_that_fetched.clear()
    vault._fetched_values.clear()


@pytest.fixture
def fake_pass(tmp_path, monkeypatch):
    """Put the stand-in ``pass`` first on PATH and give the test a fresh store."""
    install_dir = tmp_path / "bin"
    install_dir.mkdir()
    store = tmp_path / "store"
    store.mkdir()
    call_log = tmp_path / "calls.log"
    seen_stdin = tmp_path / "stdin.txt"
    control = tmp_path / "control.txt"

    executable = install_dir / "pass"
    executable.write_text(
        FAKE_PASS_SCRIPT.replace("@TRACE@", str(call_log))
        .replace("@INPUT@", str(seen_stdin))
        .replace("@CTRL@", str(control)),
        encoding="utf-8",
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(install_dir) + os.pathsep + os.environ.get("PATH", ""))

    def set_control(**flags):
        rows = [
            f"{flag}={'1' if setting is True else setting}" for flag, setting in flags.items()
        ]
        control.write_text("\n".join(rows) + "\n", encoding="utf-8")

    return SimpleNamespace(
        bin_dir=install_dir,
        script=executable,
        store=store,
        trace=call_log,
        stdin_capture=seen_stdin,
        control=control,
        set_control=set_control,
    )


def write_entry(store: Path, name: str, value: str) -> Path:
    """Create one fixture entry; the stand-in ``pass`` serves it verbatim."""
    fixture_path = store / f"{name}.gpg"
    fixture_path.parent.mkdir(parents=True, exist_ok=True)
    fixture_path.write_text(value, encoding="utf-8")
    return fixture_path
