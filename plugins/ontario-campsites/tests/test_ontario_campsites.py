"""Ontario Campsites: map tree, availability, rules, HTTP and CLI tests (offline)."""
from __future__ import annotations

import copy
import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost

from ontario_campsites_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000  # 2027-01-15T08:00:00Z (Toronto date 2027-01-15)
ROOT_MAP_ID = -2147483464
REGION_IDS = {
    "northern": -2147483463,
    "near_north": -2147483462,
    "southwest_central": -2147483461,
    "algonquin": -2147483460,
    "southeast": -2147483459,
}
MEW_LAKE = -2147483378
LAKE_OF_TWO_RIVERS = -2147483379
MEW_SECTION_A = -2147483377
MEW_SECTION_B = -2147483376
WASAGA_BEACH = -2147483019


def _localized(title, culture="en-CA"):
    return [{"cultureName": culture, "title": title}]


def _region_map(map_id, name, links):
    return {
        "mapId": map_id,
        "mapType": 1,
        "isOrganizationRoot": False,
        "parentMap": {"mapId": ROOT_MAP_ID, "resourceLocationId": -2147483648},
        "resourceLocationId": map_id + 5000,
        "localizedValues": _localized(name),
        "mapLinks": [
            {
                "childMapId": child_id,
                "resourceLocationId": rl_id,
                "localizations": _localized(link_name),
                "xCoordinate": 1,
                "yCoordinate": 2,
            }
            for child_id, rl_id, link_name in links
        ],
        "mapResources": [],
    }


def root_maps_fixture():
    regions = [
        _region_map(
            REGION_IDS["algonquin"],
            "Algonquin",
            [
                (MEW_LAKE, -2147483585, "Algonquin - Mew Lake"),
                (LAKE_OF_TWO_RIVERS, -2147483586, "Algonquin - Lake of Two Rivers"),
                (-2147483380, -2147483587, "Algonquin - Canisbay"),
            ],
        ),
        _region_map(
            REGION_IDS["northern"],
            "Northern Parks",
            [
                (-2147483401, -2147483601, "Killarney - George Lake"),
                (-2147483402, -2147483602, "Sleeping Giant - Marie Louise Lake"),
            ],
        ),
        _region_map(
            REGION_IDS["near_north"],
            "Near North Parks",
            [
                (-2147483411, -2147483611, "Arrowhead - Arrowhead"),
                (-2147483412, -2147483612, "Killarney - Killarney"),
            ],
        ),
        _region_map(
            REGION_IDS["southwest_central"],
            "Southwest and Central Parks",
            [
                (-2147483421, -2147483621, "Sandbanks - Outlet River A and B"),
                (-2147483422, -2147483622, "Sandbanks - Richardson's"),
                (-2147483423, -2147483623, "Pinery - Burley"),
            ],
        ),
        _region_map(
            REGION_IDS["southeast"],
            "Southeast Parks",
            [
                (-2147483431, -2147483631, "Bon Echo - Mazinaw"),
                (-2147483432, -2147483632, "Frontenac - Arab Lake"),
            ],
        ),
    ]
    root = {
        "mapId": ROOT_MAP_ID,
        "mapType": 1,
        "isOrganizationRoot": True,
        "resourceLocationId": -2147483648,
        "localizedValues": [
            {"cultureName": "fr-CA", "title": "Tous les parcs"},
            {"cultureName": "en-CA", "title": "All Parks"},
        ],
        "mapLinks": [
            {"childMapId": region["mapId"], "resourceLocationId": None, "localizations": region["localizedValues"]}
            for region in regions
        ],
        "mapResources": [],
    }
    overview = {
        "mapId": WASAGA_BEACH,
        "mapType": 2,
        "isOrganizationRoot": False,
        "parentMap": {"mapId": REGION_IDS["southwest_central"], "resourceLocationId": None},
        "resourceLocationId": -2147483018,
        "localizedValues": _localized("Wasaga Beach"),
        "mapLinks": [],
        "mapResources": [],
    }
    return [root, *regions, overview]


def rows(*codes):
    return [{"availability": code, "remainingQuota": 1} for code in codes]


