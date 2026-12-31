"""Offline tests for US Treasury parsing, spread maths, date handling and caching."""

from __future__ import annotations

import json

import pytest
from conftest import (
    CLOCK,
    FakeHttp,
    fixture_text,
    submodule,
    text_response,
    treasury_csv_route,
    treasury_xml_route,
)
from hermes_sdk.testing import FakeServices

INVERTED_XML = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices"
      xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata">
  <entry><content type="application/xml"><m:properties>
    <d:NEW_DATE m:type="Edm.DateTime">2026-12-31T00:00:00</d:NEW_DATE>
    <d:BC_3MONTH m:type="Edm.Double">4.60</d:BC_3MONTH>
    <d:BC_2YEAR m:type="Edm.Double">4.50</d:BC_2YEAR>
    <d:BC_10YEAR m:type="Edm.Double">4.00</d:BC_10YEAR>
  </m:properties></content></entry>
</feed>
"""


def test_parse_treasury_xml_fixture(plugin_module):
    treasury = submodule("treasury")
    rows = treasury.parse_treasury_xml(fixture_text("treasury_curve_202612.xml"))
    assert [row["date"] for row in rows] == [
        "2026-12-24",
        "2026-12-28",
        "2026-12-29",
        "2026-12-30",
        "2026-12-31",
    ]
    latest = rows[-1]["maturities"]
    assert latest["3m"] == pytest.approx(4.46)
    assert latest["2y"] == pytest.approx(4.98)
    assert latest["10y"] == pytest.approx(5.21)
    assert latest["30y"] == pytest.approx(5.59)
    assert set(treasury.MATURITY_KEYS) <= set(latest)
    assert latest["1m"] == pytest.approx(4.37)
    assert latest["1.5m"] == pytest.approx(4.42)


def test_parse_treasury_csv_fixture_matches_xml(plugin_module):
    treasury = submodule("treasury")
    rows = treasury.parse_treasury_csv(fixture_text("treasury_curve_2026.csv"))
    assert [row["date"] for row in rows] == [
        "2026-12-24",
        "2026-12-28",
        "2026-12-29",
        "2026-12-30",
        "2026-12-31",
    ]
    latest = rows[-1]["maturities"]
    assert latest["10y"] == pytest.approx(5.21)
    assert latest["2y"] == pytest.approx(4.98)
    assert latest["3m"] == pytest.approx(4.46)


def test_parse_treasury_csv_rejects_body_without_date_column(plugin_module):
    treasury = submodule("treasury")
    with pytest.raises(ValueError):
        treasury.parse_treasury_csv("<html>not a csv</html>")


def test_build_curve_spreads_and_source(plugin_module):
    treasury = submodule("treasury")
    rows = treasury.parse_treasury_xml(fixture_text("treasury_curve_202612.xml"))
    curve = treasury.build_curve(rows[-1], fetched_at="2026-12-31T21:00:00Z")
    assert curve["status"] == "ok"
    assert curve["as_of"] == "2026-12-31"
    assert curve["requested_date"] is None
    assert curve["exact_match"] is None
    assert curve["source"] == "us_treasury"
    assert "Treasury" in curve["source_name"]
    assert curve["delay"] == "eod"
    assert curve["spreads"]["10y_2y"]["value"] == pytest.approx(0.23)
    assert curve["spreads"]["10y_2y"]["inverted"] is False
    assert curve["spreads"]["10y_3m"]["value"] == pytest.approx(0.75)
    assert curve["spreads"]["10y_3m"]["inverted"] is False
    assert curve["inversion_flag"] is False
    assert curve["fetched_at"] == "2026-12-31T21:00:00Z"


def test_build_curve_flags_an_inverted_curve(plugin_module):
    treasury = submodule("treasury")
    rows = treasury.parse_treasury_xml(INVERTED_XML)
    curve = treasury.build_curve(rows[0])
    assert curve["spreads"]["10y_2y"]["value"] == pytest.approx(-0.50)
    assert curve["spreads"]["10y_2y"]["inverted"] is True
    assert curve["spreads"]["10y_3m"]["value"] == pytest.approx(-0.60)
    assert curve["spreads"]["10y_3m"]["inverted"] is True
    assert curve["inversion_flag"] is True
    # Maturities Treasury did not publish for this trimmed row stay null.
    assert curve["maturities"]["1m"] is None
    assert curve["maturities"]["30y"] is None


def test_latest_yield_curve_uses_xml_and_reports_as_of(plugin_module, build_service):
    service, http, _ = build_service([treasury_xml_route()])
    curve = service.yield_curve()
    assert curve["status"] == "ok"
    assert curve["as_of"] == "2026-12-31"
    assert curve["maturities"]["10y"] == pytest.approx(5.21)
    assert curve["spreads"]["10y_2y"]["value"] == pytest.approx(0.23)
    assert curve["fetched_at"] == "2026-12-31T21:00:00Z"
    assert http.count("field_tdr_date_value_month=202612") == 1
    assert http.requests[0]["url"].startswith(
        "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
    )
    assert "api_key" not in json.dumps(curve)


def test_yield_curve_for_exact_date(plugin_module, build_service):
    service, http, _ = build_service([treasury_xml_route()])
    curve = service.yield_curve("2026-12-30")
    assert curve["as_of"] == "2026-12-30"
    assert curve["requested_date"] == "2026-12-30"
    assert curve["exact_match"] is True
    assert curve["maturities"]["10y"] == pytest.approx(5.06)
    assert curve["spreads"]["10y_2y"]["value"] == pytest.approx(0.23)
    assert "field_tdr_date_value_month=202612" in http.requests[0]["url"]


def test_yield_curve_for_weekend_falls_back_to_prior_business_day(plugin_module, build_service):
    service, _, _ = build_service([treasury_xml_route()])
    curve = service.yield_curve("2026-12-27")  # Sunday
    assert curve["requested_date"] == "2026-12-27"
    assert curve["as_of"] == "2026-12-24"
    assert curve["exact_match"] is False
    assert any("2026-12-27" in note and "2026-12-24" in note for note in curve["notes"])
    assert curve["maturities"]["10y"] == pytest.approx(5.04)


def test_yield_curve_for_christmas_falls_back_to_prior_business_day(plugin_module, build_service):
    service, _, _ = build_service([treasury_xml_route()])
    curve = service.yield_curve("2026-12-25")
    assert curve["as_of"] == "2026-12-24"
    assert curve["exact_match"] is False


def test_yield_curve_rejects_future_and_bad_dates(plugin_module, build_service):
    service, http, _ = build_service([treasury_xml_route()])
    with pytest.raises(ValueError) as future:
        service.yield_curve("2027-01-04")
    assert "future" in str(future.value)
    with pytest.raises(ValueError):
        service.yield_curve("2026-13-40")
    with pytest.raises(ValueError):
        service.yield_curve("30/12/2026")
    with pytest.raises(ValueError):
        service.yield_curve("1980-01-02")
    assert http.requests == []


def test_latest_yield_curve_falls_back_to_csv_when_xml_fails(plugin_module, build_service):
    routes = [
        ("GET", "interest-rates/pages/xml", text_response("upstream error", 503)),
        treasury_csv_route(),
    ]
    service, http, _ = build_service(routes)
    curve = service.yield_curve()
    assert curve["as_of"] == "2026-12-31"
    assert curve["maturities"]["10y"] == pytest.approx(5.21)
    assert http.count("pages/xml") == 2  # current month + previous month
    assert http.count("daily-treasury-rates.csv/2026") == 1


def test_yield_curve_raises_when_both_treasury_endpoints_fail(plugin_module, build_service):
    routes = [
        ("GET", "interest-rates/pages/xml", text_response("upstream error", 503)),
        ("GET", "daily-treasury-rates.csv", text_response("upstream error", 503)),
    ]
    service, _, _ = build_service(routes)
    with pytest.raises(Exception) as info:
        service.yield_curve()
    text = str(info.value)
    assert "US Treasury" in text
    assert "503" in text


def test_yield_curve_reports_unparseable_xml(plugin_module, build_service):
    routes = [
        ("GET", "interest-rates/pages/xml", text_response("<html>not xml", 200, "text/html")),
        treasury_csv_route(),
    ]
    service, _, _ = build_service(routes)
    # Broken XML falls through to the yearly CSV rather than crashing the request.
    curve = service.yield_curve()
    assert curve["as_of"] == "2026-12-31"


def test_yield_curve_uses_cached_rows_within_ttl(plugin_module, build_service):
    clock = {"now": CLOCK}
    service, http, _ = build_service(
        [treasury_xml_route()], clock=lambda: clock["now"]
    )
    first = service.yield_curve()
    second = service.yield_curve()
    assert first["as_of"] == second["as_of"] == "2026-12-31"
    assert http.count("pages/xml") == 1
    clock["now"] = CLOCK + 3600  # beyond the 900 s default TTL
    third = service.yield_curve()
    assert third["as_of"] == "2026-12-31"
    assert http.count("pages/xml") >= 2


def test_yield_curve_cache_ttl_zero_disables_caching(plugin_module, build_service):
    service, http, _ = build_service(
        [treasury_xml_route()], settings={"cache_ttl_seconds": 0}
    )
    service.yield_curve()
    service.yield_curve()
    assert http.count("pages/xml") == 2


def test_yield_curve_works_when_cache_path_is_denied(plugin_module, tmp_path):
    service_mod = submodule("macro_service")
    http = FakeHttp([treasury_xml_route()])
    fake_services = FakeServices(profile_home=tmp_path, http=http)
    cache_file = fake_services.data_dir / "macro-cache.sqlite3"
    # Deny the exact cache file the service will compute from this FakeServices' data_dir.
    fake_services.policy._denied_reads = frozenset({str(cache_file)})
    fake_services.policy._denied_writes = frozenset({str(cache_file)})
    services = fake_services.to_services()
    service = service_mod.MacroService(services, clock=lambda: CLOCK)
    first = service.yield_curve()
    second = service.yield_curve()
    assert first["as_of"] == second["as_of"] == "2026-12-31"
    assert http.count("pages/xml") == 2  # no cache reads or writes happened
    # And no cache database was created underneath the denied path.
    assert not cache_file.exists()
    fake_services.dispose()


def test_treasury_request_has_no_key_and_uses_sdk_http(plugin_module, build_service):
    service, http, _ = build_service([treasury_xml_route()])
    service.yield_curve()
    request = http.requests[0]
    assert request["method"] == "GET"
    assert "api_key" not in request["url"]
    assert request["headers"]["User-Agent"].startswith("EvaMacroData/")
    assert request["timeout"] == 20.0
