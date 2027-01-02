"""USCG Notice edge cases: parsers, sparse records, clamps, transport and CLI errors."""
from __future__ import annotations

import gzip
import json
import urllib.error
import xml.etree.ElementTree as ET

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from uscg_notice_test_support import load_package, submodule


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
                    result = value(method, url, headers, data)
                    if isinstance(result, store_mod.HttpResult):
                        return result
                    return store_mod.HttpResult(200, {}, _bytes(result))
                if isinstance(value, store_mod.HttpResult):
                    return value
                if isinstance(value, tuple) and len(value) == 3:
                    return store_mod.HttpResult(value[0], value[1], _bytes(value[2]))
                return store_mod.HttpResult(200, {}, _bytes(value))
        raise AssertionError(f"unexpected request: {method} {url}")

    return fetch, calls


def test_parse_coord_variants_and_rejections():
    store_mod = submodule("store")
    parse = store_mod._parse_coord
    assert parse("40-57-23.292N", latitude=True) == pytest.approx(40.95647)
    assert parse("072-28-17.160W", latitude=False) == pytest.approx(-72.471433)
    assert parse(" 30-07-15.524n ", latitude=True) == pytest.approx(30.120979)
    assert parse("10-00-00S", latitude=True) == -10.0
    assert parse("000-00-00E", latitude=False) == 0.0
    assert parse("179-59-59.999W", latitude=False) == pytest.approx(-179.99999972, abs=1e-6)
    for bad in (
        None, "", "abc", "40-57-23", "40-57-23.292",
        "40-60-00N", "40-57-60N", "40-57-23.292X",
        "91-00-00N",
    ):
        assert parse(bad, latitude=True) is None
    # Hemisphere must match the axis.
    assert parse("40-57-23.292E", latitude=True) is None
    assert parse("40-57-23.292N", latitude=False) is None
    assert parse("40-57-23.292W", latitude=True) is None
    assert parse("40-57-23.292S", latitude=False) is None


def test_strip_html_variants():
    store_mod = submodule("store")
    strip = store_mod._strip_html
    assert strip(None) is None
    assert strip("   \n ") is None
    assert strip("<p>Hello <b>world</b> .</p>") == "Hello world."
    assert strip("A &amp; B") == "A & B"
    assert strip(["<p>Part one.</p>", None, "Part two."]) == "Part one. Part two."
    assert strip("<p> </p>") is None
    assert strip("line1\nline2\tline3") == "line1 line2 line3"


def test_normalize_alert_tolerates_missing_and_odd_fields():
    store_mod = submodule("store")
    assert store_mod.normalize_alert(None) is None
    assert store_mod.normalize_alert("x") is None
    bare = store_mod.normalize_alert({"properties": {}})
    assert bare["id"] is None and bare["event"] is None and bare["url"] is None
    assert bare["areas"] == [] and bare["area_desc"] is None
    assert bare["event_codes"] == [] and bare["source"] == "NWS marine"

    odd = store_mod.normalize_alert(
        {
            "id": "feature-id",
            "properties": {
                "areaDesc": " Alpha ; Beta ;; Alpha ; ",
                "description": "<p>One</p>",
                "instruction": None,
                "eventCode": {"NationalWeatherService": ["SCY", "SCY", None], "SAME": "ignored"},
                "event": "Small Craft Advisory",
            },
        }
    )
    assert odd["id"] == "feature-id"
    assert odd["url"] == "feature-id"
    assert odd["areas"] == ["Alpha", "Beta"]
    assert odd["event_codes"] == ["SCY"]
    assert odd["description_short"] == "One"
    assert odd["instruction_short"] is None

    # Long descriptions are capped at 400 chars with an ellipsis; instructions at 300.
    long = store_mod.normalize_alert(
        {
            "properties": {
                "id": "urn:oid:x",
                "description": "a" * 1000,
                "instruction": "b" * 1000,
                "event": "Gale Warning",
            }
        }
    )
    assert len(long["description_short"]) == 400
    assert long["description_short"].endswith("…")
    assert len(long["instruction_short"]) == 300
    assert long["url"] == "https://api.weather.gov/alerts/urn%3Aoid%3Ax"