def availability_fixture():
    return {
        MEW_LAKE: {
            "mapId": MEW_LAKE,
            "mapAvailabilities": [0, 0, 1],
            "mapLinkAvailabilities": {
                str(MEW_SECTION_A): [0, 1, 1],
                str(MEW_SECTION_B): [1, 1, 1],
            },
            "resourceAvailabilities": {},
        },
        MEW_SECTION_A: {
            "mapId": MEW_SECTION_A,
            "mapAvailabilities": [0, 1],
            "resourceAvailabilities": {
                "-2147483501": rows(0, 0),
                "-2147483502": rows(0, 1),
                "-2147483503": rows(1, 1),
                "-2147483504": rows(7),
                "-2147483505": rows(5),
                "-2147483506": rows(6),
            },
        },
        MEW_SECTION_B: {
            "mapId": MEW_SECTION_B,
            "mapAvailabilities": [1, 0],
            "resourceAvailabilities": {
                "-2147483601": rows(0, 0),
                "-2147483602": rows(1, 0),
            },
        },
        LAKE_OF_TWO_RIVERS: {
            "mapId": LAKE_OF_TWO_RIVERS,
            "mapAvailabilities": [0, 0],
            "resourceAvailabilities": {
                "-2147483501": rows(0, 0),
                "-2147483502": rows(0, 1),
                "-2147483503": rows(1, 1),
                "-2147483504": rows(7),
                "-2147483505": rows(5),
                "-2147483506": rows(6),
            },
        },
    }


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        for marker, value in self.routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return value(url, headers)
                return copy.deepcopy(value)
        raise AssertionError(f"unexpected URL: {url}")


def http_error(code):
    return urllib.error.HTTPError("https://example.test/", code, "error", {}, None)


def make_store(services, **kwargs):
    store_mod = submodule("store")
    clock = kwargs.pop("clock", lambda: NOW)
    return store_mod.OntarioCampsitesStore(services, clock=clock, **kwargs)


def make_services(**settings):
    return FakeServices(settings=settings).to_services()


def qs(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


# ── manifest, tools and CLI declarations ────────────────────────────────────


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "campsites_availability",
        "campsites_parks",
        "campsites_rules",
        "campsites_status",
    ]
    assert module.TOOLSET == "campsites"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: ontario-campsites" in text
    assert "manifest_version: 2" in text
    assert "requires_hermes:" in text
    for name in names:
        assert f"  - {name}" in text
    for key in ("cache_ttl_hours", "request_timeout_seconds", "max_nights"):
        assert f"  {key}:" in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text

    extensions = {getattr(item, "name", None) for item in module.plugin.extensions}
    for command in ("campsites", "campsites status", "campsites parks", "campsites availability", "campsites rules"):
        assert command in extensions

    store = submodule("store")
    assert store.USER_AGENT == "Eva Ontario Campsites/0.1"
    assert store.HOST == "reservations.ontarioparks.ca"
    assert store.BOOKING_URL == "https://reservations.ontarioparks.ca/"
    assert "1-888-668-PARK (7275)" == store.PHONE
    for url in (store.BASE_URL, store.BOOKING_URL, store.RULES_URL, store.MAP_TREE_URL, store.AVAILABILITY_URL):
        assert url.startswith("https://")
    source = (ROOT / "store.py").read_text(encoding="utf-8")
    assert "import subprocess" not in source and "import requests" not in source
    assert "urllib.request" in source


# ── map tree / parks ────────────────────────────────────────────────────────


def test_parks_from_map_tree_and_cache_write():
    services = make_services()
    fetcher = FakeFetcher({"/api/maps/root": root_maps_fixture()})
    store = make_store(services, fetcher=fetcher)
    result = store.parks()
    assert result["ok"] is True
    assert result["total_parks_in_tree"] == 13
    assert result["count"] == 13
    assert result["truncated"] is False
    assert result["cache"]["source"] == "live"
    assert result["cache"]["stale"] is False
    assert result["cache"]["age_hours"] == 0.0
    assert len(result["regions"]) == 5
    region_names = [item["name"] for item in result["regions"]]
    assert region_names == [
        "Algonquin",
        "Northern Parks",
        "Near North Parks",
        "Southwest and Central Parks",
        "Southeast Parks",
    ]

    by_name = {park["name"]: park for park in result["parks"]}
    mew = by_name["Algonquin - Mew Lake"]
    assert mew["map_id"] == MEW_LAKE
    assert mew["region"] == "Algonquin"
    assert mew["parent_map_id"] == REGION_IDS["algonquin"]
    assert mew["resource_location_id"] == -2147483585
    parsed = urllib.parse.urlsplit(mew["url"])
    assert parsed.scheme == "https" and parsed.netloc == "reservations.ontarioparks.ca"
    assert parsed.path == "/create-booking/results"
    assert qs(mew["url"])["mapId"] == [str(MEW_LAKE)]
    assert qs(mew["url"])["resourceLocationId"] == ["-2147483585"]
    assert by_name["Wasaga Beach"]["region"] == "Southwest and Central Parks"

    assert len(fetcher.calls) == 1
    url, headers = fetcher.calls[0]
    assert headers["User-Agent"] == "Eva Ontario Campsites/0.1"
    assert headers["Accept"] == "application/json"

    data_dir = services.data_dir
    cache_path = data_dir / "ontario-parks-map-tree.json"
    assert cache_path.exists()
    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached["host"] == "https://reservations.ontarioparks.ca"
    assert len(cached["maps"]) == 7
    assert not list(data_dir.glob("*.tmp"))


