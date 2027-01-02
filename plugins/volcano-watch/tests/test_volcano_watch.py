"""Volcano Watch: USGS HANS normalization, joins, tools and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost

from volcano_watch_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000
UA_PREFIX = "EvaVolcanoWatch/0.1"

US_VOLCANOES = [
    {
        "obs_abbr": "avo",
        "obs_fullname": "Alaska Volcano Observatory",
        "obs_email": "avo-sci@usgs.gov",
        "volcano_cd": "ak111",
        "vnum": "311120",
        "volcano_name": "Great Sitkin",
        "region": "Alaska - Aleutians",
        "latitude": 52.0765,
        "longitude": -176.1109,
        "elevation_meters": 1740,
        "boilerplate": "",
        "volcano_url": "https://www.avo.alaska.edu/activity/GreatSitkin.php",
        "volcano_image_url": "https://avo.alaska.edu/images/great-sitkin.jpg",
        "nvews_threat": "High Threat",
        "icao_coordinates": "N5205 W17607",
    },
    {
        "obs_abbr": "hvo",
        "obs_fullname": "Hawaiian Volcano Observatory",
        "obs_email": "hvo-info@usgs.gov",
        "volcano_cd": "hi3",
        "vnum": "332010",
        "volcano_name": "Kilauea",
        "region": "Hawaii",
        "latitude": 19.421,
        "longitude": -155.287,
        "elevation_meters": 1247,
        "boilerplate": "",
        "volcano_url": "https://www.usgs.gov/volcanoes/kilauea",
        "volcano_image_url": "https://avo.alaska.edu/images/kilauea.jpg",
        "nvews_threat": "Very High Threat",
        "icao_coordinates": "N1925 W15517",
    },
    {
        "obs_abbr": "avo",
        "obs_fullname": "Alaska Volcano Observatory",
        "obs_email": "avo-sci@usgs.gov",
        "volcano_cd": "ak3",
        "vnum": "311800",
        "volcano_name": "Adagdak",
        "region": "Alaska - Aleutians",
        "latitude": 51.9905,
        "longitude": -176.5852,
        "elevation_meters": 645,
        "boilerplate": "",
        "volcano_url": "https://avo.alaska.edu/volcanoes/volcinfo.php?volcname=Adagdak",
        "volcano_image_url": "",
        "nvews_threat": "Moderate Threat",
        "icao_coordinates": "N5159 W17635",
    },
    {
        "obs_abbr": "nmi",
        "obs_fullname": "Northern Mariana Islands",
        "obs_email": "nmi@usgs.gov",
        "volcano_cd": "nmi1",
        "vnum": "284141",
        "volcano_name": "Ahyi Seamount",
        "region": "Northern Mariana Islands",
        "latitude": 20.43,
        "longitude": 145.03,
        "elevation_meters": -79,
        "boilerplate": "",
        "volcano_url": "https://volcanoes.usgs.gov/volcanoes/ahyi/",
        "volcano_image_url": "",
        "nvews_threat": "Unrest",
        "icao_coordinates": "N2026 E14502",
    },
    {
        "obs_abbr": "cvo",
        "obs_fullname": "Cascades Volcano Observatory",
        "obs_email": "cvo@usgs.gov",
        "volcano_cd": "wa1",
        "vnum": "321030",
        "volcano_name": "Mount Rainier",
        "region": "Washington",
        "latitude": 46.853,
        "longitude": -121.76,
        "elevation_meters": 4392,
        "boilerplate": "",
        "volcano_url": "https://www.usgs.gov/volcanoes/mount-rainier",
        "volcano_image_url": "",
        "nvews_threat": "Very High Threat",
        "icao_coordinates": "N4651 W12145",
    },
    {
        "obs_abbr": "avo",
        "obs_fullname": "Alaska Volcano Observatory",
        "obs_email": "avo-sci@usgs.gov",
        "volcano_cd": "ak298",
        "vnum": "0",
        "volcano_name": "Ungulungwak Hill-Ingrichuak Hill",
        "region": "Alaska - Southwest Alaska",
        "latitude": 62.1778,
        "longitude": -164.0936,
        "elevation_meters": 188,
        "boilerplate": "",
        "volcano_url": "https://avo.alaska.edu/volcanoes/volcinfo.php?volcname=Ungulungwak",
        "volcano_image_url": "",
        "nvews_threat": "",
        "icao_coordinates": "N6211 W16406",
    },
]

MONITORED = [
    {
        "volcano_name": "Great Sitkin",
        "vnum": "311120",
        "sent_utc": "2027-01-01 19:21:45",
        "sent_unixtime": 1798831305,
        "alert_level": "WATCH",
        "color_code": "ORANGE",
        "volcano_cd": "ak111",
        "obs_fullname": "Alaska Volcano Observatory",
        "obs_abbr": "avo",
        "notice_type_cd": "WU",
        "notice_identifier": "DOI-USGS-AVO-2027-01-01T18:28:57+00:00",
        "notice_url": "https://volcanoes.usgs.gov/hans-public/notice/DOI-USGS-AVO-2027-01-01T18:28:57+00:00",
        "notice_data": "https://volcanoes.usgs.gov/hans-public/api/notice/getNotice/DOI-USGS-AVO-2027-01-01T18:28:57+00:00",
    },
    {
        "volcano_name": "Kilauea",
        "vnum": "332010",
        "sent_utc": "2027-01-01 19:11:16",
        "sent_unixtime": 1798830676,
        "alert_level": "ADVISORY",
        "color_code": "YELLOW",
        "volcano_cd": "hi3",
        "obs_fullname": "Hawaiian Volcano Observatory",
        "obs_abbr": "hvo",
        "notice_type_cd": "DU",
        "notice_identifier": "DOI-USGS-HVO-2027-01-01T18:04:33+00:00",
        "notice_url": "https://volcanoes.usgs.gov/hans-public/notice/DOI-USGS-HVO-2027-01-01T18:04:33+00:00",
        "notice_data": "https://volcanoes.usgs.gov/hans-public/api/notice/getNotice/DOI-USGS-HVO-2027-01-01T18:04:33+00:00",
    },
    {
        "volcano_name": "Ahyi Seamount",
        "vnum": "284141",
        "sent_utc": "2026-12-31 19:38:34",
        "sent_unixtime": 1798745914,
        "alert_level": "ADVISORY",
        "color_code": "YELLOW",
        "volcano_cd": "nmi1",
        "obs_fullname": "Northern Mariana Islands",
        "obs_abbr": "nmi",
        "notice_type_cd": "WU",
        "notice_identifier": "DOI-USGS-NMI-2026-12-31T19:37:14+00:00",
        "notice_url": "https://volcanoes.usgs.gov/hans-public/notice/DOI-USGS-NMI-2026-12-31T19:37:14+00:00",
        "notice_data": "https://volcanoes.usgs.gov/hans-public/api/notice/getNotice/DOI-USGS-NMI-2026-12-31T19:37:14+00:00",
    },
    {
        "volcano_name": "Adagdak",
        "vnum": "311800",
        "sent_utc": "2019-09-06 18:29:39",
        "sent_unixtime": 1567794579,
        "alert_level": "NORMAL",
        "color_code": "GREEN",
        "volcano_cd": "ak3",
        "obs_fullname": "Alaska Volcano Observatory",
        "obs_abbr": "avo",
        "notice_type_cd": "IS",
        "notice_identifier": "DOI-USGS-AVO-2019-09-04T15:47:55-08:00",
        "notice_url": "https://volcanoes.usgs.gov/hans-public/notice/DOI-USGS-AVO-2019-09-04T15:47:55-08:00",
        "notice_data": "https://volcanoes.usgs.gov/hans-public/api/notice/getNotice/DOI-USGS-AVO-2019-09-04T15:47:55-08:00",
    },
    {
        "volcano_name": "Ungulungwak Hill-Ingrichuak Hill",
        "vnum": "0",
        "sent_utc": "2020-01-01 00:00:00",
        "sent_unixtime": 1577836800,
        "alert_level": "UNASSIGNED",
        "color_code": "UNASSIGNED",
        "volcano_cd": "ak298",
        "obs_fullname": "Alaska Volcano Observatory",
        "obs_abbr": "avo",
        "notice_type_cd": "IS",
        "notice_identifier": "DOI-USGS-AVO-2020-01-01T00:00:00+00:00",
        "notice_url": "https://volcanoes.usgs.gov/hans-public/notice/DOI-USGS-AVO-2020-01-01T00:00:00+00:00",
        "notice_data": "https://volcanoes.usgs.gov/hans-public/api/notice/getNotice/DOI-USGS-AVO-2020-01-01T00:00:00+00:00",
    },
    {
        "volcano_name": "Alaskan Volcanoes",
        "vnum": None,
        "sent_utc": "2010-08-20 20:39:48",
        "sent_unixtime": 1282336788,
        "alert_level": "NORMAL",
        "color_code": "GREEN",
        "volcano_cd": "avo",
        "obs_fullname": "Alaska Volcano Observatory",
        "obs_abbr": "avo",
        "notice_type_cd": "WU",
        "notice_identifier": "DOI-USGS-AVO-2010-08-20T20:39:48-00:00",
        "notice_url": "https://volcanoes.usgs.gov/hans-public/notice/DOI-USGS-AVO-2010-08-20T20:39:48-00:00",
        "notice_data": "https://volcanoes.usgs.gov/hans-public/api/notice/getNotice/DOI-USGS-AVO-2010-08-20T20:39:48-00:00",
    },
]

ELEVATED = [row for row in MONITORED if row["vnum"] in ("311120", "332010", "284141")]

DETAIL_311120 = {
    "volcano_name": "Great Sitkin",
    "vnum": "311120",
    "obs_abbr": "avo",
    "obs_fullname": "Alaska Volcano Observatory",
    "volcano_cd": "ak111",
    "region": "Aleutians",
    "latitude": 52.0765,
    "longitude": -176.1109,
    "elevation_meters": 1740,
    "boilerplate": (
        '<a href="https://avo.alaska.edu/volcano/great-sitkin">Great Sitkin '
        "Volcano</a> is a <b>basaltic andesite</b> volcano in the central "
        "Aleutian Islands."
    ),
    "volcano_url": "https://www.avo.alaska.edu/activity/GreatSitkin.php",
    "volcano_image_url": "https://avo.alaska.edu/images/great-sitkin.jpg",
    "nvews_threat": "High Threat",
    "icao_coordinates": "N5205 W17607",
    "hans_url": "https://volcanoes.usgs.gov/hans-public/volcano/311120",
    "hans_data_url": "https://volcanoes.usgs.gov/hans-public/api/volcano/getVolcano/311120",
    "newest_notice_url": "https://volcanoes.usgs.gov/hans-public/api/volcano/newestForVolcano/311120",
}

DETAIL_311800 = {
    "volcano_name": "Adagdak",
    "vnum": "311800",
    "obs_abbr": "avo",
    "obs_fullname": "Alaska Volcano Observatory",
    "volcano_cd": "ak3",
    "region": "Aleutians",
    "latitude": 51.9905,
    "longitude": -176.5852,
    "elevation_meters": 645,
    "boilerplate": "",
    "volcano_url": "https://avo.alaska.edu/volcanoes/volcinfo.php?volcname=Adagdak",
    "volcano_image_url": "",
    "nvews_threat": "Moderate Threat",
    "icao_coordinates": "N5159 W17635",
    "hans_url": "https://volcanoes.usgs.gov/hans-public/volcano/311800",
    "hans_data_url": "https://volcanoes.usgs.gov/hans-public/api/volcano/getVolcano/311800",
    "newest_notice_url": "https://volcanoes.usgs.gov/hans-public/api/volcano/newestForVolcano/311800",
}

NEWEST_311120 = {
    "noticeHtml": (
        "<center><b>ALASKA VOLCANO OBSERVATORY WEEKLY UPDATE</b></center><br/>"
        '<span name="synopsis"><b>Summary:</b> Slow eruption of lava within '
        "the summit crater likely continues; very low-level seismicity "
        "persists.</span>"
    ),
    "noticeTitle": "ALASKA VOLCANO OBSERVATORY WEEKLY UPDATE",
    "noticeType": "Weekly Update",
    "sentUtc": "2027-01-01",
    "sent_unixtime": 1798831305,
    "obs": "avo",
    "obsFullname": "Alaska Volcano Observatory",
    "noticeId": "DOI-USGS-AVO-2027-01-01T18:28:57+00:00",
    "noticeUrl": "https://vhptools.usgs.gov/hans2//hans2/view/notice/DOI-USGS-AVO-2027-01-01T18:28:57+00:00",
    "noticeTypeCd": "WU",
    "noticeData": "https://vhptools.usgs.gov/hans2//hans2/apiv2/hansApi/notice/DOI-USGS-AVO-2027-01-01T18:28:57+00:00",
    "noticeHighestAlertLevel": "WATCH",
    "noticeHighestColorCode": "ORANGE",
    "noticeSections": [{"sectionHtml": "<p>Weekly update body</p>"}],
    "volcanoCdsCsv": "ak111,ak112",
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, bytes):
            self._body = payload
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        ["volcano_status", "volcano_elevated", "volcano_list", "volcano_detail"]
    )
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: volcano-watch" in text
    assert "manifest_version: 2" in text
    assert "kind: standalone" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "request_timeout_seconds:" in text
    assert "volcano" in text and "research" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "volcano",
        "volcano detail",
        "volcano elevated",
        "volcano list",
        "volcano status",
    ]


def test_status_offline_metadata(tmp_path):
    store_mod = submodule("store")

    def boom(*args, **kwargs):
        raise AssertionError("status must not make a network request")

    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=boom, clock=lambda: NOW)
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "volcano-watch"
    source = result["source"]
    assert source["keyless"] is True and source["requires_key"] is False
    assert source["verified_live"] == "2027-01-02"
    assert source["endpoints"]["elevated"].endswith("/getElevatedVolcanoes")
    assert source["endpoints"]["monitored"].endswith("/getMonitoredVolcanoes")
    assert source["endpoints"]["us_volcanoes"].endswith("/getUSVolcanoes")
    assert "{vnumOrVolcanoCd}" in source["endpoints"]["volcano"]
    assert "getVolcanoes" in source["unavailable_probed"]
    assert "getVolcanoAlertLevel" in " ".join(source["unavailable_probed"].keys())
    assert source["live_probe_2027_01_02"]["getUSVolcanoes"] == 170
    assert result["coverage"].startswith("USGS-monitored US volcanoes")
    assert result["alert_levels"] == ["NORMAL", "ADVISORY", "WATCH", "WARNING"]
    assert result["color_codes"] == ["GREEN", "YELLOW", "ORANGE", "RED"]
    assert result["limits"]["list_limit_max"] == 100
    assert result["limits"]["request_timeout_seconds"] == 25
    assert result["global_context"]["integrated"] is False
    assert result["global_context"]["url"] == "https://volcano.si.edu/"
    caveats = " ".join(result["caveats"])
    assert "interim updates may lag" in caveats
    assert "Not for aviation decisions" in caveats
    assert "Smithsonian GVP" in caveats


def test_elevated_parsing_and_normalization(tmp_path):
    store_mod = submodule("store")
    rows = [
        {
            **ELEVATED[0],
            "alert_level": " watch ",
            "color_code": "orange",
        },
        {
            **ELEVATED[1],
            "alert_level": "UNASSIGNED",
            "color_code": "UNASSIGNED",
            "notice_url": "",
        },
        {
            "obs_fullname": "Northern Mariana Islands",
            "obs_abbr": "nmi",
            "volcano_name": "Ahyi Seamount",
            "vnum": "284141",
            "notice_type_cd": "WU",
            "notice_identifier": "DOI-USGS-NMI-2026-12-31T19:37:14+00:00",
            "sent_utc": "2026-12-31 19:38:34",
        },
        {"volcano_name": "No Vnum", "alert_level": "WATCH", "color_code": "RED"},
    ]
    fetch, calls = _fetcher({"getElevatedVolcanoes": rows})
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.elevated()
    assert result["ok"] is True and result["count"] == 3
    assert result["fetched_at"].endswith("Z")
    assert len(calls) == 1
    url, headers = calls[0]
    assert url == store_mod.ELEVATED_URL
    assert headers["User-Agent"].startswith(UA_PREFIX)
    assert headers["Accept"] == "application/json"

    first, second, third = result["volcanoes"]
    assert first["vnum"] == "311120" and first["name"] == "Great Sitkin"
    assert first["alert_level"] == "WATCH" and first["color_code"] == "ORANGE"
    assert first["updated"] == "2027-01-01T19:21:45Z"
    assert first["observatory"] == "Alaska Volcano Observatory"
    assert first["observatory_abbr"] == "avo"
    assert first["notice_type"] == "WU"
    assert first["notice_id"] == "DOI-USGS-AVO-2027-01-01T18:28:57+00:00"
    assert first["notice_url"].startswith(
        "https://volcanoes.usgs.gov/hans-public/notice/"
    )
    assert first["url"] == "https://volcanoes.usgs.gov/hans-public/volcano/311120"
    assert first["hans_url"] == first["url"]
    assert second["alert_level"] == "UNASSIGNED"
    assert second["color_code"] == "UNASSIGNED"
    assert second["notice_url"] == (
        "https://volcanoes.usgs.gov/hans-public/notice/"
        "DOI-USGS-HVO-2027-01-01T18:04:33+00:00"
    )
    assert third["alert_level"] is None and third["color_code"] is None
    assert third["updated"] == "2026-12-31T19:38:34Z"
    assert third["notice_url"] == (
        "https://volcanoes.usgs.gov/hans-public/notice/"
        "DOI-USGS-NMI-2026-12-31T19:37:14+00:00"
    )
    assert third["observatory"] == "Northern Mariana Islands"


def test_elevated_empty_and_bad_payloads(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"getElevatedVolcanoes": []})
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    empty = store.elevated()
    assert empty["count"] == 0 and empty["volcanoes"] == []
    assert "No volcanoes are currently listed" in empty["note"]

    for payload in ({"not": "a list"}, ["junk", 3], [{"vnum": "1"}]):
        fetch, _ = _fetcher({"getElevatedVolcanoes": payload})
        bad = store_mod.VolcanoStore(
            _services(tmp_path), fetcher=fetch, clock=lambda: NOW
        )
        with pytest.raises(store_mod.VolcanoError) as info:
            bad.elevated()
        assert info.value.reason == "bad_upstream_response"


def test_list_join_sort_filter_and_limit(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {"getUSVolcanoes": US_VOLCANOES, "getMonitoredVolcanoes": MONITORED}
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.list_volcanoes()
    assert result["ok"] is True
    assert result["count"] == 6 and result["total"] == 6
    assert result["truncated"] is False
    assert result["filters"] == {"query": None, "region": None}
    assert result["errors"] == []
    assert len(calls) == 2
    assert "getUSVolcanoes" in calls[0][0]
    assert "getMonitoredVolcanoes" in calls[1][0]
    names = [item["name"] for item in result["volcanoes"]]
    assert names == sorted(names, key=str.casefold)
    by_vnum = {item["vnum"]: item for item in result["volcanoes"]}

    great = by_vnum["311120"]
    assert great["name"] == "Great Sitkin"
    assert great["observatory"] == "Alaska Volcano Observatory"
    assert great["region"] == "Alaska - Aleutians"
    assert great["lat"] == 52.0765 and great["lon"] == -176.1109
    assert great["elevation_m"] == 1740
    assert great["alert_level"] == "WATCH" and great["color_code"] == "ORANGE"
    assert great["updated"] == "2027-01-01T19:21:45Z"
    assert great["url"] == "https://www.avo.alaska.edu/activity/GreatSitkin.php"
    assert great["hans_url"] == "https://volcanoes.usgs.gov/hans-public/volcano/311120"

    adagdak = by_vnum["311800"]
    assert adagdak["alert_level"] == "NORMAL" and adagdak["color_code"] == "GREEN"

    # Mount Rainier is in getUSVolcanoes but has no monitored status row.
    rainier = by_vnum["321030"]
    assert rainier["alert_level"] is None and rainier["color_code"] is None
    assert rainier["updated"] is None

    # vnum "0" exists in both lists and keeps its UNASSIGNED status.
    zero = by_vnum["0"]
    assert zero["alert_level"] == "UNASSIGNED"
    assert zero["color_code"] == "UNASSIGNED"
    assert zero["elevation_m"] == 188
    assert zero["nvews_threat"] is None

    # The observatory-wide null-vnum row is not joined to any volcano.
    assert "Alaskan Volcanoes" not in {item["name"] for item in result["volcanoes"]}

    filtered = store.list_volcanoes(query="SITKIN")
    assert [item["vnum"] for item in filtered["volcanoes"]] == ["311120"]
    assert filtered["total"] == 1

    regional = store.list_volcanoes(region="alaska - aleutians")
    assert sorted(item["vnum"] for item in regional["volcanoes"]) == [
        "311120",
        "311800",
    ]

    hawaii = store.list_volcanoes(region="hawaii")
    assert [item["vnum"] for item in hawaii["volcanoes"]] == ["332010"]

    limited = store.list_volcanoes(limit=2)
    assert limited["count"] == 2 and limited["total"] == 6
    assert limited["truncated"] is True
    assert len(limited["volcanoes"]) == 2

    combo = store.list_volcanoes(query="a", region="alaska", limit=1)
    assert combo["count"] == 1 and combo["total"] >= 2
    assert combo["truncated"] is True

    for bad_limit in (0, 101, -5):
        with pytest.raises(store_mod.VolcanoError) as info:
            store.list_volcanoes(limit=bad_limit)
        assert info.value.reason == "invalid_arguments"
    for bad in (True, "10", 2.5, None):
        with pytest.raises(store_mod.VolcanoError) as info:
            store.list_volcanoes(limit=bad)
        assert info.value.reason == "invalid_arguments"


def test_list_graceful_when_monitored_fails(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(
        {
            "getUSVolcanoes": US_VOLCANOES,
            "getMonitoredVolcanoes": urllib.error.URLError("down"),
        }
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.list_volcanoes()
    assert result["ok"] is True and result["count"] == 6
    assert result["errors"] and result["errors"][0]["source"] == "getMonitoredVolcanoes"
    assert all(item["alert_level"] is None for item in result["volcanoes"])
    assert all(item["color_code"] is None for item in result["volcanoes"])

    fetch, _ = _fetcher({"getUSVolcanoes": {"not": "a list"}})
    bad = store_mod.VolcanoStore(
        _services(tmp_path), fetcher=fetch, clock=lambda: NOW
    )
    with pytest.raises(store_mod.VolcanoError) as info:
        bad.list_volcanoes()
    assert info.value.reason == "bad_upstream_response"

    fetch, _ = _fetcher({"getUSVolcanoes": ["junk"]})
    bad_rows = store_mod.VolcanoStore(
        _services(tmp_path), fetcher=fetch, clock=lambda: NOW
    )
    with pytest.raises(store_mod.VolcanoError) as info:
        bad_rows.list_volcanoes()
    assert info.value.reason == "bad_upstream_response"


def test_detail_full_with_status_and_notice(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "getVolcano/311120": DETAIL_311120,
            "getMonitoredVolcanoes": MONITORED,
            "newestForVolcano/311120": NEWEST_311120,
        }
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.detail("311120")
    assert result["ok"] is True
    assert result["warnings"] == []
    assert len(calls) == 3
    volcano = result["volcano"]
    assert volcano["vnum"] == "311120" and volcano["name"] == "Great Sitkin"
    assert volcano["observatory"] == "Alaska Volcano Observatory"
    assert volcano["observatory_abbr"] == "avo"
    assert volcano["volcano_cd"] == "ak111"
    assert volcano["region"] == "Aleutians"
    assert volcano["lat"] == 52.0765 and volcano["lon"] == -176.1109
    assert volcano["elevation_m"] == 1740
    assert volcano["nvews_threat"] == "High Threat"
    assert volcano["icao_coordinates"] == "N5205 W17607"
    assert volcano["alert_level"] == "WATCH"
    assert volcano["color_code"] == "ORANGE"
    assert volcano["updated"] == "2027-01-01T19:21:45Z"
    assert volcano["status_available"] is True
    assert volcano["status_source"] == "getMonitoredVolcanoes"
    assert volcano["status_notice_url"] == (
        "https://volcanoes.usgs.gov/hans-public/notice/"
        "DOI-USGS-AVO-2027-01-01T18:28:57+00:00"
    )
    assert volcano["url"] == "https://www.avo.alaska.edu/activity/GreatSitkin.php"
    assert volcano["volcano_url"] == volcano["url"]
    assert volcano["hans_url"] == "https://volcanoes.usgs.gov/hans-public/volcano/311120"
    assert volcano["hans_data_url"].endswith("/getVolcano/311120")
    assert volcano["newest_notice_url"].endswith("/newestForVolcano/311120")
    assert volcano["volcano_image_url"] == "https://avo.alaska.edu/images/great-sitkin.jpg"
    assert volcano["description"] == (
        "Great Sitkin Volcano is a basaltic andesite volcano in the central "
        "Aleutian Islands."
    )
    assert volcano["description_truncated"] is False

    notice = volcano["latest_notice"]
    assert notice["notice_id"] == "DOI-USGS-AVO-2027-01-01T18:28:57+00:00"
    assert notice["title"] == "ALASKA VOLCANO OBSERVATORY WEEKLY UPDATE"
    assert notice["type"] == "Weekly Update" and notice["type_code"] == "WU"
    assert notice["sent_utc"] == "2027-01-01T19:21:45Z"
    assert notice["url"] == (
        "https://volcanoes.usgs.gov/hans-public/notice/"
        "DOI-USGS-AVO-2027-01-01T18:28:57+00:00"
    )
    assert notice["highest_alert_level"] == "WATCH"
    assert notice["highest_color_code"] == "ORANGE"
    assert "may belong to another volcano" in notice["highest_note"]
    assert notice["volcano_codes"] == "ak111,ak112"
    assert "Slow eruption of lava" in notice["summary"]
    assert "<" not in notice["summary"]
    assert notice["summary_truncated"] is False
    assert set(result["source_urls"]) == {
        "volcano",
        "alert_status",
        "latest_notice",
        "docs",
    }


def test_detail_unmonitored_and_no_notice(tmp_path):
    store_mod = submodule("store")
    monitored_without_adagdak = [
        row for row in MONITORED if row["vnum"] != "311800"
    ]
    fetch, _ = _fetcher(
        {
            "getVolcano/311800": DETAIL_311800,
            "getMonitoredVolcanoes": monitored_without_adagdak,
            "newestForVolcano/311800": "",
        }
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.detail("311800")
    volcano = result["volcano"]
    assert result["warnings"] == []
    assert volcano["name"] == "Adagdak"
    assert volcano["status_available"] is False
    assert volcano["status_source"] is None
    assert volcano["alert_level"] is None and volcano["color_code"] is None
    assert volcano["updated"] is None
    assert volcano["latest_notice"] is None
    assert volcano["description"] is None
    assert volcano["description_truncated"] is False
    assert volcano["url"] == (
        "https://avo.alaska.edu/volcanoes/volcinfo.php?volcname=Adagdak"
    )


def test_detail_not_found_and_invalid_vnum(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"getVolcano/123456": ""})
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.VolcanoError) as info:
        store.detail("123456")
    assert info.value.reason == "not_found"
    assert "no volcano with vnum 123456" in str(info.value)

    for bad in ("abc", "12a45", "1234567", "", "  ", None):
        with pytest.raises(store_mod.VolcanoError) as info:
            store.detail(bad)
        assert info.value.reason == "invalid_arguments"

    fetch, _ = _fetcher(
        {"getVolcano/999999": {"error": "Did not find volcano/getVolcano/999999"}}
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.VolcanoError) as info:
        store.detail("999999")
    assert info.value.reason == "not_found"

    fetch, _ = _fetcher({"getVolcano/555555": {"foo": "bar"}})
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.VolcanoError) as info:
        store.detail("555555")
    assert info.value.reason == "bad_upstream_response"


def test_detail_supplementary_failures_become_warnings(tmp_path):
    store_mod = submodule("store")

    # newestForVolcano failure: detail still returns, notice is None.
    fetch, _ = _fetcher(
        {
            "getVolcano/311120": DETAIL_311120,
            "getMonitoredVolcanoes": MONITORED,
            "newestForVolcano/311120": RuntimeError("notice down"),
        }
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.detail("311120")
    assert result["volcano"]["status_available"] is True
    assert result["volcano"]["latest_notice"] is None
    assert result["warnings"][0]["source"] == "newestForVolcano"
    assert "request failed (RuntimeError)" in result["warnings"][0]["error"]

    # monitored failure: detail still returns, status is unavailable.
    fetch, _ = _fetcher(
        {
            "getVolcano/311120": DETAIL_311120,
            "getMonitoredVolcanoes": RuntimeError("monitor down"),
            "newestForVolcano/311120": NEWEST_311120,
        }
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.detail("311120")
    volcano = result["volcano"]
    assert volcano["status_available"] is False
    assert volcano["alert_level"] is None and volcano["color_code"] is None
    assert volcano["latest_notice"] is not None
    # Without the monitored row the public HANS URL is built from noticeId.
    assert volcano["latest_notice"]["url"] == (
        "https://volcanoes.usgs.gov/hans-public/notice/"
        "DOI-USGS-AVO-2027-01-01T18:28:57+00:00"
    )
    assert result["warnings"][0]["source"] == "getMonitoredVolcanoes"

    # Error/odd notice payloads are warnings, not detail failures.
    fetch, _ = _fetcher(
        {
            "getVolcano/311120": DETAIL_311120,
            "getMonitoredVolcanoes": MONITORED,
            "newestForVolcano/311120": {"error": "boom"},
        }
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.detail("311120")
    assert result["volcano"]["latest_notice"] is None
    assert result["warnings"][0]["source"] == "newestForVolcano"

    fetch, _ = _fetcher(
        {
            "getVolcano/311120": DETAIL_311120,
            "getMonitoredVolcanoes": MONITORED,
            "newestForVolcano/311120": ["unexpected"],
        }
    )
    store = store_mod.VolcanoStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.detail("311120")
    assert result["volcano"]["latest_notice"] is None
    assert result["warnings"][0]["source"] == "newestForVolcano"


def test_tool_handlers_return_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    # Handler-level validation runs before any network call.
    bad_detail = tools_mod.detail(
        services, tools_mod.VolcanoDetailParams(vnum="abc")
    )
    assert isinstance(bad_detail, ToolError)
    assert bad_detail.details["reason"] == "invalid_arguments"
    bad_limit = tools_mod.list_volcanoes(
        services, tools_mod.VolcanoListParams(limit=101)
    )
    assert isinstance(bad_limit, ToolError)
    assert bad_limit.details["reason"] == "invalid_arguments"

    def boom(self, *a, **k):
        raise store_mod.VolcanoError("getElevatedVolcanoes: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.VolcanoStore, "elevated", boom)
    failed = tools_mod.elevated(services)
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "http" and "HTTP 503" in failed.message

    monkeypatch.setattr(store_mod.VolcanoStore, "list_volcanoes", boom)
    failed_list = tools_mod.list_volcanoes(
        services, tools_mod.VolcanoListParams(query="x")
    )
    assert isinstance(failed_list, ToolError)
    assert failed_list.details["reason"] == "http"

    monkeypatch.setattr(store_mod.VolcanoStore, "detail", boom)
    failed_detail = tools_mod.detail(
        services, tools_mod.VolcanoDetailParams(vnum="311120")
    )
    assert isinstance(failed_detail, ToolError)
    assert failed_detail.details["reason"] == "http"

    def boom_generic(self, *a, **k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(store_mod.VolcanoStore, "status", boom_generic)
    failed_status = tools_mod.status(services)
    assert isinstance(failed_status, ToolError)
    assert failed_status.details["reason"] == "error"
    assert "Volcano status failed" in failed_status.message

    # Success path returns a dict, never a ToolError.
    monkeypatch.setattr(
        store_mod.VolcanoStore,
        "status",
        lambda self: {"ok": True, "plugin": "volcano-watch"},
    )
    ok_status = tools_mod.status(services)
    assert ok_status == {"ok": True, "plugin": "volcano-watch"}

    with pytest.raises(Exception):
        tools_mod.VolcanoDetailParams()
    with pytest.raises(Exception):
        tools_mod.VolcanoDetailParams(vnum="311120", extra="x")
    with pytest.raises(Exception):
        tools_mod.VolcanoListParams(limit="50")


def test_default_urllib_path_and_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(
            {
                "url": url,
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        if "getUSVolcanoes" in url:
            return _FakeResponse(US_VOLCANOES)
        if "getMonitoredVolcanoes" in url:
            return _FakeResponse(MONITORED)
        if "getElevatedVolcanoes" in url:
            return _FakeResponse(ELEVATED)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    store = store_mod.VolcanoStore(services, clock=lambda: NOW)
    result = store.list_volcanoes(query="Kilauea")
    assert result["count"] == 1 and result["volcanoes"][0]["vnum"] == "332010"
    assert len(captured) == 2
    assert captured[0]["url"].startswith(
        "https://volcanoes.usgs.gov/hans-public/api/volcano/getUSVolcanoes"
    )
    assert captured[0]["headers"]["user-agent"].startswith(UA_PREFIX)
    assert captured[0]["headers"]["accept"] == "application/json"
    assert captured[0]["timeout"] == 7.0
    assert captured[1]["timeout"] == 7.0

    # HTTP error -> reason http
    def http_error(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 503, "Unavailable", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.VolcanoError) as info:
        store.elevated()
    assert info.value.reason == "http" and "HTTP 503" in str(info.value)

    # Network error -> reason network
    def url_error(request, timeout=None):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.VolcanoError) as info:
        store.elevated()
    assert info.value.reason == "network"

    # Invalid JSON -> bad_upstream_response
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.VolcanoError) as info:
        store.elevated()
    assert info.value.reason == "bad_upstream_response"

    # Empty body at a list endpoint -> bad_upstream_response
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b""),
    )
    with pytest.raises(store_mod.VolcanoError) as info:
        store.elevated()
    assert info.value.reason == "bad_upstream_response"

    # Oversized body -> too_large
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"x" * 20),
    )
    with pytest.raises(store_mod.VolcanoError) as info:
        store.elevated()
    assert info.value.reason == "too_large"


def test_fetcher_accepts_json_bytes_and_strings(tmp_path):
    store_mod = submodule("store")
    for payload in (json.dumps(ELEVATED).encode("utf-8"), json.dumps(ELEVATED)):
        fetch, _ = _fetcher({"getElevatedVolcanoes": payload})
        store = store_mod.VolcanoStore(
            _services(tmp_path), fetcher=fetch, clock=lambda: NOW
        )
        result = store.elevated()
        assert result["count"] == 3
        assert result["volcanoes"][0]["vnum"] == "311120"


def test_cli_status_elevated_list_detail_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="volcano-watch", services=services)

    status_cmd = _cli_handler(module, "volcano status")
    status_text = status_cmd(ctx, {"json": False})
    assert status_text.status == 0 and "Volcano Watch" in status_text.text
    status_json = status_cmd(ctx, {"json": True})
    assert status_json.status == 0
    assert json.loads(status_json.text)["plugin"] == "volcano-watch"

    fetch, _ = _fetcher({"getElevatedVolcanoes": ELEVATED})
    elevated_result = store_mod.VolcanoStore(
        services, fetcher=fetch, clock=lambda: NOW
    ).elevated()
    monkeypatch.setattr(
        store_mod.VolcanoStore, "elevated", lambda self: elevated_result
    )
    elevated_cmd = _cli_handler(module, "volcano elevated")
    elevated_text = elevated_cmd(ctx, {"json": False})
    assert elevated_text.status == 0
    assert "Great Sitkin (311120) — WATCH/ORANGE" in elevated_text.text
    elevated_json = elevated_cmd(ctx, {"json": True})
    assert json.loads(elevated_json.text)["count"] == 3

    list_cmd = _cli_handler(module, "volcano list")
    bad_limit = list_cmd(
        ctx, {"query": None, "region": None, "limit": 101, "json": False}
    )
    assert bad_limit.status == 1 and bad_limit.text.startswith("✗ ")

    fetch, _ = _fetcher(
        {"getUSVolcanoes": US_VOLCANOES, "getMonitoredVolcanoes": MONITORED}
    )
    list_result = store_mod.VolcanoStore(
        services, fetcher=fetch, clock=lambda: NOW
    ).list_volcanoes(query="Kilauea")
    monkeypatch.setattr(
        store_mod.VolcanoStore,
        "list_volcanoes",
        lambda self, **kwargs: list_result,
    )
    list_text = list_cmd(
        ctx, {"query": "Kilauea", "region": None, "limit": 10, "json": False}
    )
    assert list_text.status == 0
    assert "Volcano list: 1 of 1" in list_text.text
    assert "Kilauea (332010) — ADVISORY/YELLOW" in list_text.text
    list_json = list_cmd(
        ctx, {"query": "Kilauea", "region": None, "limit": 10, "json": True}
    )
    assert json.loads(list_json.text)["count"] == 1

    detail_cmd = _cli_handler(module, "volcano detail")
    missing = detail_cmd(ctx, {"vnum": None, "json": False})
    assert missing.status == 1 and missing.text.startswith("✗ ")
    assert "vnum is required" in missing.text
    invalid = detail_cmd(ctx, {"vnum": "abc", "json": False})
    assert invalid.status == 1 and invalid.text.startswith("✗ ")

    fetch, _ = _fetcher(
        {
            "getVolcano/311120": DETAIL_311120,
            "getMonitoredVolcanoes": MONITORED,
            "newestForVolcano/311120": NEWEST_311120,
        }
    )
    detail_result = store_mod.VolcanoStore(
        services, fetcher=fetch, clock=lambda: NOW
    ).detail("311120")
    monkeypatch.setattr(
        store_mod.VolcanoStore, "detail", lambda self, vnum: detail_result
    )
    detail_text = detail_cmd(ctx, {"vnum": "311120", "json": False})
    assert detail_text.status == 0
    assert "Great Sitkin (vnum 311120) — WATCH/ORANGE" in detail_text.text
    assert "latest notice: ALASKA VOLCANO OBSERVATORY WEEKLY UPDATE" in detail_text.text
    detail_json = detail_cmd(ctx, {"vnum": "311120", "json": True})
    assert json.loads(detail_json.text)["volcano"]["name"] == "Great Sitkin"

    def not_found(self, vnum):
        raise store_mod.VolcanoError(
            "USGS HANS has no volcano with vnum 123456.", reason="not_found"
        )

    monkeypatch.setattr(store_mod.VolcanoStore, "detail", not_found)
    failed = detail_cmd(ctx, {"vnum": "123456", "json": False})
    assert failed.status == 1 and failed.text.startswith("✗ ")
    assert "no volcano with vnum 123456" in failed.text


def test_testhost_cli_argument_parsing(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fakes = FakeServices(profile_home=tmp_path)
    with TestHost(module.plugin, services=fakes, plugin_id="volcano-watch") as host:
        root = host.run_command("volcano", [])
        assert root.status == 0 and "Usage: eva volcano" in root.text
        status = host.run_command("volcano status", ["--json"])
        assert status.status == 0
        assert json.loads(status.text)["plugin"] == "volcano-watch"

        detail_result = {
            "ok": True,
            "volcano": {
                "vnum": "311120",
                "name": "Great Sitkin",
                "status_available": False,
                "latest_notice": None,
            },
            "warnings": [],
        }
        monkeypatch.setattr(
            store_mod.VolcanoStore,
            "detail",
            lambda self, vnum: detail_result,
        )
        parsed = host.run_command(
            "volcano detail", {"vnum": "311120", "json": True}
        )
        assert parsed.status == 0
        assert json.loads(parsed.text)["volcano"]["vnum"] == "311120"
