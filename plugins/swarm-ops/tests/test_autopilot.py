"""Autopilot: Eva cron registration via services.cron (FakeCron) and its failure modes."""

from __future__ import annotations

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy
from hermes_sdk.tools import ArgumentError

from conftest import T0, T1, T2, create_swarm
from conftest import FakeCron


def _error(result) -> ToolError:
    assert isinstance(result, ToolError), result
    return result


def test_autopilot_status_is_off_by_default(make_host_fixture, fake_cron):
    host = make_host_fixture(cron=fake_cron)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    status = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "status", "now": T1})
    assert status["swarm_id"] == sid and status["action"] == "status"
    assert status["enabled"] is False and status["minutes"] is None and status["job"] is None
    assert status["job_name"] == f"eva-swarm-ops-{sid}" and status["cron_available"] is True
    assert status["budget"]["max_llm_calls"] == 16
    assert fake_cron.jobs == {} and fake_cron.ensured == []


def test_autopilot_enable_registers_named_cron_job(make_host_fixture, fake_cron):
    host = make_host_fixture(cron=fake_cron)
    host.__enter__()
    sid = create_swarm(host, "research-sprint", name="City Compost")
    result = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "minutes": 5, "now": T1})
    name = f"eva-swarm-ops-{sid}"
    assert result["enabled"] is True and result["minutes"] == 5
    assert result["job_name"] == name and result["schedule"] == "every 5m"
    assert result["cron_available"] is True
    assert result["job"]["schedule"] == "every 5m" and result["job"]["state"] == "scheduled"
    ensured = fake_cron.ensured[0]
    assert ensured["name"] == name and ensured["schedule"] == "every 5m" and ensured["deliver"] == "local"
    assert f"eva swarm tick {sid}" in ensured["prompt"] and "City Compost" in ensured["prompt"]
    assert "Do not claim" in ensured["prompt"]
    assert len(fake_cron.jobs) == 1
    job = next(iter(fake_cron.jobs.values()))
    assert job.name == name and job.schedule == "every 5m" and job.deliver == "local"

    status = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "status", "now": T1})
    assert status["enabled"] is True and status["minutes"] == 5
    assert status["job"] == {"id": job.id, "name": name, "schedule": "every 5m", "state": "scheduled",
                             "next_run_at": "2027-01-04T10:00:00Z"}
    swarm_status = host.call_tool("swarm_status", {"swarm_id": sid, "now": T1})
    assert swarm_status["autopilot"] == {"enabled": True, "minutes": 5, "job_id": job.id, "schedule": "every 5m"}
    events = [event["kind"] for event in swarm_status["recent_events"]]
    assert events[0] == "autopilot_enabled"
    assert swarm_status["recent_events"][0]["detail"] == {"minutes": 5, "job_id": job.id, "name": name}


def test_autopilot_default_interval_comes_from_settings_and_updates_in_place(make_host_fixture):
    default_cron = FakeCron()
    host = make_host_fixture(cron=default_cron)
    host.__enter__()
    sid = create_swarm(host, "code-review")
    first = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "now": T1})
    assert first["minutes"] == 15 and first["schedule"] == "every 15m"
    job_id = first["job"]["id"]

    updated = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "minutes": 30, "now": T2})
    assert updated["job"]["id"] == job_id and updated["minutes"] == 30 and updated["schedule"] == "every 30m"
    assert len(default_cron.jobs) == 1
    assert default_cron.updated[-1]["schedule"] == "every 30m" and default_cron.updated[-1]["job_id"] == job_id
    assert default_cron.jobs[job_id].schedule == "every 30m"

    configured_cron = FakeCron()
    configured = make_host_fixture(cron=configured_cron, settings={"autopilot_minutes": 20})
    configured.__enter__()
    other = create_swarm(configured, "code-review")
    result = configured.call_tool("swarm_autopilot", {"swarm_id": other, "action": "enable", "now": T1})
    assert result["minutes"] == 20 and result["schedule"] == "every 20m"


def test_autopilot_disable_removes_job_and_clears_flag(make_host_fixture, fake_cron):
    host = make_host_fixture(cron=fake_cron)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    enabled = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "minutes": 10, "now": T1})
    job_id = enabled["job"]["id"]
    disabled = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "disable", "now": T2})
    assert disabled["enabled"] is False and disabled["removed_job_ids"] == [job_id]
    assert disabled["cron_available"] is True and fake_cron.jobs == {} and fake_cron.removed == [job_id]
    status = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "status", "now": T2})
    assert status["enabled"] is False and status["job"] is None and status["minutes"] == 10
    events = [event["kind"] for event in host.call_tool("swarm_status", {"swarm_id": sid, "now": T2})["recent_events"]]
    assert events[0] == "autopilot_disabled"
    again = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "disable", "now": T2})
    assert again["removed_job_ids"] == [] and again["enabled"] is False


def test_autopilot_without_cron_service_is_not_configured(make_host_fixture):
    host = make_host_fixture(cron=None)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    status = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "status", "now": T1})
    assert status["cron_available"] is False and status["enabled"] is False
    error = _error(host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "now": T1}))
    assert error.details["reason"] == "not_configured" and "cron" in error.message.lower()
    error = _error(host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "disable", "now": T1}))
    assert error.details["reason"] == "not_configured"
    assert host.call_tool("swarm_status", {"swarm_id": sid, "now": T1})["autopilot"]["enabled"] is False


def test_autopilot_permission_error_maps_to_not_configured(make_host_fixture):
    cron = FakeCron(fail=PermissionError("scheduled runs may not create cron jobs"))
    host = make_host_fixture(cron=cron)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    error = _error(host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "now": T1}))
    assert error.details["reason"] == "not_configured" and "refused" in error.message
    assert host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "status", "now": T1})["enabled"] is False


def test_archive_disables_autopilot_and_archived_swarm_cannot_enable_it(make_host_fixture, fake_cron):
    host = make_host_fixture(cron=fake_cron)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    enabled = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "now": T1})
    job_id = enabled["job"]["id"]
    archived = host.call_tool("swarm_control", {"swarm_id": sid, "action": "archive", "now": T2})
    assert archived["state"] == "archived" and archived["autopilot_disabled"] is True
    assert fake_cron.jobs == {} and fake_cron.removed == [job_id]
    status = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "status", "now": T2})
    assert status["enabled"] is False and status["job"] is None
    error = _error(host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "now": T2}))
    assert error.details["reason"] == "invalid_state" and error.details["state"] == "archived"


def test_autopilot_minutes_are_range_checked(make_host_fixture, fake_cron):
    host = make_host_fixture(cron=fake_cron)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    for minutes in (0, 2000):
        with pytest.raises(ArgumentError):
            host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "minutes": minutes, "now": T1})
    assert fake_cron.jobs == {}


def test_autopilot_status_reports_cron_availability_with_policy_host(make_host_fixture, fake_cron):
    host = make_host_fixture(cron=fake_cron, policy=FakePolicy())
    host.__enter__()
    sid = create_swarm(host, "content-launch")
    host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "enable", "minutes": 60, "now": T1})
    status = host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "status", "now": T1})
    assert status["enabled"] is True and status["minutes"] == 60 and status["job"]["schedule"] == "every 60m"
    assert "content-launch" not in status["job_name"] and status["job_name"] == f"eva-swarm-ops-{sid}"