def test_parks_region_filter_aliases_query_and_limit():
    services = make_services()
    fetcher = FakeFetcher({"/api/maps/root": root_maps_fixture()})
    store = make_store(services, fetcher=fetcher)

    northern = store.parks(region="Northern")
    assert [park["name"] for park in northern["parks"]] == [
        "Killarney - George Lake",
        "Sleeping Giant - Marie Louise Lake",
    ]
    assert northern["region_filter"] == "Northern"

    central = store.parks(region="Central")
    assert [park["name"] for park in central["parks"]] == [
        "Pinery - Burley",
        "Sandbanks - Outlet River A and B",
        "Sandbanks - Richardson's",
        "Wasaga Beach",
    ]
    assert central["region_filter"] == "Central"

    mew = store.parks(query="mew lake")
    assert [park["name"] for park in mew["parks"]] == ["Algonquin - Mew Lake"]
    assert mew["total_matched"] == 1

    limited = store.parks(limit=3)
    assert limited["count"] == 3 and limited["total_matched"] == 13 and limited["truncated"] is True
    assert "Showing 3 of 13" in limited["note"]

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.parks(region="Atlantis")
    assert excinfo.value.reason == "invalid_arguments"
    assert "Available regions" in str(excinfo.value)


def test_map_tree_cache_reuse_expiry_and_corruption():
    services = make_services(cache_ttl_hours=24)
    now = [NOW]
    fetcher = FakeFetcher({"/api/maps/root": root_maps_fixture()})
    store = make_store(services, fetcher=fetcher, clock=lambda: now[0])
    first = store.parks()
    assert first["cache"]["source"] == "live"

    # A fresh store with a fetcher that would fail proves the cache is used.
    def boom(url, headers):
        raise AssertionError("cache should have been used")

    cached_store = make_store(services, fetcher=boom, clock=lambda: now[0])
    second = cached_store.parks()
    assert second["cache"]["source"] == "cache"
    assert second["total_parks_in_tree"] == 13
    assert second["cache"]["age_hours"] == 0.0

    # After the 24 h TTL the tree is refetched.
    now[0] = NOW + 25 * 3600
    refreshed_store = make_store(
        services, fetcher=FakeFetcher({"/api/maps/root": root_maps_fixture()}), clock=lambda: now[0]
    )
    refreshed = refreshed_store.parks()
    assert refreshed["cache"]["source"] == "live"
    assert refreshed["cache"]["age_hours"] == 0.0

    # ttl 0 always refreshes.
    services_zero = make_services(cache_ttl_hours=0)
    calls = []

    def counting(url, headers):
        calls.append(url)
        return root_maps_fixture()

    zero_store = make_store(services_zero, fetcher=counting, clock=lambda: NOW)
    zero_store.parks()
    zero_store.parks()
    assert len(calls) == 2

    # Corrupt cache file is ignored and replaced.
    cache_path = services.data_dir / "ontario-parks-map-tree.json"
    cache_path.write_text("{not json", encoding="utf-8")
    recovered = store.parks()
    assert recovered["cache"]["source"] == "live"
    assert json.loads(cache_path.read_text(encoding="utf-8"))["host"].endswith("ontarioparks.ca")


def test_stale_cache_used_when_refresh_blocked():
    services = make_services()
    now = [NOW]
    fetcher = FakeFetcher({"/api/maps/root": root_maps_fixture()})
    store = make_store(services, fetcher=fetcher, clock=lambda: now[0])
    store.parks()

    now[0] = NOW + 30 * 3600

    def blocked(url, headers):
        raise http_error(403)

    stale_store = make_store(services, fetcher=blocked, clock=lambda: now[0])
    result = stale_store.parks()
    assert result["cache"]["source"] == "stale_cache"
    assert result["cache"]["stale"] is True
    assert result["cache"]["refresh_reason"] == "blocked"
    assert "HTTP 403" in result["cache"]["refresh_error"]
    assert result["total_parks_in_tree"] == 13
    assert "Live map-tree refresh failed" in result["note"]


def test_no_cache_and_blocked_raises_blocked():
    services = make_services()
    fetcher = FakeFetcher({"/api/maps/root": http_error(403)})
    store = make_store(services, fetcher=fetcher)
    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.parks()
    assert excinfo.value.reason == "blocked"
    assert "Azure WAF" in str(excinfo.value)
    assert "reservations.ontarioparks.ca" in str(excinfo.value)


# ── availability ────────────────────────────────────────────────────────────


