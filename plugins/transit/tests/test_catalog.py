"""Mobility Database catalog tests: path parsing, search, normalisation and service flows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .conftest import (
    CLOCK,
    MDB_CSV,
    MDB_RAW,
    MDB_TREE,
    TL,
    FakeClock,
    fixture_json,
    fixture_text,
    submodule,
)

# realtime / schedule catalog files exercised by the GitHub-JSON flow
_RT = "catalogs/sources/gtfs/realtime/"
_SCHED = "catalogs/sources/gtfs/schedule/"
RT_FILES = {
    _RT + "ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json": "mobdb_rt_ttc_2140.json",
    _SCHED + "ca-ontario-toronto-transit-commission-gtfs-2253.json": "mobdb_sched_ttc_2253.json",
    _SCHED + "ca-ontario-toronto-transit-commission-gtfs-732.json": "mobdb_sched_ttc_732.json",
    _RT + "ca-quebec-stm-gtfs-rt-sa-3345.json": "mobdb_rt_stm_3345.json",
    _RT + "ca-quebec-stm-gtfs-rt-tu-3346.json": "mobdb_rt_stm_3346.json",
    _RT + "ca-quebec-stm-gtfs-rt-vp-3347.json": "mobdb_rt_stm_3347.json",
    _SCHED + "ca-quebec-societe-de-transport-de-montreal-stm-gtfs-2126.json": "mobdb_sched_stm_2126.json",
    _RT + "ca-british-columbia-translink-vancouver-gtfs-rt-sa-3348.json": "mobdb_rt_translink_sa_3348.json",
    _RT + "ca-british-columbia-translink-vancouver-gtfs-rt-tu-3349.json": "mobdb_rt_translink_3349.json",
    _RT + "ca-british-columbia-translink-vancouver-gtfs-rt-vp-3350.json": "mobdb_rt_translink_3350.json",
    _SCHED + "ca-british-columbia-translink-vancouver-gtfs-1222.json": "mobdb_sched_translink_1222.json",
    _RT + "au-canberra-transport-for-canberra-gtfs-rt-tu-2676.json": "mobdb_rt_canberra_2676.json",
    _SCHED + "au-australian-capital-territory-transport-canberra-gtfs-2675.json": "mobdb_sched_canberra_2675.json",
    _SCHED + "ae-abu-dhabi-emirate-department-of-municipalities-and-transport-gtfs-1329.json": "mobdb_sched_abudhabi_1329.json",
    _SCHED + "fr-ile-de-france-transilien-sncf-gtfs-1069.json": "mobdb_sched_sncf_1069.json",
    _SCHED + "us-oregon-trimet-portland-streetcar-gtfs-247.json": "mobdb_sched_trimet_247.json",
    _RT + "us-oregon-trimet-gtfs-rt-sa-1709.json": "mobdb_rt_trimet_sa_1709.json",
}


def raw_routes(extra: list | None = None) -> list[tuple[str, str, object]]:
    """One GET route per realtime/schedule fixture keyed on its full raw path."""
    routes: list[tuple[str, str, object]] = []
    for catalog_path, fixture in RT_FILES.items():
        routes.append(("GET", MDB_RAW + catalog_path, fixture_json(fixture)))
    return routes + (extra or [])


# ── catalog module units ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("path", "kind", "country", "mdb_id", "entities"),
    [
        (
            "catalogs/sources/gtfs/realtime/ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json",
            "realtime",
            "CA",
            2140,
            ["vp"],
        ),
        (
            "catalogs/sources/gtfs/realtime/au-australian-capital-territory-canberra-metro-light-rail-gtfs-rt-vp-sa-tu-1423.json",
            "realtime",
            "AU",
            1423,
            ["vp", "sa", "tu"],
        ),
        ("catalogs/sources/gtfs/schedule/ae-abu-dhabi-emirate-department-of-municipalities-and-transport-gtfs-1329.json", "schedule", "AE", 1329, []),
        ("catalogs/sources/gtfs/realtime/us-maine-island-explorer-gtfs-rt-tu-3213-.json", "realtime", "US", 3213, ["tu"]),
        ("catalogs/sources/gtfs/schedule/us-virginia-fredericksburg-regional-transit-gtfs-2430.json.json", "schedule", "US", 2430, []),
        ("catalogs/sources/gtfs/schedule/lk-western-province-lanka-metro-transit-lmt-metrobus-gtfs.json", "schedule", "LK", None, []),
    ],
)
def test_parse_index_path_variants(path, kind, country, mdb_id, entities):
    catalog = submodule("catalog")
    entry = catalog.parse_index_path(path)
    assert entry is not None
    assert entry["kind"] == kind
    assert entry["country_code"] == country
    assert entry["mdb_source_id"] == mdb_id
    assert entry["entity_types"] == entities
    assert entry["raw_url"] == catalog.RAW_BASE + path


def test_parse_index_path_rejects_non_feed_paths():
    catalog = submodule("catalog")
    assert catalog.parse_index_path("catalogs/sources/gtfs/realtime") is None
    assert catalog.parse_index_path("README.md") is None
    assert catalog.parse_index_path("catalogs/sources/gtfs/schedule/not-a-feed.txt") is None


def test_parse_catalog_tree_indexes_fixture_tree():
    catalog = submodule("catalog")
    entries = catalog.parse_catalog_tree(fixture_json("mobdb_tree.json"))
    assert len(entries) == 22
    countries = [entry["country_code"] for entry in entries]
    assert countries.count("CA") == 11
    assert countries.count("US") == 6
    assert countries.count("AU") == 3
    assert countries.count("AE") == 1
    assert countries.count("FR") == 1
    # malformed catalog paths are still indexed with their filename id
    odd = next(e for e in entries if e["path"].endswith("3213-.json"))
    assert odd["mdb_source_id"] == 3213 and odd["entity_types"] == ["tu"]
    with pytest.raises(ValueError):
        catalog.parse_catalog_tree({"nope": []})


def test_index_matches_filters_and_acronym():
    catalog = submodule("catalog")
    entries = catalog.parse_catalog_tree(fixture_json("mobdb_tree.json"))
    ttc = catalog.index_matches(entries, query="TTC", country="CA")
    assert sorted(e["mdb_source_id"] for _, e in ttc) == [732, 2140, 2253]
    # acronym "ttc" matches Toronto Transit Commission, not literal substrings only
    ca_rt = catalog.index_matches(entries, country="ca", data_type="gtfs_rt")
    assert len(ca_rt) == 7
    ca_sa = catalog.index_matches(entries, country="CA", data_type="gtfs_rt", entity_type="sa")
    assert sorted(e["mdb_source_id"] for _, e in ca_sa) == [3345, 3348]
    only = catalog.index_matches(entries, mdb_id=2140)
    assert len(only) == 1 and only[0][1]["path"].endswith("2140.json")
    metro = catalog.index_matches(entries, query="canberra metro")
    assert [e["mdb_source_id"] for _, e in metro] == [1423]
    assert catalog.index_matches(entries, query="zzzzz") == []
    with pytest.raises(ValueError):
        catalog.index_matches(entries, country="CAN")
    with pytest.raises(ValueError):
        catalog.index_matches(entries, data_type="gbfs")


def test_normalize_feed_json_github_shape():
    catalog = submodule("catalog")
    entries = {e["path"]: e for e in catalog.parse_catalog_tree(fixture_json("mobdb_tree.json"))}
    ttc_entry = entries[
        "catalogs/sources/gtfs/realtime/ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json"
    ]
    static_entry = entries[
        "catalogs/sources/gtfs/schedule/ca-ontario-toronto-transit-commission-gtfs-2253.json"
    ]
    record = catalog.normalize_feed_json(
        fixture_json("mobdb_rt_ttc_2140.json"),
        ttc_entry,
        static_payload=fixture_json("mobdb_sched_ttc_2253.json"),
    )
    assert record["mdb_source_id"] == 2140
    assert record["id"] == "mdb-2140"
    assert record["name"] == "Toronto Transit Commission (TTC)"
    assert record["data_type"] == "gtfs_rt"
    assert record["entity_types"] == ["vp"]
    assert record["country_code"] == "CA"
    # location comes from the referenced static feed when the realtime file omits it
    assert record["subdivision"] == "Ontario"
    assert record["municipality"] == "Toronto"
    assert record["bbox"]["min_latitude"] == pytest.approx(43.591811)
    assert record["direct_download"] == "https://bustime.ttc.ca/gtfsrt/vehicles"
    assert record["authentication"] == "none"
    assert record["static_reference"] == ["2253"]
    assert record["source"] == "github_catalog_json"
    assert record["catalog_url"] == catalog.RAW_BASE + ttc_entry["path"]
    # the static feed itself carries its own name and location
    static_record = catalog.normalize_feed_json(
        fixture_json("mobdb_sched_ttc_2253.json"), static_entry
    )
    assert static_record["name"] == "Static feed for beta realtime feed"
    assert static_record["data_type"] == "gtfs"
    assert static_record["municipality"] == "Toronto"
    # a header-keyed feed reports the parameter name
    canberra = next(
        e
        for e in entries.values()
        if e["path"].endswith("au-canberra-transport-for-canberra-gtfs-rt-tu-2676.json")
    )
    canberra_record = catalog.normalize_feed_json(
        fixture_json("mobdb_rt_canberra_2676.json"), canberra
    )
    assert canberra_record["authentication"] == "api_key_header"
    assert canberra_record["api_key_parameter_name"] == "authorization"
    assert canberra_record["is_official"] is True


def test_parse_csv_catalog_and_search():
    catalog = submodule("catalog")
    records = catalog.parse_csv_catalog(fixture_text("mobdb_feeds_v2.csv"))
    assert len(records) == 18
    assert len(catalog.search_csv_records(records, country="CA")) == 12
    active = catalog.search_csv_records(records, country="CA", status="active")
    assert len(active) == 8 and all(r["status"] == "active" for r in active)
    ttc = catalog.search_csv_records(records, query="TTC")
    assert sorted(r["id"] for r in ttc) == ["mdb-2140", "mdb-2253", "mdb-732"]
    vp = catalog.search_csv_records(
        records, country="CA", data_type="gtfs_rt", entity_type="vp"
    )
    assert sorted(r["id"] for r in vp) == ["mdb-2140", "mdb-3347", "mdb-3350"]
    trimet = next(r for r in records if r["id"] == "mdb-1708")
    assert trimet["authentication"] == "api_key_query"
    assert trimet["api_key_parameter_name"] == "AppID"
    assert trimet["entity_types"] == ["tu"]
    assert trimet["mdb_source_id"] == 1708
    assert trimet["bbox"] is not None
    assert catalog.search_csv_records(records, mdb_id=1069)[0]["country_code"] == "FR"
    assert catalog.search_csv_records(records, query="zzzz") == []
    with pytest.raises(ValueError):
        catalog.search_csv_records(records, status="bogus")


# ── service.feeds: GitHub catalog JSON flow ────────────────────────────────────


def test_feeds_ttc_query_reads_catalog_json_files(build_service):
    service, fake, _services = build_service(routes=raw_routes([("GET", MDB_TREE, fixture_json("mobdb_tree.json"))]))
    result = service.feeds(query="TTC", country="CA")
    assert result["catalog"]["source"] == "github_catalog_json"
    assert result["total"] == 3 and result["count"] == 3
    assert [feed["mdb_source_id"] for feed in result["feeds"]] == [2140, 732, 2253]
    ttc = result["feeds"][0]
    assert ttc["name"] == "Toronto Transit Commission (TTC)"
    assert ttc["subdivision"] == "Ontario"
    assert ttc["direct_download"] == "https://bustime.ttc.ca/gtfsrt/vehicles"
    assert ttc["catalog_path"].endswith("2140.json")
    # the RT file was fetched once and its referenced static feed once
    assert fake.count("GET", MDB_RAW + _RT + "ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json") == 1
    assert fake.count("GET", MDB_RAW + _SCHED + "ca-ontario-toronto-transit-commission-gtfs-2253.json") == 1
    assert "Mobility Database" in result["attribution"]


def test_feeds_tree_is_cached_and_refresh_refetches(build_service):
    service, fake, _ = build_service(routes=raw_routes([("GET", MDB_TREE, fixture_json("mobdb_tree.json"))]))
    service.feeds(mdb_id=2140)
    assert fake.count("GET", MDB_TREE) == 1
    second = service.feeds(mdb_id=2140)
    assert fake.count("GET", MDB_TREE) == 1  # tree + raw payload cached
    assert second["catalog"]["cached"] is True
    service.feeds(mdb_id=2140, refresh=True)
    assert fake.count("GET", MDB_TREE) == 2
    assert fake.count("GET", MDB_RAW + _RT + "ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json") == 2


def test_feeds_entity_type_and_mdb_filters(build_service):
    service, _fake, _ = build_service(routes=raw_routes([("GET", MDB_TREE, fixture_json("mobdb_tree.json"))]))
    sa = service.feeds(country="CA", data_type="gtfs_rt", entity_type="sa")
    assert sorted(f["mdb_source_id"] for f in sa["feeds"]) == [3345, 3348]
    assert all("sa" in f["entity_types"] for f in sa["feeds"])
    # static feeds carry no realtime entity types, so an entity filter drops them
    assert service.feeds(country="CA", data_type="gtfs", entity_type="vp")["total"] == 0
    assert service.feeds(mdb_id=9999)["total"] == 0


def test_feeds_skips_unfetchable_catalog_file(build_service):
    from hermes_sdk import HttpResponse

    routes = [
        r
        for r in raw_routes([("GET", MDB_TREE, fixture_json("mobdb_tree.json"))])
        if "2140" not in r[1]
    ]
    routes.append(
        (
            "GET",
            MDB_RAW + _RT + "ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json",
            HttpResponse(503, {"Content-Type": "text/plain"}, b"down"),
        )
    )
    service, _fake, _ = build_service(routes=routes)
    result = service.feeds(query="TTC", country="CA")
    assert result["total"] == 3
    assert result["count"] == 2
    assert sorted(f["mdb_source_id"] for f in result["feeds"]) == [732, 2253]
    assert "Skipped 1" in (result["catalog"]["notice"] or "")
    # when every matching file fails the upstream error is raised instead of an empty list
    with pytest.raises(Exception) as info:
        service.feeds(mdb_id=2140)
    assert getattr(info.value, "status", None) == 503


# ── service.feeds: CSV bulk flow ───────────────────────────────────────────────


def test_feeds_broad_query_switches_to_csv_export(build_service):
    routes = [
        ("GET", MDB_TREE, fixture_json("mobdb_tree.json")),
        ("GET", MDB_CSV, fixture_text("mobdb_feeds_v2.csv")),
    ]
    service, fake, services = build_service(
        routes=routes, settings={"catalog_detail_fetch_limit": 5}
    )
    result = service.feeds(country="CA", limit=5)
    assert result["catalog"]["source"] == "mobility_database_csv"
    assert result["total"] == 12 and result["count"] == 5
    assert "CSV" in result["catalog"]["notice"]
    assert all(feed["source"] == "mobility_database_csv" for feed in result["feeds"])
    csv_file = Path(services.data_dir) / "catalog" / "feeds_v2.csv"
    assert csv_file.is_file()
    # the CSV export is cached on disk + state; a second call makes no requests
    before = len(fake.requests)
    again = service.feeds(country="CA", limit=5)
    assert len(fake.requests) == before
    assert again["catalog"]["cached"] is True
    assert again["total"] == 12


def test_feeds_status_filter_uses_csv_rows(build_service):
    routes = [
        ("GET", MDB_TREE, fixture_json("mobdb_tree.json")),
        ("GET", MDB_CSV, fixture_text("mobdb_feeds_v2.csv")),
    ]
    service, _fake, _ = build_service(routes=routes)
    active = service.feeds(country="CA", status="active")
    assert active["total"] == 8
    assert all(feed["status"] == "active" for feed in active["feeds"])
    assert active["catalog"]["source"] == "mobility_database_csv"


def test_feeds_tree_failure_falls_back_to_csv(build_service):
    from hermes_sdk import HttpResponse

    routes = [
        ("GET", MDB_TREE, HttpResponse(503, {"Content-Type": "text/plain"}, b"down")),
        ("GET", MDB_CSV, fixture_text("mobdb_feeds_v2.csv")),
    ]
    service, _fake, _ = build_service(routes=routes)
    result = service.feeds(query="TTC", country="CA")
    assert result["catalog"]["source"] == "mobility_database_csv"
    assert sorted(feed["id"] for feed in result["feeds"]) == ["mdb-2140", "mdb-2253", "mdb-732"]
    assert "GitHub catalog listing unavailable" in result["catalog"]["notice"]


def test_feeds_stale_tree_cache_when_refresh_fails(build_service):
    from hermes_sdk import HttpResponse

    clock = FakeClock()
    flag = {"fail": False}

    def tree(url, _body):
        if flag["fail"]:
            return HttpResponse(503, {"Content-Type": "text/plain"}, b"down")
        return fixture_json("mobdb_tree.json")

    service, _fake, _ = build_service(
        routes=raw_routes([("GET", MDB_TREE, tree)]), clock=clock
    )
    assert service.feeds(mdb_id=2140)["catalog"]["stale"] is False
    clock.advance(90000)
    flag["fail"] = True
    stale = service.feeds(mdb_id=2140)
    assert stale["catalog"]["stale"] is True
    assert stale["catalog"]["cached"] is True
    assert "503" in stale["catalog"]["cache_error"]
    assert stale["total"] == 1


def test_feeds_csv_failure_truncates_github_fetch(build_service):
    from hermes_sdk import HttpResponse

    routes = raw_routes([("GET", MDB_TREE, fixture_json("mobdb_tree.json"))])
    routes.append(
        ("GET", MDB_CSV, HttpResponse(503, {"Content-Type": "text/plain"}, b"down"))
    )
    service, _fake, _ = build_service(
        routes=routes, settings={"catalog_detail_fetch_limit": 5}
    )
    result = service.feeds(country="CA", limit=2)
    assert result["catalog"]["source"] == "github_catalog_json"
    assert result["catalog"]["truncated"] is True
    assert result["total"] == 11
    assert result["count"] <= 2
    assert "CSV export unavailable" in result["catalog"]["notice"]


def test_feeds_transitland_source(build_service):
    routes = [("GET", TL + "/feeds", fixture_json("transitland_feeds.json"))]
    service, fake, _ = build_service(
        routes=routes, secrets={"TRANSITLAND_API_KEY": "tl-test-key"}
    )
    result = service.feeds(query="TTC", data_type="gtfs_rt", source="transitland")
    assert result["catalog"]["source"] == "transitland"
    assert result["total"] == 2 and result["count"] == 2
    assert result["feeds"][0]["onestop_id"] == "f-dp3-ttc~rt"
    assert result["feeds"][0]["urls"]["realtime_alerts"] == "https://gtfsrt.ttc.ca/alerts/all"
    request = fake.requests[0]
    assert request["params"]["search"] == "TTC"
    assert request["params"]["spec"] == "gtfs-rt"
    assert request["headers"].get("apikey") == "tl-test-key"
    with pytest.raises(ValueError):
        service.feeds(source="transitland", country="CA")
