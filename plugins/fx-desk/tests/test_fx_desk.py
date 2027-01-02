"""FX Desk tests: manifest, status, rates, convert, history (offline)."""

from __future__ import annotations

import urllib.parse
from datetime import date, timedelta

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from fx_desk_test_support import ROOT, load_package, submodule

ECB_LATEST_ROWS = [
    {"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": 1.4434},
    {"date": "2026-12-31", "base": "USD", "quote": "EUR", "rate": 0.94473},
]
BLEND_LATEST_ROWS = [
    {"date": "2027-01-02", "base": "USD", "quote": "CAD", "rate": 1.4419},
]
ECB_RATE_USD_CAD = {
    "date": "2026-12-31",
    "base": "USD",
    "quote": "CAD",
    "rate": 1.4434,
}
ECB_RATE_USD_USD = {
    "date": "2026-12-31",
    "base": "USD",
    "quote": "USD",
    "rate": 1.0,
}
ECB_HISTORY_ROWS = [
    {"date": "2026-12-18", "base": "USD", "quote": "CAD", "rate": 1.4437},
    {"date": "2026-12-21", "base": "USD", "quote": "CAD", "rate": 1.4412},
    {"date": "2026-12-22", "base": "USD", "quote": "CAD", "rate": 1.4355},
    {"date": "2026-12-23", "base": "USD", "quote": "CAD", "rate": 1.4381},
    {"date": "2026-12-24", "base": "USD", "quote": "CAD", "rate": 1.4364},
    {"date": "2026-12-28", "base": "USD", "quote": "CAD", "rate": 1.435},
    {"date": "2026-12-22", "base": "USD", "quote": "EUR", "rate": 0.94},
]
BLEND_HISTORY_ROWS = [
    {"date": "2026-12-26", "base": "USD", "quote": "CAD", "rate": 1.4354},
    {"date": "2026-12-28", "base": "USD", "quote": "CAD", "rate": 1.435},
]


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20):
        self.calls.append({"url": url, "timeout": timeout})
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {url}")


def _rates_by_provider(url):
    return ECB_LATEST_ROWS if _query(url).get("providers") == ["ecb"] else BLEND_LATEST_ROWS


