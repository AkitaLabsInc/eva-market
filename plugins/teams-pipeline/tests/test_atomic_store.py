"""Tests for cross-instance transactional job updates in TeamsPipelineStore."""

from __future__ import annotations

import importlib.util
import sys
import threading
import types
from pathlib import Path


def _load_store():
    """Load store.py on its own: it must not import Eva core modules (SDK-only rule)."""
    path = Path(__file__).resolve().parents[1] / "store.py"
    spec = importlib.util.spec_from_file_location("teams_pipeline_store_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["teams_pipeline_store_test"] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_independent_store_instances_preserve_concurrent_job_updates(tmp_path):
    Store = _load_store().TeamsPipelineStore
    store_path = tmp_path / "teams_pipeline_store.json"

    gateway_store = Store(store_path)
    cli_store = Store(store_path)

    gateway_store.upsert_job("job-gateway", {"status": "running"})
    # Previously cli_store had a stale in-memory copy and would clobber job-gateway
    cli_store.upsert_job("job-cli", {"status": "queued"})

    jobs = gateway_store.list_jobs()
    assert set(jobs.keys()) == {"job-gateway", "job-cli"}
    assert jobs["job-gateway"]["status"] == "running"
    assert jobs["job-cli"]["status"] == "queued"

    # Concurrent threads writing through separate store instances must not lose jobs
    errors: list[Exception] = []

    def worker(prefix: str):
        try:
            store = Store(store_path)
            for i in range(5):
                store.upsert_job(f"{prefix}-{i}", {"step": i})
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=("gw",))
    t2 = threading.Thread(target=worker, args=("cli",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert not errors
    final_jobs = Store(store_path).list_jobs()
    for i in range(5):
        assert f"gw-{i}" in final_jobs
        assert f"cli-{i}" in final_jobs


def test_windows_lock_keeps_waiting_past_lk_lock_timeout(monkeypatch, tmp_path):
    import errno

    calls = []

    def locking(fd, mode, nbytes):
        calls.append(mode)
        if mode == fake.LK_LOCK and calls.count(fake.LK_LOCK) < 3:
            raise OSError(errno.EDEADLK, "Resource deadlock avoided")

    fake = types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0, locking=locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    Store = _load_store().TeamsPipelineStore
    Store(tmp_path / "store.json")
    assert calls == [1, 1, 1, 0]


def test_resolve_store_path_defaults_to_the_profile_home(tmp_path):
    store_module = _load_store()
    assert store_module.resolve_teams_pipeline_store_path(profile_home=tmp_path) == tmp_path / "teams_pipeline_store.json"
    assert store_module.resolve_teams_pipeline_store_path(profile_home=tmp_path, env_path="  ") == tmp_path / "teams_pipeline_store.json"
    assert store_module.resolve_teams_pipeline_store_path(profile_home=tmp_path, env_path="/tmp/override.json") == Path("/tmp/override.json")
    assert store_module.resolve_teams_pipeline_store_path("/tmp/explicit.json", profile_home=tmp_path, env_path="/tmp/override.json") == Path("/tmp/explicit.json")
