"""Pure analysis tests: Sahm-style rule, trends, YoY and dashboard assembly."""

from __future__ import annotations

import json

import pytest
from conftest import fixture_json, fixture_text, submodule


def _obs(pairs):
    return [{"date": date, "value": value} for date, value in pairs]


def _monthly(values, start_year=2024, start_month=1):
    pairs = []
    year, month = start_year, start_month
    for value in values:
        pairs.append((f"{year:04d}-{month:02d}-01", value))
        month += 1
        if month > 12:
            month = 1
            year += 1
    return _obs(pairs)


def _parsed(plugin_module, name):
    fred = submodule("fred")
    return fred.parse_observations(fixture_json(name))["observations"]


# ── Sahm-style rule ─────────────────────────────────────────────────────────


def test_sahm_rule_triggers_at_threshold(plugin_module):
    analysis = submodule("analysis")
    values = [4.0] * 20 + [4.5] * 4
    result = analysis.sahm_rule(_monthly(values), 0.5)
    assert result["status"] == "ok"
    assert result["value"] == pytest.approx(0.5)
    assert result["threshold"] == pytest.approx(0.5)
    assert result["triggered"] is True
    assert result["months_used"] == 24
    assert result["current_3m_avg"] == pytest.approx(4.5)
    assert result["prior_min_3m_avg"] == pytest.approx(4.0)


def test_sahm_rule_below_threshold_does_not_trigger(plugin_module):
    analysis = submodule("analysis")
    values = [4.0] * 20 + [4.4] * 4
    result = analysis.sahm_rule(_monthly(values), 0.5)
    assert result["status"] == "ok"
    assert result["value"] == pytest.approx(0.4)
    assert result["triggered"] is False


def test_sahm_rule_needs_fifteen_months(plugin_module):
    analysis = submodule("analysis")
    short = analysis.sahm_rule(_monthly([4.0] * 14), 0.5)
    assert short["status"] == "insufficient_history"
    assert short["months_available"] == 14
    assert short["months_needed"] == 15
    exact = analysis.sahm_rule(_monthly([4.0] * 15), 0.5)
    assert exact["status"] == "ok"
    assert exact["triggered"] is False


def test_sahm_rule_honours_custom_threshold_and_skips_missing(plugin_module):
    analysis = submodule("analysis")
    values = [4.0] * 20 + [4.3] * 4
    observations = _monthly(values)
    observations.insert(3, {"date": "2024-04-01", "value": None})
    result = analysis.sahm_rule(observations, 0.25)
    assert result["status"] == "ok"
    assert result["threshold"] == pytest.approx(0.25)
    assert result["triggered"] is True
    assert result["months_available"] == 24  # the null is dropped before counting


# ── unemployment / claims / YoY / payrolls ──────────────────────────────────


def test_unemployment_summary_from_fixture(plugin_module):
    analysis = submodule("analysis")
    observations = _parsed(plugin_module, "fred_observations_unrate.json")
    summary = analysis.unemployment_summary(observations, threshold=0.5)
    assert summary["status"] == "ok"
    assert summary["series_id"] == "UNRATE"
    assert summary["as_of"] == "2026-11-01"
    assert summary["latest"] == pytest.approx(4.0)
    assert summary["change_1m"] == pytest.approx(-0.1)
    assert summary["change_3m"] == pytest.approx(-0.1)
    assert summary["change_12m"] == pytest.approx(-0.5)
    assert summary["trend"] == "falling"
    assert summary["history_months"] == 23
    sahm = summary["sahm"]
    assert sahm["status"] == "ok"
    assert sahm["value"] == pytest.approx(-0.03)
    assert sahm["triggered"] is False
    assert sahm["current_3m_avg"] == pytest.approx(4.1, abs=1e-3)
    assert sahm["prior_min_3m_avg"] == pytest.approx(4.133, abs=1e-3)


def test_unemployment_trend_thresholds(plugin_module):
    analysis = submodule("analysis")
    rising = analysis.unemployment_summary(_monthly([4.0] * 12 + [4.3]))
    assert rising["trend"] == "rising"
    flat = analysis.unemployment_summary(_monthly([4.0] * 12 + [4.05]))
    assert flat["trend"] == "stable"
    empty = analysis.unemployment_summary([])
    assert empty["status"] == "unavailable"


