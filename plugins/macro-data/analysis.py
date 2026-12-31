"""Pure numeric summaries for the macro dashboard (no I/O, no SDK imports).

Everything here works on FRED-shaped observations ``[{"date": "YYYY-MM-DD", "value": 4.0}]``
or ``None`` (missing). Missing values are dropped before computing; monthly helpers count
the remaining points and say ``insufficient_history`` instead of guessing.

Definitions used (documented in the README):

- Sahm-style rule: current 3-month average of the unemployment rate minus the minimum of
  the previous 12 three-month averages. The published Sahm rule triggers at +0.50
  percentage points; it needs at least 15 monthly observations.
- Unemployment trend: change over 3 months; ``rising`` at >= +0.1 pp, ``falling`` at
  <= -0.1 pp, otherwise ``stable``.
- Claims trend: latest 4-week average versus the previous 4-week average; ``rising`` at
  >= +5%, ``falling`` at <= -5%, otherwise ``stable``.
- YoY inflation: latest index versus the same calendar month one year earlier.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

UNEMPLOYMENT_TREND_PP = 0.1
CLAIMS_TREND_PCT = 5.0
SAHM_MONTHS_NEEDED = 15
YOY_MONTHS_NEEDED = 13


def numeric_points(observations: Iterable[Any] | None) -> list[tuple[str, float]]:
    """Ascending ``(date, value)`` pairs with missing/non-numeric values dropped."""
    points: list[tuple[str, float]] = []
    for item in observations or []:
        if not isinstance(item, dict):
            continue
        day = item.get("date")
        value = item.get("value")
        if not isinstance(day, str) or isinstance(value, bool):
            continue
        if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            continue
        points.append((day[:10], float(value)))
    points.sort(key=lambda pair: pair[0])
    return points


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def sahm_rule(observations: Iterable[Any] | None, threshold: float = 0.5) -> dict[str, Any]:
    """Sahm-rule-style check on monthly unemployment observations."""
    points = numeric_points(observations)
    threshold = round(float(threshold), 2)
    base = {
        "threshold": threshold,
        "months_available": len(points),
        "months_needed": SAHM_MONTHS_NEEDED,
    }
    if len(points) < SAHM_MONTHS_NEEDED:
        return {
            "status": "insufficient_history",
            "reason": (
                f"needs at least {SAHM_MONTHS_NEEDED} monthly observations to compare the current "
                "3-month average with the prior 12 three-month averages"
            ),
            **base,
        }
    values = [value for _, value in points]

    def avg3(index: int) -> float:
        return _mean(values[index - 2 : index + 1])

    last = len(values) - 1
    current = avg3(last)
    prior_indices = list(range(last - 12, last))  # 12 three-month averages ending t-1 .. t-12
    prior_values = [avg3(index) for index in prior_indices]
    prior_min = min(prior_values)
    prior_min_index = prior_indices[prior_values.index(prior_min)]
    gap = round(current - prior_min, 2)
    return {
        "status": "ok",
        "value": gap,
        "threshold": threshold,
        "triggered": gap >= threshold,
        "as_of": points[last][0],
        "current_3m_avg": round(current, 3),
        "prior_min_3m_avg": round(prior_min, 3),
        "prior_min_as_of": points[prior_min_index][0],
        "months_available": len(points),
        "months_used": len(points),
    }


def unemployment_summary(
    observations: Iterable[Any] | None, *, threshold: float = 0.5
) -> dict[str, Any]:
    points = numeric_points(observations)
    if not points:
        return {"status": "unavailable", "reason": "no observations"}
    latest_date, latest = points[-1]

    def back(steps: int) -> float | None:
        return points[-1 - steps][1] if len(points) > steps else None

    one_month = back(1)
    three_months = back(3)
    twelve_months = back(12)
    change_1m = round(latest - one_month, 2) if one_month is not None else None
    change_3m = round(latest - three_months, 2) if three_months is not None else None
    change_12m = round(latest - twelve_months, 2) if twelve_months is not None else None
    if change_3m is None:
        trend = "insufficient_history"
    elif change_3m >= UNEMPLOYMENT_TREND_PP:
        trend = "rising"
    elif change_3m <= -UNEMPLOYMENT_TREND_PP:
        trend = "falling"
    else:
        trend = "stable"
    return {
        "status": "ok",
        "series_id": "UNRATE",
        "as_of": latest_date,
        "latest": round(latest, 2),
        "change_1m": change_1m,
        "change_3m": change_3m,
        "change_12m": change_12m,
        "trend": trend,
        "history_months": len(points),
        "sahm": sahm_rule(observations, threshold),
    }


def claims_summary(observations: Iterable[Any] | None) -> dict[str, Any]:
    points = numeric_points(observations)
    if len(points) < 2:
        return {
            "status": "insufficient_history",
            "series_id": "ICSA",
            "reason": "needs at least 2 weekly observations",
            "weeks_available": len(points),
        }
    latest_date, latest = points[-1]
    values = [value for _, value in points]
    last4 = _mean(values[-4:])
    previous4 = _mean(values[-8:-4]) if len(values) >= 8 else None
    change_4w = round(last4 - previous4, 1) if previous4 is not None else None
    pct_change_4w = (
        round((last4 / previous4 - 1.0) * 100.0, 2)
        if previous4 not in (None, 0)
        else None
    )
    if pct_change_4w is None:
        trend = "insufficient_history"
    elif pct_change_4w >= CLAIMS_TREND_PCT:
        trend = "rising"
    elif pct_change_4w <= -CLAIMS_TREND_PCT:
        trend = "falling"
    else:
        trend = "stable"
    return {
        "status": "ok",
        "series_id": "ICSA",
        "as_of": latest_date,
        "latest": round(latest, 1),
        "average_4w": round(last4, 1),
        "previous_4w_average": round(previous4, 1) if previous4 is not None else None,
        "change_4w": change_4w,
        "pct_change_4w": pct_change_4w,
        "trend": trend,
        "weeks_used": len(points),
    }


def yoy_summary(observations: Iterable[Any] | None) -> dict[str, Any]:
    """Year-over-year (same calendar month) and month-over-month percent changes."""
    points = numeric_points(observations)
    if len(points) < YOY_MONTHS_NEEDED:
        return {
            "status": "insufficient_history",
            "reason": f"needs at least {YOY_MONTHS_NEEDED} monthly observations for a YoY change",
            "months_available": len(points),
            "months_needed": YOY_MONTHS_NEEDED,
        }
    latest_date, latest = points[-1]
    year, month = latest_date[0:4], latest_date[5:7]
    try:
        target_prefix = f"{int(year) - 1:04d}-{month}"
    except ValueError:
        return {"status": "insufficient_history", "reason": "unreadable observation date"}
    prior_date, prior_value = next(
        ((day, value) for day, value in reversed(points[:-1]) if day.startswith(target_prefix)),
        (None, None),
    )
    if prior_value is None or prior_value == 0:
        return {
            "status": "insufficient_history",
            "as_of": latest_date,
            "reason": f"no observation found for {target_prefix} (same month one year earlier)",
            "months_available": len(points),
        }
    mom_date, mom_value = points[-2]
    yoy = round((latest / prior_value - 1.0) * 100.0, 2)
    mom = round((latest / mom_value - 1.0) * 100.0, 2) if mom_value else None
    return {
        "status": "ok",
        "as_of": latest_date,
        "latest": latest,
        "previous_year": {"date": prior_date, "value": prior_value},
        "yoy_pct": yoy,
        "previous_month": {"date": mom_date, "value": mom_value},
        "mom_pct": mom,
        "months_used": len(points),
    }


def payrolls_summary(observations: Iterable[Any] | None) -> dict[str, Any]:
    points = numeric_points(observations)
    if len(points) < 2:
        return {
            "status": "insufficient_history",
            "series_id": "PAYEMS",
            "reason": "needs at least 2 monthly observations",
            "months_available": len(points),
        }
    latest_date, latest = points[-1]
    previous_date, previous = points[-2]
    return {
        "status": "ok",
        "series_id": "PAYEMS",
        "as_of": latest_date,
        "level_thousands": latest,
        "previous": {"date": previous_date, "value": previous},
        "change_thousands": round(latest - previous, 1),
        "months_used": len(points),
    }


def policy_rate_summary(observations: Iterable[Any] | None) -> dict[str, Any]:
    points = numeric_points(observations)
    if not points:
        return {"status": "unavailable", "series_id": "DFF", "reason": "no observations"}
    latest_date, latest = points[-1]
    return {
        "status": "ok",
        "series_id": "DFF",
        "as_of": latest_date,
        "value": round(latest, 2),
        "units": "percent",
    }


def _section(
    series_map: dict[str, dict[str, Any]],
    series_id: str,
    builder,
) -> dict[str, Any]:
    entry = series_map.get(series_id)
    if not isinstance(entry, dict) or entry.get("status") != "ok":
        return {
            "status": "unavailable",
            "series_id": series_id,
            "reason": (entry or {}).get("reason") or "not_fetched",
            "error": (entry or {}).get("error"),
        }
    try:
        summary = builder(entry.get("observations") or [])
    except Exception as exc:  # noqa: BLE001 - pure computation boundary
        return {
            "status": "error",
            "series_id": series_id,
            "reason": "computation_failed",
            "error": f"{type(exc).__name__}",
        }
    if not isinstance(summary, dict):
        return {"status": "error", "series_id": series_id, "reason": "computation_failed"}
    summary.setdefault("series_id", series_id)
    if entry.get("name"):
        summary["name"] = entry.get("name")
    if entry.get("units"):
        summary["units"] = entry.get("units")
    if summary.get("status") in {"ok", "insufficient_history"}:
        summary["source"] = "fred"
    return summary


def build_dashboard(
    *,
    curve: dict[str, Any],
    series_map: dict[str, dict[str, Any]],
    now_iso: str,
    threshold: float = 0.5,
    key_configured: bool = False,
) -> dict[str, Any]:
    """Assemble the recession-watch snapshot from a curve result and raw series payloads."""
    yield_curve = dict(curve) if isinstance(curve, dict) else {
        "status": "unavailable",
        "error": "yield curve unavailable",
    }
    if yield_curve.get("status") == "ok":
        yield_curve["source"] = yield_curve.get("source") or "us_treasury"

    unemployment = _section(
        series_map, "UNRATE", lambda obs: unemployment_summary(obs, threshold=threshold)
    )
    claims = _section(series_map, "ICSA", claims_summary)
    payrolls = _section(series_map, "PAYEMS", payrolls_summary)
    cpi = _section(series_map, "CPIAUCSL", yoy_summary)
    core_pce = _section(series_map, "PCEPILFE", yoy_summary)
    policy_rate = _section(series_map, "DFF", policy_rate_summary)

    # ── recession-watch signals (descriptive, not a forecast) ────────────────
    signals: list[dict[str, Any]] = []
    if yield_curve.get("status") == "ok":
        spreads = yield_curve.get("spreads") or {}
        s_10_2 = (spreads.get("10y_2y") or {}).get("value")
        s_10_3 = (spreads.get("10y_3m") or {}).get("value")
        inverted = bool(yield_curve.get("inversion_flag"))
        parts = []
        if s_10_2 is not None:
            parts.append(f"10y-2y {s_10_2:+.2f} pp")
        if s_10_3 is not None:
            parts.append(f"10y-3m {s_10_3:+.2f} pp")
        signals.append(
            {
                "name": "yield_curve_inversion",
                "status": "ok",
                "triggered": inverted,
                "as_of": yield_curve.get("as_of"),
                "detail": "; ".join(parts) if parts else "spreads unavailable",
            }
        )
    else:
        signals.append(
            {
                "name": "yield_curve_inversion",
                "status": "unavailable",
                "triggered": None,
                "detail": yield_curve.get("error") or "yield curve unavailable",
            }
        )

    sahm = unemployment.get("sahm") if unemployment.get("status") == "ok" else None
    if isinstance(sahm, dict) and sahm.get("status") == "ok":
        signals.append(
            {
                "name": "sahm_rule",
                "status": "ok",
                "triggered": bool(sahm.get("triggered")),
                "as_of": sahm.get("as_of"),
                "detail": (
                    f"Sahm-style gap {sahm.get('value'):+.2f} pp vs threshold "
                    f"{sahm.get('threshold'):.2f} pp"
                ),
            }
        )
    elif isinstance(sahm, dict):
        signals.append(
            {
                "name": "sahm_rule",
                "status": "insufficient_history",
                "triggered": None,
                "detail": sahm.get("reason") or "insufficient unemployment history",
            }
        )
    else:
        signals.append(
            {
                "name": "sahm_rule",
                "status": "unavailable",
                "triggered": None,
                "detail": unemployment.get("error") or "unemployment series unavailable",
            }
        )

    evaluated = sum(1 for signal in signals if signal.get("triggered") is not None)
    flagged = sum(1 for signal in signals if signal.get("triggered") is True)

    notes = [
        "Descriptive checks on published data, not a forecast or a recession call. "
        "Yield-curve inversion and the Sahm-style gap are historical indicators, not guarantees.",
        "Treasury par yields are published once per business day (end-of-day); FRED series "
        "carry their own publication lag and revision schedule.",
    ]
    if not key_configured:
        notes.append(
            "FRED series were skipped because EVA_FINANCE_FRED_API_KEY is not configured; "
            "yield-curve signals still work without a key."
        )

    return {
        "generated_at": now_iso,
        "fred_key_configured": bool(key_configured),
        "yield_curve": yield_curve,
        "recession_watch": {
            "signals": signals,
            "flagged": flagged,
            "evaluated": evaluated,
            "notes": [
                "Signals are descriptive checks on published data, not a forecast.",
            ],
        },
        "labour": {
            "unemployment": unemployment,
            "claims": claims,
            "payrolls": payrolls,
        },
        "inflation": {
            "cpi": cpi,
            "core_pce": core_pce,
        },
        "policy_rate": policy_rate,
        "notes": notes,
        "disclosure": "Descriptive macro data only; not investment advice.",
    }
