"""Offline tests for one-shot cron reminders (FOMC, earnings, custom)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import CLOCK, FakeCron, earnings_route, fomc_route, submodule


def _calendar_error():
    return submodule("calendar_service").CalendarError


def _reminder_manager():
    return submodule("reminders").ReminderManager


def _manager(build_service, *, cron=None, settings=None, routes=None, secrets=None, clock=CLOCK):
    cron = cron if cron is not None else FakeCron()
    service, http, fake_services = build_service(
        routes if routes is not None else [fomc_route(), earnings_route()],
        secrets=secrets or {},
        settings=settings or {},
        cron=cron,
        clock=clock,
    )
    return _reminder_manager()(service), service, cron, http, fake_services


# ── FOMC reminders ─────────────────────────────────────────────────────────────


def test_create_fomc_reminder_default_time(build_service):
    manager, service, cron, http, _ = _manager(build_service)
    result = manager.create(kind="fomc")
    reminder = result["reminder"]
    assert result["status"] == "ok" and result["action"] == "create"
    assert reminder["kind"] == "fomc"
    assert reminder["title"] == "FOMC meeting January 26-27, 2027"
    assert reminder["event_date"] == "2027-01-27"
    assert reminder["event_time"] == "13:30"
    assert reminder["timezone"] == "America/New_York"
    assert reminder["schedule"] == "2027-01-27T13:30:00"
    assert reminder["deliver"] == "local"
    assert reminder["name"] == "mkt-calendar: FOMC meeting January 26-27, 2027"
    assert "FOMC meeting January 26-27, 2027" in reminder["prompt"]
    assert "14:00 ET" in reminder["prompt"]
    assert "one-shot" in reminder["prompt"]
    assert "Do not call tools" in reminder["prompt"]
    assert len(cron.created) == 1
    call = cron.created[0]
    assert call["schedule"] == "2027-01-27T13:30:00"
    assert call["timezone"] == "America/New_York"
    assert call["repeat"] == 1
    assert call["deliver"] is None
    assert call["name"].startswith("mkt-calendar:")
    stored = service.storage.list_reminders()
    assert len(stored) == 1
    assert stored[0]["job_id"] == reminder["job_id"]
    assert stored[0]["event_date"] == "2027-01-27"
    assert http.count("fomccalendars.htm") == 1


def test_create_fomc_reminder_time_overrides_and_date(build_service):
    manager, _, cron, _, _ = _manager(build_service)
    early = manager.create(kind="fomc", minutes_before=60)["reminder"]
    assert early["event_time"] == "13:00"
    explicit = manager.create(kind="fomc", time_text="15:00")["reminder"]
    assert explicit["event_time"] == "15:00"
    march = manager.create(kind="fomc", date_text="2027-03-16")["reminder"]
    assert march["event_date"] == "2027-03-17"
    assert march["title"] == "FOMC meeting March 16-17, 2027"
    assert march["event_time"] == "13:30"
    assert len(cron.created) == 3


def test_create_fomc_reminder_skips_meeting_whose_time_passed(build_service):
    after_january = datetime(2027, 2, 1, 15, 0, tzinfo=timezone.utc).timestamp()
    manager, _, cron, _, _ = _manager(build_service, clock=after_january)
    reminder = manager.create(kind="fomc")["reminder"]
    assert reminder["event_date"] == "2027-03-17"
    assert reminder["title"] == "FOMC meeting March 16-17, 2027"
    assert reminder["event_time"] == "13:30"
    assert len(cron.created) == 1


def test_create_fomc_reminder_bad_date_and_bad_minutes(build_service):
    manager, _, cron, _, _ = _manager(build_service)
    CalendarError = _calendar_error()
    with pytest.raises(CalendarError) as excinfo:
        manager.create(kind="fomc", date_text="2027-01-15")
    assert excinfo.value.reason == "not_found"
    with pytest.raises(ValueError):
        manager.create(kind="fomc", minutes_before=9999)
    with pytest.raises(ValueError):
        manager.create(kind="fomc", time_text="25:99")
    assert cron.created == []


# ── Earnings reminders ─────────────────────────────────────────────────────────


def test_create_earnings_reminder_for_symbol_with_date(build_service):
    manager, _, cron, http, _ = _manager(build_service)
    ge = manager.create(kind="earnings", symbol="ge", date_text="2027-01-28")["reminder"]
    assert ge["kind"] == "earnings"
    assert ge["symbol"] == "GE"
    assert ge["title"] == "GE earnings (2027-01-28)"
    assert ge["event_date"] == "2027-01-28"
    assert ge["event_time"] == "09:00"  # 09:30 open minus 30 minutes
    assert ge["prompt"].startswith("Calendar reminder from market-calendar (one-shot):")
    assert "GE Aerospace (GE) reports earnings on 2027-01-28" in ge["prompt"]
    assert "Consensus EPS forecast: $2.03" in ge["prompt"]
    assert http.count("api/calendar/earnings") == 1

    tmus = manager.create(kind="earnings", symbol="TMUS", date_text="2027-01-28")["reminder"]
    assert tmus["event_time"] == "15:30"  # after-hours 16:00 minus 30 minutes
    assert "after market close" in tmus["prompt"]
    assert len(cron.created) == 2


def test_create_earnings_reminder_finds_next_date(build_service):
    manager, _, cron, http, _ = _manager(build_service)
    aiv = manager.create(kind="earnings", symbol="AIV", days_ahead=3)["reminder"]
    assert aiv["event_date"] == "2027-01-04"
    assert aiv["title"] == "AIV earnings (2027-01-04)"
    assert http.count("api/calendar/earnings") == 4  # Jan 1..4
    ge = manager.create(kind="earnings", symbol="GE")["reminder"]
    assert ge["event_date"] == "2027-01-28"
    assert len(cron.created) == 2


def test_create_earnings_reminder_time_override_and_past(build_service):
    manager, _, _, _, _ = _manager(build_service)
    CalendarError = _calendar_error()
    override = manager.create(
        kind="earnings", symbol="GE", date_text="2027-01-28", time_text="08:15"
    )["reminder"]
    assert override["event_time"] == "08:15"
    with pytest.raises(CalendarError) as excinfo:
        manager.create(kind="earnings", symbol="GE", date_text="2026-12-31")
    assert excinfo.value.reason == "time_in_past"
    with pytest.raises(CalendarError) as excinfo:
        manager.create(kind="earnings", symbol="GE", date_text="2027-01-01")
    assert excinfo.value.reason == "not_found"
    with pytest.raises(ValueError):
        manager.create(kind="earnings", date_text="2027-01-28")
    with pytest.raises(ValueError):
        manager.create(kind="earnings", symbol="GE", days_ahead=40)
    with pytest.raises(CalendarError) as excinfo:
        manager.create(kind="earnings", symbol="ZZZZ", days_ahead=2)
    assert excinfo.value.reason == "not_found"
    assert "ZZZZ" in str(excinfo.value)


# ── Custom reminders ───────────────────────────────────────────────────────────


def test_create_custom_reminder_defaults_and_override(build_service):
    manager, _, cron, _, _ = _manager(build_service)
    default = manager.create(
        kind="custom", date_text="2027-01-15", title="  Review   portfolio  "
    )["reminder"]
    assert default["title"] == "Review portfolio"
    assert default["event_date"] == "2027-01-15"
    assert default["event_time"] == "08:30"
    assert default["schedule"] == "2027-01-15T08:30:00"
    assert "Review portfolio — 2027-01-15 at 08:30 (America/New_York)." in default["prompt"]
    override = manager.create(
        kind="custom", date_text="2027-01-15", time_text="09:05", title="Call accountant"
    )["reminder"]
    assert override["event_time"] == "09:05"
    assert len(cron.created) == 2


def test_create_custom_reminder_uses_settings(build_service):
    manager, _, _, _, _ = _manager(
        build_service,
        settings={
            "default_reminder_time": "07:45",
            "reminder_timezone": "America/Chicago",
            "reminder_deliver": "telegram",
        },
    )
    reminder = manager.create(
        kind="custom", date_text="2027-01-15", title="Morning note"
    )["reminder"]
    assert reminder["event_time"] == "07:45"
    assert reminder["timezone"] == "America/Chicago"
    assert reminder["deliver"] == "telegram"


def test_create_custom_reminder_validation(build_service):
    manager, _, cron, _, _ = _manager(build_service)
    CalendarError = _calendar_error()
    with pytest.raises(ValueError):
        manager.create(kind="custom", date_text="2027-01-15")
    with pytest.raises(ValueError):
        manager.create(kind="custom", title="No date")
    with pytest.raises(ValueError):
        manager.create(kind="custom", date_text="2027-01-15", title="x" * 200)
    with pytest.raises(CalendarError) as excinfo:
        manager.create(kind="custom", date_text="2026-12-31", title="Past day")
    assert excinfo.value.reason == "time_in_past"
    with pytest.raises(CalendarError) as excinfo:
        manager.create(kind="custom", date_text="2027-01-01", time_text="09:00", title="Earlier today")
    assert excinfo.value.reason == "time_in_past"
    with pytest.raises(ValueError):
        manager.create(kind="birthday", date_text="2027-01-15")
    assert cron.created == []


# ── Cron boundary failures ─────────────────────────────────────────────────────


def test_cron_failures_map_to_clear_reasons(build_service):
    CalendarError = _calendar_error()
    cases = [
        (FakeCron(fail=PermissionError("scheduled run")), "cron_denied"),
        (FakeCron(fail=ValueError("bad schedule")), "invalid_arguments"),
        (FakeCron(fail=RuntimeError("boom")), "cron_failed"),
        (FakeCron(preview=None), "time_in_past"),
    ]
    for cron, reason in cases:
        manager, _, _, _, _ = _manager(build_service, cron=cron)
        with pytest.raises(CalendarError) as excinfo:
            manager.create(kind="custom", date_text="2027-01-15", title="Test")
        assert excinfo.value.reason == reason, reason

    # FakeServices with no cron service at all (the guarded SDK proxy refuses calls).
    service, _, _ = build_service(
        [fomc_route(), earnings_route()], cron=None, clock=CLOCK
    )
    manager = _reminder_manager()(service)
    with pytest.raises(CalendarError) as excinfo:
        manager.create(kind="custom", date_text="2027-01-15", title="Test")
    assert excinfo.value.reason == "cron_unavailable"
    with pytest.raises(CalendarError) as excinfo:
        manager.list()
    assert excinfo.value.reason == "cron_unavailable"


def test_deliver_override(build_service):
    manager, _, cron, _, _ = _manager(build_service)
    reminder = manager.create(
        kind="custom", date_text="2027-01-15", title="Ping", deliver="discord"
    )["reminder"]
    assert reminder["deliver"] == "discord"
    assert cron.created[0]["deliver"] == "discord"


# ── List and delete ────────────────────────────────────────────────────────────


def test_list_merges_cron_jobs_and_metadata(build_service):
    manager, service, cron, _, _ = _manager(build_service)
    first = manager.create(kind="fomc")["reminder"]
    second = manager.create(
        kind="custom", date_text="2027-01-15", title="Review portfolio"
    )["reminder"]
    # A job created directly in the cron store with our prefix but no metadata row.
    cron.create(
        "2027-02-01T09:00:00",
        "manual reminder",
        name="mkt-calendar: manual note",
        timezone="America/New_York",
    )
    # An unrelated job must not be listed.
    cron.create("30m", "other plugin job", name="other-job")
    listed = manager.list()
    assert listed["action"] == "list"
    assert listed["count"] == 3
    ids = [row["job_id"] for row in listed["reminders"]]
    assert first["job_id"] in ids and second["job_id"] in ids
    by_id = {row["job_id"]: row for row in listed["reminders"]}
    fomc_row = by_id[first["job_id"]]
    assert fomc_row["kind"] == "fomc"
    assert fomc_row["title"] == "FOMC meeting January 26-27, 2027"
    assert fomc_row["state"] == "scheduled"
    assert fomc_row["managed"] is True
    assert fomc_row["event_date"] == "2027-01-27"
    assert fomc_row["event_time"] == "13:30"
    manual = next(row for row in listed["reminders"] if not row["managed"])
    assert manual["title"] == "manual note"
    assert manual["kind"] == "unknown"
    # Sorted by next run time (the Jan 15 custom reminder comes first).
    assert listed["reminders"][0]["job_id"] == second["job_id"]


def test_delete_by_full_id_and_prefix(build_service):
    from hermes_sdk import CronJob

    manager, service, cron, _, _ = _manager(build_service)
    first = manager.create(kind="fomc")["reminder"]
    second = manager.create(
        kind="custom", date_text="2027-01-15", title="Review portfolio"
    )["reminder"]
    CalendarError = _calendar_error()

    with pytest.raises(CalendarError) as excinfo:
        manager.delete("job00000000")  # matches both auto-generated job ids
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(CalendarError) as excinfo:
        manager.delete("no-such-job")
    assert excinfo.value.reason == "not_found"
    with pytest.raises(ValueError):
        manager.delete("")

    # A unique prefix resolves to one job.
    cron.jobs["rem-abc123"] = CronJob(
        id="rem-abc123",
        name="mkt-calendar: manual note",
        prompt="manual reminder",
        schedule="2027-02-01T09:00:00",
        skills=(),
        deliver="local",
        state="scheduled",
        next_run_at="2027-02-01T09:00:00",
        last_run_at=None,
        last_status=None,
        timezone="America/New_York",
    )
    prefixed = manager.delete("rem-abc")
    assert prefixed["deleted"] is True
    assert prefixed["reminder"]["job_id"] == "rem-abc123"
    assert "rem-abc123" in cron.removed

    deleted = manager.delete(first["job_id"])
    assert deleted["deleted"] is True
    assert deleted["reminder"]["job_id"] == first["job_id"]
    assert deleted["reminder"]["kind"] == "fomc"
    assert cron.removed[-1] == first["job_id"]
    assert second["job_id"] in cron.jobs
    assert [row["job_id"] for row in service.storage.list_reminders()] == [second["job_id"]]
    assert manager.list()["count"] == 1

    # Deleting a job that vanished from the cron store is a clear not_found.
    cron.jobs.clear()
    with pytest.raises(CalendarError) as excinfo:
        manager.delete(second["job_id"])
    assert excinfo.value.reason == "not_found"