def test_availability_direct_sites_params_and_counts():
    services = make_services()
    fetcher = FakeFetcher(
        {
            "/api/maps/root": root_maps_fixture(),
            f"mapId={LAKE_OF_TWO_RIVERS}": availability_fixture()[LAKE_OF_TWO_RIVERS],
        }
    )
    store = make_store(services, fetcher=fetcher)
    result = store.availability(
        park="Algonquin - Lake of Two Rivers",
        start_date="2027-07-09",
        nights=2,
        party_size=3,
    )
    assert result["ok"] is True
    assert result["park"] == "Algonquin - Lake of Two Rivers"
    assert result["map_id"] == LAKE_OF_TWO_RIVERS
    assert result["region"] == "Algonquin"
    assert result["start_date"] == "2027-07-09"
    assert result["end_date"] == "2027-07-11"
    assert result["nights"] == 2 and result["party_size"] == 3
    assert result["total_sites"] == 6
    assert result["available_sites"] == 1
    assert result["partial_sites"] == 2
    assert result["unavailable_sites"] == 3
    assert result["availability_counts"] == {"available": 1, "partial": 2, "unavailable": 3}
    assert result["code_counts"] == {"0": 3, "1": 3, "5": 2, "6": 2, "7": 2}
    assert "sites" not in result
    assert "maps" not in result
    parsed = urllib.parse.urlsplit(result["source_url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "reservations.ontarioparks.ca"
    assert parsed.path == "/api/availability/map"
    params = qs(result["source_url"])
    assert params["mapId"] == [str(LAKE_OF_TWO_RIVERS)]
    assert params["resourceLocationId"] == ["-2147483586"]
    assert params["startDate"] == ["2027-07-09"]
    assert params["endDate"] == ["2027-07-11"]
    assert params["partySize"] == ["3"]
    assert params["getDailyAvailability"] == ["true"]
    assert params["isReserving"] == ["true"]
    assert params["bookingCategoryId"] == ["0"]

    booking = qs(result["booking_url"])
    assert booking["mapId"] == [str(LAKE_OF_TWO_RIVERS)]
    assert booking["resourceLocationId"] == ["-2147483586"]


def test_availability_park_with_sections_recurses_and_site_list():
    services = make_services()
    fetcher = FakeFetcher(
        {
            "/api/maps/root": root_maps_fixture(),
            f"mapId={MEW_SECTION_A}": availability_fixture()[MEW_SECTION_A],
            f"mapId={MEW_SECTION_B}": availability_fixture()[MEW_SECTION_B],
            f"mapId={MEW_LAKE}": availability_fixture()[MEW_LAKE],
        }
    )
    store = make_store(services, fetcher=fetcher)
    result = store.availability(
        park="Mew Lake", start_date="2027-07-09", nights=2, include_sites=True
    )
    assert result["park"] == "Algonquin - Mew Lake"
    assert result["map_id"] == MEW_LAKE
    assert result["total_sites"] == 8
    assert result["maps"]
    by_id = {item["map_id"]: item for item in result["maps"]}
    assert set(by_id) == {MEW_SECTION_A, MEW_SECTION_B}
    assert by_id[MEW_SECTION_A]["fetched"] is True
    assert by_id[MEW_SECTION_A]["total_sites"] == 6
    assert by_id[MEW_SECTION_A]["available_sites"] == 1
    assert by_id[MEW_SECTION_B]["total_sites"] == 2
    assert by_id[MEW_SECTION_B]["available_sites"] == 1
    assert result["maps_truncated"] is False
    assert len(result["sites"]) == 8
    assert {item["map_id"] for item in result["sites"]} == {MEW_SECTION_A, MEW_SECTION_B}
    # 2 tree calls (root + target + two sections) = 4 total, with 0.6s spacing on live calls.
    assert len(fetcher.calls) == 4


def test_availability_unlisted_map_id_and_parsing_helpers():
    store_mod = submodule("store")
    services = make_services()
    unlisted = -2147483999
    fetcher = FakeFetcher(
        {
            "/api/maps/root": root_maps_fixture(),
            f"mapId={unlisted}": {
                "mapId": unlisted,
                "mapAvailabilities": [0],
                "resourceAvailabilities": {"-2147487001": rows(0)},
            },
        }
    )
    store = make_store(services, fetcher=fetcher)
    result = store.availability(map_id=unlisted, start_date="2027-07-09", include_sites=True)
    assert result["park"] == f"Map {unlisted}"
    assert result["resource_location_id"] is None
    assert "queried directly" in result["note"]
    params = qs(result["source_url"])
    assert params["mapId"] == [str(unlisted)]
    assert "resourceLocationId" not in params
    assert result["sites"][0]["site"] == "-2147487001"
    assert result["sites"][0]["available"] is True

    # Legacy resource key and shared code helpers.
    assert store_mod._extract_resources(
        {"resourceAvailabilityMap": {"7": [{"availability": 0}, {"availability": 1}]}}
    ) == {"7": [0, 1]}
    assert store_mod._classify_codes([0, 0, 1], 2)["available"] is True
    assert store_mod._classify_codes([0, 1], 2)["partial"] is True
    assert store_mod._classify_codes([0], 3)["nights_available"] == 3
    assert store_mod._classify_codes([7], 2)["partial"] is True
    assert store_mod._classify_codes([1, 5], 2)["availability_label"] == "Unavailable"


def test_availability_inclusive_end_date_slicing_and_labels():
    services = make_services()
    fetcher = FakeFetcher(
        {
            "/api/maps/root": root_maps_fixture(),
            f"mapId={LAKE_OF_TWO_RIVERS}": availability_fixture()[LAKE_OF_TWO_RIVERS],
        }
    )
    store = make_store(services, fetcher=fetcher)
    result = store.availability(
        park="Lake of Two Rivers",
        start_date="2027-07-09",
        nights=1,
        include_sites=True,
    )
    by_site = {item["site"]: item for item in result["sites"]}
    # rows(0, 1): only the first night (0) counts for a 1-night stay.
    assert by_site["-2147483502"]["available"] is True
    assert by_site["-2147483502"]["nights_available"] == 1
    assert by_site["-2147483502"]["availability_label"] == "Available"
    # rows(1, 0): first night unavailable.
    assert by_site["-2147483503"]["available"] is False
    assert by_site["-2147483504"]["availability_label"] == "Partially available"
    assert by_site["-2147483504"]["partial"] is True
    assert by_site["-2147483505"]["availability_label"] == (
        "Restricted — may not match selected equipment"
    )
    assert by_site["-2147483505"]["available"] is False
    assert by_site["-2147483505"]["partial"] is False
    assert by_site["-2147483506"]["availability_label"] == (
        "Not available for selected booking category"
    )
    assert result["total_sites"] == 6
    assert result["available_sites"] == 2
    assert result["partial_sites"] == 1
    assert result["unavailable_sites"] == 3
    assert result["end_date"] == "2027-07-10"


def test_availability_site_cap():
    services = make_services()
    big = {
        "mapId": -2147483399,
        "mapAvailabilities": [0],
        "resourceAvailabilities": {
            str(-2147484000 - index): rows(0) for index in range(250)
        },
    }
    tree = [
        {
            "mapId": -2147483464,
            "mapType": 1,
            "isOrganizationRoot": True,
            "resourceLocationId": -2147483648,
            "localizedValues": _localized("All Parks"),
            "mapLinks": [
                {"childMapId": -2147483460, "localizations": _localized("Algonquin")}
            ],
        },
        _region_map(-2147483460, "Algonquin", [(-2147483399, -2147483599, "Big Park")]),
    ]
    fetcher = FakeFetcher(
        {"/api/maps/root": tree, "mapId=-2147483399": big}
    )
    store = make_store(services, fetcher=fetcher)
    result = store.availability(park="Big Park", start_date="2027-07-09", include_sites=True)
    assert result["total_sites"] == 250
    assert result["available_sites"] == 250
    assert len(result["sites"]) == 200
    assert result["sites_truncated"] is True
    assert "capped at 200" in result["note"]


def test_availability_ambiguous_not_found_and_region():
    services = make_services()
    fetcher = FakeFetcher(
        {
            "/api/maps/root": root_maps_fixture(),
            f"mapId={REGION_IDS['algonquin']}": {
                "mapId": REGION_IDS["algonquin"],
                "mapAvailabilities": [0, 1],
                "mapLinkAvailabilities": {
                    str(MEW_LAKE): [0, 0],
                    str(LAKE_OF_TWO_RIVERS): [1, 1],
                    "-2147483380": [5, 5],
                },
                "resourceAvailabilities": {},
            },
        }
    )
    store = make_store(services, fetcher=fetcher)
    ambiguous = store.availability(park="Algonquin", start_date="2027-07-09")
    assert ambiguous["ok"] is True and ambiguous["ambiguous"] is True
    assert ambiguous["total_matches"] == 3
    assert {item["map_id"] for item in ambiguous["matches"]} == {
        MEW_LAKE,
        LAKE_OF_TWO_RIVERS,
        -2147483380,
    }
    assert len(fetcher.calls) == 1  # only the map tree was fetched

    region = store.availability(map_id=REGION_IDS["algonquin"], start_date="2027-07-09")
    assert region["map_id"] == REGION_IDS["algonquin"]
    assert region["total_sites"] == 0
    child_ids = {item["map_id"] for item in region["maps"]}
    assert child_ids == {MEW_LAKE, LAKE_OF_TWO_RIVERS, -2147483380}
    assert all(item["fetched"] is False for item in region["maps"])
    assert "region map" in region["note"]

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.availability(park="Atlantis", start_date="2027-07-09")
    assert excinfo.value.reason == "not_found"
    assert "campsites_parks" in str(excinfo.value)

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.availability(map_id=ROOT_MAP_ID, start_date="2027-07-09")
    assert excinfo.value.reason == "invalid_arguments"

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.availability(map_id=12345, start_date="2027-07-09")
    assert excinfo.value.reason == "invalid_arguments"


def test_availability_validation_and_limits():
    services = make_services()
    fetcher = FakeFetcher(
        {
            "/api/maps/root": root_maps_fixture(),
            f"mapId={LAKE_OF_TWO_RIVERS}": availability_fixture()[LAKE_OF_TWO_RIVERS],
        }
    )
    store = make_store(services, fetcher=fetcher)

    for bad in ("2027-7-9", "2027-02-30", "not-a-date"):
        with pytest.raises(submodule("store").OntarioError) as excinfo:
            store.availability(park="Lake of Two Rivers", start_date=bad)
        assert excinfo.value.reason == "invalid_arguments"

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.availability(park="Lake of Two Rivers", start_date="2027-01-01")
    assert "in the past" in str(excinfo.value)

    # Today itself is allowed (clock is 2027-01-15 Toronto time).
    today = store.availability(park="Lake of Two Rivers", start_date="2027-01-15")
    assert today["ok"] is True

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.availability(park="Lake of Two Rivers", start_date="2027-07-09", nights=0)
    assert excinfo.value.reason == "invalid_arguments"

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.availability(park="Lake of Two Rivers", start_date="2027-07-09", nights=24)
    assert excinfo.value.reason == "invalid_arguments"

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.availability(park="Lake of Two Rivers", start_date="2027-07-09", nights=15)
    assert excinfo.value.reason == "invalid_arguments"
    assert "max_nights" in str(excinfo.value)

    with pytest.raises(submodule("store").OntarioError) as excinfo:
        store.availability(park="Lake of Two Rivers", start_date="2027-07-09", party_size=7)
    assert excinfo.value.reason == "invalid_arguments"

    strict = make_store(
        make_services(max_nights=23),
        fetcher=FakeFetcher(
            {
                "/api/maps/root": root_maps_fixture(),
                f"mapId={LAKE_OF_TWO_RIVERS}": availability_fixture()[LAKE_OF_TWO_RIVERS],
            }
        ),
    )
    longer = strict.availability(
        park="Lake of Two Rivers", start_date="2027-07-09", nights=21
    )
    assert longer["end_date"] == "2027-07-30"


def test_availability_map_fetch_cap_marks_truncated():
    tree = [
        {
            "mapId": ROOT_MAP_ID,
            "mapType": 1,
            "isOrganizationRoot": True,
            "localizedValues": _localized("All Parks"),
            "mapLinks": [{"childMapId": REGION_IDS["algonquin"], "localizations": _localized("Algonquin")}],
        },
        _region_map(
            REGION_IDS["algonquin"],
            "Algonquin",
            [(-2147483390, -2147483590, "Many Sections Park")],
        ),
    ]
    children = {str(-2147485000 - index): [0] for index in range(12)}
    routes = {
        "/api/maps/root": tree,
        "mapId=-2147483390": {
            "mapId": -2147483390,
            "mapAvailabilities": [0],
            "mapLinkAvailabilities": children,
            "resourceAvailabilities": {},
        },
    }
    for child_index, child_id in enumerate(children):
        routes[f"mapId={child_id}"] = {
            "mapId": int(child_id),
            "mapAvailabilities": [0],
            "resourceAvailabilities": {f"-2147486{child_index:03d}": rows(0)},
        }
    fetcher = FakeFetcher(routes)
    store = make_store(make_services(), fetcher=fetcher)
    result = store.availability(park="Many Sections Park", start_date="2027-07-09")
    # 1 map-tree call + MAX_MAPS_PER_QUERY (10) availability calls.
    assert len(fetcher.calls) == 1 + submodule("store").MAX_MAPS_PER_QUERY
    assert result["maps_truncated"] is True
    assert result["total_sites"] == submodule("store").MAX_MAPS_PER_QUERY - 1
    assert "politeness cap" in result["note"]


# ── rules ───────────────────────────────────────────────────────────────────


LIVE_RULES_HTML = """
<html><head><title>Rules and Regulations</title></head><body>
<h1>Rules and Regulations</h1>
<p>Reservations are accepted up to five months in advance of your arrival date.</p>
<p>Reservations with an arrival date of July 29, 30 &amp; 31, will first become available on
March 1 at 7:00am ET. The exception will be during a leap year when reservations with an
arrival date of July 29 can first be made on February 29 at 7:00am ET.</p>
<p>A non-refundable reservation fee is required for all reservations.</p>
<p>Reservations can be made up to 9:00 pm on your day of arrival.</p>
<p>Check-in time is after 2:00 pm and check-out time is before 2:00 pm.</p>
<p>No more than six people can occupy a campsite.</p>
<p>The campsite permit holder must be sixteen years of age or older.</p>
<p>Full payment of camping fees is required at the time your reservation is made.</p>
<p>Reservations cannot be changed or cancelled more than four months in advance of your
arrival day. A reservation penalty or administration fee may be applicable.</p>
<p>The maximum stay on a campsite is twenty-three consecutive nights; select parks have a
seven or fourteen nights maximum between July 1 and Labour Day.</p>
<p>To cancel or change a reservation, login to your reservation account at
reservations.OntarioParks.ca, or call 1-888-668-PARK (7275).</p>
</body></html>
"""


def test_rules_live_parse_and_verification():
    services = make_services()
    page = LIVE_RULES_HTML.replace("\n", " ")
    fetcher = FakeFetcher({"/reservations/rules": page})
    store = make_store(services, text_fetcher=fetcher)
    result = store.rules()
    assert result["ok"] is True
    assert result["source"] == "live"
    assert result["source_url"] == "https://www.ontarioparks.ca/reservations/rules"
    by_id = {item["id"]: item for item in result["rules"]}
    assert len(by_id) == len(submodule("store").RULES)
    for rule_id in (
        "booking_window",
        "july_29_31",
        "reservation_fee",
        "arrival_day_booking",
        "check_in_out",
        "occupancy",
        "permit_holder",
        "payment",
        "changes_cancellations",
        "phone",
    ):
        assert by_id[rule_id]["verified"] is True, rule_id
    # length_of_stay keywords are both in the fixture (twenty-three / seven or fourteen).
    assert by_id["length_of_stay"]["verified"] is True
    assert "five months" in by_id["booking_window"]["rule"]
    assert "March 1" in by_id["july_29_31"]["rule"]
    assert "February 29" in by_id["july_29_31"]["rule"]
    assert "1-888-668-PARK (7275)" in by_id["phone"]["rule"]
    assert result["fallback_reason"] is None


def test_rules_falls_back_to_stored_summary():
    services = make_services()
    fetcher = FakeFetcher({"/reservations/rules": http_error(403)})
    store = make_store(services, text_fetcher=fetcher)
    result = store.rules()
    assert result["ok"] is True
    assert result["source"] == "stored"
    assert result["fallback_reason"] and "HTTP 403" in result["fallback_reason"]
    assert "returning the stored concise summary" in result["note"]
    assert "https://www.ontarioparks.ca/reservations/rules" in result["note"]
    assert all(item["verified"] is None for item in result["rules"])
    assert any("non-refundable" in item["rule"] for item in result["rules"])

    # A 200 page without the expected rules text is also treated as a fallback.
    empty = make_store(make_services(), text_fetcher=FakeFetcher({"/reservations/rules": "<html>maintenance</html>"}))
    fallback = empty.rules()
    assert fallback["source"] == "stored"
    assert "did not contain the expected rule text" in fallback["fallback_reason"]


# ── production urllib path (monkeypatched urlopen) ──────────────────────────


class FakeUrlopenResponse:
    def __init__(self, payload, status=200):
        if isinstance(payload, (bytes, bytearray)):
            self.body = bytes(payload)
        elif isinstance(payload, str):
            self.body = payload.encode("utf-8")
        else:
            self.body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self, size=-1):
        return self.body if size is None or size < 0 else self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_production_urlopen_get_headers_timeout_and_json(monkeypatch):
    store_mod = submodule("store")
    requests = []

    def fake_urlopen(request, timeout=None):
        requests.append((request, timeout))
        if request.full_url.endswith("/api/maps/root"):
            return FakeUrlopenResponse(root_maps_fixture())
        raise AssertionError(f"unexpected URL {request.full_url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = make_services()
    result = make_store(services).parks()
    assert result["total_parks_in_tree"] == 13
    request, timeout = requests[0]
    assert request.get_method() == "GET"
    assert request.full_url == "https://reservations.ontarioparks.ca/api/maps/root"
    headers = {key.lower(): value for key, value in request.header_items()}
    assert headers["user-agent"] == "Eva Ontario Campsites/0.1"
    assert headers["accept-language"] == "en-CA,en;q=0.9"
    assert timeout == 18.0


def test_production_urlopen_errors_map_to_tool_errors(monkeypatch):
    store_mod = submodule("store")
    services = make_services()
    store = make_store(services)

    def raise_http(code):
        def fake(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, code, "err", {}, None)

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake)

    raise_http(403)
    with pytest.raises(store_mod.OntarioError) as excinfo:
        store.parks()
    assert excinfo.value.reason == "blocked"
    assert "Azure WAF" in str(excinfo.value)

    raise_http(429)
    with pytest.raises(store_mod.OntarioError) as excinfo:
        store.parks()
    assert excinfo.value.reason == "rate_limited"

    raise_http(404)
    with pytest.raises(store_mod.OntarioError) as excinfo:
        store.parks()
    assert excinfo.value.reason == "not_found"

    def html_200(request, timeout=None):
        return FakeUrlopenResponse("<!doctype html><html>Azure WAF challenge</html>")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", html_200)
    with pytest.raises(store_mod.OntarioError) as excinfo:
        store.parks()
    assert excinfo.value.reason == "bad_upstream_response"
    assert "WAF" in str(excinfo.value)

    def network_error(request, timeout=None):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", network_error)
    with pytest.raises(store_mod.OntarioError) as excinfo:
        store.parks()
    assert excinfo.value.reason == "network"


# ── status, tools and CLI ───────────────────────────────────────────────────


def test_status_reports_cache_and_safety():
    services = make_services(cache_ttl_hours=12, request_timeout_seconds=20, max_nights=21)
    fetcher = FakeFetcher({"/api/maps/root": root_maps_fixture()})
    store = make_store(services, fetcher=fetcher)
    before = store.status()
    assert before["plugin"] == "ontario-campsites"
    assert before["host"] == "reservations.ontarioparks.ca"
    assert before["api"]["live_verified"] is False
    assert "Azure WAF" in before["api"]["verification_note"]
    assert before["cache"]["valid"] is False
    assert before["cache"]["fresh"] is False
    safety = before["safety"]
    assert safety["read_only"] is True
    assert safety["books_or_holds_sites"] is False
    assert safety["handles_accounts"] is False
    assert safety["handles_payment"] is False
    assert "never books" in safety["note"].lower()
    assert before["settings"] == {
        "cache_ttl_hours": 12,
        "request_timeout_seconds": 20,
        "max_nights": 21,
    }
    assert before["rules_notes"] and any("five months" in line for line in before["rules_notes"])
    assert before["tools"] == [
        "campsites_status",
        "campsites_parks",
        "campsites_availability",
        "campsites_rules",
    ]

    store.parks()
    after = store.status()
    assert after["cache"]["valid"] is True
    assert after["cache"]["fresh"] is True
    assert after["cache"]["park_count"] == 13
    assert after["cache"]["age_hours"] == 0.0


def test_tool_handlers_return_toolerror_never_raise(monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = FakeServices(settings={})
    host = TestHost(module.plugin, services=services, plugin_id="ontario-campsites")
    with host:
        status = host.call_tool("campsites_status", {})
        assert status["ok"] is True and status["plugin"] == "ontario-campsites"

        # Missing park/map_id becomes a ToolError (not an exception).
        err = host.call_tool("campsites_availability", {"start_date": "2027-07-09"})
        assert isinstance(err, ToolError)
        assert err.details["reason"] == "invalid_arguments"

        # A 403 on the map tree becomes a blocked ToolError for parks.
        def blocked(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", blocked)
        err = host.call_tool("campsites_parks", {})
        assert isinstance(err, ToolError)
        assert err.details["reason"] == "blocked"
        assert "Azure WAF" in err.message

        # Unexpected internal exceptions are converted too.
        def explode(self, *args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(store_mod.OntarioCampsitesStore, "status", explode)
        err = host.call_tool("campsites_status", {})
        assert isinstance(err, ToolError)
        assert err.details["reason"] == "error"
        assert "boom" not in err.message


def test_cli_commands_and_error_status(monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = FakeServices(settings={"cache_ttl_hours": 24})
    host = TestHost(module.plugin, services=services, plugin_id="ontario-campsites")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if url.endswith("/api/maps/root"):
            return FakeUrlopenResponse(root_maps_fixture())
        if "/api/availability/map" in url:
            query = qs(url)
            map_id = int(query["mapId"][0])
            return FakeUrlopenResponse(availability_fixture()[map_id])
        if "/reservations/rules" in url:
            return FakeUrlopenResponse(LIVE_RULES_HTML.replace("\n", " "))
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    with host:
        root = host.run_command("campsites")
        assert root.status == 0 and "Usage: eva campsites status" in root.text

        status = host.run_command("campsites status")
        assert status.status == 0
        assert "Ontario Campsites" in status.text and "read-only" in status.text

        parks = host.run_command("campsites parks", {"query": "mew lake"})
        assert parks.status == 0
        assert "Algonquin - Mew Lake" in parks.text and "map_id -2147483378" in parks.text

        as_json = host.run_command("campsites parks", {"json": True, "limit": 2})
        payload = json.loads(as_json.text)
        assert payload["count"] == 2 and payload["truncated"] is True

        avail = host.run_command(
            "campsites availability",
            {"park": "Algonquin - Mew Lake", "start_date": "2027-07-09", "nights": 2},
        )
        assert avail.status == 0
        assert "8 sites" in avail.text
        assert "https://reservations.ontarioparks.ca/create-booking/results" in avail.text

        rules = host.run_command("campsites rules")
        assert rules.status == 0
        assert "Ontario Parks rules (live)" in rules.text

        missing = host.run_command("campsites availability", {"park": "Nowhere", "start_date": "2027-07-09"})
        assert missing.status == 1
        assert missing.text.startswith("✗ ")
        assert "campsites_parks" in missing.text

        bad_args = host.run_command("campsites availability", {"start_date": "2027-07-09"})
        assert bad_args.status == 1 and bad_args.text.startswith("✗ ")
