"""Offline statistics tests over parsed fixtures."""

from __future__ import annotations

import pytest

from conftest import fixture_text, submodule


def _parser():
    return submodule("parser")


def _stats():
    return submodule("stats")


def test_android_fixture_stats_participants_and_days():
    parsed = _parser().parse_export_text(fixture_text("android_chat.txt"))
    result = _stats().compute_stats(parsed)

    assert result["format"] == "android"
    assert result["message_count"] == 16
    assert result["total_messages"] == 16
    assert result["truncated"] is False
    assert result["authored_count"] == 13
    assert result["day_count"] == 2
    assert result["timezone"] == "UTC"

    rows = {row["name"]: row for row in result["per_participant"]}
    assert [row["name"] for row in result["per_participant"]] == ["Alice", "Bob", "Carol"]
    assert rows["Alice"]["messages"] == 6
    assert rows["Alice"]["text"] == 5
    assert rows["Alice"]["media"] == 1
    assert rows["Alice"]["deleted"] == 0
    assert rows["Alice"]["edited"] == 1
    assert rows["Alice"]["share"] == pytest.approx(6 / 13, abs=1e-4)
    assert rows["Alice"]["first"] == "2026-12-31T21:16:00+00:00"
    assert rows["Alice"]["last"] == "2027-01-01T08:05:00+00:00"
    assert rows["Bob"]["messages"] == 5
    assert rows["Bob"]["text"] == 4
    assert rows["Bob"]["media"] == 1
    assert rows["Bob"]["share"] == pytest.approx(5 / 13, abs=1e-4)
    assert rows["Carol"]["messages"] == 2
    assert rows["Carol"]["media"] == 1
    assert rows["Carol"]["deleted"] == 1
    assert rows["Carol"]["edited"] == 0
    assert rows["Carol"]["share"] == pytest.approx(2 / 13, abs=1e-4)

    days = {day["date"]: day for day in result["per_day"]}
    assert [day["date"] for day in result["per_day"]] == ["2026-12-31", "2027-01-01"]
    first_day = days["2026-12-31"]
    assert first_day["weekday"] == "Thursday"
    assert first_day["messages"] == 11
    assert first_day["text"] == 7
    assert first_day["media"] == 3
    assert first_day["deleted"] == 1
    assert first_day["system"] == 2
    assert first_day["by_participant"] == {"Alice": 5, "Bob": 4, "Carol": 2}
    second_day = days["2027-01-01"]
    assert second_day["weekday"] == "Friday"
    assert second_day["messages"] == 2
    assert second_day["system"] == 1
    assert second_day["by_participant"] == {"Alice": 1, "Bob": 1}


def test_android_fixture_busiest_hours_media_and_totals():
    parsed = _parser().parse_export_text(fixture_text("android_chat.txt"))
    result = _stats().compute_stats(parsed)

    by_hour = {entry["hour"]: entry["messages"] for entry in result["by_hour"]}
    assert len(result["by_hour"]) == 24
    assert by_hour[21] == 10
    assert by_hour[8] == 2
    assert by_hour[23] == 1
    assert sum(by_hour.values()) == 13
    assert result["busiest_hours"] == [
        {"hour": 21, "messages": 10},
        {"hour": 8, "messages": 2},
        {"hour": 23, "messages": 1},
    ]
    assert result["busiest_day"] == {"date": "2026-12-31", "messages": 11}
    assert result["media"] == {
        "total": 3,
        "by_kind": {"image": 2, "media": 1},
        "by_participant": {"Alice": 1, "Bob": 1, "Carol": 1},
    }
    assert result["counts"] == {
        "total": 16, "text": 9, "media": 3, "system": 3, "deleted": 1, "edited": 1,
    }


def test_ios_fixture_stats():
    parsed = _parser().parse_export_text(fixture_text("ios_chat.txt"))
    result = _stats().compute_stats(parsed)

    assert result["authored_count"] == 13
    assert result["day_count"] == 2
    rows = {row["name"]: row for row in result["per_participant"]}
    assert rows["Alice"]["messages"] == 5
    assert rows["Bob"]["messages"] == 5
    assert rows["Bob"]["media"] == 4
    assert rows["Carol"]["messages"] == 3
    assert rows["Carol"]["media"] == 2
    assert rows["Carol"]["deleted"] == 1
    assert result["media"]["total"] == 6
    assert result["media"]["by_kind"] == {"image": 4, "sticker": 1, "video": 1}
    assert result["media"]["by_participant"] == {"Bob": 4, "Carol": 2}
    assert result["busiest_hours"] == [
        {"hour": 21, "messages": 12},
        {"hour": 9, "messages": 1},
    ]
    assert result["busiest_day"] == {"date": "2026-12-31", "messages": 12}
    days = {day["date"]: day for day in result["per_day"]}
    assert days["2026-12-31"]["messages"] == 12
    assert days["2026-12-31"]["system"] == 2
    assert days["2027-01-01"]["messages"] == 1


def test_system_only_export_has_no_participants_or_busiest_values():
    parsed = _parser().parse_export_text(
        '1/2/27, 10:00 AM - Alice created group "Empty"\n'
        "1/2/27, 10:01 AM - Messages and calls are end-to-end encrypted.\n"
    )
    result = _stats().compute_stats(parsed)
    assert result["authored_count"] == 0
    assert result["participants"] == []
    assert result["per_participant"] == []
    assert result["busiest_hours"] == []
    assert result["busiest_day"] is None
    assert result["media"] == {"total": 0, "by_kind": {}, "by_participant": {}}
    assert result["day_count"] == 1
    assert result["per_day"][0]["messages"] == 0
    assert result["per_day"][0]["system"] == 2
    assert sum(entry["messages"] for entry in result["by_hour"]) == 0


def test_stats_respects_max_messages_truncation():
    parsed = _parser().parse_export_text(fixture_text("android_chat.txt"), max_messages=5)
    result = _stats().compute_stats(parsed)
    assert result["message_count"] == 5
    assert result["total_messages"] == 16
    assert result["truncated"] is True
    assert result["authored_count"] == 3
    rows = {row["name"]: row for row in result["per_participant"]}
    assert rows["Alice"]["messages"] == 2
    assert rows["Bob"]["messages"] == 1
    assert "Carol" not in rows
    assert result["busiest_hours"] == [{"hour": 21, "messages": 3}]