def _history_by_provider(url):
    return ECB_HISTORY_ROWS if _query(url).get("providers") == ["ecb"] else BLEND_HISTORY_ROWS


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["fx_status", "fx_rates", "fx_convert", "fx_history"])
    for tool in module.plugin.tools:
        assert tool.toolset == "fx"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: fx-desk" in text
    assert "manifest_version: 2" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/fx-desk" in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "default_base:" in text and 'default: "USD"' in text
    assert "provider:" in text and 'default: "ecb"' in text
    assert "request_timeout_seconds:" in text
    assert "tags:" in text
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "fx",
        "fx status",
        "fx rates",
        "fx convert",
        "fx history",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_source_coverage_caveats_no_network(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "fx-desk"
    assert result["keyless"] is True
    assert result["provider"] == "ecb"
    assert "ECB reference rates" in result["source"]
    assert result["api_base"] == "https://api.frankfurter.dev/v2"
    assert result["default_base"] == "USD"
    assert result["timeout_seconds"] == 20
    assert result["coverage"]["ecb_currency_count"] == 30
    assert len(result["coverage"]["ecb_currencies"]) == 30
    for code in ("USD", "EUR", "CAD", "GBP", "JPY", "ZAR"):
        assert code in result["coverage"]["ecb_currencies"]
    assert "BGN" not in result["coverage"]["ecb_currencies"]
    assert result["coverage"]["blended_currencies"] == 219
    assert result["coverage"]["blended_other_assets"] == 39
    assert result["coverage"]["blended_providers"] == 138
    assert result["limits"]["max_history_days"] == 90
    assert result["limits"]["max_symbols"] == 30
    assert "v2/rates" in result["sources"]["rates"]
    assert "v2/rate/{base}/{quote}" in result["sources"]["rate_pair"]
    assert "301" in result["sources"]["legacy_v1"]
    caveats = " ".join(result["caveats"]).lower()
    assert "not transaction rates" in caveats
    assert "weekends" in caveats and "holidays" in caveats
    assert "bank" in caveats
    assert "reference rate" in caveats
    assert result["verified"] == "2027-01-02"
    assert any("301" in note for note in result["verified_notes"])
    assert any("404" in note and "/v1/rates" in note for note in result["verified_notes"])
    assert any("2026-12-31" in note for note in result["verified_notes"])
    assert any("422" in note for note in result["verified_notes"])
    assert any("219" in note for note in result["verified_notes"])
    assert any("urllib" in note for note in result["notes"])

    custom = store.status(
        _services(tmp_path, default_base="eur", provider="blend", request_timeout_seconds=45)
    )
    assert custom["provider"] == "blend"
    assert "blended" in custom["source"]
    assert custom["default_base"] == "EUR"
    assert custom["timeout_seconds"] == 45
    assert store.status(_services(tmp_path, request_timeout_seconds=999))["timeout_seconds"] == 120
    assert store.status(_services(tmp_path, request_timeout_seconds=1))["timeout_seconds"] == 5
    assert store.status(_services(tmp_path, request_timeout_seconds="bad"))["timeout_seconds"] == 20

    with pytest.raises(store.FxError) as info:
        store.status(_services(tmp_path, provider="weird"))
    assert info.value.reason == "invalid_provider"

    with pytest.raises(store.FxError) as info:
        store.status(_services(tmp_path, default_base="US"))
    assert info.value.reason == "invalid_currency"


# ── rates ─────────────────────────────────────────────────────────────────────


def test_rates_latest_default_and_filtering(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/v2/rates", _rates_by_provider)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)

    result = store.rates(services, symbols="CAD,EUR")
    assert result["ok"] is True
    assert result["service"] == "rates"
    assert result["base"] == "USD"
    assert result["date"] == "2026-12-31"
    assert result["rates"] == {"CAD": 1.4434, "EUR": 0.94473}
    assert result["count"] == 2
    assert result["provider"] == "ecb"
    assert "ECB reference rates" in result["source"]
    assert result["request_url"] == fake.calls[0]["url"]
    query = _query(fake.calls[0]["url"])
    assert fake.calls[0]["url"].startswith("https://api.frankfurter.dev/v2/rates?")
    assert query["base"] == ["USD"]
    assert query["quotes"] == ["CAD,EUR"]
    assert query["providers"] == ["ecb"]
    assert fake.calls[0]["timeout"] == 20

    # A list is accepted, lowercase is upper-cased and duplicates are removed.
    listed = store.rates(services, symbols=["cad", "EUR", "CAD"])
    assert listed["rates"] == {"CAD": 1.4434, "EUR": 0.94473}
    assert _query(fake.calls[-1]["url"])["quotes"] == ["CAD,EUR"]

    # Omitting symbols requests all provider quotes (no quotes parameter).
    everything = store.rates(services)
    assert everything["count"] == 2
    assert "quotes" not in _query(fake.calls[-1]["url"])
    assert _query(fake.calls[-1]["url"])["base"] == ["USD"]

    # Base override and configured default base.
    def by_base(url):
        base = _query(url).get("base", ["USD"])[0]
        return [
            {"date": "2026-12-31", "base": base, "quote": "USD", "rate": 1.05}
            if base == "EUR"
            else {"date": "2026-12-31", "base": base, "quote": "CAD", "rate": 1.44}
        ]

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/v2/rates", by_base)]))
    eur = store.rates(services, base="eur", symbols="usd")
    assert eur["base"] == "EUR"
    assert eur["rates"] == {"USD": 1.05}
    eur_default = store.rates(_services(tmp_path, default_base="EUR"), symbols="USD")
    assert eur_default["base"] == "EUR"
    assert eur_default["rates"] == {"USD": 1.05}

    # Symbols may include the base (identity rate 1.0 is returned by the API).
    identity_fake = FakeFetcher(
        [
            (
                "/v2/rates",
                [
                    {"date": "2026-12-31", "base": "USD", "quote": "USD", "rate": 1.0},
                    {"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": 1.4434},
                ],
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", identity_fake)
    identity = store.rates(services, symbols="USD,CAD")
    assert identity["rates"] == {"CAD": 1.4434, "USD": 1.0}
    assert _query(identity_fake.calls[-1]["url"])["quotes"] == ["USD,CAD"]


def test_rates_provider_blend_and_missing_or_unknown_symbols(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    fake = FakeFetcher([("/v2/rates", _rates_by_provider)])
    monkeypatch.setattr(store, "fetch_json", fake)
    blended = store.rates(_services(tmp_path, provider="blend"), symbols="CAD")
    assert blended["provider"] == "blend"
    assert "blended" in blended["source"]
    assert blended["date"] == "2027-01-02"
    assert blended["rates"] == {"CAD": 1.4419}
    assert "providers" not in _query(fake.calls[0]["url"])

    # A requested code the provider does not return is an explicit not_found.
    with pytest.raises(store.FxError) as info:
        store.rates(services, symbols="CAD,AED")
    assert info.value.reason == "not_found"
    assert "AED" in str(info.value)
    assert "provider=blend" in str(info.value)

    # Empty list result is not_found.
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/v2/rates", [])]))
    with pytest.raises(store.FxError) as info:
        store.rates(services, symbols="AED")
    assert info.value.reason == "not_found"

    # Upstream 422 for an unknown code propagates as not_found with status 422.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (
                    "/v2/rates",
                    store.FxError(
                        "Frankfurter request failed (HTTP 422): invalid currency: ZZZ",
                        reason="not_found",
                        status=422,
                    ),
                )
            ]
        ),
    )
    with pytest.raises(store.FxError) as info:
        store.rates(services, symbols="ZZZ")
    assert info.value.reason == "not_found"
    assert info.value.status == 422


def test_rates_validation_and_bad_payloads(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("validation must run before fetching")

    monkeypatch.setattr(store, "fetch_json", no_network)
    services = _services(tmp_path)

    for bad_base in ("US", "USDD", "U1D", "", 123, "€€€"):
        with pytest.raises(store.FxError) as info:
            store.rates(services, base=bad_base)
        assert info.value.reason == "invalid_currency", bad_base

    too_many = ",".join(chr(65 + i // 26) + chr(65 + i % 26) + "X" for i in range(31))
    for bad_symbols, reason in (
        ("", "invalid_symbols"),
        ("  ,  ", "invalid_symbols"),
        ([], "invalid_symbols"),
        (123, "invalid_symbols"),
        (["CAD", 5], "invalid_symbols"),
        ("US", "invalid_currency"),
        ("USDD", "invalid_currency"),
        ("U1D", "invalid_currency"),
        (too_many, "invalid_symbols"),
        ("CAD CAD", "invalid_currency"),
    ):
        with pytest.raises(store.FxError) as info:
            store.rates(services, symbols=bad_symbols)
        assert info.value.reason == reason, bad_symbols

    bad_payloads = [
        {"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": 1.44},
        [None],
        [{"date": "2026-12-31", "base": "USD", "quote": "CAD"}],
        [{"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": 0}],
        [{"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": -1}],
        [{"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": "1.44"}],
        [{"date": "2026-12-31", "base": "USD", "quote": "", "rate": 1.44}],
        [{"date": "", "base": "USD", "quote": "CAD", "rate": 1.44}],
        [{"date": "2026-12-31", "base": "EUR", "quote": "CAD", "rate": 1.44}],
    ]
    for payload in bad_payloads:
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/v2/rates", payload)]))
        with pytest.raises(store.FxError) as info:
            store.rates(services, symbols="CAD")
        assert info.value.reason == "invalid_response", payload


# ── convert ───────────────────────────────────────────────────────────────────


def test_convert_uses_rate_and_rounds(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/v2/rate/USD/CAD", ECB_RATE_USD_CAD),
            ("/v2/rate/USD/USD", ECB_RATE_USD_USD),
            ("/v2/rate/EUR/CAD", {"date": "2026-12-31", "base": "EUR", "quote": "CAD", "rate": 1.52}),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)

    result = store.convert(services, 100, "usd", "cad")
    assert result["ok"] is True
    assert result["service"] == "convert"
    assert result["amount"] == 100.0
    assert result["from"] == "USD"
    assert result["to"] == "CAD"
    assert result["result"] == 144.34
    assert result["rate"] == 1.4434
    assert result["date"] == "2026-12-31"
    assert result["provider"] == "ecb"
    assert "ECB reference rates" in result["source"]
    assert result["request_url"] == "https://api.frankfurter.dev/v2/rate/USD/CAD?providers=ecb"
    assert result["note"] == "result rounded to 2 decimals"
    assert fake.calls[0]["url"] == result["request_url"]

    fractional = store.convert(services, 12.5, "USD", "CAD")
    assert fractional["result"] == 18.04
    assert fractional["amount"] == 12.5

    tiny = store.convert(services, 1, "USD", "CAD")
    assert tiny["result"] == 1.44

    identity = store.convert(services, 50, "USD", "USD")
    assert identity["rate"] == 1.0
    assert identity["result"] == 50.0

    blended = store.convert(_services(tmp_path, provider="blend"), 10, "EUR", "CAD")
    assert blended["request_url"] == "https://api.frankfurter.dev/v2/rate/EUR/CAD"
    assert blended["result"] == 15.2
    assert blended["provider"] == "blend"


def test_convert_validation_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    def no_network(*args, **kwargs):
        raise AssertionError("validation must run before fetching")

    monkeypatch.setattr(store, "fetch_json", no_network)
    for bad_amount in (0, -1, -0.01, True, "100", None, float("nan"), float("inf")):
        with pytest.raises(store.FxError) as info:
            store.convert(services, bad_amount, "USD", "CAD")
        assert info.value.reason == "invalid_amount", bad_amount

    for bad_code in ("US", "USDD", "", 123, None):
        with pytest.raises(store.FxError) as info:
            store.convert(services, 10, bad_code, "CAD")
        assert info.value.reason == "invalid_currency", bad_code
        with pytest.raises(store.FxError) as info:
            store.convert(services, 10, "USD", bad_code)
        assert info.value.reason == "invalid_currency", bad_code

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (
                    "/v2/rate/USD/AED",
                    store.FxError("Frankfurter request failed (HTTP 404): not found", reason="not_found", status=404),
                ),
                (
                    "/v2/rate/USD/ZZZ",
                    store.FxError(
                        "Frankfurter request failed (HTTP 422): invalid currency: ZZZ",
                        reason="not_found",
                        status=422,
                    ),
                ),
            ]
        ),
    )
    with pytest.raises(store.FxError) as info:
        store.convert(services, 10, "USD", "AED")
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    with pytest.raises(store.FxError) as info:
        store.convert(services, 10, "USD", "ZZZ")
    assert info.value.reason == "not_found"
    assert info.value.status == 422

    bad_payloads = [
        [],
        {},
        {"date": "2026-12-31", "base": "USD", "quote": "CAD"},
        {"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": 0},
        {"date": "", "base": "USD", "quote": "CAD", "rate": 1.44},
        {"date": "2026-12-31", "base": "EUR", "quote": "CAD", "rate": 1.44},
        {"date": "2026-12-31", "base": "USD", "quote": "EUR", "rate": 1.44},
    ]
    for payload in bad_payloads:
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/v2/rate/USD/CAD", payload)]))
        with pytest.raises(store.FxError) as info:
            store.convert(services, 10, "USD", "CAD")
        assert info.value.reason == "invalid_response", payload


# ── history ───────────────────────────────────────────────────────────────────


def test_history_filters_range_and_normalizes_points(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/v2/rates", _history_by_provider)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)

    result = store.history(services, "usd", "cad", "2026-12-21", "2026-12-24")
    assert result["ok"] is True
    assert result["service"] == "history"
    assert result["base"] == "USD"
    assert result["target"] == "CAD"
    assert result["start"] == "2026-12-21"
    assert result["end"] == "2026-12-24"
    assert result["count"] == 4
    assert result["points"] == [
        {"date": "2026-12-21", "rate": 1.4412},
        {"date": "2026-12-22", "rate": 1.4355},
        {"date": "2026-12-23", "rate": 1.4381},
        {"date": "2026-12-24", "rate": 1.4364},
    ]
    query = _query(fake.calls[0]["url"])
    assert query["base"] == ["USD"]
    assert query["quotes"] == ["CAD"]
    assert query["from"] == ["2026-12-21"]
    assert query["to"] == ["2026-12-24"]
    assert query["providers"] == ["ecb"]
    assert result["provider"] == "ecb"
    assert "ECB reference rates" in result["source"]
    assert "note" not in result

    # Blend mode drops providers and keeps weekend rows inside the range.
    blend = store.history(
        _services(tmp_path, provider="blend"), "USD", "CAD", "2026-12-24", "2026-12-28"
    )
    assert [p["date"] for p in blend["points"]] == ["2026-12-26", "2026-12-28"]
    assert "providers" not in _query(fake.calls[-1]["url"])

    # Unsorted API rows are sorted and duplicate dates keep the last value.
    unsorted_rows = [
        {"date": "2026-12-23", "base": "USD", "quote": "CAD", "rate": 1.44},
        {"date": "2026-12-21", "base": "USD", "quote": "CAD", "rate": 1.41},
        {"date": "2026-12-23", "base": "USD", "quote": "CAD", "rate": 1.45},
    ]
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/v2/rates", unsorted_rows)]))
    ordered = store.history(services, "USD", "CAD", "2026-12-21", "2026-12-23")
    assert ordered["points"] == [
        {"date": "2026-12-21", "rate": 1.41},
        {"date": "2026-12-23", "rate": 1.45},
    ]


def test_history_empty_and_anchor_only_ranges(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/v2/rates", [])]))
    empty = store.history(services, "USD", "CAD", "2027-01-01", "2027-01-05")
    assert empty["count"] == 0
    assert empty["points"] == []
    assert "working days" in empty["note"]

    # API can return an anchor record before start_date; it must be filtered out.
    anchor_only = [
        {"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": 1.4434},
    ]
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/v2/rates", anchor_only)]))
    filtered = store.history(services, "USD", "CAD", "2027-01-01", "2027-01-05")
    assert filtered["count"] == 0
    assert filtered["points"] == []
    assert "note" in filtered


def test_history_validation_and_bad_payloads(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    def no_network(*args, **kwargs):
        raise AssertionError("validation must run before fetching")

    monkeypatch.setattr(store, "fetch_json", no_network)

    with pytest.raises(store.FxError) as info:
        store.history(services, "USD", "USD", "2026-12-21", "2026-12-24")
    assert info.value.reason == "invalid_pair"

    for bad in ("US", "USDD", 123):
        with pytest.raises(store.FxError) as info:
            store.history(services, bad, "CAD", "2026-12-21", "2026-12-24")
        assert info.value.reason == "invalid_currency"
        with pytest.raises(store.FxError) as info:
            store.history(services, "USD", bad, "2026-12-21", "2026-12-24")
        assert info.value.reason == "invalid_currency"

    for bad_date in ("2027-1-2", "2027-02-30", "not-a-date", "20270102", "", 20270102):
        with pytest.raises(store.FxError) as info:
            store.history(services, "USD", "CAD", bad_date, "2027-01-05")
        assert info.value.reason == "invalid_date", bad_date
        with pytest.raises(store.FxError) as info:
            store.history(services, "USD", "CAD", "2027-01-01", bad_date)
        assert info.value.reason == "invalid_date", bad_date

    with pytest.raises(store.FxError) as info:
        store.history(services, "USD", "CAD", "2026-12-24", "2026-12-21")
    assert info.value.reason == "invalid_date_range"

    start = date(2026, 10, 1)
    plus_89 = start + timedelta(days=89)  # 90 calendar days inclusive
    plus_90 = start + timedelta(days=90)  # 91 calendar days inclusive
    with pytest.raises(store.FxError) as info:
        store.history(services, "USD", "CAD", start.isoformat(), plus_90.isoformat())
    assert info.value.reason == "invalid_date_range"

    # Exactly 90 days is accepted and reaches the fetch.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (
                    "/v2/rates",
                    [{"date": plus_89.isoformat(), "base": "USD", "quote": "CAD", "rate": 1.4}],
                )
            ]
        ),
    )
    accepted = store.history(services, "USD", "CAD", start.isoformat(), plus_89.isoformat())
    assert accepted["count"] == 1
    assert accepted["points"] == [{"date": plus_89.isoformat(), "rate": 1.4}]

    bad_payloads = [
        {"date": "2026-12-21", "base": "USD", "quote": "CAD", "rate": 1.44},
        [None],
        [{"date": "bad-date", "base": "USD", "quote": "CAD", "rate": 1.44}],
        [{"date": "2026-12-21", "base": "USD", "quote": "CAD", "rate": 0}],
        [{"date": "2026-12-21", "base": "USD", "quote": "CAD"}],
        [{"date": "2026-12-21", "base": "EUR", "quote": "CAD", "rate": 1.44}],
    ]
    for payload in bad_payloads:
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/v2/rates", payload)]))
        with pytest.raises(store.FxError) as info:
            store.history(services, "USD", "CAD", "2026-12-21", "2026-12-23")
        assert info.value.reason == "invalid_response", payload


# ── tools through TestHost ────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/v2/rates", _rates_by_provider),
            ("/v2/rate/USD/CAD", ECB_RATE_USD_CAD),
            (
                "/v2/rate/USD/AED",
                store.FxError("Frankfurter request failed (HTTP 404): not found", reason="not_found", status=404),
            ),
        ]
    )

    def router(url, timeout=20):
        if "from=" in url:
            return _history_by_provider(url)
        if "/v2/rate/" in url:
            return fake(url, timeout)
        return _rates_by_provider(url)

    monkeypatch.setattr(store, "fetch_json", router)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="fx-desk") as host:
        status = host.call_tool("fx_status", {})
        assert status["provider"] == "ecb"
        assert status["keyless"] is True

        rates = host.call_tool("fx_rates", {"symbols": "CAD,EUR"})
        assert rates["base"] == "USD"
        assert rates["rates"] == {"CAD": 1.4434, "EUR": 0.94473}

        converted = host.call_tool(
            "fx_convert", {"amount": 100, "from": "USD", "to": "CAD"}
        )
        assert converted["result"] == 144.34
        assert converted["from"] == "USD" and converted["to"] == "CAD"

        hist = host.call_tool(
            "fx_history",
            {"from": "USD", "to": "CAD", "start_date": "2026-12-21", "end_date": "2026-12-24"},
        )
        assert hist["count"] == 4
        assert hist["points"][0] == {"date": "2026-12-21", "rate": 1.4412}

        missing_rate = host.call_tool("fx_convert", {"amount": 10, "from": "USD", "to": "AED"})
        assert isinstance(missing_rate, ToolError)
        assert missing_rate.details["reason"] == "not_found"
        assert missing_rate.details["status"] == 404

        bad_amount = host.call_tool("fx_convert", {"amount": 0, "from": "USD", "to": "CAD"})
        assert isinstance(bad_amount, ToolError)
        assert bad_amount.details["reason"] == "invalid_amount"

        bad_range = host.call_tool(
            "fx_history",
            {"from": "USD", "to": "CAD", "start_date": "2026-01-01", "end_date": "2026-12-31"},
        )
        assert isinstance(bad_range, ToolError)
        assert bad_range.details["reason"] == "invalid_date_range"

        bad_pair = host.call_tool(
            "fx_history",
            {"from": "USD", "to": "USD", "start_date": "2026-12-21", "end_date": "2026-12-24"},
        )
        assert isinstance(bad_pair, ToolError)
        assert bad_pair.details["reason"] == "invalid_pair"

        bad_currency = host.call_tool("fx_rates", {"base": "US"})
        assert isinstance(bad_currency, ToolError)
        assert bad_currency.details["reason"] == "invalid_currency"

        with pytest.raises(ArgumentError):
            host.call_tool("fx_convert", {"amount": "100", "from": "USD", "to": "CAD"})
        with pytest.raises(ArgumentError):
            host.call_tool("fx_convert", {"amount": 100, "from": 123, "to": "CAD"})
        with pytest.raises(ArgumentError):
            host.call_tool("fx_convert", {"amount": 100, "from": "USD"})
        with pytest.raises(ArgumentError):
            host.call_tool("fx_rates", {"symbols": 5})
        with pytest.raises(ArgumentError):
            host.call_tool("fx_status", {"bogus": True})


def test_tool_handlers_return_toolerror_for_errors(tmp_path, monkeypatch):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)

    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda url, timeout=20: (_ for _ in ()).throw(
            store.FxError("rate limited", reason="rate_limited", status=429)
        ),
    )
    error = tools.handle_rates(services, tools.RatesParams(symbols="CAD"))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "rate_limited", "status": 429}

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_rates(services, tools.RatesParams(symbols="CAD")),
        tools.handle_convert(
            services, tools.ConvertParams(**{"amount": 10, "from": "USD", "to": "CAD"})
        ),
        tools.handle_history(
            services,
            tools.HistoryParams(
                **{
                    "from": "USD",
                    "to": "CAD",
                    "start_date": "2026-12-21",
                    "end_date": "2026-12-24",
                }
            ),
        ),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    invalid_provider = tools.handle_status(_services(tmp_path, provider="weird"))
    assert isinstance(invalid_provider, ToolError)
    assert invalid_provider.details["reason"] == "invalid_provider"

    monkeypatch.setattr(tools, "_status", boom)
    status_error = tools.handle_status(services)
    assert isinstance(status_error, ToolError)
    assert status_error.details["reason"] == "internal_error"