def test_parse_recalls_handles_th_headers_entities_and_junk():
    store_mod = submodule("store")
    html = """<html><body>
    <p>Records Found: 42</p>
    <table>
      <tr><th> Number </th><th>MIC</th><th>Company Name</th><th>Model Name</th>
          <th>Problem 1</th><th>Opened On</th></tr>
      <tr><td><a href="recalls-details.php?id=26CG0012">26CG0012</a></td>
          <td>ABC</td><td>Acme &amp; Sons</td><td>Model&nbsp;X</td>
          <td>Loose &lt;bracket&gt; bolt</td><td>2026-01-02</td></tr>
      <tr><td>junk</td><td>only</td></tr>
      <tr><td></td><td></td><td></td><td></td><td></td><td></td></tr>
    </table></body></html>"""
    recalls, total = store_mod._parse_recalls(html)
    assert total == 42
    assert len(recalls) == 1
    item = recalls[0]
    assert item["id"] == "26CG0012"
    assert item["company"] == "Acme & Sons"
    assert item["model"] == "Model X"
    assert item["summary"] == "Loose <bracket> bolt"
    assert item["date"] == "2026-01-02"
    assert item["url"] == "https://uscgboating.org/content/recalls-details.php?id=26CG0012"

    with pytest.raises(store_mod.UscgError) as excinfo:
        store_mod._parse_recalls("<html><table><tr><td>Number</td><td>Opened On</td></tr></table></html>")
    assert excinfo.value.reason == "bad_upstream_response"

    # Rows before the header are ignored.
    html2 = """<table><tr><td>26MF0001</td><td>X</td><td>Pre</td><td>Header</td><td></td><td>2026-01-01</td></tr>
    <tr><td>Number</td><td>MIC</td><td>Company Name</td><td>Model Name</td><td>Problem 1</td><td>Opened On</td></tr>
    <tr><td>26MF0002</td><td>Y</td><td>Post</td><td>Header</td><td></td><td>2026-01-02</td></tr></table>"""
    recalls2, total2 = store_mod._parse_recalls(html2)
    assert total2 is None
    assert [r["id"] for r in recalls2] == ["26MF0002"]


def test_normalize_notice_sparse_and_cross_reference():
    store_mod = submodule("store")
    empty = ET.fromstring("<DISCREPANCY/>")
    assert store_mod.normalize_notice(empty, "discrepancy") is None

    sparse = ET.fromstring(
        "<DISCREPANCY><AID><AID_NAME>Bare Aid</AID_NAME>"
        "<USCG_DISTRICT>not-a-number</USCG_DISTRICT>"
        "<ASSIGNED_LATITUDE>bad</ASSIGNED_LATITUDE></AID></DISCREPANCY>"
    )
    item = store_mod.normalize_notice(sparse, "discrepancy")
    assert item["id"] is None and item["aid_name"] == "Bare Aid"
    assert item["district"] is None
    assert item["latitude"] is None and item["longitude"] is None
    assert item["chart"] is None and item["source"] == "USCG NAVCEN"

    temp = ET.fromstring(
        "<TEMPORARY_CHANGE><TEMPCHANGE_UNIQUE_IDENTIFIER>t1</TEMPCHANGE_UNIQUE_IDENTIFIER>"
        "<AID><CROSS_REFERENCE_NUMBER>999</CROSS_REFERENCE_NUMBER>"
        "<AID_NAME>Temp Aid</AID_NAME></AID><STATUS><SUMMARY>LT EXT</SUMMARY></STATUS>"
        "</TEMPORARY_CHANGE>"
    )
    item2 = store_mod.normalize_notice(temp, "temporary_change")
    assert item2["id"] == "t1" and item2["kind"] == "temporary_change"
    assert item2["cross_reference"] == "999"
    assert item2["status"] == "LT EXT"
    assert item2["chart"] is None


def test_notice_kind_and_haystack_variants():
    store_mod = submodule("store")
    assert store_mod._notice_kind(None) == "all"
    assert store_mod._notice_kind("") == "all"
    assert store_mod._notice_kind("ALL") == "all"
    assert store_mod._notice_kind(" Discrepancy ") == "discrepancy"
    assert store_mod._notice_kind("TEMPORARY") == "temporary"
    assert store_mod._notice_kind("temporary_change") == "temporary"
    for bad in ("temp", "bogus", 5, ["all"]):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store_mod._notice_kind(bad)
        assert excinfo.value.reason == "invalid_kind"

    assert store_mod._notice_haystack({"chart": "not-a-dict", "aid_name": "Alpha"}) == "alpha"
    hay = store_mod._notice_haystack(
        {"id": "ID1", "aid_name": "Buoy 6", "chart": {"number": "12354", "name": "Harbor"}}
    )
    assert "id1" in hay and "buoy 6" in hay and "12354" in hay and "harbor" in hay


def test_limits_and_timeout_clamps(tmp_path):
    store_mod = submodule("store")
    store = store_mod.UscgStore(_services(tmp_path))
    assert store._timeout() == 15.0
    assert store_mod.UscgStore(_services(tmp_path, request_timeout_seconds=0))._timeout() == 1.0
    assert store_mod.UscgStore(_services(tmp_path, request_timeout_seconds=999))._timeout() == 120.0
    assert store_mod.UscgStore(_services(tmp_path, request_timeout_seconds="x"))._timeout() == 15.0

    assert store_mod._limit(None, 10, 25) == 10
    assert store_mod._limit(0, 10, 25) == 1
    assert store_mod._limit(-9, 10, 25) == 1
    assert store_mod._limit(999, 10, 25) == 25
    assert store_mod._limit(25.0, 10, 25) == 25
    for bad in ("x", 2.5, True, []):
        with pytest.raises(store_mod.UscgError) as excinfo:
            store_mod._limit(bad, 10, 25)
        assert excinfo.value.reason == "invalid_limit"