def test_claims_summary_from_fixture(plugin_module):
    analysis = submodule("analysis")
    observations = _parsed(plugin_module, "fred_observations_icsa.json")
    summary = analysis.claims_summary(observations)
    assert summary["status"] == "ok"
    assert summary["series_id"] == "ICSA"
    assert summary["as_of"] == "2026-12-26"
    assert summary["latest"] == pytest.approx(188000.0)
    assert summary["average_4w"] == pytest.approx(186250.0)
    assert summary["previous_4w_average"] == pytest.approx(194000.0)
    assert summary["change_4w"] == pytest.approx(-7750.0)
    assert summary["pct_change_4w"] == pytest.approx(-3.99)
    assert summary["trend"] == "stable"
    assert summary["weeks_used"] == 24


def test_claims_trend_rising_and_falling(plugin_module):
    analysis = submodule("analysis")
    rising = analysis.claims_summary(_monthly([200000] * 4 + [220000] * 4, 2026))
    assert rising["trend"] == "rising"
    assert rising["pct_change_4w"] == pytest.approx(10.0)
    falling = analysis.claims_summary(_monthly([220000] * 4 + [200000] * 4, 2026))
    assert falling["trend"] == "falling"
    short = analysis.claims_summary(_monthly([200000], 2026))
    assert short["status"] == "insufficient_history"


def test_yoy_summary_from_fixtures(plugin_module):
    analysis = submodule("analysis")
    cpi = analysis.yoy_summary(_parsed(plugin_module, "fred_observations_cpiaucsl.json"))
    assert cpi["status"] == "ok"
    assert cpi["as_of"] == "2026-11-01"
    assert cpi["latest"] == pytest.approx(337.196)
    assert cpi["previous_year"] == {"date": "2025-11-01", "value": pytest.approx(325.063)}
    assert cpi["yoy_pct"] == pytest.approx(3.73)
    assert cpi["mom_pct"] == pytest.approx(-0.08)
    pce = analysis.yoy_summary(_parsed(plugin_module, "fred_observations_pcepilfe.json"))
    assert pce["status"] == "ok"
    assert pce["yoy_pct"] == pytest.approx(3.41)
    assert pce["mom_pct"] == pytest.approx(0.25)


def test_yoy_summary_insufficient_history(plugin_module):
    analysis = submodule("analysis")
    short = analysis.yoy_summary(_monthly([100.0] * 12))
    assert short["status"] == "insufficient_history"
    assert short["months_needed"] == 13
    # 13 points present but the same calendar month one year earlier is absent.
    gappy = analysis.yoy_summary(
        _obs(
            [("2024-11-01", 98.0), ("2024-12-01", 99.0)]
            + [(f"2025-{m:02d}-01", 100.0 + m) for m in range(2, 13)]
            + [("2026-01-01", 120.0)]
        )
    )
    assert gappy["status"] == "insufficient_history"
    assert "2025-01" in gappy["reason"]


def test_yoy_summary_percent_change(plugin_module):
    analysis = submodule("analysis")
    pairs = []
    for month in range(1, 13):
        pairs.append((f"2025-{month:02d}-01", 99.0 + month))  # 100 .. 111
    pairs.append(("2026-01-01", 112.0))
    result = analysis.yoy_summary(_obs(pairs))
    assert result["status"] == "ok"
    assert result["yoy_pct"] == pytest.approx(12.0)
    assert result["mom_pct"] == pytest.approx(0.9)


def test_payrolls_and_policy_rate_from_fixtures(plugin_module):
    analysis = submodule("analysis")
    payrolls = analysis.payrolls_summary(_parsed(plugin_module, "fred_observations_payems.json"))
    assert payrolls["status"] == "ok"
    assert payrolls["as_of"] == "2026-11-01"
    assert payrolls["level_thousands"] == pytest.approx(159209.0)
    assert payrolls["change_thousands"] == pytest.approx(-6.0)
    policy = analysis.policy_rate_summary(_parsed(plugin_module, "fred_observations_dff.json"))
    assert policy["status"] == "ok"
    assert policy["as_of"] == "2026-12-30"
    assert policy["value"] == pytest.approx(4.14)
    assert analysis.payrolls_summary([])["status"] == "insufficient_history"


