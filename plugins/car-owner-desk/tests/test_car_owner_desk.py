"""Car Owner Desk tests: manifest, history VIN, insurance, rentals, roadside, forums, CLI (offline)."""
from __future__ import annotations

import json

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost

from car_owner_desk_test_support import ROOT, load_package, submodule


def _services(tmp_path):
    return FakeServices(profile_home=tmp_path, settings={}).to_services()


def _fake_services(tmp_path):
    return FakeServices(profile_home=tmp_path, settings={})


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        [
            "owner_status",
            "owner_history_links",
            "owner_insurance",
            "owner_rentals",
            "owner_roadside",
            "owner_forums",
        ]
    )
    for tool in module.plugin.tools:
        assert tool.toolset == "owner"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: car-owner-desk" in text
    assert "manifest_version: 2" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/car-owner-desk"
        in text
    )
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "config_schema:" in text
    assert "tags:" in text
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "owner",
        "owner status",
        "owner history-links",
        "owner insurance",
        "owner rentals",
        "owner roadside",
        "owner forums",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_sources_gaps_and_disclaimers(tmp_path):
    store = submodule("store")
    result = store.CarOwnerDesk(_services(tmp_path)).status()
    assert result["ok"] is True
    assert result["plugin"] == "car-owner-desk"
    assert result["version"] == "0.1.0"
    assert result["toolset"] == "owner"
    assert result["verified_on"] == "2027-01-02"
    assert result["network"] == "none"
    assert len(result["tools"]) == 6
    assert "owner_history_links" in result["tools"]
    gaps = " ".join(result["gaps"])
    assert "CARFAX" in gaps and "never scraped" in gaps
    assert "insurance quotes" in gaps
    assert "rental car prices" in gaps
    assert "roadside dispatch" in gaps
    unavailable = " ".join(result["free_apis"]["not_available"])
    assert "vehicle history" in unavailable
    assert "insurance quotes" in unavailable
    assert "rental car prices" in unavailable
    assert "roadside dispatch" in unavailable
    available = " ".join(result["free_apis"]["verified_available"])
    assert "NHTSA vPIC" in available and "NICB VINCheck" in available
    disclaimers = " ".join(result["disclaimers"])
    assert "legal" in disclaimers and "insurance" in disclaimers and "safety advice" in disclaimers
    assert result["sources"]["history"][0] == "https://www.carfax.ca/"
    assert "content.naic.org/state-insurance-departments" in result["sources"]["insurance"]["united_states"]
    assert result["sources"]["roadside"]


# ── history ───────────────────────────────────────────────────────────────────


