"""Offline tests for digest.build_digest / inspect_sources / window resolution."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from conftest import copy_inbox, inbox_file
from hermes_sdk.testing import FakePolicy, FakeServices

CLOCK = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def _digest():
    from conftest import submodule

    return submodule("digest")


def _parsers():
    from conftest import submodule

    return submodule("parsers")


def _build(tmp_path: Path, *, copy: bool = True, settings: dict | None = None,
           policy: FakePolicy | None = None, clock: datetime = CLOCK, **kwargs):
    digest = _digest()
    fake = FakeServices(profile_home=tmp_path, settings=settings or {}, policy=policy)
    if copy:
        copy_inbox(Path(fake.data_dir) / "inbox")
    try:
        return digest.build_digest(fake.to_services(), clock=clock, **kwargs)
    finally:
        fake.dispose()


def _error(build_callable):
    digest = _digest()
    with pytest.raises(digest.DigestError) as info:
        build_callable()
    return info.value


# ── full inbox briefing ─────────────────────────────────────────────────────


def test_full_inbox_build_merges_counts_and_highlights(tmp_path):
    result = _build(tmp_path, since="2026-12-30", until="2026-12-31")
    assert set(result) == {"markdown", "json", "sources", "counts", "window"}
    doc = result["json"]
    assert doc["schema"] == "eva.comms-digest/1"
    assert doc["title"] == "Comms digest"
    assert doc["generated_at"] == "2027-01-01T12:00:00Z"
    assert doc["timezone"] == "UTC"
    window = result["window"]
    assert window["since"] == "2026-12-30T00:00:00Z"
    assert window["until"] == "2026-12-31T23:59:59Z"
    assert window["since_date"] == "2026-12-30" and window["until_date"] == "2026-12-31"
    assert window["timezone"] == "UTC" and window["lookback_days"] == 1 and window["days"] == 2
    assert window["label"] == "2026-12-30 00:00 UTC → 2026-12-31 23:59 UTC"
    assert result["window"] == window and doc["window"] == window

    counts = result["counts"]
    assert counts["files"] == 14 and counts["parsed"] == 12
    assert counts["events"] == 20
    assert counts["messages"] == 17 and counts["system_messages"] == 3
    assert counts["participants"] == 8
    assert counts["meetings"] == 2 and counts["decisions"] == 2 and counts["notes"] == 3
    assert counts["actions_open"] == 2 and counts["actions_carry_over"] == 1
    assert counts["actions_closed"] == 1
    assert counts["by_source"] == {
        "irc": {"files": 1, "events": 2, "messages": 1, "system": 1, "participants": 1},
        "minutes": {"files": 3, "events": 2, "messages": 2, "system": 0, "participants": 2},
        "notes": {"files": 2, "events": 2, "messages": 2, "system": 0, "participants": 2},
        "slack": {"files": 2, "events": 7, "messages": 6, "system": 1, "participants": 3},
        "teams": {"files": 2, "events": 2, "messages": 2, "system": 0, "participants": 2},
        "telegram": {"files": 1, "events": 2, "messages": 2, "system": 0, "participants": 2},
        "whatsapp": {"files": 1, "events": 3, "messages": 2, "system": 1, "participants": 2},
    }
    assert counts["by_day"] == [
        {"date": "2026-12-30", "count": 8, "messages": 6, "system": 2},
        {"date": "2026-12-31", "count": 12, "messages": 11, "system": 1},
    ]
    assert counts["by_hour"] == [
        {"hour": "07:00", "count": 1},
        {"hour": "08:00", "count": 3},
        {"hour": "09:00", "count": 9},
        {"hour": "11:00", "count": 1},
        {"hour": "12:00", "count": 1},
        {"hour": "15:00", "count": 1},
        {"hour": "18:00", "count": 1},
    ]
    participants = {item["name"]: item for item in counts["by_participant"]}
    assert participants["Alice Chen"] == {"name": "Alice Chen", "count": 4, "sources": ["notes", "slack", "teams"]}
    assert participants["Bob Smith"] == {"name": "Bob Smith", "count": 4, "sources": ["slack", "teams"]}
    assert participants["Sam Park"] == {"name": "Sam Park", "count": 3, "sources": ["minutes", "notes", "whatsapp"]}
    assert participants["alice"]["count"] == 2 and participants["alice"]["sources"] == ["irc", "telegram"]
    assert "U0NEW00001" not in participants  # system join message excluded from participants

    highlights = doc["highlights"]
    assert highlights["top_senders"] == [
        {"name": "Alice Chen", "count": 4},
        {"name": "Bob Smith", "count": 4},
        {"name": "Sam Park", "count": 3},
        {"name": "alice", "count": 2},
        {"name": "bob", "count": 1},
    ]
    assert highlights["busiest_hours"] == [
        {"hour": "09:00", "count": 9},
        {"hour": "08:00", "count": 3},
        {"hour": "07:00", "count": 1},
    ]
    assert highlights["busiest_day"] == {"date": "2026-12-31", "count": 11}
    recent = highlights["recent_messages"]
    assert len(recent) == 10
    assert recent[-1] == {
        "ts": "2026-12-31T15:04:00Z",
        "date": "2026-12-31",
        "time": "15:04",
        "source": "teams",
        "conversation": "Engineering / General",
        "author": "Alice Chen",
        "text": "Deploy done & verified",
    }
    assert all("has joined" not in item["text"] for item in recent)


def test_full_inbox_timeline_is_merged_chronologically_by_day(tmp_path):
    result = _build(tmp_path, since="2026-12-30", until="2026-12-31")
    timeline = result["json"]["timeline"]
    assert [day["date"] for day in timeline] == ["2026-12-30", "2026-12-31"]
    assert [day["weekday"] for day in timeline] == ["Wednesday", "Thursday"]
    assert [day["count"] for day in timeline] == [8, 12]
    day1, day2 = timeline
    assert [event["time"] for event in day1["events"]] == [
        "09:00", "09:02", "09:05", "09:10", "10:40", "12:00", "12:01", "18:20",
    ]
    assert [event["source"] for event in day1["events"]] == [
        "slack", "slack", "slack", "slack", "slack", "irc", "irc", "telegram",
    ]
    join = day1["events"][4]
    assert join["system"] is True and join["author"] == "U0NEW00001"
    reply = day1["events"][1]
    assert reply["thread_reply"] is True and reply["author"] == "Bob Smith"
    assert day2["events"][0]["time"] == "07:45" and day2["events"][0]["source"] == "telegram"
    assert day2["events"][-1]["time"] == "15:04" and day2["events"][-1]["author"] == "Alice Chen"
    # the JSON and Markdown exports of a channel merge into single events
    day2_sources = [(event["time"], event["author"]) for event in day2["events"]]
    assert day2_sources.count(("09:15", "Alice Chen")) == 1
    # window timestamps are ISO UTC and UTC day labels
    assert day2["events"][0]["ts"] == "2026-12-31T07:45:00Z"
    assert day2["events"][0]["date"] == "2026-12-31"

    markdown = result["markdown"]
    assert markdown.startswith("# Comms digest\n")
    assert "**Window:** 2026-12-30 00:00 UTC → 2026-12-31 23:59 UTC" in markdown
    assert "**Timezone:** UTC · **Generated:** 2027-01-01T12:00:00Z" in markdown
    assert "**Sources:** 12 of 14 files · **Events:** 20 (17 messages, 3 system) · **Participants:** 8" in markdown
    assert "**Open actions:** 2 · **Carry-over:** 1 · **Decisions:** 2" in markdown
    assert "1. **Alice Chen** — 4 event(s)" in markdown
    assert "- **09:00** — 9 event(s)" in markdown
    assert "### 2026-12-30 (Wednesday) — 8 event(s)" in markdown
    assert (
        "- `09:00` **Alice Chen** (#general · slack): Morning team! Quick sync on the **launch** checklist."
        in markdown
    )
    assert "- `09:02` **Bob Smith** (#general · slack · thread reply):" in markdown
    assert "- `10:40` **U0NEW00001** (#general · slack · system): @U0NEW00001 has joined the channel" in markdown
    assert "## Timeline" in markdown and "## Notes" in markdown and "## Sources" in markdown
    assert "Reminder: ship the digest before noon." in markdown
    assert "Call the accountant this week." in markdown
    assert markdown.rstrip().endswith("*" + result["json"]["disclosure"] + "*")


def test_actions_carry_over_overdue_and_decisions(tmp_path):
    result = _build(tmp_path, since="2026-12-30", until="2026-12-31")
    actions = result["json"]["actions"]
    assert [item["action"] for item in actions["open"]] == [
        "Prototype the two-step signup",
        "Update welcome screen copy",
    ]
    first = actions["open"][0]
    assert first["owner"] == "Dana Lee" and first["due"] == "2026-12-30"
    assert first["overdue"] is True and first["meeting"] == "Design Review"
    assert first["meeting_date"] == "2026-12-31"
    assert first["source"] == "minutes-design-review-2026-12-31.json"
    second = actions["open"][1]
    assert second["owner"] == "Sam Park" and second["due"] == "2027-01-05"
    assert second["overdue"] is False and second["source"] == "minutes-design-review-2026-12-31.json"
    assert all(item["id"] for item in actions["open"])

    assert len(actions["carry_over"]) == 1
    carry = actions["carry_over"][0]
    assert carry["action"] == "Update the on-call rota"
    assert carry["owner"] == "Dana Lee" and carry["due"] == "2026-12-29"
    assert carry["overdue"] is True and carry["age_days"] == 7
    assert carry["meeting"] == "Weekly Ops Sync" and carry["meeting_date"] == "2026-12-23"
    assert carry["source"] == "minutes-weekly-ops-sync-2026-12-23.json"
    assert actions["closed_count"] == 1

    assert [item["decision"] for item in actions["decisions"]] == [
        "Simplify the welcome screen",
        "Move standup to 09:30",
    ]
    assert actions["decisions"][0]["owner"] == "Dana Lee"
    assert actions["decisions"][0]["rationale"] == "Fewer choices up front"
    assert actions["decisions"][0]["meeting_date"] == "2026-12-31"
    assert actions["decisions"][1]["meeting"] == "Weekly Ops Sync"

    markdown = result["markdown"]
    assert "| Prototype the two-step signup | Dana Lee | 2026-12-30 | open · overdue | Design Review (2026-12-31) |" in markdown
    assert "| Update welcome screen copy | Sam Park | 2027-01-05 | open | Design Review (2026-12-31) |" in markdown
    assert "| Update the on-call rota | Dana Lee | 2026-12-29 | open · overdue | Weekly Ops Sync (2026-12-23) · 7d old |" in markdown
    assert "*1 closed action item(s) were left out.*" in markdown


def test_meetings_notes_sources_and_warnings(tmp_path):
    result = _build(tmp_path, since="2026-12-30", until="2026-12-31")
    doc = result["json"]
    meetings = {item["title"]: item for item in doc["meetings"]}
    assert meetings["Design Review"]["date"] == "2026-12-31"
    assert meetings["Design Review"]["time"] == "09:30"
    assert meetings["Design Review"]["attendees"] == ["Dana Lee", "Sam Park"]
    assert meetings["Design Review"]["open_actions"] == 2
    assert meetings["Design Review"]["summary"] == "Reviewed the onboarding flow and agreed on two changes."
    assert meetings["Weekly Ops Sync"]["date"] == "2026-12-23" and meetings["Weekly Ops Sync"]["open_actions"] == 1
    assert [note["text"] for note in doc["notes"]] == [
        "Reminder: ship the digest before noon.",
        "Call the accountant this week.",
        "Review pricing page copy.",
    ]
    assert [note["date"] for note in doc["notes"]] == ["2026-12-31", None, None]
    assert [note["title"] for note in doc["notes"]] == ["Standup notes", "Random thoughts", "Random thoughts"]
    assert [note["source"] for note in doc["notes"]] == [
        "notes-standup-2026-12-31.md", "notes-undated.md", "notes-undated.md",
    ]
    assert all(note["source_path"].endswith(note["source"]) for note in doc["notes"])

    sources = {item["file"]: item for item in result["sources"]}
    assert len(sources) == 14
    assert sources["slack-general-export.json"]["parser"] == "slack-export-json"
    assert sources["slack-general-export.json"]["events"] == 7
    assert sources["slack-general-export.md"]["parser"] == "slack-export-markdown"
    assert sources["slack-general-export.md"]["events"] == 0  # merged into the JSON copy
    assert sources["teams-general-events.json"]["events"] == 2
    assert sources["teams-general-export.md"]["events"] == 0
    assert sources["telegram-export.json"]["parser"] == "telegram-events-json"
    assert sources["whatsapp-launch-export.json"]["parser"] == "whatsapp-export-json"
    assert sources["irc-ops-export.json"]["parser"] == "irc-export-json"
    assert sources["minutes-design-review-2026-12-31.json"]["actions"] == 2
    assert sources["minutes-design-review-2026-12-31.json"]["decisions"] == 1
    assert sources["minutes-design-review-2026-12-31.md"]["events"] == 0
    assert sources["minutes-design-review-2026-12-31.md"]["actions"] == 0
    assert sources["minutes-weekly-ops-sync-2026-12-23.json"]["actions"] == 1
    assert sources["notes-standup-2026-12-31.md"]["events"] == 2
    assert sources["notes-standup-2026-12-31.md"]["notes"] == 1
    assert sources["notes-undated.md"]["notes"] == 2
    assert sources["broken.json"]["detected"] is False and sources["broken.json"]["error"] == "invalid_json"
    assert sources["unknown.json"]["detected"] is False and sources["unknown.json"]["error"] == "unrecognized_input"
    assert all(item["parser"] is None for item in sources.values() if not item["detected"])

    warnings = doc["warnings"]
    assert any("broken.json: Invalid JSON" in warning for warning in warnings)
    assert any("unknown.json: Unrecognized JSON shape" in warning for warning in warnings)
    assert any("2 event(s) fell outside the digest window" in warning for warning in warnings)
    assert any("11 duplicate event(s) were merged across files" in warning for warning in warnings)


# ── window resolution ───────────────────────────────────────────────────────


def test_explicit_datetime_bounds_are_inclusive(tmp_path):
    result = _build(tmp_path, since="2026-12-31T09:15:00Z", until="2026-12-31T09:30:00Z")
    assert result["counts"]["events"] == 2
    assert result["counts"]["messages"] == 2
    events = result["json"]["timeline"][0]["events"]
    assert [event["time"] for event in events] == ["09:15", "09:30"]
    assert [event["source"] for event in events] == ["slack", "minutes"]
    assert result["window"]["since"] == "2026-12-31T09:15:00Z"
    assert result["window"]["until"] == "2026-12-31T09:30:00Z"
    # actions still come from every minutes file; carry-over is relative to the window start date
    assert result["counts"]["actions_open"] == 2
    assert result["counts"]["actions_carry_over"] == 1


def test_single_day_date_bound_covers_whole_utc_day(tmp_path):
    result = _build(tmp_path, since="2026-12-31", until="2026-12-31")
    assert result["window"]["since"] == "2026-12-31T00:00:00Z"
    assert result["window"]["until"] == "2026-12-31T23:59:59Z"
    assert result["counts"]["events"] == 12
    assert result["counts"]["messages"] == 11 and result["counts"]["system_messages"] == 1
    # the earlier meeting's chat is outside; its open action is still listed as carry-over
    assert result["counts"]["actions_carry_over"] == 1


def _note_file(path: Path, day: str, text: str) -> None:
    path.write_text(f"# Team notes\n\nDate: {day}\n\n- 08:00 Alice: {text}\n", encoding="utf-8")


def test_default_lookback_window_uses_utc_days(tmp_path):
    inbox = tmp_path / "custom-inbox"
    inbox.mkdir()
    _note_file(inbox / "day1.md", "2027-01-01", "Today's item.")
    _note_file(inbox / "day2.md", "2026-12-31", "Yesterday's item.")
    digest = _digest()
    fake = FakeServices(profile_home=tmp_path, settings={})
    try:
        services = fake.to_services()
        one = digest.build_digest(services, inputs=[str(inbox)], clock=CLOCK)
        assert one["window"]["since"] == "2027-01-01T00:00:00Z"
        assert one["window"]["until"] == "2027-01-01T23:59:59Z"
        assert one["window"]["lookback_days"] == 1 and one["window"]["days"] == 1
        assert one["counts"]["events"] == 1
        assert one["json"]["timeline"][0]["events"][0]["text"] == "Today's item."
    finally:
        fake.dispose()

    fake2 = FakeServices(profile_home=tmp_path, settings={"lookback_days": 2})
    try:
        services2 = fake2.to_services()
        two = digest.build_digest(services2, inputs=[str(inbox)], clock=CLOCK)
        assert two["window"]["since"] == "2026-12-31T00:00:00Z"
        assert two["window"]["until"] == "2027-01-01T23:59:59Z"
        assert two["window"]["lookback_days"] == 2 and two["window"]["days"] == 2
        assert two["counts"]["events"] == 2
    finally:
        fake2.dispose()

    fake3 = FakeServices(profile_home=tmp_path, settings={"lookback_days": 2})
    try:
        services3 = fake3.to_services()
        until_only = digest.build_digest(services3, inputs=[str(inbox)], until="2027-01-01", clock=CLOCK)
        assert until_only["window"]["since"] == "2026-12-31T00:00:00Z"
        assert until_only["window"]["until"] == "2027-01-01T23:59:59Z"
        since_only = digest.build_digest(services3, inputs=[str(inbox)], since="2026-12-31", clock=CLOCK)
        assert since_only["window"]["since"] == "2026-12-31T00:00:00Z"
        assert since_only["window"]["until"] == "2026-12-31T23:59:59Z"
        assert since_only["counts"]["events"] == 1
        since_iso = digest.build_digest(
            services3, inputs=[str(inbox)], since="2027-01-01T10:00:00Z", clock=CLOCK
        )
        assert since_iso["window"]["until"] == "2027-01-01T12:00:00Z"
        assert since_iso["counts"]["events"] == 0
    finally:
        fake3.dispose()


def test_invalid_window_bounds_raise_digest_error(tmp_path):
    digest = _digest()
    fake = FakeServices(profile_home=tmp_path)
    try:
        services = fake.to_services()
        with pytest.raises(digest.DigestError) as info:
            digest.build_digest(services, inputs=[str(inbox_file("slack-general-export.json"))], since="nonsense")
        assert info.value.reason == "invalid_input" and "since must be" in str(info.value)
        with pytest.raises(digest.DigestError) as info:
            digest.build_digest(
                services,
                inputs=[str(inbox_file("slack-general-export.json"))],
                since="2026-12-31",
                until="2026-12-30",
            )
        assert info.value.reason == "invalid_input" and "on or before" in str(info.value)
        with pytest.raises(digest.DigestError):
            digest.build_digest(
                services, inputs=[str(inbox_file("slack-general-export.json"))], until="2026-12-31T25:00"
            )
    finally:
        fake.dispose()


# ── inputs and policy ───────────────────────────────────────────────────────


def test_missing_and_unrecognized_inputs_raise(tmp_path):
    result_error = _error(
        lambda: _build(tmp_path, inputs=[str(tmp_path / "does-not-exist.json")], copy=False)
    )
    assert result_error.reason == "no_inputs"
    missing_inbox = _error(lambda: _build(tmp_path, copy=False))
    assert missing_inbox.reason == "no_inputs"
    assert "inbox" in str(missing_inbox)

    bad_dir = tmp_path / "only-bad"
    bad_dir.mkdir()
    shutil.copy(inbox_file("unknown.json"), bad_dir / "unknown.json")
    bad = _error(lambda: _build(tmp_path, inputs=[str(bad_dir)], copy=False))
    assert bad.reason == "no_sources"


def test_read_policy_denial_blocks_when_every_file_is_denied(tmp_path):
    target = inbox_file("slack-general-export.json")
    policy = FakePolicy(denied_reads={str(target.resolve())})
    error = _error(lambda: _build(tmp_path, inputs=[str(target)], copy=False, policy=policy))
    assert error.reason == "read_denied"
    assert "Read denied" in str(error)


def test_directory_read_policy_denial_is_read_denied(tmp_path):
    custom = tmp_path / "in"
    custom.mkdir()
    shutil.copy(inbox_file("notes-standup-2026-12-31.md"), custom / "notes-standup-2026-12-31.md")
    policy = FakePolicy(denied_reads={str(custom.resolve())})
    error = _error(lambda: _build(tmp_path, inputs=[str(custom)], copy=False, policy=policy))
    assert error.reason == "read_denied"
    assert "Read denied for directory" in str(error)


def test_read_policy_denied_file_is_reported_and_skipped_in_inbox(tmp_path):
    custom = tmp_path / "in"
    custom.mkdir()
    shutil.copy(inbox_file("notes-standup-2026-12-31.md"), custom / "notes-standup-2026-12-31.md")
    denied = custom / "teams-general-events.json"
    shutil.copy(inbox_file("teams-general-events.json"), denied)
    policy = FakePolicy(denied_reads={str(denied.resolve())})
    digest = _digest()
    fake = FakeServices(profile_home=tmp_path, policy=policy)
    try:
        result = digest.build_digest(
            fake.to_services(), inputs=[str(custom)], since="2026-12-31", until="2026-12-31", clock=CLOCK
        )
    finally:
        fake.dispose()
    assert result["counts"]["events"] == 2
    sources = {item["file"]: item for item in result["sources"]}
    assert sources["teams-general-events.json"]["detected"] is False
    assert sources["teams-general-events.json"]["error"] == "read_denied"
    assert any("teams-general-events.json: read denied" in warning for warning in result["json"]["warnings"])


# ── max_items, title, notes filtering ───────────────────────────────────────


def test_max_items_param_caps_most_recent_events_per_file(tmp_path):
    result = _build(tmp_path, since="2026-12-30", until="2026-12-31", max_items=2)
    assert result["counts"]["events"] == 14
    assert result["counts"]["messages"] == 12 and result["counts"]["system_messages"] == 2
    sources = {item["file"]: item for item in result["sources"]}
    slack = sources["slack-general-export.json"]
    assert slack["events"] == 2 and slack["truncated"] is True and slack["omitted"] == 5
    assert any("max_items=2" in warning for warning in slack["warnings"])
    whatsapp = sources["whatsapp-launch-export.json"]
    assert whatsapp["events"] == 2 and whatsapp["truncated"] is True and whatsapp["omitted"] == 1
    # actions and decisions are not dropped by the event cap
    assert result["counts"]["actions_open"] == 2 and result["counts"]["decisions"] == 2


def test_max_items_setting_applies_without_param(tmp_path):
    result = _build(tmp_path, since="2026-12-30", until="2026-12-31", settings={"max_items": 2})
    assert result["counts"]["events"] == 14
    sources = {item["file"]: item for item in result["sources"]}
    assert sources["slack-general-export.json"]["truncated"] is True


def test_title_setting_and_override(tmp_path):
    configured = _build(tmp_path, inputs=[str(inbox_file("notes-standup-2026-12-31.md"))], settings={"title": "Team Briefing"}, copy=False)
    assert configured["json"]["title"] == "Team Briefing"
    assert configured["markdown"].startswith("# Team Briefing\n")
    overridden = _build(
        tmp_path,
        inputs=[str(inbox_file("notes-standup-2026-12-31.md"))],
        title="Friday Digest",
        copy=False,
    )
    assert overridden["json"]["title"] == "Friday Digest"
    assert overridden["markdown"].startswith("# Friday Digest\n")


def test_notes_respect_window_when_dated_and_keep_undated(tmp_path):
    inbox = tmp_path / "notes-in"
    inbox.mkdir()
    _note_file(inbox / "old.md", "2026-12-20", "Old note line.")
    (inbox / "undated.md").write_text("# Loose ends\n\n- Keep this undated note.\n", encoding="utf-8")
    digest = _digest()
    fake = FakeServices(profile_home=tmp_path)
    try:
        result = digest.build_digest(
            fake.to_services(), inputs=[str(inbox)], since="2026-12-31", until="2026-12-31", clock=CLOCK
        )
    finally:
        fake.dispose()
    assert [note["text"] for note in result["json"]["notes"]] == ["Keep this undated note."]
    assert result["counts"]["events"] == 0


# ── digest_sources inspection ───────────────────────────────────────────────


def test_inspect_sources_default_inbox_lists_parsers(tmp_path):
    digest = _digest()
    fake = FakeServices(profile_home=tmp_path)
    copy_inbox(Path(fake.data_dir) / "inbox")
    try:
        result = digest.inspect_sources(fake.to_services())
    finally:
        fake.dispose()
    assert result["exists"] is True
    assert result["count"] == 14 and result["detected"] == 12
    entries = {item["file"]: item for item in result["files"]}
    assert entries["slack-general-export.json"]["parser"] == "slack-export-json"
    assert entries["slack-general-export.json"]["source"] == "slack"
    assert entries["slack-general-export.json"]["kind"] == "chat"
    assert entries["slack-general-export.json"]["events"] == 7
    assert entries["minutes-design-review-2026-12-31.json"]["parser"] == "minutes-json"
    assert entries["minutes-design-review-2026-12-31.json"]["actions"] == 2
    assert entries["notes-standup-2026-12-31.md"]["parser"] == "markdown-notes"
    assert entries["unknown.json"]["detected"] is False and entries["unknown.json"]["parser"] is None
    assert entries["broken.json"]["detected"] is False and entries["broken.json"]["error"] == "invalid_json"


def test_inspect_sources_explicit_inputs_and_denial(tmp_path):
    digest = _digest()
    denied = inbox_file("slack-general-export.json")
    policy = FakePolicy(denied_reads={str(denied.resolve())})
    fake = FakeServices(profile_home=tmp_path, policy=policy)
    try:
        result = digest.inspect_sources(
            fake.to_services(),
            inputs=[str(denied), str(inbox_file("telegram-export.json"))],
        )
    finally:
        fake.dispose()
    assert result["inbox"] is None
    assert result["count"] == 2 and result["detected"] == 1
    entries = {item["file"]: item for item in result["files"]}
    assert entries["slack-general-export.json"]["error"] == "read_denied"
    assert entries["telegram-export.json"]["parser"] == "telegram-events-json"
    assert any("read denied" in warning for warning in result["warnings"])


def test_inspect_sources_missing_inbox_is_not_an_error(tmp_path):
    digest = _digest()
    fake = FakeServices(profile_home=tmp_path)
    try:
        result = digest.inspect_sources(fake.to_services())
    finally:
        fake.dispose()
    assert result["exists"] is False and result["count"] == 0 and result["files"] == []
    assert result["warnings"] and "not found" in result["warnings"][0]