# ── dashboard assembly ──────────────────────────────────────────────────────


def _curve(plugin_module):
    treasury = submodule("treasury")
    rows = treasury.parse_treasury_xml(fixture_text("treasury_curve_202612.xml"))
    return treasury.build_curve(rows[-1], fetched_at="2026-12-31T21:00:00Z")


def _series_map(plugin_module):
    fred = submodule("fred")
    mapping = {}
    for series_id in ("UNRATE", "ICSA", "CPIAUCSL", "PCEPILFE", "PAYEMS", "DFF"):
        fixture = f"fred_observations_{series_id.lower()}.json"
        parsed = fred.parse_observations(fixture_json(fixture))["observations"]
        mapping[series_id] = {
            "status": "ok",
            "observations": parsed,
            "name": fred.SERIES_CATALOG[series_id]["name"],
            "units": fred.SERIES_CATALOG[series_id]["units"],
        }
    return mapping


def test_build_dashboard_full_snapshot(plugin_module):
    analysis = submodule("analysis")
    dashboard = analysis.build_dashboard(
        curve=_curve(plugin_module),
        series_map=_series_map(plugin_module),
        now_iso="2026-12-31T21:00:00Z",
        threshold=0.5,
        key_configured=True,
    )
    assert dashboard["generated_at"] == "2026-12-31T21:00:00Z"
    assert dashboard["fred_key_configured"] is True
    assert dashboard["yield_curve"]["status"] == "ok"
    assert dashboard["yield_curve"]["spreads"]["10y_2y"]["value"] == pytest.approx(0.23)

    unemployment = dashboard["labour"]["unemployment"]
    assert unemployment["status"] == "ok"
    assert unemployment["latest"] == pytest.approx(4.0)
    assert unemployment["sahm"]["status"] == "ok"
    assert unemployment["sahm"]["triggered"] is False
    assert unemployment["name"] == "Unemployment Rate"
    assert unemployment["source"] == "fred"

    claims = dashboard["labour"]["claims"]
    assert claims["status"] == "ok"
    assert claims["trend"] == "stable"
    assert claims["pct_change_4w"] == pytest.approx(-3.99)

    payrolls = dashboard["labour"]["payrolls"]
    assert payrolls["status"] == "ok"
    assert payrolls["change_thousands"] == pytest.approx(-6.0)

    assert dashboard["inflation"]["cpi"]["status"] == "ok"
    assert dashboard["inflation"]["cpi"]["yoy_pct"] == pytest.approx(3.73)
    assert dashboard["inflation"]["core_pce"]["status"] == "ok"
    assert dashboard["inflation"]["core_pce"]["yoy_pct"] == pytest.approx(3.41)
    assert dashboard["policy_rate"]["status"] == "ok"
    assert dashboard["policy_rate"]["value"] == pytest.approx(4.14)

    watch = dashboard["recession_watch"]
    assert [signal["name"] for signal in watch["signals"]] == [
        "yield_curve_inversion",
        "sahm_rule",
    ]
    assert watch["evaluated"] == 2
    assert watch["flagged"] == 0
    assert all(signal["triggered"] is False for signal in watch["signals"])
    assert "not investment advice" in dashboard["disclosure"].lower()
    json.dumps(dashboard)  # must be JSON-serialisable


