"""USCG Notice: NWS marine alerts, USCG recalls, NAVCEN LNM XML and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from uscg_notice_test_support import ROOT, load_package, submodule

USER_AGENT = "Mozilla/5.0 (compatible; Eva-USCG-Notice/0.1; contact@example.invalid)"
ALERT_ID = "urn:oid:2.49.0.1.840.0.4161049b6ec4dcd2bab44b501c11bff7993e2ba3.001.1"


# -- helpers --------------------------------------------------------------------


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="uscg-notice",
    )


def _bytes(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value).encode("utf-8")


def _as_result(value, store_mod):
    if isinstance(value, store_mod.HttpResult):
        return value
    if isinstance(value, tuple) and len(value) == 3:
        status, headers, payload = value
        return store_mod.HttpResult(status, headers, _bytes(payload))
    return store_mod.HttpResult(200, {}, _bytes(value))


def _fetcher(routes):
    calls = []
    store_mod = submodule("store")

    def fetch(method, url, headers, data):
        calls.append({"method": method, "url": url, "headers": dict(headers), "data": data})
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _as_result(value(method, url, headers, data), store_mod)
                return _as_result(value, store_mod)
        raise AssertionError(f"unexpected request: {method} {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None, headers=None, status=200):
        self._body = raw if raw is not None else _bytes(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(monkeypatch, routes):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(
            {
                "url": url,
                "method": request.get_method(),
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _FakeResponse(value(request))
                if isinstance(value, tuple) and len(value) == 3:
                    status, headers, payload = value
                    if status >= 400:
                        raise urllib.error.HTTPError(url, status, "error", headers, None)
                    return _FakeResponse(payload, headers=headers, status=status)
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    return captured


# -- fixtures -------------------------------------------------------------------


def _feature(
    *,
    alert_id=ALERT_ID,
    event="Small Craft Advisory",
    headline="Small Craft Advisory issued January 2 at 11:02AM CST until January 4 at 6:00PM CST by NWS Chicago IL",
    severity="Minor",
    area="Winthrop Harbor to Wilmette Harbor IL; Lake Michigan from Winthrop Harbor to Wilmette Harbor IL 5 NM offshore",
    onset="2027-01-03T00:00:00-06:00",
    expires="2027-01-04T18:00:00-06:00",
    description="* WHAT...Southeast winds to 30 kt and significant waves to 9 ft occasionally to 12 ft expected.\n\n* WHERE...Winthrop Harbor to Wilmette Harbor IL.\n\n* IMPACTS...Conditions will be hazardous to small craft.",
    instruction="Inexperienced mariners, especially those operating smaller vessels, should avoid navigating in hazardous conditions.",
    sender="NWS Chicago IL",
    codes=("SCY",),
    ugc=("LMZ740",),
    url=None,
):
    return {
        "id": url or f"https://api.weather.gov/alerts/{alert_id}",
        "type": "Feature",
        "properties": {
            "@id": url or f"https://api.weather.gov/alerts/{alert_id}",
            "id": alert_id,
            "areaDesc": area,
            "event": event,
            "headline": headline,
            "severity": severity,
            "urgency": "Expected",
            "certainty": "Likely",
            "onset": onset,
            "effective": onset,
            "expires": expires,
            "ends": expires,
            "sent": "2027-01-02T17:02:00+00:00",
            "description": description,
            "instruction": instruction,
            "senderName": sender,
            "eventCode": {"NationalWeatherService": list(codes), "SAME": ["NWS"]},
            "geocode": {"UGC": list(ugc), "SAME": ["092740"]},
        },
    }


def _alerts_payload(features):
    return {
        "@context": {"@version": "1.1"},
        "type": "FeatureCollection",
        "features": features,
        "updated": "2027-01-02T17:22:37+00:00",
        "title": "Current watches, warnings, and advisories for United States marine zones",
    }


RECALLS_HTML = """<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN">
<html><head><title>Recalls</title></head><body>
<table width="100%"><tr><td class="defaultFont"> Records Found: 01706</td>
<td><a href="/content/recalls.php?pageNum_allRecalls=1&amp;totalRows_allRecalls=1706">Next</a></td></tr></table>
<table width="100%">
  <tr>
    <td><strong>Number</strong></td>
    <td><strong>MIC</strong></td>
    <td><strong> Company Name</strong></td>
    <td><strong>Model Name</strong></td>
    <td><strong>Problem 1</strong></td>
    <td><strong>Opened On</strong></td>
  </tr>
  <tr class="defaultFont">
    <td><a class="iframe" href="recalls-details.php?id=26MF0631">26MF0631</a></td>
    <td>VKM</td>
    <td>IKON BOATS LLC</td>
    <td>VLX20/21, LX20/21</td>
    <td></td>
    <td>2026-12-11</td>
  </tr>
  <tr class="defaultFont">
    <td><a class="iframe" href="/content/recalls-details.php?id=26MF0339">26MF0339</a></td>
    <td>YDV</td>
    <td>Bombardier Recreational Produ</td>
    <td>Sea Doo Switch</td>
    <td>Fuel &amp; vent hose routing</td>
    <td>2026-07-10</td>
  </tr>
  <tr class="defaultFont">
    <td>25CG0034</td>
    <td></td>
    <td>Example Marine Corp</td>
    <td></td>
    <td></td>
    <td>2025-12-01</td>
  </tr>
  <tr><td colspan="6">footer</td></tr>