def test_transport_fetcher_failures_http_errors_and_gzip(tmp_path):
    store_mod = submodule("store")

    def broken(method, url, headers, data):
        raise RuntimeError("transport exploded")

    store = store_mod.UscgStore(_services(tmp_path), fetcher=broken)
    with pytest.raises(store_mod.UscgError) as excinfo:
        store.alerts()
    assert excinfo.value.reason == "network"
    assert "RuntimeError" in str(excinfo.value)

    bad_status = store_mod.UscgStore(
        _services(tmp_path), fetcher=lambda *a: store_mod.HttpResult(429, {}, b"")
    )
    with pytest.raises(store_mod.UscgError) as excinfo:
        bad_status.alerts()
    assert excinfo.value.reason == "rate_limited"

    assert store_mod._http_error("x", 500).reason == "http"
    assert store_mod._http_error("x", 400).reason == "bad_request"
    assert store_mod._http_error("x", 404).reason == "not_found"
    assert store_mod._http_error("x", 429).reason == "rate_limited"
    assert store_mod._http_error("x", 401).reason == "auth_failed"
    assert store_mod._http_error("x", 403).reason == "auth_failed"

    with pytest.raises(store_mod.UscgError) as excinfo:
        store_mod._decode_json("test", b"\x1f\x8bnot gzip")
    assert excinfo.value.reason == "bad_upstream_response"
    with pytest.raises(store_mod.UscgError) as excinfo:
        store_mod._maybe_gunzip("test", b"\x1f\x8bnot gzip")
    assert excinfo.value.reason == "bad_upstream_response"


def test_gzip_html_and_xml_payloads(tmp_path):
    store_mod = submodule("store")
    html = """<table><tr><td>Number</td><td>MIC</td><td>Company Name</td><td>Model Name</td>
    <td>Problem 1</td><td>Opened On</td></tr><tr><td>26MF0001</td><td>M</td><td>Co</td>
    <td>Model</td><td></td><td>2026-01-01</td></tr></table>"""
    fetch, _ = _fetcher({"recalls.php": gzip.compress(html.encode("utf-8"))})
    result = store_mod.UscgStore(_services(tmp_path), fetcher=fetch).recalls()
    assert result["count"] == 1 and result["recalls"][0]["id"] == "26MF0001"

    xml = b"<LNM><WEEK>1/27</WEEK><DISCREPANCIES><DISCREPANCY><DISCREPANCY_UNIQUE_IDENTIFIER>x</DISCREPANCY_UNIQUE_IDENTIFIER><AID><AID_NAME>Aid</AID_NAME></AID><STATUS><SUMMARY>MISSING</SUMMARY></STATUS></DISCREPANCY></DISCREPANCIES><TEMPORARY_CHANGES/></LNM>"
    fetch2, _ = _fetcher({"LNM.xml": gzip.compress(xml)})
    result2 = store_mod.UscgStore(_services(tmp_path), fetcher=fetch2).notices()
    assert result2["lnm_week"] == "1/27" and result2["count"] == 1


def test_tool_status_failure(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    def boom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.UscgStore, "status", boom)
    err = tools_mod.status(services)
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "error"
    assert "USCG Notice status failed" in err.message


class _FakeResponse:
    def __init__(self, payload=None, *, raw=None, headers=None, status=200):
        self._body = raw if raw is not None else _bytes(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_cli_error_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "api.weather.gov" in url:
            return _FakeResponse("<html>nope</html>")
        if "recalls.php" in url:
            return _FakeResponse("<html><body>no table</body></html>")
        if "LNM.xml" in url:
            return _FakeResponse("<LNM>")
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        alerts = host.run_command("uscg alerts", ["--json"])
        assert alerts.status == 1 and alerts.text.startswith("✗")
        assert "not valid JSON" in alerts.text

        recalls = host.run_command("uscg recalls", ["--json"])
        assert recalls.status == 1 and recalls.text.startswith("✗")
        assert "recalls table not found" in recalls.text

        notices = host.run_command("uscg notices", ["--json"])
        assert notices.status == 1 and notices.text.startswith("✗")
        assert "LNM XML was not well-formed" in notices.text

    # Network failure surfaces as a CLI error, not a traceback.
    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        lambda request, timeout=None: (_ for _ in ()).throw(urllib.error.URLError("offline")),
    )
    host2 = _host(tmp_path)
    with host2:
        down = host2.run_command("uscg alerts")
        assert down.status == 1 and down.text.startswith("✗")
        assert "network" in down.text.lower()

        bad_zone = host2.run_command("uscg alerts", ["--zone", "nope"])
        assert bad_zone.status == 1 and bad_zone.text.startswith("✗")
        assert "zone must be" in bad_zone.text
