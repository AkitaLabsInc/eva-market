"""Domain tests: day window, projection, shorten/restore, legacy migration.

The gateway is replaced with an in-memory fake implementing the three
operations the core needs; Calendar-shaped dicts are the fixture data.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

JST = ZoneInfo("Asia/Tokyo")
MORNING = datetime(2026, 10, 9, 10, 0, tzinfo=JST)


class FakeGateway:
    """In-memory stand-in for CalendarGateway (fetch_page / fetch / apply_patch)."""

    def __init__(self, events):
        self.by_id = {event["id"]: copy.deepcopy(event) for event in events}
        self.page_args = None
        self.patches = []

    def fetch_page(self, *, time_min, time_max, page_token=None):
        self.page_args = {"timeMin": time_min, "timeMax": time_max, "pageToken": page_token}
        return {"items": [copy.deepcopy(event) for event in self.by_id.values()]}

    def fetch(self, event_id):
        return copy.deepcopy(self.by_id[event_id])

    def apply_patch(self, event_id, body, *, etag=None):
        self.patches.append(
            {"body": copy.deepcopy(body), "etag": etag, "sendUpdates": "none"}
        )
        self.by_id[event_id].update(copy.deepcopy(body))
        return copy.deepcopy(self.by_id[event_id])


def solo_event():
    return {
        "id": "evt-1",
        "etag": '"etag-1"',
        "status": "confirmed",
        "summary": "Deep work",
        "start": {"dateTime": "2026-10-09T09:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "end": {"dateTime": "2026-10-09T12:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "organizer": {"self": True},
        "extendedProperties": {
            "private": {"unrelatedPrivate": "keep-me"},
            "shared": {"unrelatedShared": "keep-me-too"},
        },
    }


def test_day_window_is_tokyo_midnight_and_cancelled_are_hidden(agenda_module):
    dropped = dict(solo_event(), id="gone", status="cancelled")
    gateway = FakeGateway([solo_event(), dropped])
    result = agenda_module.load_agenda(now=MORNING, gateway=gateway)

    assert result["date"] == "2026-10-09"
    assert result["timeZone"] == "Asia/Tokyo"
    assert [row["id"] for row in result["events"]] == ["evt-1"]
    assert gateway.page_args["timeMin"] == "2026-10-09T00:00:00+09:00"
    assert gateway.page_args["timeMax"] == "2026-10-10T00:00:00+09:00"


def test_pagination_follows_next_page_token(agenda_module):
    class TwoPages(FakeGateway):
        def fetch_page(self, *, time_min, time_max, page_token=None):
            if page_token is None:
                return {"items": [dict(solo_event(), id="a")], "nextPageToken": "p2"}
            return {"items": [dict(solo_event(), id="b")]}

    result = agenda_module.load_agenda(now=MORNING, gateway=TwoPages([]))
    assert [row["id"] for row in result["events"]] == ["a", "b"]


def test_projection_never_exposes_description_or_location(agenda_module):
    event = solo_event()
    event["description"] = "private notes"
    event["location"] = "private place"
    result = agenda_module.load_agenda(now=MORNING, gateway=FakeGateway([event]))
    shown = result["events"][0]

    assert set(shown) == {
        "id", "summary", "start", "end", "allDay",
        "state", "hasAttendees", "timeChangeAllowed",
    }
    assert shown["state"] == {"result": None, "keepSlot": None, "updatedAt": None}
    assert shown["hasAttendees"] is False
    assert shown["timeChangeAllowed"] is True
    assert shown["allDay"] is False


def test_releasing_a_solo_event_shortens_it_and_saves_the_original(agenda_module):
    event = solo_event()
    gateway = FakeGateway([event])
    result = agenda_module.write_state(
        "evt-1", "done", False,
        now=datetime(2026, 10, 9, 10, 15, tzinfo=JST), gateway=gateway,
    )

    updated = gateway.by_id["evt-1"]
    private = updated["extendedProperties"]["private"]
    assert updated["end"]["dateTime"] == "2026-10-09T10:15:00+09:00"
    assert updated["end"]["timeZone"] == "Asia/Tokyo"
    assert json.loads(private[agenda_module.KEY_ORIGINAL_END]) == event["end"]
    assert private[agenda_module.KEY_OUTCOME] == "done"
    assert private[agenda_module.KEY_KEEP_SLOT] == "false"
    assert private[agenda_module.KEY_UPDATED_AT] == "2026-10-09T10:15:00+09:00"
    assert private["unrelatedPrivate"] == "keep-me"
    assert updated["extendedProperties"]["shared"] == {"unrelatedShared": "keep-me-too"}
    assert gateway.patches[-1]["sendUpdates"] == "none"
    assert gateway.patches[-1]["etag"] == '"etag-1"'
    assert result["verified"] is True
    assert result["calendarEndChanged"] is True
    assert result["originalEndSaved"] is True
    assert result["calendarEnd"] == "2026-10-09T10:15:00+09:00"
    assert result["timeChangeReason"] is None


def test_an_event_with_guests_keeps_its_times(agenda_module):
    event = solo_event()
    event["attendees"] = [{"email": "guest@example.test", "self": False}]
    gateway = FakeGateway([event])
    result = agenda_module.write_state(
        "evt-1", "interrupted", False,
        now=datetime(2026, 10, 9, 10, 15, tzinfo=JST), gateway=gateway,
    )

    updated = gateway.by_id["evt-1"]
    assert updated["end"] == event["end"]
    assert updated["extendedProperties"]["private"][agenda_module.KEY_OUTCOME] == "interrupted"
    assert "end" not in gateway.patches[-1]["body"]
    assert result["calendarEndChanged"] is False
    assert result["timeChangeReason"] == "shared_or_not_owned"


def test_keeping_the_slot_restores_a_shortened_end(agenda_module):
    event = solo_event()
    original_end = copy.deepcopy(event["end"])
    event["end"] = {"dateTime": "2026-10-09T10:15:00+09:00", "timeZone": "Asia/Tokyo"}
    event["extendedProperties"]["private"].update({
        agenda_module.KEY_ORIGINAL_END: json.dumps(original_end, separators=(",", ":")),
        agenda_module.KEY_KEEP_SLOT: "false",
    })
    gateway = FakeGateway([event])
    result = agenda_module.write_state(
        "evt-1", "done", True,
        now=datetime(2026, 10, 9, 10, 30, tzinfo=JST), gateway=gateway,
    )

    assert gateway.by_id["evt-1"]["end"] == original_end
    assert gateway.by_id["evt-1"]["extendedProperties"]["private"][
        agenda_module.KEY_KEEP_SLOT
    ] == "true"
    assert result["calendarEndChanged"] is True


def test_finish_moment_outside_the_event_does_not_retime(agenda_module):
    gateway = FakeGateway([solo_event()])
    result = agenda_module.write_state(
        "evt-1", "done", False,
        actual_end="2026-10-09T08:00:00+09:00",
        now=datetime(2026, 10, 9, 10, 15, tzinfo=JST), gateway=gateway,
    )
    assert result["calendarEndChanged"] is False
    assert result["timeChangeReason"] == "actual_end_outside_remaining_event_time"
    assert gateway.by_id["evt-1"]["end"]["dateTime"] == "2026-10-09T12:00:00+09:00"


def test_all_day_events_are_never_retimed(agenda_module):
    event = solo_event()
    event["start"] = {"date": "2026-10-09"}
    event["end"] = {"date": "2026-10-10"}
    gateway = FakeGateway([event])
    result = agenda_module.load_agenda(now=MORNING, gateway=gateway)
    assert result["events"][0]["allDay"] is True

    written = agenda_module.write_state(
        "evt-1", "done", False,
        now=datetime(2026, 10, 9, 10, 15, tzinfo=JST), gateway=gateway,
    )
    assert written["timeChangeReason"] == "all_day_event"
    assert gateway.by_id["evt-1"]["end"] == {"date": "2026-10-10"}


def test_offset_less_actual_end_is_rejected(agenda_module):
    with pytest.raises(ValueError, match="timezone"):
        agenda_module.write_state(
            "evt-1", "done", False,
            actual_end="2026-10-09T10:15:00", gateway=FakeGateway([solo_event()]),
        )


def test_cancelled_events_and_bad_inputs_are_refused(agenda_module):
    gateway = FakeGateway([dict(solo_event(), status="cancelled")])
    with pytest.raises(ValueError, match="Cancelled"):
        agenda_module.write_state("evt-1", "done", True, gateway=gateway)
    with pytest.raises(ValueError, match="event_id"):
        agenda_module.write_state("", "done", True, gateway=gateway)
    with pytest.raises(ValueError, match="outcome"):
        agenda_module.write_state("evt-1", "frozen", True, gateway=gateway)
    with pytest.raises(ValueError, match="boolean"):
        agenda_module.write_state("evt-1", "done", "yes", gateway=gateway)


def test_legacy_keys_are_read_and_migrated_on_write(agenda_module):
    event = solo_event()
    original_end = copy.deepcopy(event["end"])
    event["end"] = {"dateTime": "2026-10-09T10:15:00+09:00", "timeZone": "Asia/Tokyo"}
    event["extendedProperties"]["private"].update({
        "hermesAgendaOutcome": "interrupted",
        "hermesAgendaKeepSlot": "false",
        "hermesAgendaUpdatedAt": "2026-10-09T10:15:00+09:00",
        "hermesAgendaOriginalEnd": json.dumps(original_end, separators=(",", ":")),
    })
    gateway = FakeGateway([event])

    listed = agenda_module.load_agenda(now=MORNING, gateway=gateway)
    assert listed["events"][0]["state"] == {
        "result": "interrupted",
        "keepSlot": False,
        "updatedAt": "2026-10-09T10:15:00+09:00",
    }

    result = agenda_module.write_state(
        "evt-1", "done", True,
        now=datetime(2026, 10, 9, 10, 30, tzinfo=JST), gateway=gateway,
    )
    updated = gateway.by_id["evt-1"]
    private = updated["extendedProperties"]["private"]
    assert updated["end"] == original_end          # legacy saved end restored it
    assert result["calendarEndChanged"] is True
    assert private[agenda_module.KEY_OUTCOME] == "done"
    assert json.loads(private[agenda_module.KEY_ORIGINAL_END]) == original_end
    for legacy_key in (
        "hermesAgendaOutcome", "hermesAgendaKeepSlot",
        "hermesAgendaUpdatedAt", "hermesAgendaOriginalEnd",
    ):
        assert legacy_key not in private           # migrated away


def test_naive_now_is_rejected(agenda_module):
    with pytest.raises(ValueError, match="timezone"):
        agenda_module.load_agenda(
            now=datetime(2026, 10, 9, 10, 0), gateway=FakeGateway([])
        )