</table>
</body></html>"""


LNM_XML = """<?xml version="1.0" encoding="WINDOWS-1252"?>
<LNM>
<WEEK>11/25</WEEK>
<DISCREPANCIES>
<DISCREPANCY>
  <DISCREPANCY_UNIQUE_IDENTIFIER>100119394085</DISCREPANCY_UNIQUE_IDENTIFIER>
  <AID>
    <AID_UNIQUE_IDENTIFIER>200100193183</AID_UNIQUE_IDENTIFIER>
    <LIGHT_LIST_NUMBER>28755</LIGHT_LIST_NUMBER>
    <USCG_DISTRICT>1</USCG_DISTRICT>
    <AID_NAME>Robins Island Rock Danger Buoy</AID_NAME>
    <TYPE>FEDERAL</TYPE>
    <ASSIGNED_LATITUDE>40-57-23.292N</ASSIGNED_LATITUDE>
    <ASSIGNED_LONGITUDE>072-28-17.160W</ASSIGNED_LONGITUDE>
    <WATERWAY_NAME>Robins Island</WATERWAY_NAME>
  </AID>
  <STATUS><SUMMARY>MISSING/TRUB</SUMMARY></STATUS>
  <CHART><CHART_NUMBER>12354</CHART_NUMBER><CHART_NAME>Long Island Sound Eastern part</CHART_NAME></CHART>
  <BNM_REFERENCE>SLIS-037-24</BNM_REFERENCE>
  <LNM_START_DATE>12/24</LNM_START_DATE>
</DISCREPANCY>
<DISCREPANCY>
  <DISCREPANCY_UNIQUE_IDENTIFIER>100119466371</DISCREPANCY_UNIQUE_IDENTIFIER>
  <AID>
    <AID_UNIQUE_IDENTIFIER>200100419769</AID_UNIQUE_IDENTIFIER>
    <LIGHT_LIST_NUMBER>3370</LIGHT_LIST_NUMBER>
    <USCG_DISTRICT>7</USCG_DISTRICT>
    <AID_NAME>St Andrew Bay Entrance Lighted Buoy 6</AID_NAME>
    <TYPE>FEDERAL</TYPE>
    <ASSIGNED_LATITUDE>30-07-15.524N</ASSIGNED_LATITUDE>
    <ASSIGNED_LONGITUDE>085-43-44.742W</ASSIGNED_LONGITUDE>
    <WATERWAY_NAME>St Andrew Bay</WATERWAY_NAME>
  </AID>
  <STATUS><SUMMARY>STRUCT DEST</SUMMARY></STATUS>
  <LNM_START_DATE>11/25</LNM_START_DATE>
</DISCREPANCY>
</DISCREPANCIES>
<TEMPORARY_CHANGES>
<TEMPORARY_CHANGE>
  <TEMPCHANGE_UNIQUE_IDENTIFIER>100119419373</TEMPCHANGE_UNIQUE_IDENTIFIER>
  <AID>
    <AID_UNIQUE_IDENTIFIER>200100189577</AID_UNIQUE_IDENTIFIER>
    <LIGHT_LIST_NUMBER>23470</LIGHT_LIST_NUMBER>
    <CROSS_REFERENCE_NUMBER>43040</CROSS_REFERENCE_NUMBER>
    <USCG_DISTRICT>1</USCG_DISTRICT>
    <AID_NAME>Clinton Harbor Channel Buoy 6</AID_NAME>
    <TYPE>FEDERAL</TYPE>
    <ASSIGNED_LATITUDE>41-15-39.186N</ASSIGNED_LATITUDE>
    <ASSIGNED_LONGITUDE>072-31-35.858W</ASSIGNED_LONGITUDE>
    <WATERWAY_NAME>Clinton Harbor &amp; Approaches</WATERWAY_NAME>
  </AID>
  <STATUS><SUMMARY>DISCONTINUED FOR DREDGING</SUMMARY></STATUS>
  <BNM_REFERENCE>NONE</BNM_REFERENCE>
  <LNM_START_DATE>23/24</LNM_START_DATE>
