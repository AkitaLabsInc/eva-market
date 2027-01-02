"""Offline suite for Agenda: tool, turn hook, cron reminders and CLI.

Everything runs against the SDK's TestHost/FakeServices with a recording
fake cron service, so the suite needs no network, subprocesses or real
plugin data.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from hermes_sdk import CronJob, turn
from hermes_sdk.hooks import TurnInput
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import PLUGIN_ID

BASE_SETTINGS = {"timezone": "UTC", "user_name": "Sam", "max_tokens": 300}


# ── test doubles and helpers ──────────────────────────────────────────────────


class PinnedDirServices(FakeServices):
    """FakeServices backed by a caller-owned data dir that outlives the host."""

    def __init__(self, data_dir: Path, **kwargs):
        self._pinned = Path(data_dir)
        super().__init__(**kwargs)

    @property
    def data_dir(self) -> Path:
        self._check()
        return self._pinned


class RecordingCron:
    """CronService stand-in: records creates/removes, can be told to fail."""

    def __init__(self, *, fail: BaseException | None = None):
        self.fail = fail
        self.jobs: dict[str, CronJob] = {}
        self.created: list[dict] = []
        self.removed: list[str] = []
        self._counter = 0

    def create(self, schedule, prompt, *, name=None, deliver=None, skills=(),
               repeat=None, paused=False, paused_reason=None, timezone=None,
               enabled_toolsets=None):
        self.created.append({
            "schedule": schedule, "prompt": prompt, "name": name,
            "deliver": deliver, "skills": tuple(skills), "repeat": repeat,
            "timezone": timezone,
        })
        if self.fail is not None:
            raise self.fail
        self._counter += 1
        job_id = f"job{self._counter:09d}"
        job = CronJob(
            id=job_id, name=name or "", prompt=prompt, schedule=schedule,
            skills=tuple(skills), deliver=deliver or "local",
            state="scheduled", next_run_at=schedule, last_run_at=None,
            last_status=None, timezone=timezone,
        )
        self.jobs[job_id] = job
        return job

    def remove(self, job_id):
        self.removed.append(job_id)
        if job_id not in self.jobs:
            raise LookupError(job_id)
        del self.jobs[job_id]


def make_host(module, *, settings=None, cron=None, data_dir=None):
    merged = dict(BASE_SETTINGS)
    merged.update(settings or {})
    if data_dir is not None:
        services = PinnedDirServices(data_dir, settings=merged, cron=cron,
                                     session_id="chat-1")
    else:
        services = FakeServices(settings=merged, cron=cron, session_id="chat-1")
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


def stored_entries(host) -> list[dict]:
    path = Path(host.services.data_dir) / "open.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def add_entry(host, **overrides):
    payload = {
        "action": "add",
        "text": "Send the tax form",
        "when": "tomorrow",
        "context": "Accountant asked for it; attach the PDF.",
    }
    payload.update(overrides)
    return host.call_tool("agenda", payload)


def entry_id_of(reply: str) -> str:
    return reply.removeprefix("added [").split("]", 1)[0]


def fire_turn(host, *, session_id="chat-1", first=False, parent=None):
    event = TurnInput(
        session_id=session_id,
        user_message="hello",
        conversation_history=[],
        is_first_turn=first,
        parent_session_id=parent,
    )
    return host.fire_hook(turn.before_start, event)


# ── declarations ──────────────────────────────────────────────────────────────


def test_tool_and_hook_declarations(plugin_module):
    tools = plugin_module.plugin.tools
    assert [tool.name for tool in tools] == ["agenda"]
    tool = tools[0]
    assert tool.toolset == "agenda"
    assert tool.emoji == "📋"
    assert "Your running todo list" in tool.description

    params = tool.schema["parameters"]
    assert params["required"] == ["action"]
    assert set(params["properties"]) == {
        "action", "id", "text", "owner", "when", "context",
        "remind_at", "until", "note", "query",
    }
    assert params["properties"]["action"]["enum"] == [
        "list", "add", "done", "drop", "snooze", "edit", "search",
    ]
    owner = params["properties"]["owner"]
    owner_enum = owner.get("enum") or next(
        branch["enum"] for branch in owner["anyOf"] if "enum" in branch
    )
    assert owner_enum == ["me", "user"]
    assert "additionalProperties" not in params

    hook_names = [sub.hook.name for sub in plugin_module.plugin.subscriptions]
    assert hook_names == ["pre_llm_call"]


def test_invalid_tool_arguments_never_reach_the_handler(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            with pytest.raises(ArgumentError):
                host.call_tool("agenda", {"action": "bogus"})
            with pytest.raises(ArgumentError):
                host.call_tool("agenda", {"action": "add", "owner": "someone"})
            with pytest.raises(ArgumentError):
                host.call_tool("agenda", {})
    finally:
        host.dispose()


# ── when-spelling parser (new internals) ──────────────────────────────────────


def test_parse_due_keywords_offsets_and_clocks(plugin_module):
    import importlib
    from datetime import timezone
    from zoneinfo import ZoneInfo

    entries_mod = importlib.import_module(f"{plugin_module.__name__}.entries")
    utc = timezone.utc
    now = datetime(2027, 1, 2, 9, 0, tzinfo=utc)  # a Saturday

    parse = lambda text: entries_mod.parse_due(text, now=now, zone=utc)  # noqa: E731
    assert parse("today") == datetime(2027, 1, 2, 23, 59, tzinfo=utc)
    assert parse("tomorrow") == datetime(2027, 1, 3, 10, 0, tzinfo=utc)
    assert parse("this week") == datetime(2027, 1, 3, 18, 0, tzinfo=utc)
    assert parse("next week") == datetime(2027, 1, 4, 10, 0, tzinfo=utc)
    assert parse("+30m") == datetime(2027, 1, 2, 9, 30, tzinfo=utc)
    assert parse("+2h") == datetime(2027, 1, 2, 11, 0, tzinfo=utc)
    assert parse("+3d") == datetime(2027, 1, 5, 9, 0, tzinfo=utc)
    assert parse("14:30") == datetime(2027, 1, 2, 14, 30, tzinfo=utc)
    assert parse("08:00") == datetime(2027, 1, 3, 8, 0, tzinfo=utc)
    assert parse("2030-01-15") == datetime(2030, 1, 15, 10, 0, tzinfo=utc)
    assert parse("2030-01-15 14:30") == datetime(2030, 1, 15, 14, 30, tzinfo=utc)

    tokyo = ZoneInfo("Asia/Tokyo")
    assert entries_mod.parse_due("2030-01-15", now=now, zone=tokyo).utcoffset().total_seconds() == 9 * 3600

    with pytest.raises(ValueError, match="can't read time"):
        parse("someday")
    with pytest.raises(ValueError, match="can't read time"):
        parse("25:00")


# ── add / list / done / drop / edit / search ─────────────────────────────────


def test_add_list_done_search_round_trip_and_reopen(plugin_module, tmp_path):
    data_dir = tmp_path / "agenda-data"
    host = make_host(plugin_module, data_dir=data_dir)
    try:
        with host:
            reply = add_entry(host)
            assert reply.startswith("added [")
            item_id = entry_id_of(reply)
            assert len(item_id) == 4

            stored = stored_entries(host)
            assert [row["id"] for row in stored] == [item_id]
            assert stored[0]["owner"] == "me"
            assert stored[0]["context"].startswith("Accountant asked")

            listing = host.call_tool("agenda", {"action": "list"})
            assert f"[{item_id}]" in listing
            assert "Send the tax form" in listing
            assert "Accountant asked" in listing  # tomorrow is within 48h

            done_reply = host.call_tool(
                "agenda",
                {"action": "done", "id": item_id, "note": "shipped to accountant"},
            )
            assert done_reply == f"done [{item_id}] archived"
            assert stored_entries(host) == []
            assert host.call_tool("agenda", {"action": "list"}) == "agenda empty"

            archived = [
                json.loads(line)
                for line in (data_dir / "archive.jsonl").read_text(
                    encoding="utf-8"
                ).splitlines()
            ]
            assert len(archived) == 1
            assert archived[0]["status"] == "done"
            assert archived[0]["note"] == "shipped to accountant"

            found = host.call_tool("agenda", {"action": "search", "query": "shipped"})
            assert f"[{item_id}] done: Send the tax form" in found
            assert "outcome: shipped to accountant" in found
            assert (
                host.call_tool("agenda", {"action": "search", "query": "nothing-here"})
                == "no archived match"
            )
    finally:
        host.dispose()

    # A new host over the same directory sees the persisted archive only.
    reopened = make_host(plugin_module, data_dir=data_dir)
    try:
        with reopened:
            assert reopened.call_tool("agenda", {"action": "list"}) == "agenda empty"
            assert "Send the tax form" in reopened.call_tool(
                "agenda", {"action": "search", "query": "tax"}
            )
    finally:
        reopened.dispose()


def test_open_entries_persist_across_hosts(plugin_module, tmp_path):
    data_dir = tmp_path / "data"
    first = make_host(plugin_module, data_dir=data_dir)
    try:
        with first:
            add_entry(first, text="Renew passport")
            assert (data_dir / "open.json").exists()
    finally:
        first.dispose()

    second = make_host(plugin_module, data_dir=data_dir)
    try:
        with second:
            assert "Renew passport" in second.call_tool("agenda", {"action": "list"})
            assert stored_entries(second)[0]["text"] == "Renew passport"
    finally:
        second.dispose()


def test_edit_then_drop(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_entry(host, text="Old text")
            item_id = stored_entries(host)[0]["id"]

            edited = host.call_tool(
                "agenda",
                {
                    "action": "edit", "id": item_id, "text": "New text",
                    "when": "2030-01-15", "context": "new context", "owner": "user",
                },
            )
            assert edited == f"edited [{item_id}]"
            row = stored_entries(host)[0]
            assert row["text"] == "New text"
            assert row["owner"] == "user"
            assert row["when"] == "2030-01-15T10:00+00:00"
            assert row["context"] == "new context"

            dropped = host.call_tool(
                "agenda", {"action": "drop", "id": item_id, "note": "not needed"}
            )
            assert dropped == f"drop [{item_id}] archived"
            assert stored_entries(host) == []
            assert (
                host.call_tool("agenda", {"action": "done", "id": item_id})
                == f"no open item {item_id!r}"
            )
            assert (
                host.call_tool("agenda", {"action": "edit", "id": "zz05"})
                == "no open item 'zz05'"
            )
    finally:
        host.dispose()


def test_add_validation_and_length_caps(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            missing = host.call_tool("agenda", {"action": "add", "text": "x"})
            assert missing.startswith("error: add needs")

            too_long = host.call_tool(
                "agenda",
                {"action": "add", "text": "x" * 121, "when": "tomorrow",
                 "context": "ctx"},
            )
            assert too_long == (
                "error: text over 120 chars; shorten it (detail goes in context)"
            )

            ctx_long = host.call_tool(
                "agenda",
                {"action": "add", "text": "ok", "when": "tomorrow",
                 "context": "c" * 301},
            )
            assert ctx_long == (
                "error: context over 300 chars; keep why/source/next step only"
            )

            bad_time = host.call_tool(
                "agenda",
                {"action": "add", "text": "ok", "when": "someday", "context": "ctx"},
            )
            assert bad_time.startswith("error: can't read time")
            assert stored_entries(host) == []
    finally:
        host.dispose()


def test_configured_timezone_governs_stored_times(plugin_module):
    host = make_host(plugin_module, settings={"timezone": "Asia/Tokyo"})
    try:
        with host:
            add_entry(host, text="Tokyo item", when="2030-01-15", context="JST check")
            assert stored_entries(host)[0]["when"] == "2030-01-15T10:00+09:00"
            assert "Tokyo item" in host.call_tool("agenda", {"action": "list"})
    finally:
        host.dispose()


# ── due-window injection through the hook ────────────────────────────────────


def test_hook_injects_only_items_due_within_24h(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_entry(host, text="Due soon", when="+1h", context="soon context")
            soon_id = stored_entries(host)[0]["id"]
            add_entry(host, text="Far future", when="+3d", context="later context")
            future_id = next(
                row["id"] for row in stored_entries(host)
                if row["text"] == "Far future"
            )
            add_entry(host, text="Already done", when="+1h", context="done context")
            done_id = next(
                row["id"] for row in stored_entries(host)
                if row["text"] == "Already done"
            )
            host.call_tool("agenda", {"action": "done", "id": done_id})

            results = fire_turn(host, first=True)
            assert len(results) == 1 and isinstance(results[0], dict)
            body = results[0]["context"]
            assert body.startswith("[agenda] 1 due within 24h of 2 open")
            assert f"- [{soon_id}]" in body and "Due soon" in body
            assert future_id not in body and "Far future" not in body
            assert done_id not in body and "Already done" not in body
            # Not yet due: the background line stays out of the digest.
            assert "soon context" not in body
            assert (Path(host.services.data_dir) / "seen.json").exists()
    finally:
        host.dispose()


def test_hook_includes_background_for_overdue_items(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_entry(host, text="Overdue task", when="2020-01-01",
                      context="call the bank today")
            body = fire_turn(host, first=True)[0]["context"]
            assert "OVERDUE" in body
            assert "Overdue task" in body
            assert "    call the bank today" in body
    finally:
        host.dispose()


def test_no_injection_for_future_done_or_snoozed_items(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_entry(host, text="Future only", when="+3d", context="later")
            assert fire_turn(host, first=True) == [None]

            add_entry(host, text="Snooze me", when="+1h", context="hidden")
            snoozed_row = next(
                row for row in stored_entries(host) if row["text"] == "Snooze me"
            )
            snoozed = host.call_tool(
                "agenda",
                {"action": "snooze", "id": snoozed_row["id"], "until": "+2h"},
            )
            assert snoozed.startswith(f"snoozed [{snoozed_row['id']}] until ")
            assert fire_turn(host, session_id="chat-2", first=True) == [None]
            listing = host.call_tool("agenda", {"action": "list"})
            assert "Snoozed:" in listing and "Snooze me" in listing

            add_entry(host, text="Done already", when="+1h", context="closed")
            done_row = next(
                row for row in stored_entries(host) if row["text"] == "Done already"
            )
            host.call_tool("agenda", {"action": "done", "id": done_row["id"]})
            assert fire_turn(host, session_id="chat-3", first=True) == [None]
    finally:
        host.dispose()


def test_hook_skips_empty_agenda_and_subagent_turns(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            assert fire_turn(host, first=True) == [None]
            add_entry(host, text="Due now", when="+1h", context="ctx")
            assert fire_turn(host, parent="parent-session", first=True) == [None]
            assert fire_turn(host, session_id="", first=True) == [None]
    finally:
        host.dispose()


def test_token_budget_and_five_item_cap(plugin_module):
    cramped = make_host(plugin_module, settings={"max_tokens": 1})
    try:
        with cramped:
            for n in range(6):
                add_entry(cramped, text=f"Due item {n} " + "x" * 80,
                          when="+1h", context="ctx")
            body = fire_turn(cramped, first=True)[0]["context"]
            assert "[agenda] 6 due within 24h of 6 open" in body
            assert "- [" not in body  # a 4-char budget fits no item line
            assert "+6 more due: `agenda list`" in body
    finally:
        cramped.dispose()

    roomy = make_host(plugin_module, settings={"max_tokens": 300})
    try:
        with roomy:
            for n in range(6):
                add_entry(roomy, text=f"Due item {n}", when="+1h", context="ctx")
            body = fire_turn(roomy, first=True)[0]["context"]
            shown = [line for line in body.splitlines() if line.startswith("- [")]
            assert len(shown) == 5
            assert "+1 more due: `agenda list`" in body
    finally:
        roomy.dispose()


def test_seen_cache_short_line_until_the_digest_changes(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_entry(host, text="Something due", when="+1h", context="ctx")
            first = fire_turn(host, first=True)[0]["context"]
            assert first.startswith("[agenda] 1 due within 24h of 1 open (tool")
            assert "- [" in first

            second = fire_turn(host, first=False)[0]["context"]
            assert second == (
                "[agenda] 1 due within 24h of 1 open, unchanged since last shown."
            )

            add_entry(host, text="Another due", when="+1h", context="ctx")
            third = fire_turn(host, first=False)[0]["context"]
            assert third.startswith("[agenda] 2 due within 24h of 2 open (tool")
            assert "- [" in third
    finally:
        host.dispose()


def test_corrupt_open_file_reads_as_empty_everywhere(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            data_dir = Path(host.services.data_dir)
            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "open.json").write_text("{not json", encoding="utf-8")
            assert fire_turn(host, first=True) == [None]
            assert host.call_tool("agenda", {"action": "list"}) == "agenda empty"
    finally:
        host.dispose()


# ── hard-deadline reminders through services.cron ────────────────────────────


def test_remind_at_arms_one_shot_job_for_the_calling_chat(plugin_module):
    cron = RecordingCron()
    host = make_host(plugin_module, cron=cron)
    try:
        with host:
            reply = add_entry(host, when="+1h", remind_at="+2h")
            row = stored_entries(host)[0]
            job_id = next(iter(cron.jobs))
            assert reply == f"added [{row['id']}], reminder cron:{job_id}"
            assert row["wake_id"] == f"cron:{job_id}"

            call = cron.created[0]
            assert call["name"] == "agenda-reminder"
            assert call["deliver"] is None  # wake: back to the originating chat
            assert call["repeat"] == 1
            assert call["schedule"].endswith("+00:00") and "T" in call["schedule"]
            assert f"Agenda [{row['id']}] reminder: Send the tax form." in call["prompt"]
            assert "message Sam; update the agenda." in call["prompt"]
    finally:
        host.dispose()


def test_cron_mode_delivers_to_configured_target_and_off_arms_nothing(plugin_module):
    cron = RecordingCron()
    host = make_host(
        plugin_module, cron=cron,
        settings={"reminders": "cron", "cron_deliver": "telegram"},
    )
    try:
        with host:
            add_entry(host, when="+1h", remind_at="+2h")
            assert cron.created[0]["deliver"] == "telegram"
            assert len(cron.jobs) == 1
    finally:
        host.dispose()

    silent_cron = RecordingCron()
    quiet = make_host(plugin_module, cron=silent_cron, settings={"reminders": "off"})
    try:
        with quiet:
            reply = add_entry(quiet, when="+1h", remind_at="+2h")
            assert reply.startswith("added [") and "reminder" not in reply
            assert silent_cron.created == []
            assert "wake_id" not in stored_entries(quiet)[0]
    finally:
        quiet.dispose()


def test_edit_snooze_and_done_cancel_or_replace_the_job(plugin_module):
    cron = RecordingCron()
    host = make_host(plugin_module, cron=cron)
    try:
        with host:
            add_entry(host, text="First", when="+1h", remind_at="+2h")
            item_id = stored_entries(host)[0]["id"]
            first_ref = stored_entries(host)[0]["wake_id"]
            assert first_ref.startswith("cron:")

            edited = host.call_tool(
                "agenda", {"action": "edit", "id": item_id, "remind_at": "+3h"}
            )
            assert edited == f"edited [{item_id}]"
            second_ref = stored_entries(host)[0]["wake_id"]
            assert second_ref != first_ref
            assert cron.removed == [first_ref.removeprefix("cron:")]
            assert set(cron.jobs) == {second_ref.removeprefix("cron:")}

            snoozed = host.call_tool(
                "agenda", {"action": "snooze", "id": item_id, "until": "+4h"}
            )
            assert snoozed.startswith("snoozed [")
            assert "wake_id" not in stored_entries(host)[0]
            assert second_ref.removeprefix("cron:") in cron.removed
            assert cron.jobs == {}

            host.call_tool(
                "agenda", {"action": "edit", "id": item_id, "remind_at": "+5h"}
            )
            third_ref = stored_entries(host)[0]["wake_id"]
            assert third_ref.startswith("cron:") and len(cron.jobs) == 1

            done_reply = host.call_tool(
                "agenda", {"action": "done", "id": item_id, "note": "finished"}
            )
            assert done_reply == f"done [{item_id}] archived"
            assert third_ref.removeprefix("cron:") in cron.removed
            assert cron.jobs == {}
    finally:
        host.dispose()


def test_cron_permission_refusal_is_reported_and_entry_still_saved(plugin_module):
    cron = RecordingCron(fail=PermissionError("scheduled runs may not create cron jobs"))
    host = make_host(plugin_module, cron=cron)
    try:
        with host:
            reply = add_entry(host, when="+1h", remind_at="+2h")
            assert reply.startswith("added [")
            assert (
                "reminder not set: this is a cron run and "
                "cron.allow_agent_scheduling is off" in reply
            )
            assert "wake_id" not in stored_entries(host)[0]
            assert "Send the tax form" in host.call_tool("agenda", {"action": "list"})
    finally:
        host.dispose()


def test_missing_cron_service_is_reported_not_faked(plugin_module):
    host = make_host(plugin_module)  # no cron service supplied
    try:
        with host:
            reply = add_entry(host, when="+1h", remind_at="+2h")
            assert reply.startswith("added [")
            assert "reminder not set: Eva's cron service did not confirm it" in reply
            assert "wake_id" not in stored_entries(host)[0]
    finally:
        host.dispose()


# ── CLI surface ───────────────────────────────────────────────────────────────


def test_cli_add_list_snooze_done_search(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            added = host.run_command(
                "agenda add",
                ["File the report", "+1h", "--context", "Boss asked; attach annexes."],
            )
            assert added.status == 0
            assert added.text.startswith("added [")
            item_id = stored_entries(host)[0]["id"]

            listing = host.run_command("agenda list")
            assert listing.status == 0
            assert "File the report" in listing.text

            snoozed = host.run_command(
                "agenda snooze", [item_id, "--until", "+2h"]
            )
            assert snoozed.status == 0 and snoozed.text.startswith(f"snoozed [{item_id}]")

            done = host.run_command(
                "agenda done", [item_id, "--note", "filed"]
            )
            assert done.status == 0
            assert done.text == f"done [{item_id}] archived"

            found = host.run_command("agenda search", ["filed"])
            assert found.status == 0 and "outcome: filed" in found.text
    finally:
        host.dispose()


def test_cli_failures_exit_nonzero_but_keep_the_tool_text(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            missing = host.run_command("agenda done", ["nope"])
            assert missing.status == 1
            assert missing.text == "no open item 'nope'"

            bad_add = host.run_command(
                "agenda add", ["Only text", "tomorrow"]  # no --context
            )
            assert bad_add.status == 1
            assert bad_add.text.startswith("error: add needs")

            assert host.run_command("agenda list").text == "agenda empty"
    finally:
        host.dispose()


def test_cli_root_shows_usage(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            root = host.run_command("agenda")
            assert root.status == 0
            assert "eva agenda list" in root.text
    finally:
        host.dispose()
