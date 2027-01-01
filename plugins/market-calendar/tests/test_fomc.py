"""Offline parser tests for the Federal Reserve FOMC calendar (trimmed live fixture)."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import fixture_text, submodule


@pytest.fixture(scope="module")
def fomc(plugin_module):
    return submodule("fomc")


def test_parse_live_trimmed_fixture(fomc):
    meetings = fomc.parse_fomc_calendars(
        fixture_text("fomc_calendars.html")
    )
    assert len(meetings) == 25
    by_start = {meeting["start_date"]: meeting for meeting in meetings}
    # 2027 (upcoming) panel
    jan = by_start["2027-01-26"]
    assert jan["end_date"] == "2027-01-27"
    assert jan["label"] == "January 26-27, 2027"
    assert jan["sep"] is False
    assert jan["statement_url"] is None and jan["minutes_url"] is None
    assert by_start["2027-03-16"]["sep"] is True
    assert by_start["2027-06-08"]["sep"] is True
    assert by_start["2027-09-14"]["sep"] is True
    assert by_start["2027-11-16"]["sep"] is True
    assert by_start["2027-10-26"]["note"] == "Monetary Policy Strategy Meeting"


def test_parse_past_meeting_links_and_minutes(fomc):
    meetings = fomc.parse_fomc_calendars(fixture_text("fomc_calendars.html"))
    by_start = {meeting["start_date"]: meeting for meeting in meetings}
    jan26 = by_start["2026-01-27"]
    assert jan26["label"] == "January 27-28, 2026"
    assert jan26["statement_url"] == (
        "https://www.federalreserve.gov/newsevents/pressreleases/monetary20260128a.htm"
    )
    assert jan26["statement_pdf_url"] == (
        "https://www.federalreserve.gov/monetarypolicy/files/monetary20260128a1.pdf"
    )
    assert jan26["implementation_note_url"] == (
        "https://www.federalreserve.gov/newsevents/pressreleases/monetary20260128a1.htm"
    )
    assert jan26["press_conference_url"] == (
        "https://www.federalreserve.gov/monetarypolicy/fomcpressconf20260128.htm"
    )
    assert jan26["longer_run_goals_url"] == (
        "https://www.federalreserve.gov/newsevents/pressreleases/monetary20260128b.htm"
    )
    assert jan26["minutes_url"] == (
        "https://www.federalreserve.gov/monetarypolicy/fomcminutes20260128.htm"
    )
    assert jan26["minutes_pdf_url"] == (
        "https://www.federalreserve.gov/monetarypolicy/files/fomcminutes20260128.pdf"
    )
    assert jan26["minutes_released"] == "2026-02-18"
    assert by_start["2026-12-08"]["minutes_released"] == "2026-12-30"


def test_parse_notation_vote_and_projection_materials(fomc):
    meetings = fomc.parse_fomc_calendars(fixture_text("fomc_calendars.html"))
    by_start = {meeting["start_date"]: meeting for meeting in meetings}
    notation = by_start["2025-08-22"]
    assert notation["start_date"] == notation["end_date"] == "2025-08-22"
    assert notation["note"] == "notation vote"
    assert notation["statement_url"] is None
    assert notation["longer_run_goals_url"] == (
        "https://www.federalreserve.gov/newsevents/pressreleases/monetary20250822a.htm"
    )
    # March 2025 was a SEP meeting with projection materials.
    march = by_start["2025-03-18"]
    assert march["sep"] is True
    assert march["projection_materials_url"] is not None
    assert march["projection_materials_pdf_url"] is not None


def test_parse_cross_month_meeting_date(fomc):
    start, end, sep, note = fomc.parse_meeting_dates(2024, "Apr/May", "30-1")
    assert start == date(2024, 4, 30)
    assert end == date(2024, 5, 1)
    assert sep is False and note is None
    assert fomc.format_label(start, end) == "April 30 - May 1, 2024"

    start, end, sep, note = fomc.parse_meeting_dates(2023, "Jan/Feb", "31-1")
    assert start == date(2023, 1, 31)
    assert end == date(2023, 2, 1)
    assert sep is False

    start, end, sep, note = fomc.parse_meeting_dates(2025, "August", "22 (notation vote)")
    assert start == end == date(2025, 8, 22)
    assert note == "notation vote"


def test_parse_meeting_date_cross_year_and_single_day(fomc):
    start, end, sep, note = fomc.parse_meeting_dates(2026, "December", "30-2*")
    assert start == date(2026, 12, 30)
    assert end == date(2027, 1, 2)
    assert sep is True
    start, end, _, _ = fomc.parse_meeting_dates(2027, "January", "17")
    assert start == end == date(2027, 1, 17)


def test_parse_meeting_dates_rejects_bad_input(fomc):
    with pytest.raises(fomc.FomcParseError):
        fomc.parse_meeting_dates(2027, "Smarch", "1-2")
    with pytest.raises(fomc.FomcParseError):
        fomc.parse_meeting_dates(2027, "January", "no-day")
    with pytest.raises(fomc.FomcParseError):
        fomc.parse_meeting_dates(2027, "February", "30-31")


def test_parse_empty_or_unrecognised_page_raises(fomc):
    with pytest.raises(fomc.FomcParseError):
        fomc.parse_fomc_calendars("<html><body><p>nothing here</p></body></html>")
    with pytest.raises(fomc.FomcParseError):
        fomc.parse_fomc_calendars("")


def test_parse_relative_links_are_made_absolute(fomc):
    html = (
        '<div class="panel panel-default">'
        '<h4><a id="1">2027 FOMC Meetings</a></h4>'
        '<div class="row fomc-meeting">'
        '<div class="fomc-meeting__month"><strong>January</strong></div>'
        '<div class="fomc-meeting__date">26-27</div>'
        '<a href="/newsevents/pressreleases/monetary20270127a.htm">HTML</a>'
        '<div class="fomc-meeting__minutes">'
        '<a href="/monetarypolicy/fomcminutes20270127.htm">HTML</a>'
        ' (Released February 17, 2027)'
        "</div></div></div>"
    )
    meetings = fomc.parse_fomc_calendars(html)
    assert meetings[0]["statement_url"].startswith("https://www.federalreserve.gov/")
    assert meetings[0]["minutes_url"] == (
        "https://www.federalreserve.gov/monetarypolicy/fomcminutes20270127.htm"
    )
    assert meetings[0]["minutes_released"] == "2027-02-17"
    assert meetings[0]["sep"] is False
