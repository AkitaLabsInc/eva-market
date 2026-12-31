"""Offline SDK TestHost/FakeServices suite for Agenda (no network, no subprocesses)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_sdk import CronJob, turn
from hermes_sdk.hooks import TurnInput
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import PLUGIN_ID

UTC = {"timezone": "UTC", "user_name": "Sam", "max_tokens": 300}


# ── fakes / helpers ───────────────────────────────────────────────────────────


class FixedDataDirServices(FakeServices):
    """FakeServices whose plugin data dir is a test-owned path that survives host disposal."""

    def __init__(self, data_dir: Path, **kwargs):
        self._fixed_data_dir = Path(data_dir)
        super().__init__(**kwargs)

    @property
    def data_dir(self) -> Path:
        self._check()
        return self._fixed_data_dir


class FakeCron:
    """Minimal CronService recording creates/removes; optionally fails creates."""

    def __init__(self, *, fail: BaseException | None = None):
        self.fail = fail
        self.jobs: dict[str, CronJob] = {}
        self.created: list[dict] = []
        self.removed: list[str] = []
        self._next = 0

    def create(self, schedule, prompt, *, name=None, deliver=None, skills=(), repeat=None,
               paused=False, paused_reason=None, timezone=None, enabled_toolsets=None):
        call = {
            "schedule": schedule, "prompt": prompt, "name": name, "deliver": deliver,
            "skills": tuple(skills), "repeat": repeat, "timezone": timezone,
        }
        self.created.append(call)
        if self.fail is not None:
            raise self.fail
        self._next += 1
        job_id = f"job{self._next:09d}"
        job = CronJob(
            id=job_id, name=name or "", prompt=prompt, schedule=schedule,
            skills=tuple(skills), deliver=deliver or "local", state="scheduled",
            next_run_at=schedule, last_run_at=None, last_status=None, timezone=timezone,
        )
        self.jobs[job_id] = job
        return job

    def remove(self, job_id):
        self.removed.append(job_id)
        if job_id not in self.jobs:
            raise LookupError(job_id)
        del self.jobs[job_id]

    def get(self, job_id):
        return self.jobs.get(job_id)

    def list(self):
        return tuple(self.jobs.values())

    def preview_next_run(self, schedule, *, timezone=None):
        return None

    def delivery_platforms(self, job_id=None):
        return None

    @property
    def agent_scheduling_allowed(self):
        return True


def make_host(plugin_module, *, settings=None, cron=None, data_dir=None):
    cfg = dict(UTC)
    if settings:
        cfg.update(settings)
    if data_dir is not None:
        services = FixedDataDirServices(data_dir, settings=cfg, cron=cron, session_id="chat-1")
    else:
        services = FakeServices(settings=cfg, cron=cron, session_id="chat-1")
    return TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)


def open_items(host, plugin_module):
    path = Path(host.services.data_dir) / "open.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def add_item(host, **extra):
    args = {"action": "add", "text": "Send the tax form",
            "when": "tomorrow", "context": "Accountant asked for it; attach the PDF."}
    args.update(extra)
    return host.call_tool("agenda", args)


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


def test_single_agenda_tool_declaration(plugin_module):
    tools = plugin_module.plugin.tools
    assert [t.name for t in tools] == ["agenda"]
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
    enum = owner.get("enum") or next(b["enum"] for b in owner["anyOf"] if "enum" in b)
    assert enum == ["me", "user"]
    assert "additionalProperties" not in params


def test_pre_llm_call_subscription(plugin_module):
    names = [sub.hook.name for sub in plugin_module.plugin.subscriptions]
    assert names == ["pre_llm_call"]


def test_invalid_arguments_are_rejected_before_the_tool_runs(plugin_module):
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


# ── add / list / done / drop / edit / search ─────────────────────────────────


def test_add_list_done_search_and_persistence_in_tmp_data_dir(plugin_module, tmp_path):
    data_dir = tmp_path / "agenda-data"
    host = make_host(plugin_module, data_dir=data_dir)
    try:
        with host:
            added = add_item(host)
            assert added.startswith("added [")
            item_id = added.removeprefix("added [").split("]", 1)[0]
            assert len(item_id) == 4
            stored = open_items(host, plugin_module)
            assert [i["id"] for i in stored] == [item_id]
            assert stored[0]["owner"] == "me"
            assert stored[0]["context"].startswith("Accountant asked")

            listing = host.call_tool("agenda", {"action": "list"})
            assert f"[{item_id}]" in listing
            assert "Send the tax form" in listing
            assert "Accountant asked" in listing  # due within 48h -> context line

            done = host.call_tool("agenda", {"action": "done", "id": item_id, "note": "shipped to accountant"})
            assert done == f"done [{item_id}] archived"
            assert open_items(host, plugin_module) == []
            assert host.call_tool("agenda", {"action": "list"}) == "agenda empty"
            archive = (data_dir / "archive.jsonl").read_text(encoding="utf-8").splitlines()
            assert len(archive) == 1
            record = json.loads(archive[0])
            assert record["status"] == "done" and record["note"] == "shipped to accountant"

            found = host.call_tool("agenda", {"action": "search", "query": "shipped"})
            assert f"[{item_id}] done: Send the tax form" in found
            assert "outcome: shipped to accountant" in found
            assert host.call_tool("agenda", {"action": "search", "query": "nothing-here"}) == "no archived match"
    finally:
        host.dispose()

    # A fresh host over the same data dir reads the persisted archive; the plugin has no module state.
    host2 = make_host(plugin_module, data_dir=data_dir)
    try:
        with host2:
            assert host2.call_tool("agenda", {"action": "list"}) == "agenda empty"
            found = host2.call_tool("agenda", {"action": "search", "query": "tax"})
            assert "Send the tax form" in found
    finally:
        host2.dispose()


def test_open_items_survive_a_new_host_and_data_dir_layout(plugin_module, tmp_path):
    data_dir = tmp_path / "data"
    host1 = make_host(plugin_module, data_dir=data_dir)
    try:
        with host1:
            add_item(host1, text="Renew passport")
            assert (data_dir / "open.json").exists()
    finally:
        host1.dispose()

    host2 = make_host(plugin_module, data_dir=data_dir)
    try:
        with host2:
            listing = host2.call_tool("agenda", {"action": "list"})
            assert "Renew passport" in listing
            before = open_items(host2, plugin_module)
            assert before[0]["text"] == "Renew passport"
    finally:
        host2.dispose()


def test_drop_and_edit(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_item(host, text="Old text")
            item = open_items(host, plugin_module)[0]
            item_id = item["id"]

            edited = host.call_tool("agenda", {"action": "edit", "id": item_id,
                                                "text": "New text", "when": "2030-01-15",
                                                "context": "new context", "owner": "user"})
            assert edited == f"edited [{item_id}]"
            item = open_items(host, plugin_module)[0]
            assert item["text"] == "New text"
            assert item["owner"] == "user"
            assert item["when"] == "2030-01-15T10:00+00:00"
            assert item["context"] == "new context"

            dropped = host.call_tool("agenda", {"action": "drop", "id": item_id, "note": "not needed"})
            assert dropped == f"drop [{item_id}] archived"
            assert open_items(host, plugin_module) == []
            assert host.call_tool("agenda", {"action": "done", "id": item_id}) == f"no open item {item_id!r}"
            assert host.call_tool("agenda", {"action": "edit", "id": "zz05"}) == "no open item 'zz05'"
    finally:
        host.dispose()


def test_add_validation_and_length_caps(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            missing = host.call_tool("agenda", {"action": "add", "text": "x"})
            assert missing.startswith("error: add needs")
            too_long = host.call_tool("agenda", {"action": "add", "text": "x" * 121,
                                                 "when": "tomorrow", "context": "ctx"})
            assert too_long == "error: text over 120 chars; shorten it (detail goes in context)"
            ctx_long = host.call_tool("agenda", {"action": "add", "text": "ok",
                                                 "when": "tomorrow", "context": "c" * 301})
            assert ctx_long == "error: context over 300 chars; keep why/source/next step only"
            bad_time = host.call_tool("agenda", {"action": "add", "text": "ok",
                                                 "when": "someday", "context": "ctx"})
            assert bad_time.startswith("error: can't read time")
            assert open_items(host, plugin_module) == []
    finally:
        host.dispose()


def test_timezone_setting_makes_times_timezone_aware(plugin_module):
    host = make_host(plugin_module, settings={"timezone": "Asia/Tokyo"})
    try:
        with host:
            add_item(host, text="Tokyo item", when="2030-01-15", context="JST check")
            item = open_items(host, plugin_module)[0]
            assert item["when"] == "2030-01-15T10:00+09:00"
            assert "Tokyo item" in host.call_tool("agenda", {"action": "list"})
    finally:
        host.dispose()


# ── due-window injection through the pre_llm_call hook ───────────────────────


def test_hook_injects_only_items_due_within_24h(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_item(host, text="Due soon", when="+1h", context="soon context")
            soon_id = open_items(host, plugin_module)[0]["id"]
            add_item(host, text="Far future", when="+3d", context="later context")
            future_id = next(i["id"] for i in open_items(host, plugin_module) if i["text"] == "Far future")
            add_item(host, text="Already done", when="+1h", context="done context")
            done_id = next(i["id"] for i in open_items(host, plugin_module) if i["text"] == "Already done")
            host.call_tool("agenda", {"action": "done", "id": done_id})

            results = fire_turn(host, first=True)
            assert len(results) == 1 and isinstance(results[0], dict)
            body = results[0]["context"]
            assert body.startswith("[agenda] 1 due within 24h of 2 open")
            assert f"- [{soon_id}]" in body and "Due soon" in body
            assert future_id not in body and "Far future" not in body
            assert done_id not in body and "Already done" not in body
            # A future-only item does not inject its context (only overdue/due-now items do).
            assert "soon context" not in body
            assert (Path(host.services.data_dir) / "seen.json").exists()
    finally:
        host.dispose()


def test_hook_includes_context_for_overdue_items(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_item(host, text="Overdue task", when="2020-01-01", context="call the bank today")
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
            add_item(host, text="Future only", when="+3d", context="later")
            assert fire_turn(host, first=True) == [None]

            add_item(host, text="Snooze me", when="+1h", context="hidden")
            item = next(i for i in open_items(host, plugin_module) if i["text"] == "Snooze me")
            snoozed = host.call_tool("agenda", {"action": "snooze", "id": item["id"], "until": "+2h"})
            assert snoozed.startswith(f"snoozed [{item['id']}] until ")
            assert fire_turn(host, session_id="chat-2", first=True) == [None]
            listing = host.call_tool("agenda", {"action": "list"})
            assert "Snoozed:" in listing and "Snooze me" in listing

            add_item(host, text="Done already", when="+1h", context="closed")
            done = next(i for i in open_items(host, plugin_module) if i["text"] == "Done already")
            host.call_tool("agenda", {"action": "done", "id": done["id"]})
            assert fire_turn(host, session_id="chat-3", first=True) == [None]
    finally:
        host.dispose()


def test_hook_skips_empty_agenda_and_subagent_turns(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            assert fire_turn(host, first=True) == [None]  # empty agenda
            add_item(host, text="Due now", when="+1h", context="ctx")
            assert fire_turn(host, parent="parent-session", first=True) == [None]
            assert fire_turn(host, session_id="", first=True) == [None]
    finally:
        host.dispose()


def test_max_tokens_caps_injection_and_five_item_limit(plugin_module):
    host = make_host(plugin_module, settings={"max_tokens": 1})
    try:
        with host:
            ids = []
            for n in range(6):
                add_item(host, text=f"Due item {n} " + "x" * 80, when="+1h", context="ctx")
                ids.append(open_items(host, plugin_module)[-1]["id"])
            # Budget 1 token -> 4 chars: no item line fits, only the count.
            body = fire_turn(host, first=True)[0]["context"]
            assert "[agenda] 6 due within 24h of 6 open" in body
            assert "- [" not in body
            assert "+6 more due: `agenda list`" in body
    finally:
        host.dispose()

    host2 = make_host(plugin_module, settings={"max_tokens": 300})
    try:
        with host2:
            for n in range(6):
                add_item(host2, text=f"Due item {n}", when="+1h", context="ctx")
            body = fire_turn(host2, first=True)[0]["context"]
            shown = [line for line in body.splitlines() if line.startswith("- [")]
            assert len(shown) == 5  # INJECT_MAX, not 6
            assert "+1 more due: `agenda list`" in body
    finally:
        host2.dispose()


def test_seen_cache_sends_short_line_until_item_changes(plugin_module):
    host = make_host(plugin_module)
    try:
        with host:
            add_item(host, text="Something due", when="+1h", context="ctx")
            first = fire_turn(host, first=True)[0]["context"]
            assert first.startswith("[agenda] 1 due within 24h of 1 open (tool")
            assert "- [" in first

            second = fire_turn(host, first=False)[0]["context"]
            assert second == "[agenda] 1 due within 24h of 1 open, unchanged since last shown."

            # A changed list produces the full body again.
            add_item(host, text="Another due", when="+1h", context="ctx")
            third = fire_turn(host, first=False)[0]["context"]
            assert third.startswith("[agenda] 2 due within 24h of 2 open (tool")
            assert "- [" in third
    finally:
        host.dispose()


def test_corrupt_open_file_is_ignored_by_hook_and_tool(plugin_module):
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


# ── hard-deadline reminders through services.cron ─────────────────────────────


def test_remind_at_schedules_one_shot_cron_delivered_to_calling_chat(plugin_module):
    cron = FakeCron()
    host = make_host(plugin_module, cron=cron)
    try:
        with host:
            result = add_item(host, when="+1h", remind_at="+2h")
            item = open_items(host, plugin_module)[0]
            job_id = next(iter(cron.jobs))
            assert result == f"added [{item['id']}], reminder cron:{job_id}"
            assert item["wake_id"] == f"cron:{job_id}"

            call = cron.created[0]
            assert call["name"] == "agenda-reminder"
            assert call["deliver"] is None  # wake: Eva delivers to the chat the item was set in
            assert call["repeat"] == 1
            assert call["schedule"].endswith("+00:00") and "T" in call["schedule"]
            assert f"Agenda [{item['id']}] reminder: Send the tax form." in call["prompt"]
            assert "message Sam; update the agenda." in call["prompt"]
    finally:
        host.dispose()


def test_reminders_cron_uses_cron_deliver_and_off_schedules_nothing(plugin_module):
    cron = FakeCron()
    host = make_host(plugin_module, cron=cron, settings={"reminders": "cron", "cron_deliver": "telegram"})
    try:
        with host:
            add_item(host, when="+1h", remind_at="+2h")
            assert cron.created[0]["deliver"] == "telegram"
            assert len(cron.jobs) == 1
    finally:
        host.dispose()

    cron2 = FakeCron()
    host2 = make_host(plugin_module, cron=cron2, settings={"reminders": "off"})
    try:
        with host2:
            result = add_item(host2, when="+1h", remind_at="+2h")
            assert result.startswith("added [") and "reminder" not in result
            assert cron2.created == []
            assert "wake_id" not in open_items(host2, plugin_module)[0]
    finally:
        host2.dispose()


def test_done_snooze_and_edit_cancel_or_replace_the_reminder(plugin_module):
    cron = FakeCron()
    host = make_host(plugin_module, cron=cron)
    try:
        with host:
            add_item(host, text="First", when="+1h", remind_at="+2h")
            item = open_items(host, plugin_module)[0]
            first_job = item["wake_id"]
            assert first_job.startswith("cron:")

            edited = host.call_tool("agenda", {"action": "edit", "id": item["id"], "remind_at": "+3h"})
            assert edited == f"edited [{item['id']}]"
            item = open_items(host, plugin_module)[0]
            second_job = item["wake_id"]
            assert second_job != first_job
            assert cron.removed == [first_job[5:]]
            assert set(cron.jobs) == {second_job[5:]}

            snoozed = host.call_tool("agenda", {"action": "snooze", "id": item["id"], "until": "+4h"})
            assert snoozed.startswith("snoozed [")
            assert "wake_id" not in open_items(host, plugin_module)[0]
            assert second_job[5:] in cron.removed
            assert cron.jobs == {}

            # Add a fresh reminder, then complete the item: the job is removed and archived.
            host.call_tool("agenda", {"action": "edit", "id": item["id"], "remind_at": "+5h"})
            third_job = open_items(host, plugin_module)[0]["wake_id"]
            assert third_job.startswith("cron:") and len(cron.jobs) == 1
            done = host.call_tool("agenda", {"action": "done", "id": item["id"], "note": "finished"})
            assert done == f"done [{item['id']}] archived"
            assert third_job[5:] in cron.removed
            assert cron.jobs == {}
    finally:
        host.dispose()


def test_cron_permission_error_is_reported_and_item_still_saved(plugin_module):
    cron = FakeCron(fail=PermissionError("scheduled runs may not create cron jobs"))
    host = make_host(plugin_module, cron=cron)
    try:
        with host:
            result = add_item(host, when="+1h", remind_at="+2h")
            assert result.startswith("added [")
            assert "reminder not set: this is a cron run and cron.allow_agent_scheduling is off" in result
            item = open_items(host, plugin_module)[0]
            assert "wake_id" not in item
            assert "Send the tax form" in host.call_tool("agenda", {"action": "list"})
    finally:
        host.dispose()


def test_missing_cron_service_is_reported_not_faked(plugin_module):
    host = make_host(plugin_module)  # FakeServices without a cron: every call raises
    try:
        with host:
            result = add_item(host, when="+1h", remind_at="+2h")
            assert result.startswith("added [")
            assert "reminder not set: Eva's cron service did not confirm it" in result
            assert "wake_id" not in open_items(host, plugin_module)[0]
    finally:
        host.dispose()
