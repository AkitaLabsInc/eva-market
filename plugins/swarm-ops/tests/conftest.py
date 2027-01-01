"""Test bootstrap for swarm-ops: package loader, schema template, TestHost factory, fakes.

All tests are offline: time is passed explicitly (``now=``) everywhere, model calls go to a
scripted ``FakeLlm``, cron goes to an in-memory ``FakeCron`` and writes stay in temp dirs.
"""

from __future__ import annotations

import dataclasses
import importlib
import importlib.util
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

import pytest

from hermes_sdk import Completion, CronJob
from hermes_sdk.testing import FakeLlm, FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
PLUGIN_ID = "swarm-ops"

sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]

# Fixed clock values (UTC).
NOW = "2027-01-04T09:00:00Z"
T0 = "2027-01-04T09:00:00Z"
T1 = "2027-01-04T09:01:00Z"
T2 = "2027-01-04T09:02:00Z"
T3 = "2027-01-04T09:03:00Z"
T4 = "2027-01-04T09:04:00Z"
T5 = "2027-01-04T09:05:00Z"


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("swarm-ops-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "swarm-ops-root")


def load_plugin():
    name = "eva_swarm_ops_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def submodule(name: str):
    load_plugin()
    return importlib.import_module(f"eva_swarm_ops_plugin.{name}")


# ── fakes ────────────────────────────────────────────────────────────────────


class FakeCron:
    """In-memory ``CronService``: records every job create/update/remove; optional failure."""

    def __init__(self, *, fail: BaseException | None = None) -> None:
        self.fail = fail
        self.jobs: dict[str, CronJob] = {}
        self.created: list[dict[str, Any]] = []
        self.ensured: list[dict[str, Any]] = []
        self.updated: list[dict[str, Any]] = []
        self.removed: list[str] = []
        self._next = 0

    def _make(self, schedule: str, prompt: str, *, name: str | None, deliver: str | None,
              skills: Sequence[str] = (), paused: bool = False, timezone: str | None = None) -> CronJob:
        self._next += 1
        job_id = f"job{self._next:04d}"
        job = CronJob(
            id=job_id, name=name or "", prompt=prompt, schedule=schedule, skills=tuple(skills),
            deliver=deliver or "local", state="paused" if paused else "scheduled",
            next_run_at=None if paused else "2027-01-04T10:00:00Z", last_run_at=None,
            last_status=None, timezone=timezone,
        )
        self.jobs[job_id] = job
        return job

    def _guard(self) -> None:
        if self.fail is not None:
            raise self.fail

    def list(self) -> tuple[CronJob, ...]:
        self._guard()
        return tuple(self.jobs.values())

    def get(self, job_id: str) -> CronJob | None:
        self._guard()
        return self.jobs.get(str(job_id))

    def create(self, schedule: str, prompt: str, *, name: str | None = None, deliver: str | None = None,
               skills: Sequence[str] = (), repeat: int | None = None, paused: bool = False,
               paused_reason: str | None = None, timezone: str | None = None,
               enabled_toolsets: Sequence[str] | None = None) -> CronJob:
        self._guard()
        self.created.append({"schedule": schedule, "prompt": prompt, "name": name, "deliver": deliver})
        return self._make(schedule, prompt, name=name, deliver=deliver, skills=skills, paused=paused,
                          timezone=timezone)

    def ensure_named(self, name: str, schedule: str, prompt: str, *, deliver: str | None = None,
                     skills: Sequence[str] = (), repeat: int | None = None,
                     enabled_toolsets: Sequence[str] | None = None) -> CronJob:
        self._guard()
        self.ensured.append({"name": name, "schedule": schedule, "prompt": prompt, "deliver": deliver})
        for job in self.jobs.values():
            if job.name == name:
                return job
        return self._make(schedule, prompt, name=name, deliver=deliver, skills=skills)

    def update(self, job_id: str, *, name: str | None = None, schedule: str | None = None,
               prompt: str | None = None, deliver: str | None = None,
               skills: Sequence[str] | None = None, repeat: int | None = None) -> CronJob:
        self._guard()
        job = self.jobs.get(str(job_id))
        if job is None:
            raise LookupError(job_id)
        self.updated.append({"job_id": job_id, "name": name, "schedule": schedule, "prompt": prompt})
        replaced = dataclasses.replace(
            job, name=name if name is not None else job.name,
            schedule=schedule if schedule is not None else job.schedule,
            prompt=prompt if prompt is not None else job.prompt,
            next_run_at=(schedule if schedule is not None else job.next_run_at),
        )
        self.jobs[str(job_id)] = replaced
        return replaced

    def pause(self, job_id: str, *, reason: str | None = None) -> CronJob:
        self._guard()
        job = self.jobs[str(job_id)]
        self.jobs[str(job_id)] = dataclasses.replace(job, state="paused", paused_reason=reason)
        return self.jobs[str(job_id)]

    def resume(self, job_id: str) -> CronJob:
        self._guard()
        job = self.jobs[str(job_id)]
        self.jobs[str(job_id)] = dataclasses.replace(job, state="scheduled")
        return self.jobs[str(job_id)]

    def remove(self, job_id: str) -> None:
        self._guard()
        self.removed.append(str(job_id))
        if str(job_id) not in self.jobs:
            raise LookupError(job_id)
        del self.jobs[str(job_id)]

    def preview_next_run(self, schedule: str, *, timezone: str | None = None) -> str | None:
        self._guard()
        if not str(schedule).startswith("every ") and len(str(schedule).split()) != 5:
            raise ValueError(f"invalid schedule: {schedule!r}")
        return "2027-01-04T10:00:00Z"

    def delivery_platforms(self, job_id: str | None = None) -> tuple[str, ...]:
        return ()

    @property
    def agent_scheduling_allowed(self) -> bool:
        return True


def scripted_llm(*replies: Any) -> FakeLlm:
    """A ``FakeLlm`` whose ``structured()`` answers from a queue.

    Each reply is a dict (wrapped as ``Completion(data=...)``), a ``Completion``, or a
    callable receiving the call kwargs and returning either. An empty queue fails loudly.
    """

    queue = list(replies)

    def responder(**kwargs: Any) -> Completion:
        if not queue:
            raise AssertionError(f"unexpected LLM call: {kwargs.get('purpose')}")
        reply = queue.pop(0)
        if callable(reply):
            reply = reply(**kwargs)
        if isinstance(reply, Completion):
            return reply
        return Completion(text=json.dumps(reply), model="fake-model", data=reply, provider="fake-provider")

    fake = FakeLlm(structured=responder)
    fake.remaining = queue  # type: ignore[attr-defined]
    return fake


def make_host(plugin_module, *, llm: Any = None, cron: Any = None, policy: Any = None,
              settings: dict[str, Any] | None = None, data_dir: Path | None = None,
              schema_template: Path | None = None) -> TestHost:
    services = FakeServices(profile_home=None, llm=llm, cron=cron, policy=policy, settings=settings or {})
    target = Path(services.data_dir)
    target.mkdir(parents=True, exist_ok=True)
    if schema_template is not None and data_dir is None:
        shutil.copyfile(schema_template, target / schema_template.name)
    return TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)


