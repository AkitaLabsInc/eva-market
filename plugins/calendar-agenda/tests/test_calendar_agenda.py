"""Agenda service tests: Tokyo-midnight windowing, pagination and two-axis state semantics."""

from __future__ import annotations

import copy
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

JST = ZoneInfo("Asia/Tokyo")


class FakeAPI:
    """The CalendarClient surface the service depends on, without any transport."""

    def __init__(self, events):
        self.events_by_id = {event["id"]: copy.deepcopy(event) for event in events}
        self.list_args = None
        self.patches = []

    def list_events(self, *, time_min, time_max, page_token=None):
        self.list_args = {"timeMin": time_min, "timeMax": time_max, "pageToken": page_token}
        return {"items": [copy.deepcopy(event) for event in self.events_by_id.values()]}

    def get_event(self, event_id):
        return copy.deepcopy(self.events_by_id[event_id])

    def patch_event(self, event_id, body, *, etag=None, send_updates="none"):
        self.patches.append({"body": copy.deepcopy(body), "etag": etag, "sendUpdates": send_updates})
        self.events_by_id[event_id].update(copy.deepcopy(body))
        return copy.deepcopy(self.events_by_id[event_id])


def _personal_event():
    return {
        "id": "personal-1",
        "etag": '"etag-1"',
        "status": "confirmed",
        "summary": "制作時間",
        "start": {"dateTime": "2026-10-09T09:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "end": {"dateTime": "2026-10-09T12:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "organizer": {"self": True},
        "extendedProperties": {"private": {"otherPrivate": "keep-me"}, "shared": {"otherShared": "keep-me-too"}},
    }


def test_list_today_uses_tokyo_midnight_and_hides_cancelled_items(service_module):
    event = _personal_event()
    cancelled = dict(event, id="cancelled", status="cancelled")
    api = FakeAPI([event, cancelled])
    result = service_module.list_today_events(now=datetime(2026, 10, 9, 10, tzinfo=JST), api=api)

    assert result["date"] == "2026-10-09"
    assert result["timeZone"] == "Asia/Tokyo"
    assert [item["id"] for item in result["events"]] == ["personal-1"]
    assert api.list_args["timeMin"] == "2026-10-09T00:00:00+09:00"
    assert api.list_args["timeMax"] == "2026-10-10T00:00:00+09:00"


def test_list_today_follows_page_tokens(service_module):
    class PagedAPI(FakeAPI):
        def list_events(self, *, time_min, time_max, page_token=None):
            if page_token is None:
                return {"items": [dict(_personal_event(), id="a")], "nextPageToken": "p2"}
            return {"items": [dict(_personal_event(), id="b")]}

    result = service_module.list_today_events(now=datetime(2026, 10, 9, 10, tzinfo=JST), api=PagedAPI([]))
    assert [item["id"] for item in result["events"]] == ["a", "b"]


def test_event_projection_omits_descriptions_and_locations(service_module):
    event = _personal_event()
    event["description"] = "secret notes"
    event["location"] = "secret address"
    api = FakeAPI([event])
    result = service_module.list_today_events(now=datetime(2026, 10, 9, 10, tzinfo=JST), api=api)
    shown = result["events"][0]
    assert "description" not in shown and "location" not in shown
    assert set(shown) == {"id", "summary", "start", "end", "allDay", "state", "hasAttendees", "timeChangeAllowed"}


def test_personal_event_shortens_and_saves_exact_original_end(service_module):
    event = _personal_event()
    api = FakeAPI([event])
    now = datetime(2026, 10, 9, 10, 15, tzinfo=JST)
    result = service_module.set_event_state("personal-1", "done", False, now=now, api=api)
    updated = api.events_by_id["personal-1"]
    private = updated["extendedProperties"]["private"]

    assert updated["end"]["dateTime"] == "2026-10-09T10:15:00+09:00"
    assert json.loads(private[service_module.ORIGINAL_END_KEY]) == event["end"]
    assert private[service_module.OUTCOME_KEY] == "done"
    assert private[service_module.KEEP_SLOT_KEY] == "false"
    assert updated["extendedProperties"]["shared"] == {"otherShared": "keep-me-too"}
    assert api.patches[-1]["sendUpdates"] == "none"
    assert api.patches[-1]["etag"] == '"etag-1"'
    assert api.patches[-1]["body"]["end"]["dateTime"] == "2026-10-09T10:15:00+09:00"
    assert result["verified"] is True
    assert result["calendarEndChanged"] is True
    assert result["originalEndSaved"] is True


def test_guest_event_only_changes_private_state(service_module):
    event = _personal_event()
    event["attendees"] = [{"email": "guest@example.test", "self": False}]
    api = FakeAPI([event])
    result = service_module.set_event_state(
        "personal-1", "interrupted", False,
        now=datetime(2026, 10, 9, 10, 15, tzinfo=JST),
        api=api,
    )

    updated = api.events_by_id["personal-1"]
    assert updated["end"] == event["end"]
    assert updated["extendedProperties"]["private"][service_module.OUTCOME_KEY] == "interrupted"
    assert "end" not in api.patches[-1]["body"]
    assert result["calendarEndChanged"] is False
    assert result["timeChangeReason"] == "shared_or_not_owned"


def test_retained_slot_restores_previously_shortened_end(service_module):
    event = _personal_event()
    original_end = copy.deepcopy(event["end"])
    event["end"] = {"dateTime": "2026-10-09T10:15:00+09:00", "timeZone": "Asia/Tokyo"}
    event["extendedProperties"]["private"].update({
        service_module.ORIGINAL_END_KEY: json.dumps(original_end, separators=(",", ":")),
        service_module.KEEP_SLOT_KEY: "false",
    })
    api = FakeAPI([event])

    result = service_module.set_event_state(
        "personal-1", "done", True,
        now=datetime(2026, 10, 9, 10, 30, tzinfo=JST),
        api=api,
    )

    updated = api.events_by_id["personal-1"]
    assert updated["end"] == original_end
    assert updated["extendedProperties"]["private"][service_module.KEEP_SLOT_KEY] == "true"
    assert result["calendarEndChanged"] is True


def test_naive_actual_end_is_rejected(service_module):
    api = FakeAPI([_personal_event()])
    with pytest.raises(ValueError, match="timezone"):
        service_module.set_event_state(
            "personal-1", "done", False,
            actual_end="2026-10-09T10:15:00",
            api=api,
        )


def test_cancelled_event_refuses_state_and_inputs_are_validated(service_module):
    api = FakeAPI([dict(_personal_event(), status="cancelled")])
    with pytest.raises(ValueError, match="Cancelled"):
        service_module.set_event_state("personal-1", "done", True, api=api)
    with pytest.raises(ValueError, match="event_id"):
        service_module.set_event_state("", "done", True, api=api)
    with pytest.raises(ValueError, match="outcome"):
        service_module.set_event_state("personal-1", "frozen", True, api=api)
    with pytest.raises(ValueError, match="boolean"):
        service_module.set_event_state("personal-1", "done", "yes", api=api)