</TEMPORARY_CHANGE>
</TEMPORARY_CHANGES>
</LNM>
"""


# -- tests ----------------------------------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["uscg_alerts", "uscg_notices", "uscg_recalls", "uscg_status"]
    assert all(tool.toolset == "uscg-notice" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: uscg-notice" in text
    assert "label: USCG Notice" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "api.weather.gov/alerts/active" in text
    assert "uscgboating.org/content/recalls.php" in text
    assert "navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml" in text
    assert "2027-01-02" in text
    assert "not a live distress" in text.lower()
    assert "official" in text.lower()
    assert "no telemetry" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["uscg", "uscg alerts", "uscg notices", "uscg recalls", "uscg status"]
    assert not any(name.startswith("uscg-notice") for name in cli_names)


def test_status_is_offline_with_sources_links_and_caveats(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(*args, **kwargs):
        called.append(args)
        raise AssertionError("status must not use the network")

    services = _services(tmp_path, request_timeout_seconds=9)
    result = store_mod.UscgStore(services, fetcher=fetch).status()
    assert called == []
    assert result["ok"] is True
    assert result["plugin"] == "uscg-notice"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["timeout_seconds"] == 9.0
    sources = result["sources"]
    assert sources["nws_marine_alerts"]["endpoint"] == "https://api.weather.gov/alerts/active"
    assert "2027-01-02" in sources["nws_marine_alerts"]["verified"]
    assert "259" in sources["nws_marine_alerts"]["verified"]
    assert sources["nws_marine_zones"]["endpoint"] == "https://api.weather.gov/zones/marine"
    assert "699" in sources["nws_marine_zones"]["verified"]
    assert sources["uscg_boating_recalls"]["endpoint"] == "https://uscgboating.org/content/recalls.php"
    assert "01706" in sources["uscg_boating_recalls"]["verified"]
    assert sources["navcen_lnm_xml"]["endpoint"] == (
        "https://navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml"
    )
    assert "4,123" in sources["navcen_lnm_xml"]["verified"]
    assert "147" in sources["navcen_lnm_xml"]["verified"]
    link_names = " ".join(item["name"] for item in result["link_only"])
    assert "Local Notices to Mariners" in link_names
    assert "Broadcast Notice to Mariners" in link_names
    assert any("news.uscg.mil" in item["url"] for item in result["unavailable"])
    assert any("403" in item["observed"] for item in result["unavailable"])
    assert result["limits"]["alerts_limit_max"] == 25
    assert result["limits"]["recalls_limit_max"] == 25
    assert result["limits"]["notices_limit_max"] == 20
    assert "LM" in result["limits"]["marine_areas"]
    assert "not a live distress" in result["safety"].lower()
    assert "vhf channel 16" in result["safety"].lower()
    assert any("not a live distress" in line.lower() for line in result["disclaimers"])
    assert any("official uscg broadcasts" in line.lower() for line in result["disclaimers"])
    assert any("user-agent" in caveat.lower() for caveat in result["caveats"])
    assert any("windows-1252" in caveat.lower() for caveat in result["caveats"])
    assert any("2027-01-02" in note for note in result["notes"])
    assert "U.S. Coast Guard" in result["attribution"]


def test_alerts_normalizes_marine_default_and_event_filter(tmp_path):
    store_mod = submodule("store")
    features = [
        _feature(),
        _feature(
            alert_id="urn:oid:gale-1",
            event="Gale Warning",
            headline="Gale Warning issued for Lake Michigan",
            severity="Moderate",
            area="Lake Michigan from 5 NM east of Milwaukee to 10 NM east of Sheboygan WI",
            codes=("GLW",),
            ugc=("LMZ645",),
        ),
        _feature(
            alert_id="urn:oid:scy-2",
            event="Small Craft Advisory",
            headline="Small Craft Advisory issued for Lake Michigan",
            area="Lake Michigan from Winthrop Harbor to Wilmette Harbor IL",
            codes=("SCY",),
            ugc=("LMZ740",),
        ),
    ]
    fetch, calls = _fetcher({"api.weather.gov": _alerts_payload(features)})
    store = store_mod.UscgStore(_services(tmp_path), fetcher=fetch)

    result = store.alerts()
    url = urllib.parse.urlparse(calls[0]["url"])
    query = urllib.parse.parse_qs(url.query)
    assert calls[0]["url"].startswith("https://api.weather.gov/alerts/active?")
    assert query["status"] == ["actual"]
    assert query["message_type"] == ["alert"]
    assert query["region_type"] == ["marine"]
    assert "area" not in query and "zone" not in query and "event" not in query
    assert result["ok"] is True
    assert result["filters"] == {"area": None, "zone": None, "event": None}
    assert result["limit"] == 10
    assert result["count"] == 3 and result["matched"] == 3
    assert result["updated"] == "2027-01-02T17:22:37+00:00"
    assert result["source"] == "NOAA/NWS"
    alert = result["alerts"][0]
    assert alert["id"] == ALERT_ID
    assert alert["event"] == "Small Craft Advisory"
    assert alert["event_codes"] == ["SCY"]
    assert alert["headline"].startswith("Small Craft Advisory issued January 2")
    assert alert["severity"] == "Minor"
    assert alert["urgency"] == "Expected"
    assert alert["certainty"] == "Likely"
    assert alert["areas"] == [
        "Winthrop Harbor to Wilmette Harbor IL",
        "Lake Michigan from Winthrop Harbor to Wilmette Harbor IL 5 NM offshore",
    ]
    assert alert["area_desc"].startswith("Winthrop Harbor to Wilmette Harbor IL")
    assert alert["onset"] == "2027-01-03T00:00:00-06:00"
    assert alert["expires"] == "2027-01-04T18:00:00-06:00"
    assert alert["description_short"].startswith("* WHAT...Southeast winds to 30 kt")
    assert "\n" not in alert["description_short"]
    assert alert["instruction_short"].startswith("Inexperienced mariners")
    assert alert["sender"] == "NWS Chicago IL"
    assert alert["url"] == f"https://api.weather.gov/alerts/{ALERT_ID}"
    assert alert["source"] == "NWS marine"
    assert "official uscg broadcasts" in result["safety"].lower()

    # Limit is applied locally after the full active set is fetched.
    limited = store.alerts(limit=2)
    assert limited["count"] == 2 and limited["matched"] == 3
    assert [a["id"] for a in limited["alerts"]] == [ALERT_ID, "urn:oid:gale-1"]

    # Event filter is local, case-insensitive and substring-based.
    gales = store.alerts(event="gale")
    assert gales["count"] == 1 and gales["matched"] == 1
    assert gales["alerts"][0]["event"] == "Gale Warning"
    assert gales["filters"]["event"] == "gale"
    assert "event" not in urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1]["url"]).query)
    assert store.alerts(event="SMALL CRAFT")["matched"] == 2
    assert store.alerts(event="not-a-real-event")["matched"] == 0
    assert "not a guarantee" in store.alerts(event="not-a-real-event")["note"]


def test_alerts_routing_area_zone_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.weather.gov": _alerts_payload([_feature()])})
    store = store_mod.UscgStore(_services(tmp_path), fetcher=fetch)

    by_area = store.alerts(area=" lm ", limit=99)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1]["url"]).query)
    assert query["area"] == ["LM"]
    assert "region_type" not in query and "zone" not in query
    assert by_area["filters"] == {"area": "LM", "zone": None, "event": None}
    assert by_area["limit"] == 25

    by_zone = store.alerts(zone="anz335")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1]["url"]).query)
    assert query["zone"] == ["ANZ335"]
    assert "region_type" not in query and "area" not in query
    assert by_zone["filters"]["zone"] == "ANZ335"

    by_area_event = store.alerts(area="PZ", event="small craft")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1]["url"]).query)
    assert query["area"] == ["PZ"] and "event" not in query
    assert by_area_event["matched"] == 1

    before = len(calls)
    for bad_area in ("FL", "ZZ", "L", "LMX", 5):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store.alerts(area=bad_area)
        assert excinfo.value.reason == "invalid_area"
    for bad_zone in ("LMZ74", "LMZ740X", "lmz740-", "nope", 12):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store.alerts(zone=bad_zone)
        assert excinfo.value.reason == "invalid_zone"
    with pytest.raises(store_mod.UscgError) as excinfo:
        store.alerts(area="LM", zone="LMZ740")
    assert excinfo.value.reason == "invalid_request"
    with pytest.raises(store_mod.UscgError) as excinfo:
        store.alerts(event="x" * 129)
    assert excinfo.value.reason == "invalid_query"
    for bad_limit in ("abc", 2.5, True):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store.alerts(limit=bad_limit)
        assert excinfo.value.reason == "invalid_limit"
    assert len(calls) == before  # validation never hit the network

    # Sparse/empty results and malformed payloads.
    fetch_empty, _ = _fetcher({"api.weather.gov": _alerts_payload([])})
    empty = store_mod.UscgStore(_services(tmp_path), fetcher=fetch_empty).alerts()
    assert empty["count"] == 0 and empty["matched"] == 0 and empty["alerts"] == []
    assert "No active NWS marine alerts matched" in empty["note"]

    for payload in ({}, [], "nope", {"features": "not-a-list"}):
        fetch_bad, _ = _fetcher({"api.weather.gov": payload})
        with pytest.raises(store_mod.UscgError) as excinfo:
            store_mod.UscgStore(_services(tmp_path), fetcher=fetch_bad).alerts()
        assert excinfo.value.reason == "bad_upstream_response"


def test_recalls_parses_html_normalizes_and_filters(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"recalls.php": RECALLS_HTML})
    store = store_mod.UscgStore(_services(tmp_path), fetcher=fetch)

    result = store.recalls()
    assert calls[0]["url"] == "https://uscgboating.org/content/recalls.php"
    assert result["ok"] is True
    assert result["limit"] == 10
    assert result["count"] == 3 and result["matched"] == 3
    assert result["page_size"] == 3
    assert result["total_records"] == 1706
    first, second, third = result["recalls"]
    assert first == {
        "id": "26MF0631",
        "title": "26MF0631: IKON BOATS LLC — VLX20/21, LX20/21",
        "company": "IKON BOATS LLC",
        "mic": "VKM",
        "model": "VLX20/21, LX20/21",
        "date": "2026-12-11",
        "summary": None,
        "url": "https://uscgboating.org/content/recalls-details.php?id=26MF0631",
        "source": "USCG Boating Safety",
    }
    assert second["id"] == "26MF0339"
    assert second["company"] == "Bombardier Recreational Produ"
    assert second["model"] == "Sea Doo Switch"
    assert second["summary"] == "Fuel & vent hose routing"
    assert second["url"] == "https://uscgboating.org/content/recalls-details.php?id=26MF0339"
    assert third["mic"] is None and third["model"] is None and third["summary"] is None
    # Missing href falls back to the detail URL built from the recall number.
    assert third["url"] == "https://uscgboating.org/content/recalls-details.php?id=25CG0034"
    assert result["source"] == "USCG Boating Safety"

    filtered = store.recalls(query="sea doo")
    assert filtered["matched"] == 1 and filtered["count"] == 1
    assert filtered["recalls"][0]["id"] == "26MF0339"
    assert filtered["page_size"] == 3
    assert "latest" in filtered["note"].lower()

    by_number = store.recalls(query="26MF0631")
    assert by_number["recalls"][0]["id"] == "26MF0631"
    by_problem = store.recalls(query="fuel & vent")
    assert by_problem["matched"] == 1
    none = store.recalls(query="zzzzz")
    assert none["count"] == 0 and none["matched"] == 0
    assert "not proof" in none["note"].lower()

    limited = store.recalls(limit=1)
    assert limited["count"] == 1 and limited["matched"] == 3
    assert store.recalls(limit=99)["limit"] == 25
    with pytest.raises(store_mod.UscgError) as excinfo:
        store.recalls(query="x" * 129)
    assert excinfo.value.reason == "invalid_query"
    for bad_limit in ("x", 1.5, True):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store.recalls(limit=bad_limit)
        assert excinfo.value.reason == "invalid_limit"


def test_recalls_rejects_changed_or_non_table_html(tmp_path):
    store_mod = submodule("store")
    for html in (
        "<html><body><h1>Recalls</h1><p>No table here</p></body></html>",
        "<table><tr><td>Number</td><td>Opened On</td></tr></table>",
        RECALLS_HTML.split("<tr class=\"defaultFont\">")[0] + "</table></body></html>",
    ):
        fetch, _ = _fetcher({"recalls.php": html})
        with pytest.raises(store_mod.UscgError) as excinfo:
            store_mod.UscgStore(_services(tmp_path), fetcher=fetch).recalls()
        assert excinfo.value.reason == "bad_upstream_response"

    # No "Records Found" line -> total_records is null, rows still parsed.
    html = RECALLS_HTML.replace("Records Found: 01706", "Records")
    fetch, _ = _fetcher({"recalls.php": html})
    result = store_mod.UscgStore(_services(tmp_path), fetcher=fetch).recalls()
    assert result["total_records"] is None
    assert result["count"] == 3


def test_notices_parses_lnm_xml_filters_and_normalizes(tmp_path):
    store_mod = submodule("store")
    raw = LNM_XML.encode("cp1252")
    fetch, calls = _fetcher({"LNM.xml": raw})
    store = store_mod.UscgStore(_services(tmp_path), fetcher=fetch)

    result = store.notices()
    assert calls[0]["url"] == "https://navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml"
    assert result["ok"] is True
    assert result["kind"] == "all"
    assert result["limit"] == 10
    assert result["lnm_week"] == "11/25"
    assert result["totals"] == {"discrepancies": 2, "temporary_changes": 1, "all": 3}
    assert result["count"] == 3 and result["matched"] == 3
    first = result["notices"][0]
    assert first["id"] == "100119394085"
    assert first["kind"] == "discrepancy"
    assert first["aid_name"] == "Robins Island Rock Danger Buoy"
    assert first["aid_type"] == "FEDERAL"
    assert first["district"] == 1
    assert first["light_list_number"] == "28755"
    assert first["waterway"] == "Robins Island"
    assert first["latitude"] == pytest.approx(40.95647)
    assert first["longitude"] == pytest.approx(-72.471433)
    assert first["status"] == "MISSING/TRUB"
    assert first["chart"] == {"number": "12354", "name": "Long Island Sound Eastern part"}
    assert first["bnm_reference"] == "SLIS-037-24"
    assert first["lnm_start"] == "12/24"
    assert first["cross_reference"] is None
    assert first["url"] == "https://navcen.uscg.gov/local-notices-to-mariners-by-cg-district"
    assert first["source"] == "USCG NAVCEN"

    second = result["notices"][1]
    assert second["district"] == 7
    assert second["aid_name"] == "St Andrew Bay Entrance Lighted Buoy 6"
    assert second["chart"] is None and second["bnm_reference"] is None
    assert second["latitude"] == pytest.approx(30.120979)
    assert second["longitude"] == pytest.approx(-85.729095)

    temporary = result["notices"][2]
    assert temporary["kind"] == "temporary_change"
    assert temporary["id"] == "100119419373"
    assert temporary["waterway"] == "Clinton Harbor & Approaches"
    assert temporary["status"] == "DISCONTINUED FOR DREDGING"
    assert temporary["cross_reference"] == "43040"
    assert temporary["bnm_reference"] == "NONE"
    assert temporary["latitude"] == pytest.approx(41.260885)
    assert temporary["longitude"] == pytest.approx(-72.526627)

    # Filters: kind, district, query, limit.
    assert store.notices(kind="temporary")["count"] == 1
    assert store.notices(kind="temporary_change")["count"] == 1
    assert store.notices(kind="discrepancy")["matched"] == 2
    assert store.notices(district=7)["count"] == 1
    assert store.notices(district=7)["notices"][0]["aid_name"].startswith("St Andrew Bay")
    assert store.notices(query="andrew")["count"] == 1
    assert store.notices(query="12354")["count"] == 1
    assert store.notices(query="clinton")["count"] == 1
    assert store.notices(query="zzzz")["matched"] == 0
    combined = store.notices(kind="discrepancy", district=1, limit=1)
    assert combined["count"] == 1 and combined["matched"] == 1
    assert store.notices(limit=99)["limit"] == 20

    for kind in ("bogus", 5, ["all"]):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store.notices(kind=kind)
        assert excinfo.value.reason == "invalid_kind"
    for district in (0, 21, -1, "x", 1.5, True):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store.notices(district=district)
        assert excinfo.value.reason == "invalid_district"
    with pytest.raises(store_mod.UscgError) as excinfo:
        store.notices(query="x" * 129)
    assert excinfo.value.reason == "invalid_query"
    for bad_limit in ("x", 2.5, True):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store.notices(limit=bad_limit)
        assert excinfo.value.reason == "invalid_limit"


def test_notices_handles_malformed_xml_and_sparse_records(tmp_path):
    store_mod = submodule("store")
    for raw in (
        b"<LNM><WEEK>11/25</WEEK>",
        b"<NOTLNM><WEEK>11/25</WEEK></NOTLNM>",
        b"not xml at all",
        b"",
    ):
        fetch, _ = _fetcher({"LNM.xml": raw})
        with pytest.raises(store_mod.UscgError) as excinfo:
            store_mod.UscgStore(_services(tmp_path), fetcher=fetch).notices()
        assert excinfo.value.reason == "bad_upstream_response"

    sparse = b"""<LNM><DISCREPANCIES><DISCREPANCY>