# ── helpers ──────────────────────────────────────────────────────────────────


def create_swarm(host: TestHost, blueprint: Any = "research-sprint", *, now: str = T0, **extra: Any) -> str:
    arguments: dict[str, Any] = {"blueprint": blueprint, "now": now}
    arguments.update(extra)
    result = host.call_tool("swarm_create", arguments)
    assert isinstance(result, dict) and result.get("swarm_id"), result
    return result["swarm_id"]


def work(host: TestHost, task_id: str, agent: str, summary: str, *, at: str = T2,
         artifacts: Sequence[str] = (), evidence: Sequence[str] = (), now: str | None = None) -> dict[str, Any]:
    """Claim a task and submit it in one step (claim at ``at``, submit at ``now``)."""
    claimed = host.call_tool("swarm_claim", {"task_id": task_id, "agent": agent, "now": at})
    assert isinstance(claimed, dict) and claimed.get("status") == "claimed", claimed
    return host.call_tool("swarm_submit", {
        "task_id": task_id, "agent": agent, "summary": summary,
        "artifacts": list(artifacts), "evidence": list(evidence), "now": now or at,
    })


# ── fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture()
def plugin_module():
    return load_plugin()


@pytest.fixture(scope="session")
def schema_template(tmp_path_factory):
    """One migrated database per run; each test host starts from a copy."""
    db = submodule("db")
    target = tmp_path_factory.mktemp("swarm-ops-schema")
    connection = db.connect(target)
    connection.close()
    return target / db.DB_FILENAME


@pytest.fixture()
def make_host_fixture(plugin_module, schema_template):
    def factory(**kwargs: Any) -> TestHost:
        return make_host(plugin_module, schema_template=schema_template, **kwargs)

    return factory


@pytest.fixture()
def host(make_host_fixture):
    instance = make_host_fixture()
    instance.__enter__()
    yield instance


@pytest.fixture()
def swarm(host) -> str:
    """A research-sprint swarm created at T0."""
    return create_swarm(host, "research-sprint")


@pytest.fixture()
def support_swarm(host) -> str:
    """A custom fixture-path swarm (3 tasks, max_attempts 2) created at T0."""
    return create_swarm(host, str(FIXTURES / "custom-swarm.yaml"))


@pytest.fixture()
def fake_cron():
    return FakeCron()


@pytest.fixture()
def fake_policy():
    return FakePolicy()


@pytest.fixture()
def fixture_path():
    def resolve(name: str) -> str:
        return str(FIXTURES / name)

    return resolve
