"""Offline tests for FRED release-date parsing, friendly labels and error mapping."""

from __future__ import annotations

import json

import pytest

from conftest import FRED_KEY, fixture_json, submodule


@pytest.fixture(scope="module")
def fred(plugin_module):
    return submodule("fred")


def test_fixture_envelope_parses_real_2027_dates(fred):
    rows = fred.parse_release_dates(fixture_json("fred_releases_dates_2027.json"))
    assert len(rows) == 92
    labels = {row["label"] for row in rows}
    assert {"CPI", "PPI", "JOBS", "FOMC", "GDP", "PCE", "JOLTS", "IMPORT_EXPORT_PRICES"} <= labels
    join = next(row for row in rows if row["date"] == "2027-01-08")
    assert join["release_id"] == 50
    assert join["release_name"] == "Employment Situation"
    assert join["label"] == "JOBS"
    assert join["category"] == "employment"
    cpi = [row for row in rows if row["label"] == "CPI"]
    assert len(cpi) == 12
    assert cpi[0]["date"] == "2027-01-13"
    fomc_dates = [row["date"] for row in rows if row["label"] == "FOMC"]
    assert "2027-01-27" in fomc_dates and "2027-11-17" in fomc_dates


def test_classify_release_by_id_and_name(fred):
    assert fred.classify_release(10, "Whatever") == {"label": "CPI", "category": "inflation"}
    assert fred.classify_release(46, "x")["label"] == "PPI"
    assert fred.classify_release(50, "x")["category"] == "employment"
    assert fred.classify_release(101, "x")["label"] == "FOMC"
    assert fred.classify_release(192, "x")["label"] == "JOLTS"
    assert fred.classify_release(9, "x")["label"] == "RETAIL"
    assert fred.classify_release(180, "x")["label"] == "CLAIMS"
    assert fred.classify_release(51, "x")["label"] == "TRADE"
    # Unknown ids still get a label from the name when it is a known release.
    assert fred.classify_release(9999, "Consumer Price Index")["label"] == "CPI"
    assert fred.classify_release(9999, "Some Regional Survey") == {
        "label": None,
        "category": "other",
    }


def test_resolve_alias_and_filter(fred):
    assert fred.resolve_alias("cpi") == "CPI"
    assert fred.resolve_alias("JOBS") == "JOBS"
    assert fred.resolve_alias("employment situation") == "JOBS"
    assert fred.resolve_alias("FOMC") == "FOMC"
    assert fred.resolve_alias("nonsense") is None
    rows = fred.parse_release_dates(fixture_json("fred_releases_dates_2027.json"))
    cpi = [row for row in rows if fred.matches_filter(row, "cpi")]
    assert len(cpi) == 12
    jobs = [row for row in rows if fred.matches_filter(row, "jobs")]
    assert len(jobs) == 12
    assert all(row["label"] == "JOBS" for row in jobs)
    by_id = [row for row in rows if fred.matches_filter(row, "50")]
    assert len(by_id) == 12
    by_name = [row for row in rows if fred.matches_filter(row, "consumer price")]
    assert len(by_name) == 12
    assert not [row for row in rows if fred.matches_filter(row, "no-such-release")]


def test_parse_release_dates_rejects_error_envelope(fred):
    with pytest.raises(fred.FredError) as excinfo:
        fred.parse_release_dates(
            {"error_code": 400, "error_message": "Bad Request. api_key is not valid"}
        )
    assert excinfo.value.reason == "bad_request"
    with pytest.raises(fred.FredError) as excinfo:
        fred.parse_release_dates({"not": "an envelope"})
    assert excinfo.value.reason == "parse"
    with pytest.raises(fred.FredError):
        fred.parse_release_dates("not a dict")


def test_parse_release_dates_rejects_bad_date_and_skips_unusable_rows(fred):
    bad_date = {
        "release_dates": [
            {"release_id": 50, "release_name": "Employment Situation", "release_date": "not-a-date"},
        ]
    }
    with pytest.raises(fred.FredError) as excinfo:
        fred.parse_release_dates(bad_date)
    assert excinfo.value.reason == "parse"

    payload = {
        "release_dates": [
            {"release_id": 10, "release_name": "Consumer Price Index", "release_date": "2027-01-13"},
            {"release_id": "x", "release_name": "Bad id", "release_date": "2027-01-14"},
            "not a dict",
            {"release_id": 46, "release_name": "", "release_date": "2027-01-15"},
        ]
    }
    rows = fred.parse_release_dates(payload)
    assert [(row["release_id"], row["label"]) for row in rows] == [(10, "CPI")]


def test_error_from_response_scrubs_key_and_maps_reasons(fred):
    key = "abcdefghijklmnopqrstuvwxyz123456"
    body = json.dumps(
        {
            "error_code": 400,
            "error_message": (
                "Bad Request.  The value for variable api_key is not a 32 character "
                "alpha-numeric lower-case string."
            ),
        }
    )
    err = fred.error_from_response(400, body, key)
    assert err.reason == "invalid_api_key"
    assert key not in str(err) and "api_key=[REDACTED]" not in str(err)
    assert "EVA_FINANCE_FRED_API_KEY" in str(err)

    err = fred.error_from_response(429, "slow down", key)
    assert err.reason == "rate_limited"
    err = fred.error_from_response(503, "", key)
    assert err.reason == "unavailable"
    err = fred.error_from_response(400, json.dumps({"error_code": 400, "error_message": "bad limit"}), key)
    assert err.reason == "bad_request"
    err = fred.error_from_response(400, f"failed for api_key={key}&limit=2", key)
    assert key not in str(err)
    assert err.reason == "bad_request"


def test_scrub_secret(fred):
    key = "secret-key-value"
    text = f"url?api_key={key}&file_type=json and key {key}"
    scrubbed = fred.scrub_secret(text, key)
    assert key not in scrubbed
    assert "api_key=[REDACTED]" in scrubbed
    assert "[REDACTED]" in scrubbed