def test_history_links_without_and_with_vin(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    bare = tools.history_links(services, tools.HistoryParams())
    assert isinstance(bare, dict)
    assert bare["ok"] is True
    assert bare["vin"] is None and bare["vin_valid"] is None
    assert bare["count"] == 8
    urls = {item["url"] for item in bare["links"]}
    assert urls == {
        "https://www.carfax.ca/",
        "https://www.carfax.ca/fr-ca",
        "https://www.carfax.com/",
        "https://vehiclehistory.bja.ojp.gov/nmvtis_consumers",
        "https://www.ontario.ca/page/used-vehicle-information-package",
        "https://icbc.com/vehicle-registration/buy-vehicle/buy-a-used-vehicle/Vehicle-history-reports",
        "https://www.nicb.org/vincheck",
        "https://vpic.nhtsa.dot.gov/decoder/",
    }
    for item in bare["links"]:
        assert set(item) == {"service", "url", "note"}
        assert item["service"] and item["note"] and item["url"].startswith("https://")
    assert "No free API for full vehicle history reports" in bare["no_free_history_api"]
    assert any("No VIN supplied" in note for note in bare["notes"])
    assert any("never scrapes CARFAX" in caveat for caveat in bare["caveats"])

    with_vin = tools.history_links(services, tools.HistoryParams(vin="1hgcm82633a004352"))
    assert with_vin["vin"] == "1HGCM82633A004352"
    assert with_vin["vin_valid"] is True
    assert any("VIN normalized" in note for note in with_vin["notes"])

    spaced = tools.history_links(services, tools.HistoryParams(vin=" 1HG CM826 33A 004352 "))
    assert spaced["vin"] == "1HGCM82633A004352"


def test_history_invalid_vin_returns_toolerror(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    for bad in ("12345", "1HGCM82633A00435I", "1HGCM82633A00435O", "1HGCM82633A00435Q", "1HGCM82633A00435-", "1HGCM82633A00435"):
        result = tools.history_links(services, tools.HistoryParams(vin=bad))
        assert isinstance(result, ToolError), bad
        assert result.details["reason"] == "invalid_vin"
    with pytest.raises(store.CarOwnerError) as excinfo:
        store.normalize_vin("short")
    assert excinfo.value.reason == "invalid_vin"


# ── insurance ─────────────────────────────────────────────────────────────────


def test_insurance_canadian_provinces_and_us(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    ontario = tools.insurance(services, tools.InsuranceParams(region="ON"))
    assert isinstance(ontario, dict)
    assert ontario["region"] == {"code": "ON", "name": "Ontario", "country": "Canada"}
    on_urls = {item["url"] for item in ontario["links"]}
    assert "https://www.fsrao.ca/consumers/auto-insurance/understanding-auto-insurance-rates/your-average-premium" in on_urls
    assert "https://www.fsrao.ca/consumers/auto-insurance/understanding-auto-insurance-rates/auto-insurance-rate-approvals" in on_urls
    assert "https://autorateapprovals.fsrao.ca/" in on_urls
    assert "https://www.ibc.ca/insurance-basics/auto" in on_urls
    for item in ontario["links"]:
        assert set(item) == {"name", "url"}
        assert item["url"].startswith("https://")
    assert len(ontario["factors"]) == 12
    assert any("No quotes" in note for note in ontario["notes"])
    assert any("Not insurance advice" in text for text in ontario["disclaimers"])

    by_name = tools.insurance(services, tools.InsuranceParams(region="Ontario"))
    assert by_name["region"]["code"] == "ON"

    bc = tools.insurance(services, tools.InsuranceParams(region="British Columbia"))
    assert any(item["url"] == "https://www.icbc.com/insurance" for item in bc["links"])
    ab = tools.insurance(services, tools.InsuranceParams(region="AB"))
    assert any(item["url"] == "https://www.airbfordrivers.ca/" for item in ab["links"])
    sk = tools.insurance(services, tools.InsuranceParams(region="Saskatchewan"))
    assert any(item["url"] == "https://sgi.sk.ca/" for item in sk["links"])
    mb = tools.insurance(services, tools.InsuranceParams(region="MB"))
    assert any(item["url"] == "https://www.mpi.mb.ca/" for item in mb["links"])
    qc = tools.insurance(services, tools.InsuranceParams(region="Quebec"))
    qc_urls = {item["url"] for item in qc["links"]}
    assert "https://saaq.gouv.qc.ca/en/" in qc_urls
    assert "https://lautorite.qc.ca/en/" in qc_urls
    nl = tools.insurance(services, tools.InsuranceParams(region="NL"))
    assert any(item["url"] == "https://www.gov.nl.ca/gs/insurance/" for item in nl["links"])

    # Province without a verified regulator link still returns IBC plus an honest note.
    ns = tools.insurance(services, tools.InsuranceParams(region="Nova Scotia"))
    assert {item["url"] for item in ns["links"]} == {"https://www.ibc.ca/insurance-basics/auto"}
    assert any("No province-specific regulator link is verified" in note for note in ns["notes"])

    canada = tools.insurance(services, tools.InsuranceParams(region="canada"))
    assert canada["region"]["code"] == "CANADA"
    assert {item["url"] for item in canada["links"]} == {"https://www.ibc.ca/insurance-basics/auto"}
    assert any("Province-specific" in note for note in canada["notes"])

    # "CA" is California in a region context; use "canada" for the country.
    california = tools.insurance(services, tools.InsuranceParams(region="CA"))
    assert california["region"] == {"code": "CA", "name": "California", "country": "United States"}
    assert {item["url"] for item in california["links"]} == {
        "https://content.naic.org/state-insurance-departments"
    }
    assert any("California" in note and "NAIC" in note for note in california["notes"])

    us = tools.insurance(services, tools.InsuranceParams(region="us"))
    assert us["region"]["code"] == "US"
    assert {item["url"] for item in us["links"]} == {
        "https://content.naic.org/state-insurance-departments"
    }


def test_insurance_vehicle_and_validation(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    tailored = tools.insurance(
        services,
        tools.InsuranceParams(region="ON", make="Toyota", model="Camry", year=2018),
    )
    assert tailored["vehicle"] == {"year": 2018, "make": "Toyota", "model": "Camry"}
    assert len(tailored["factors"]) == 13
    assert tailored["factors"][0].startswith("Your vehicle (2018 Toyota Camry)")

    missing = tools.insurance(services, tools.InsuranceParams(region="  "))
    assert isinstance(missing, ToolError) and missing.details["reason"] == "missing_region"
    invalid = tools.insurance(services, tools.InsuranceParams(region="Atlantis"))
    assert isinstance(invalid, ToolError) and invalid.details["reason"] == "invalid_region"
    bad_year = tools.insurance(services, tools.InsuranceParams(region="ON", year=1800))
    assert isinstance(bad_year, ToolError) and bad_year.details["reason"] == "invalid_year"
    with pytest.raises(store.CarOwnerError) as excinfo:
        store.CarOwnerDesk(services).insurance(region="ON", year="soon")
    assert excinfo.value.reason == "invalid_year"
    with pytest.raises(store.CarOwnerError) as excinfo:
        store.CarOwnerDesk(services).insurance(region="XX")
    assert excinfo.value.reason == "invalid_region"


# ── rentals ───────────────────────────────────────────────────────────────────


def test_rentals_links_deep_link_and_checklist(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    bare = tools.rentals(services, tools.RentalsParams())
    assert isinstance(bare, dict)
    assert bare["ok"] is True
    assert bare["count"] == 8
    names = [item["name"] for item in bare["links"]]
    assert any("Expedia.ca" in name for name in names)
    assert any("Expedia.com" in name for name in names)
    assert any("KAYAK" in name for name in names)
    assert any("Costco Travel" in name for name in names)
    assert any("CAA" in name for name in names)
    assert any("AAA" in name for name in names)
    kayak = next(item for item in bare["links"] if item["name"].startswith("KAYAK"))
    assert kayak["url"] == "https://www.kayak.com/cars"
    assert bare["trip"] == {"pickup_location": None, "pickup_date": None, "dropoff_date": None}
    assert bare["rental_days"] is None
    assert len(bare["checklist"]) == 12
    assert any("No live prices" in note for note in bare["notes"])

    pre_filled = tools.rentals(
        services,
        tools.RentalsParams(
            pickup_location="Toronto, ON",
            pickup_date="2027-03-01",
            dropoff_date="2027-03-05",
        ),
    )
    assert pre_filled["rental_days"] == 4
    assert pre_filled["trip"] == {
        "pickup_location": "Toronto, ON",
        "pickup_date": "2027-03-01",
        "dropoff_date": "2027-03-05",
    }
    kayak = next(item for item in pre_filled["links"] if item["name"].startswith("KAYAK"))
    assert kayak["url"] == (
        "https://www.kayak.com/cars/Toronto,%20ON/2027-03-01/2027-03-05"
    )
    assert "pre-filled" in kayak["note"]

    partial = tools.rentals(
        services, tools.RentalsParams(pickup_location="Ottawa")
    )
    kayak = next(item for item in partial["links"] if item["name"].startswith("KAYAK"))
    assert kayak["url"] == "https://www.kayak.com/cars"
    assert any("pickup_location, pickup_date and dropoff_date" in note for note in partial["notes"])


def test_rentals_validation_errors(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    for kwargs, reason in (
        ({"pickup_date": "03/01/2027"}, "invalid_date"),
        ({"dropoff_date": "2027-02-30"}, "invalid_date"),
        ({"pickup_date": "2027-03-05", "dropoff_date": "2027-03-01"}, "invalid_date_range"),
        ({"pickup_location": "x" * 121}, "invalid_location"),
    ):
        result = tools.rentals(services, tools.RentalsParams(**kwargs))
        assert isinstance(result, ToolError), kwargs
        assert result.details["reason"] == reason

    with pytest.raises(store.CarOwnerError) as excinfo:
        store.CarOwnerDesk(services).rentals(pickup_date="nope")
    assert excinfo.value.reason == "invalid_date"


# ── roadside ──────────────────────────────────────────────────────────────────


def test_roadside_regions_and_phone_numbers(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    all_providers = tools.roadside(services, tools.RoadsideParams())
    assert isinstance(all_providers, dict)
    assert all_providers["ok"] is True
    assert all_providers["count"] == 5
    by_name = {item["name"]: item for item in all_providers["providers"]}
    assert by_name["CAA National (Canada)"]["phone"] == "1-800-222-4357"
    assert by_name["CAA Atlantic"]["phone"] == "+1 800-222-4357"
    assert "1-800-AAA-HELP" in by_name["AAA (United States)"]["phone"]
    assert "1-800-222-4357" in by_name["AAA (United States)"]["phone"]
    for item in all_providers["providers"]:
        assert item["url"].startswith("https://")
        assert item["name"] and item["region"] and item["notes"]
    assert any("No dispatch API" in note for note in all_providers["notes"])
    assert any("911" in item for item in all_providers["safety"])

    ontario = tools.roadside(services, tools.RoadsideParams(region="ON"))
    on_names = {item["name"] for item in ontario["providers"]}
    assert on_names == {"CAA National (Canada)", "CAA South Central Ontario"}

    atlantic = tools.roadside(services, tools.RoadsideParams(region="Nova Scotia"))
    atlantic_names = {item["name"] for item in atlantic["providers"]}
    assert atlantic_names == {"CAA National (Canada)", "CAA Atlantic"}

    quebec = tools.roadside(services, tools.RoadsideParams(region="QC"))
    assert {item["name"] for item in quebec["providers"]} == {
        "CAA National (Canada)",
        "CAA-Quebec",
    }

    alberta = tools.roadside(services, tools.RoadsideParams(region="Alberta"))
    assert {item["name"] for item in alberta["providers"]} == {"CAA National (Canada)"}
    assert any("No province-specific CAA club link is verified" in note for note in alberta["notes"])

    canada = tools.roadside(services, tools.RoadsideParams(region="canada"))
    assert {item["name"] for item in canada["providers"]} == {"CAA National (Canada)"}

    us = tools.roadside(services, tools.RoadsideParams(region="California"))
    assert {item["name"] for item in us["providers"]} == {"AAA (United States)"}

    invalid = tools.roadside(services, tools.RoadsideParams(region="Atlantis"))
    assert isinstance(invalid, ToolError) and invalid.details["reason"] == "invalid_region"


# ── forums ────────────────────────────────────────────────────────────────────


def test_forums_directory_make_specific_and_search(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    general = tools.forums(services, tools.ForumsParams())
    assert isinstance(general, dict)
    assert general["ok"] is True
    assert general["count"] == 5
    assert general["search_urls"] == []
    names = [item["name"] for item in general["forums"]]
    assert "r/MechanicAdvice" in names and "r/Cartalk" in names
    for item in general["forums"]:
        assert set(item) == {"name", "url", "scope"}
        assert item["url"].startswith("https://www.reddit.com/r/")

    toyota = tools.forums(services, tools.ForumsParams(make="Toyota", model="Camry"))
    toyota_names = [item["name"] for item in toyota["forums"]]
    assert "r/Toyota" in toyota_names
    assert "ToyotaNation" in toyota_names
    assert any(name.startswith("Reddit search: Toyota Camry") for name in toyota_names)
    search = next(item for item in toyota["forums"] if item["name"].startswith("Reddit search"))
    assert search["url"] == "https://www.reddit.com/search/?q=Toyota+Camry"
    assert toyota["search_urls"] == [search["url"]]
    assert toyota["count"] == 8

    for alias, expected in (("VW", "VW Vortex"), ("chevy", "r/Chevrolet"), ("BMW", "BimmerFest")):
        result = tools.forums(services, tools.ForumsParams(make=alias))
        assert expected in [item["name"] for item in result["forums"]], alias

    unknown = tools.forums(services, tools.ForumsParams(make="DeLorean", model="DMC-12"))
    assert unknown["count"] == 6  # 5 general + search link
    assert any("No curated make-specific community" in note for note in unknown["notes"])
    assert unknown["search_urls"] == ["https://www.reddit.com/search/?q=DeLorean+DMC-12"]

    model_only = tools.forums(services, tools.ForumsParams(model="Camry"))
    assert model_only["search_urls"] == ["https://www.reddit.com/search/?q=Camry"]
    assert any("Only a model was supplied" in note for note in model_only["notes"])
    assert any("no forum is scraped" in note.lower() for note in model_only["notes"])


# ── handler boundary ──────────────────────────────────────────────────────────


def test_handler_boundary_never_raises(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(self, *args, **kwargs):
        raise RuntimeError("unexpected boom")

    monkeypatch.setattr(store.CarOwnerDesk, "status", boom)
    failed = tools.status(services)
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "error"
    assert "RuntimeError" in failed.message


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_all_commands(tmp_path):
    module = load_package()
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="car-owner-desk", services=services)

    root = _cli_handler(module, "owner")(ctx, {})
    assert root.status == 0 and "Usage: eva owner" in root.text

    status = _cli_handler(module, "owner status")(ctx, {"json": False})
    assert status.status == 0
    assert "Car Owner Desk 0.1.0" in status.text
    assert "No free APIs:" in status.text

    status_json = _cli_handler(module, "owner status")(ctx, {"json": True})
    assert status_json.status == 0
    assert json.loads(status_json.text)["plugin"] == "car-owner-desk"

    history = _cli_handler(module, "owner history-links")(ctx, {"vin": "1hgcm82633a004352", "json": False})
    assert history.status == 0
    assert "1HGCM82633A004352" in history.text
    assert "CARFAX Canada" in history.text

    bad_history = _cli_handler(module, "owner history-links")(ctx, {"vin": "123", "json": False})
    assert bad_history.status == 1 and bad_history.text.startswith("✗")
    assert "VIN" in bad_history.text

    insurance = _cli_handler(module, "owner insurance")(
        ctx,
        {"value": "ON", "region": None, "make": "Toyota", "model": "Camry", "year": 2018, "json": False},
    )
    assert insurance.status == 0
    assert "Ontario" in insurance.text
    assert "fsrao.ca" in insurance.text
    assert "Your vehicle (2018 Toyota Camry)" in insurance.text

    insurance_json = _cli_handler(module, "owner insurance")(
        ctx,
        {"value": None, "region": "BC", "make": None, "model": None, "year": None, "json": True},
    )
    assert insurance_json.status == 0
    assert json.loads(insurance_json.text)["region"]["code"] == "BC"

    missing_region = _cli_handler(module, "owner insurance")(
        ctx,
        {"value": None, "region": None, "make": None, "model": None, "year": None, "json": False},
    )
    assert missing_region.status == 1 and missing_region.text.startswith("✗")

    rentals = _cli_handler(module, "owner rentals")(
        ctx,
        {
            "pickup_location": "Toronto, ON",
            "pickup_date": "2027-03-01",
            "dropoff_date": "2027-03-05",
            "json": False,
        },
    )
    assert rentals.status == 0
    assert "2027-03-01" in rentals.text and "4 day(s)" in rentals.text
    assert "https://www.kayak.com/cars/Toronto,%20ON/2027-03-01/2027-03-05" in rentals.text

    bad_rental = _cli_handler(module, "owner rentals")(
        ctx,
        {"pickup_location": None, "pickup_date": "2027-03-05", "dropoff_date": "2027-03-01", "json": False},
    )
    assert bad_rental.status == 1 and bad_rental.text.startswith("✗")

    roadside = _cli_handler(module, "owner roadside")(
        ctx, {"value": None, "region": "Nova Scotia", "json": False}
    )
    assert roadside.status == 0
    assert "CAA Atlantic" in roadside.text
    assert "+1 800-222-4357" in roadside.text
    assert "No dispatch API" in roadside.text

    bad_roadside = _cli_handler(module, "owner roadside")(
        ctx, {"value": None, "region": "Atlantis", "json": False}
    )
    assert bad_roadside.status == 1 and bad_roadside.text.startswith("✗")

    forums = _cli_handler(module, "owner forums")(
        ctx, {"make": "Toyota", "model": "Camry", "json": False}
    )
    assert forums.status == 0
    assert "ToyotaNation" in forums.text
    assert "https://www.reddit.com/search/?q=Toyota+Camry" in forums.text

    forums_json = _cli_handler(module, "owner forums")(
        ctx, {"make": None, "model": None, "json": True}
    )
    assert forums_json.status == 0
    assert json.loads(forums_json.text)["count"] == 5


# ── TestHost integration ─────────────────────────────────────────────────────


def test_testhost_tool_calls(tmp_path):
    module = load_package()
    with TestHost(
        module.plugin,
        services=_fake_services(tmp_path),
        plugin_id="car-owner-desk",
    ) as host:
        status = host.call_tool("owner_status", {})
        assert status["plugin"] == "car-owner-desk"
        assert status["network"] == "none"

        history = host.call_tool("owner_history_links", {"vin": "1hgcm82633a004352"})
        assert history["vin"] == "1HGCM82633A004352"
        assert history["count"] == 8

        insurance = host.call_tool("owner_insurance", {"region": "Ontario", "make": "Honda", "model": "Civic"})
        assert insurance["region"]["code"] == "ON"
        assert any(item["url"] == "https://www.fsrao.ca/consumers/auto-insurance/understanding-auto-insurance-rates/your-average-premium" for item in insurance["links"])

        rentals = host.call_tool(
            "owner_rentals",
            {"pickup_location": "Vancouver, BC", "pickup_date": "2027-06-01", "dropoff_date": "2027-06-03"},
        )
        assert rentals["rental_days"] == 2
        assert any("Vancouver,%20BC/2027-06-01/2027-06-03" in link["url"] for link in rentals["links"])

        roadside = host.call_tool("owner_roadside", {"region": "CA"})
        assert [item["name"] for item in roadside["providers"]] == ["AAA (United States)"]

        forums = host.call_tool("owner_forums", {"make": "Honda", "model": "Civic"})
        assert "r/Honda" in [item["name"] for item in forums["forums"]]

        bad_vin = host.call_tool("owner_history_links", {"vin": "nope"})
        assert isinstance(bad_vin, ToolError)
        assert bad_vin.details["reason"] == "invalid_vin"

        bad_region = host.call_tool("owner_insurance", {"region": "Atlantis"})
        assert isinstance(bad_region, ToolError)
        assert bad_region.details["reason"] == "invalid_region"
