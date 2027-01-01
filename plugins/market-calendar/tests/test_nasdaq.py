"""Offline parser tests for the Nasdaq earnings/dividends/quote payloads."""

from __future__ import annotations

import pytest

from conftest import fixture_json, fixture_text, submodule


@pytest.fixture(scope="module")
def nasdaq(plugin_module):
    return submodule("nasdaq")


def test_parse_earnings_fixture(nasdaq):
    parsed = nasdaq.parse_earnings(
        fixture_text("nasdaq_earnings_2027-01-28.json"), "2027-01-28"
    )
    assert parsed["date"] == "2027-01-28"
    assert parsed["as_of"] == "Thu, Jan 28, 2027"
    rows = parsed["rows"]
    assert len(rows) == 12
    ge = rows[0]
    assert ge["symbol"] == "GE"
    assert ge["name"] == "GE Aerospace"
    assert ge["market_cap"] == 363150868000
    assert ge["market_cap_display"] == "$363,150,868,000"
    assert ge["eps_forecast"] == pytest.approx(2.03)
    assert ge["eps_forecast_display"] == "$2.03"
    assert ge["eps_estimate_count"] == 6
    assert ge["time_of_day"] is None
    assert ge["time_raw"] == "time-not-supplied"
    assert ge["fiscal_quarter_ending"] == "Dec/2026"
    assert ge["last_year_eps"] == pytest.approx(1.57)
    assert ge["last_year_report_date"] == "2026-01-22"
    by_symbol = {row["symbol"]: row for row in rows}
    assert by_symbol["TMUS"]["time_of_day"] == "after-hours"
    assert by_symbol["VLO"]["time_of_day"] == "pre-market"
    assert by_symbol["VLO"]["eps_forecast"] == pytest.approx(16.98)


def test_parse_earnings_empty_forecasts(nasdaq):
    parsed = nasdaq.parse_earnings(
        fixture_text("nasdaq_earnings_2027-01-04.json"), "2027-01-04"
    )
    rows = parsed["rows"]
    assert len(rows) == 6
    htt = rows[0]
    assert htt["symbol"] == "HTT"
    assert htt["eps_forecast"] is None
    assert htt["eps_estimate_count"] is None
    assert htt["market_cap"] == 226713920
    assert htt["time_of_day"] is None


def test_parse_dividends_fixture(nasdaq):
    parsed = nasdaq.parse_dividends(
        fixture_text("nasdaq_dividends_2027-01-14.json"), "2027-01-14"
    )
    assert parsed["as_of"] == "Thu, Jan 14, 2027"
    rows = parsed["rows"]
    assert len(rows) == 9
    jout = next(row for row in rows if row["symbol"] == "JOUT")
    assert jout["name"] == "Johnson Outdoors Inc. Class A Common Stock"
    assert jout["ex_date"] == "2027-01-14"
    assert jout["record_date"] == "2027-01-14"
    assert jout["pay_date"] == "2027-01-28"
    assert jout["announcement_date"] == "2026-12-03"
    assert jout["dividend"] == pytest.approx(0.33)
    assert jout["annual_dividend_indicated"] == pytest.approx(1.32)
    assert jout["yield"] is None
    assert jout["yield_source"] is None
    chad = next(row for row in rows if row["symbol"] == "CHAD")
    assert chad["dividend"] == pytest.approx(0.00614)
    assert chad["pay_date"] == "2027-01-15"


def test_parse_quote_dividends_fixture(nasdaq):
    parsed = nasdaq.parse_quote_dividends(
        fixture_text("nasdaq_quote_dividends_JOUT.json")
    )
    assert parsed["yield"] == pytest.approx(5.12)
    assert parsed["annual_dividend"] == pytest.approx(1.32)
    assert parsed["ex_dividend_date"] == "2026-10-09"
    assert parsed["dividend_payment_date"] == "2026-10-23"


def test_parse_quote_dividends_na_yield(nasdaq):
    payload = '{"data":{"yield":"N/A","annualizedDividend":"N/A"},"status":{"rCode":200}}'
    parsed = nasdaq.parse_quote_dividends(payload)
    assert parsed["yield"] is None
    assert parsed["annual_dividend"] is None


def test_parse_money_and_dates(nasdaq):
    assert nasdaq.parse_money("$363,150,868,000") == 363150868000
    assert nasdaq.parse_money("$2.03") == pytest.approx(2.03)
    assert nasdaq.parse_money("($0.10)") == pytest.approx(-0.10)
    assert nasdaq.parse_money("N/A") is None
    assert nasdaq.parse_money("") is None
    assert nasdaq.parse_int("13") == 13
    assert nasdaq.parse_int("N/A") is None
    assert nasdaq.parse_nasdaq_date("1/14/2027") == "2027-01-14"
    assert nasdaq.parse_nasdaq_date("12/15/2026") == "2026-12-15"
    assert nasdaq.parse_nasdaq_date("N/A") is None
    assert nasdaq.parse_nasdaq_date("nonsense") is None


def test_normalize_time_of_day(nasdaq):
    assert nasdaq.normalize_time_of_day("time-pre-market") == ("pre-market", "time-pre-market")
    assert nasdaq.normalize_time_of_day("time-after-hours") == ("after-hours", "time-after-hours")
    assert nasdaq.normalize_time_of_day("time-during-market") == (
        "during-market",
        "time-during-market",
    )
    assert nasdaq.normalize_time_of_day("time-not-supplied") == (None, "time-not-supplied")
    assert nasdaq.normalize_time_of_day("") == (None, "")


def test_headers_are_browser_like(nasdaq):
    headers = nasdaq.nasdaq_headers("earnings")
    assert "Mozilla/5.0" in headers["User-Agent"] and "Chrome/" in headers["User-Agent"]
    assert headers["Accept"] == "application/json, text/plain, */*"
    assert headers["Origin"] == "https://www.nasdaq.com"
    assert "earnings" in headers["Referer"]
    assert "dividends" in nasdaq.nasdaq_headers("dividends")["Referer"]
    assert "Sec-Fetch-Mode" in headers


def test_parse_errors(nasdaq):
    with pytest.raises(nasdaq.NasdaqError) as excinfo:
        nasdaq.parse_earnings("not json", "2027-01-28")
    assert excinfo.value.reason == "parse"
    with pytest.raises(nasdaq.NasdaqError) as excinfo:
        nasdaq.parse_earnings('{"data": null, "status": {"rCode": 500}}', "2027-01-28")
    assert excinfo.value.reason == "unavailable"
    with pytest.raises(nasdaq.NasdaqError) as excinfo:
        nasdaq.parse_earnings('{"data": null, "message": "No data", "status": {"rCode": 200}}', "2027-01-28")
    assert excinfo.value.reason == "no_data"
    with pytest.raises(nasdaq.NasdaqError):
        nasdaq.parse_dividends('{"data": {"calendar": {"rows": "bad"}}, "status": {"rCode": 200}}', "2027-01-14")


def test_symbol_validation_and_quote_url(nasdaq):
    assert nasdaq.symbol_allowed("JOUT")
    assert nasdaq.symbol_allowed("BRK.B")
    assert nasdaq.symbol_allowed("^GSPC")
    assert not nasdaq.symbol_allowed("")
    assert not nasdaq.symbol_allowed("AB CD")
    assert not nasdaq.symbol_allowed("A" * 20)
    assert nasdaq.quote_url("jout").endswith("/quote/JOUT/dividends?assetclass=stocks")
