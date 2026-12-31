"""Test bootstrap: load the plugin directory as a package and provide offline SDK fakes.

The Eva plugin loader imports a directory plugin as a package so the relative imports in
``__init__.py`` resolve; tests mirror that under a stable alias and drive the declared CLI commands
through ``hermes_sdk.testing.TestHost`` with disposable profile directories and an in-memory cron
service. Nothing here touches the network or a real Eva home.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, Sequence

import pytest

PACKAGE = "agent_importers_plugin"
_ROOT = Path(__file__).resolve().parents[1]

# ``python -m pytest`` from the plugin root puts that root on sys.path, where this plugin's modules
# could shadow other imports. Keep it off.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != _ROOT]


def _load_plugin_package():
    if PACKAGE in sys.modules:
        return sys.modules[PACKAGE]
    spec = importlib.util.spec_from_file_location(
        PACKAGE, _ROOT / "__init__.py", submodule_search_locations=[str(_ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
    return module


plugin_module = _load_plugin_package()

# The host imports a plugin package's submodules by path through the package name.
for _name in ("cli", "importer", "antigravity", "openbot", "openclaw", "grok_bot", "grok_bot_status",
              "grok_bot_cache", "routine_rehearsal", "eva_cron", "sync", "output"):
    __import__(f"{PACKAGE}.{_name}")


class _RepoRootIsNotATestPackage:
    """The plugin root is a package (it has an ``__init__.py`` with relative imports), so pytest
    would try to collect it as a test ``Package`` when pointed at the repo root. Collect it as a
    plain directory instead."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == _ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("agent-importers-repo-root"):
        config.pluginmanager.register(_RepoRootIsNotATestPackage(), "agent-importers-repo-root")


# ── fake cron service ────────────────────────────────────────────────────────────

_CRON_CHARS = set("0123456789*/,-")
_CRON_NAMES = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
               "sun", "mon", "tue", "wed", "thu", "fri", "sat"}


def _valid_schedule(expression: str) -> bool:
    text = str(expression).strip()
    if not text:
        return False
    if text.startswith("every "):
        amount = text[6:].strip()
        return bool(amount[:-1].isdigit()) and amount[-1:] in ("m", "h", "d")
    fields = text.split()
    if len(fields) != 5:
        return False
    for field in fields:
        lowered = "".join(ch for ch in field.lower() if not ch.isdigit())
        if not set(field) <= _CRON_CHARS and lowered not in _CRON_NAMES:
            return False
    return True


class FakeCron:
    """In-memory ``CronService``: records every job this plugin creates."""

    def __init__(self, timezone: str | None = None) -> None:
        self.jobs: dict[str, Any] = {}
        self.creates: list[dict[str, Any]] = []
        self._next_id = 0
        self.timezone = timezone

    # ── protocol ──
    def list(self):
        return tuple(self.jobs.values())

    def get(self, job_id: str):
        return self.jobs.get(job_id)

    def create(self, schedule: str, prompt: str, *, name: str | None = None, deliver: str | None = None,
               skills: Sequence[str] = (), repeat: int | None = None, paused: bool = False,
               paused_reason: str | None = None, timezone: str | None = None,
               enabled_toolsets: Sequence[str] | None = None):
        from hermes_sdk import CronJob

        if not _valid_schedule(schedule):
            raise ValueError(f"invalid schedule: {schedule!r}")
        self._next_id += 1
        job_id = f"job-{self._next_id}"
        job = CronJob(
            id=job_id, name=name or prompt[:40], prompt=prompt, schedule=schedule,
            skills=tuple(skills), deliver=deliver or "local",
            state="paused" if paused else "scheduled",
            next_run_at=None if paused else self.preview_next_run(schedule, timezone=timezone),
            last_run_at=None, last_status=None, timezone=timezone, output_dir="",
            paused_reason=paused_reason,
        )
        self.jobs[job_id] = job
        self.creates.append({"name": name, "schedule": schedule, "prompt": prompt,
                             "skills": tuple(skills), "deliver": deliver, "paused": paused,
                             "paused_reason": paused_reason, "timezone": timezone})
        return job

    def preview_next_run(self, schedule: str, *, timezone: str | None = None) -> str | None:
        if not _valid_schedule(schedule):
            raise ValueError(f"invalid schedule: {schedule!r}")
        return "2026-01-05T09:00:00+00:00"

    def delivery_platforms(self, job_id: str | None = None):
        return ()


@pytest.fixture
def cron():
    return FakeCron()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A disposable profile home; nothing reads the real home directory."""
    profile_home = tmp_path / "profile-home"
    profile_home.mkdir()
    user_home = tmp_path / "user-home"
    (user_home / "Downloads").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    return profile_home


@pytest.fixture
def fake_services(home, cron, tmp_path):
    from hermes_sdk.testing import FakeRedaction, FakeServices

    return FakeServices(profile_home=home, profile="default", cron=cron,
                        redaction=FakeRedaction(secrets=["sk-live-secret-1234567890"]))


@pytest.fixture
def host(fake_services):
    from hermes_sdk.testing import TestHost

    with TestHost(plugin_module.plugin, services=fake_services, plugin_id="agent-importers") as running:
        yield running


@pytest.fixture
def run(host):
    """Run a declared CLI command and return its ``CliResult``."""

    def _run(command: str, *argv):
        arguments = list(argv[0]) if len(argv) == 1 and isinstance(argv[0], (list, tuple)) else list(argv)
        return host.run_command(command, arguments)

    return _run