<DISCREPANCY_UNIQUE_IDENTIFIER>id-1</DISCREPANCY_UNIQUE_IDENTIFIER>
<AID><AID_NAME>Bare Aid</AID_NAME></AID>
<STATUS><SUMMARY></SUMMARY></STATUS>
</DISCREPANCY><DISCREPANCY></DISCREPANCY><DISCREPANCY><STATUS><SUMMARY>LT EXT</SUMMARY></STATUS></DISCREPANCY></DISCREPANCIES>
<TEMPORARY_CHANGES></TEMPORARY_CHANGES></LNM>"""
    fetch, _ = _fetcher({"LNM.xml": sparse})
    result = store_mod.UscgStore(_services(tmp_path), fetcher=fetch).notices()
    assert result["lnm_week"] is None
    assert result["totals"] == {"discrepancies": 2, "temporary_changes": 0, "all": 2}
    assert result["count"] == 2
    first, second = result["notices"]
    assert first["aid_name"] == "Bare Aid" and first["district"] is None
    assert first["latitude"] is None and first["longitude"] is None
    assert first["chart"] is None and first["status"] is None
    assert second["id"] is None and second["status"] == "LT EXT"


def test_tool_handlers_return_toolerror_instead_of_raising(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)
    _patch_urlopen(
        monkeypatch,
        {
            "api.weather.gov": _alerts_payload([_feature()]),
            "recalls.php": RECALLS_HTML,
            "LNM.xml": LNM_XML.encode("cp1252"),
        },
    )
    assert tools_mod.status(services)["plugin"] == "uscg-notice"
    alerts = tools_mod.alerts(services, tools_mod.UscgAlertsParams(area="LM"))
    assert isinstance(alerts, dict) and alerts["count"] == 1
    recalls = tools_mod.recalls(services, tools_mod.UscgRecallsParams(limit=2))
    assert isinstance(recalls, dict) and recalls["count"] == 2
    notices = tools_mod.notices(services, tools_mod.UscgNoticesParams(kind="temporary"))
    assert isinstance(notices, dict) and notices["count"] == 1

    # Constructed params bypassing pydantic still land on ToolError.
    bad_area = tools_mod.alerts(
        services, tools_mod.UscgAlertsParams.model_construct(area="FL")
    )
    assert isinstance(bad_area, ToolError)
    assert bad_area.details["reason"] == "invalid_area"
    bad_zone = tools_mod.alerts(
        services, tools_mod.UscgAlertsParams.model_construct(zone="bad zone!")
    )
    assert isinstance(bad_zone, ToolError) and bad_zone.details["reason"] == "invalid_zone"
    both = tools_mod.alerts(
        services, tools_mod.UscgAlertsParams.model_construct(area="LM", zone="LMZ740")
    )
    assert isinstance(both, ToolError) and both.details["reason"] == "invalid_request"
    bad_kind = tools_mod.notices(
        services, tools_mod.UscgNoticesParams.model_construct(kind="bogus")
    )
    assert isinstance(bad_kind, ToolError) and bad_kind.details["reason"] == "invalid_kind"
    bad_district = tools_mod.notices(
        services, tools_mod.UscgNoticesParams.model_construct(district=99)
    )
    assert isinstance(bad_district, ToolError) and bad_district.details["reason"] == "invalid_district"
    bad_limit = tools_mod.recalls(
        services, tools_mod.UscgRecallsParams.model_construct(limit="many")
    )
    assert isinstance(bad_limit, ToolError) and bad_limit.details["reason"] == "invalid_limit"

    # Network failure and malformed upstream payloads.
    _patch_urlopen(monkeypatch, {"api.weather.gov": urllib.error.URLError("offline")})
    down = tools_mod.alerts(services, tools_mod.UscgAlertsParams())
    assert isinstance(down, ToolError) and down.details["reason"] == "network"
    _patch_urlopen(monkeypatch, {"recalls.php": "<html>no table</html>"})
    changed = tools_mod.recalls(services, tools_mod.UscgRecallsParams())
    assert isinstance(changed, ToolError)
    assert changed.details["reason"] == "bad_upstream_response"
    _patch_urlopen(monkeypatch, {"LNM.xml": b"<LNM>"})
    bad_xml = tools_mod.notices(services, tools_mod.UscgNoticesParams())
    assert isinstance(bad_xml, ToolError)
    assert bad_xml.details["reason"] == "bad_upstream_response"

    # TestHost argument validation and tool calls.
    _patch_urlopen(
        monkeypatch,
        {
            "api.weather.gov": _alerts_payload([_feature()]),
            "recalls.php": RECALLS_HTML,
            "LNM.xml": LNM_XML.encode("cp1252"),
        },
    )
    host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("uscg_alerts", {"limit": "five"})
        with pytest.raises(ArgumentError):
            host.call_tool("uscg_notices", {"district": "seven"})
        with pytest.raises(ArgumentError):
            host.call_tool("uscg_alerts", {"area": "LM", "extra": 1})
        out = host.call_tool("uscg_alerts", {"area": "LM"})
        assert isinstance(out, dict) and out["count"] == 1
        out_recalls = host.call_tool("uscg_recalls", {"query": "sea doo"})
        assert isinstance(out_recalls, dict) and out_recalls["count"] == 1
        out_notices = host.call_tool("uscg_notices", {"district": 7})
        assert isinstance(out_notices, dict) and out_notices["count"] == 1

    # Unexpected exceptions are converted to ToolError at the handler boundary.
    def boom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    for name in ("status", "alerts", "recalls", "notices"):
        monkeypatch.setattr(store_mod.UscgStore, name, boom)
    err = tools_mod.status(services)
    assert isinstance(err, ToolError) and err.details["reason"] == "error"
    err2 = tools_mod.alerts(services, tools_mod.UscgAlertsParams())
    assert isinstance(err2, ToolError) and err2.message.startswith("USCG Notice marine alert lookup failed")
    err3 = tools_mod.recalls(services, tools_mod.UscgRecallsParams())
    assert isinstance(err3, ToolError) and err3.message.startswith("USCG Notice recall lookup failed")
    err4 = tools_mod.notices(services, tools_mod.UscgNoticesParams())
    assert isinstance(err4, ToolError) and err4.message.startswith("USCG Notice notice lookup failed")


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    _patch_urlopen(
        monkeypatch,
        {
            "api.weather.gov": _alerts_payload([_feature()]),
            "recalls.php": RECALLS_HTML,
            "LNM.xml": LNM_XML.encode("cp1252"),
        },
    )
    host = _host(tmp_path)
    with host:
        root = host.run_command("uscg")
        assert root.status == 0
        assert "eva uscg alerts" in root.text
        assert "not a live distress" in root.text.lower()

        status_text = host.run_command("uscg status")
        assert status_text.status == 0
        assert "USCG Notice 0.1.0" in status_text.text
        assert "api.weather.gov/alerts/active" in status_text.text
        assert "uscgboating.org/content/recalls.php" in status_text.text
        assert "LNM.xml" in status_text.text

        status_json = host.run_command("uscg status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "uscg-notice"
        assert payload["keyless"] is True
        assert payload["timeout_seconds"] == 15.0

        alerts_json = host.run_command("uscg alerts", ["--area", "LM", "--limit", "1", "--json"])
        assert alerts_json.status == 0
        alerts = json.loads(alerts_json.text)
        assert alerts["count"] == 1
        assert alerts["filters"]["area"] == "LM"
        assert alerts["alerts"][0]["event"] == "Small Craft Advisory"

        alerts_text = host.run_command("uscg alerts", ["--event", "gale"])
        assert alerts_text.status == 0
        assert "0 of 0 NWS marine alert(s)" in alerts_text.text
        assert "not a guarantee" in alerts_text.text

        bad_area = host.run_command("uscg alerts", ["--area", "FL"])
        assert bad_area.status == 1 and bad_area.text.startswith("✗")
        assert "area must be an NWS marine area code" in bad_area.text

        recalls_json = host.run_command("uscg recalls", ["--query", "sea doo", "--json"])
        assert recalls_json.status == 0
        recalls = json.loads(recalls_json.text)
        assert recalls["count"] == 1 and recalls["recalls"][0]["id"] == "26MF0339"

        recalls_text = host.run_command("uscg recalls", ["--limit", "2"])
        assert recalls_text.status == 0
        assert "2 of 3 matching recall(s)" in recalls_text.text
        assert "26MF0631" in recalls_text.text

        notices_json = host.run_command(
            "uscg notices", ["--kind", "temporary", "--district", "1", "--json"]
        )
        assert notices_json.status == 0
        notices = json.loads(notices_json.text)
        assert notices["count"] == 1 and notices["notices"][0]["id"] == "100119419373"

        notices_text = host.run_command("uscg notices", ["--query", "andrew"])
        assert notices_text.status == 0
        assert "St Andrew Bay Entrance Lighted Buoy 6" in notices_text.text
        assert "D7" in notices_text.text

        bad_district = host.run_command("uscg notices", ["--district", "99"])
        assert bad_district.status == 1 and bad_district.text.startswith("✗")
        assert "district must be" in bad_district.text

        with pytest.raises((SystemExit, Exception)):
            host.run_command("uscg alerts", ["--limit"])


def test_transport_uses_https_timeout_user_agent_and_caps(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = _patch_urlopen(monkeypatch, {"api.weather.gov": _alerts_payload([_feature()])})
    services = _services(tmp_path, request_timeout_seconds=11)
    store = store_mod.UscgStore(services)
    store.alerts()

    call = captured[0]
    assert call["url"].startswith("https://api.weather.gov/alerts/active?")
    assert call["method"] == "GET"
    assert call["timeout"] == 11.0
    assert call["headers"]["user-agent"] == USER_AGENT
    assert "Mozilla/5.0" in call["headers"]["user-agent"]
    assert "Eva-USCG-Notice/0.1" in call["headers"]["user-agent"]
    assert "geo+json" in call["headers"]["accept"]

    # gzip-compressed JSON is accepted.
    raw = gzip.compress(json.dumps(_alerts_payload([_feature()])).encode("utf-8"))
    _patch_urlopen(monkeypatch, {"api.weather.gov": (200, {}, raw)})
    assert store.alerts()["count"] == 1

    # Size cap.
    _patch_urlopen(monkeypatch, {"oversize": (200, {}, b"x" * 64)})
    with pytest.raises(store_mod.UscgError) as excinfo:
        store._fetch("GET", "https://example.invalid/oversize", max_bytes=16, source="test")
    assert excinfo.value.reason == "too_large"

    for status, reason in ((404, "not_found"), (403, "auth_failed"), (429, "rate_limited"),
                           (400, "bad_request"), (500, "http")):
        _patch_urlopen(monkeypatch, {"err": (status, {}, {})})
        with pytest.raises(store_mod.UscgError) as excinfo:
            store._fetch("GET", "https://example.invalid/err", source="test")
        assert excinfo.value.reason == reason
        assert excinfo.value.status == status

    _patch_urlopen(monkeypatch, {"down": urllib.error.URLError("offline")})
    with pytest.raises(store_mod.UscgError) as excinfo:
        store._fetch("GET", "https://example.invalid/down", source="test")
    assert excinfo.value.reason == "network"

    _patch_urlopen(monkeypatch, {"badjson": "<html>nope</html>"})
    with pytest.raises(store_mod.UscgError) as excinfo:
        store._get_json("test", "https://example.invalid/badjson")
    assert excinfo.value.reason == "bad_upstream_response"