def test_build_dashboard_flags_inversion(plugin_module):
    analysis = submodule("analysis")
    treasury = submodule("treasury")
    inverted_xml = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices"
      xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata">
  <entry><content><m:properties>
    <d:NEW_DATE m:type="Edm.DateTime">2026-12-31T00:00:00</d:NEW_DATE>
    <d:BC_3MONTH m:type="Edm.Double">4.60</d:BC_3MONTH>
    <d:BC_2YEAR m:type="Edm.Double">4.50</d:BC_2YEAR>
    <d:BC_10YEAR m:type="Edm.Double">4.00</d:BC_10YEAR>
  </m:properties></content></entry></feed>"""
    curve = treasury.build_curve(treasury.parse_treasury_xml(inverted_xml)[0])
    dashboard = analysis.build_dashboard(
        curve=curve,
        series_map=_series_map(plugin_module),
        now_iso="2026-12-31T21:00:00Z",
        key_configured=True,
    )
    watch = dashboard["recession_watch"]
    inversion = watch["signals"][0]
    assert inversion["name"] == "yield_curve_inversion"
    assert inversion["triggered"] is True
    assert "-0.50" in inversion["detail"]
    assert watch["flagged"] == 1
    assert watch["evaluated"] == 2


def test_build_dashboard_without_fred_key_degrades_honestly(plugin_module):
    analysis = submodule("analysis")
    message = (
        "FRED API key is not configured. Set EVA_FINANCE_FRED_API_KEY in the profile .env ..."
    )
    series_map = {
        series_id: {"status": "unavailable", "reason": "missing_api_key", "error": message}
        for series_id in ("UNRATE", "ICSA", "CPIAUCSL", "PCEPILFE", "PAYEMS", "DFF")
    }
    dashboard = analysis.build_dashboard(
        curve=_curve(plugin_module),
        series_map=series_map,
        now_iso="2026-12-31T21:00:00Z",
        key_configured=False,
    )
    assert dashboard["fred_key_configured"] is False
    assert dashboard["yield_curve"]["status"] == "ok"
    unemployment = dashboard["labour"]["unemployment"]
    assert unemployment["status"] == "unavailable"
    assert unemployment["reason"] == "missing_api_key"
    assert dashboard["labour"]["claims"]["status"] == "unavailable"
    assert dashboard["inflation"]["cpi"]["status"] == "unavailable"
    assert dashboard["policy_rate"]["status"] == "unavailable"
    watch = dashboard["recession_watch"]
    assert watch["signals"][0]["triggered"] is False
    assert watch["signals"][1]["status"] == "unavailable"
    assert watch["signals"][1]["triggered"] is None
    assert watch["evaluated"] == 1
    assert any("EVA_FINANCE_FRED_API_KEY" in note for note in dashboard["notes"])


def test_build_dashboard_reports_insufficient_history(plugin_module):
    analysis = submodule("analysis")
    series_map = {
        "UNRATE": {"status": "ok", "observations": _monthly([4.0] * 10), "name": "Unemployment Rate"},
    }
    dashboard = analysis.build_dashboard(
        curve=_curve(plugin_module),
        series_map=series_map,
        now_iso="2026-12-31T21:00:00Z",
        key_configured=True,
    )
    unemployment = dashboard["labour"]["unemployment"]
    assert unemployment["status"] == "ok"
    assert unemployment["sahm"]["status"] == "insufficient_history"
    assert unemployment["sahm"]["months_available"] == 10
    sahm_signal = dashboard["recession_watch"]["signals"][1]
    assert sahm_signal["name"] == "sahm_rule"
    assert sahm_signal["status"] == "insufficient_history"
    assert sahm_signal["triggered"] is None
    # CPI/claims/payrolls were not fetched -> unavailable sections, not errors.
    assert dashboard["inflation"]["cpi"]["status"] == "unavailable"
    assert dashboard["inflation"]["cpi"]["reason"] == "not_fetched"


def test_build_dashboard_with_unavailable_curve(plugin_module):
    analysis = submodule("analysis")
    dashboard = analysis.build_dashboard(
        curve={"status": "unavailable", "error": "US Treasury: HTTP 503"},
        series_map=_series_map(plugin_module),
        now_iso="2026-12-31T21:00:00Z",
        key_configured=True,
    )
    assert dashboard["yield_curve"]["status"] == "unavailable"
    inversion = dashboard["recession_watch"]["signals"][0]
    assert inversion["name"] == "yield_curve_inversion"
    assert inversion["status"] == "unavailable"
    assert inversion["triggered"] is None
    assert dashboard["recession_watch"]["evaluated"] == 1
    assert dashboard["recession_watch"]["signals"][1]["triggered"] is False
