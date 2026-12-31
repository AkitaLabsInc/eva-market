"""CLI handlers for ``eva macro yield-curve | dashboard | series``."""

from __future__ import annotations

from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .macro_service import MacroError, MacroService

ROOT_HELP = (
    "Usage: eva macro yield-curve [--date YYYY-MM-DD] | dashboard | series SERIES [options]\n"
    "  yield-curve  US Treasury par yield curve, spreads and inversion flags (no key needed)\n"
    "  dashboard    Recession-watch snapshot: yields, unemployment/Sahm, claims, CPI/PCE\n"
    "  series       FRED observations by series ID or friendly name (needs EVA_FINANCE_FRED_API_KEY)"
)

_DISPLAY_ROWS = 40


def _redacted(ctx: CliContext, text: str) -> str:
    redaction = getattr(ctx.services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(str(text))
        except Exception:
            return str(text)
    return str(text)


def _fail(ctx: CliContext, exc: BaseException, label: str) -> CliResult:
    if isinstance(exc, (ValueError, MacroError)):
        return CliResult(_redacted(ctx, str(exc)), 1)
    return CliResult(f"{label} ({type(exc).__name__}).", 1)


def _fmt_yield(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_signed(value: Any, places: int = 2, suffix: str = "") -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):+.{places}f}{suffix}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_number(value: Any, places: int = 2) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number) and abs(number) < 1e15:
        return f"{int(number):,}"
    return f"{number:,.{places}f}".rstrip("0").rstrip(".")


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _section_error(section: Mapping[str, Any]) -> str:
    return str(section.get("error") or section.get("reason") or "no data")


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def yield_curve(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    raw_date = args.get("date")
    try:
        curve = MacroService(ctx.services).yield_curve(
            str(raw_date) if raw_date not in (None, "") else None
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "US Treasury yield-curve request failed")

    maturities = curve.get("maturities") or {}
    from .treasury import MATURITY_KEYS

    rows = [[key, _fmt_yield(maturities.get(key))] for key in MATURITY_KEYS]
    lines = [
        f"US Treasury par yield curve — as of {curve.get('as_of')}",
        f"Source: {curve.get('source_name')} (end-of-day, percent)",
    ]
    if curve.get("requested_date") and curve.get("exact_match") is False:
        lines.append(
            f"Requested {curve.get('requested_date')}: no curve was published that day "
            f"(weekend or holiday); showing {curve.get('as_of')}."
        )
    lines.append("")
    lines.append(_table(["MATURITY", "YIELD (%)"], rows))
    lines.append("")
    lines.append("Spreads (percentage points, long minus short)")
    for label, display in (("10y_2y", "10y-2y"), ("10y_3m", "10y-3m")):
        entry = (curve.get("spreads") or {}).get(label) or {}
        value = entry.get("value")
        if value is None:
            state = "unavailable"
        else:
            state = "inverted" if entry.get("inverted") else "not inverted"
        lines.append(f"  {display}: {_fmt_signed(value)} pp ({state})")
    lines.append("")
    lines.append(
        f"Fetched {curve.get('fetched_at')}. Par yields are published once per business day; "
        "not investment advice."
    )
    return CliResult("\n".join(lines), 0)


def dashboard(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = MacroService(ctx.services).dashboard()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Macro dashboard request failed")

    lines = [f"Recession watch — generated {data.get('generated_at')}"]

    curve = data.get("yield_curve") or {}
    lines.append("")
    if curve.get("status") == "ok":
        mats = curve.get("maturities") or {}
        spreads = curve.get("spreads") or {}
        lines.append(f"Yield curve (US Treasury, as of {curve.get('as_of')})")
        lines.append(
            f"  10y {_fmt_yield(mats.get('10y'))}% · 2y {_fmt_yield(mats.get('2y'))}% · "
            f"3m {_fmt_yield(mats.get('3m'))}%"
        )
        for label, display in (("10y_2y", "10y-2y"), ("10y_3m", "10y-3m")):
            entry = spreads.get(label) or {}
            value = entry.get("value")
            state = (
                "inverted"
                if entry.get("inverted")
                else ("not inverted" if value is not None else "unavailable")
            )
            lines.append(f"  {display}: {_fmt_signed(value)} pp ({state})")
    else:
        lines.append(f"Yield curve: unavailable — {_section_error(curve)}")

    labour = data.get("labour") or {}
    lines.append("")
    lines.append("Labour")
    unemployment = labour.get("unemployment") or {}
    if unemployment.get("status") == "ok":
        lines.append(
            f"  Unemployment (UNRATE): {_fmt_number(unemployment.get('latest'))}% "
            f"({unemployment.get('as_of')}); 3m change "
            f"{_fmt_signed(unemployment.get('change_3m'))} pp → {unemployment.get('trend')}"
        )
        sahm = unemployment.get("sahm") or {}
        if sahm.get("status") == "ok":
            state = "triggered" if sahm.get("triggered") else "not triggered"
            lines.append(
                f"    Sahm-style check: {_fmt_signed(sahm.get('value'))} pp vs threshold "
                f"{sahm.get('threshold'):.2f} pp — {state} (as of {sahm.get('as_of')})"
            )
        else:
            lines.append(
                f"    Sahm-style check: {sahm.get('status')} — {sahm.get('reason') or 'insufficient history'}"
            )
    else:
        lines.append(f"  Unemployment: unavailable — {_section_error(unemployment)}")

    claims = labour.get("claims") or {}
    if claims.get("status") == "ok":
        pct = claims.get("pct_change_4w")
        pct_text = _fmt_signed(pct, 2, "%") if pct is not None else "—"
        lines.append(
            f"  Initial claims (ICSA): {_fmt_number(claims.get('latest'))} "
            f"({claims.get('as_of')}); 4w avg {_fmt_number(claims.get('average_4w'))} "
            f"({pct_text} vs prior 4w) → {claims.get('trend')}"
        )
    else:
        lines.append(f"  Initial claims: unavailable — {_section_error(claims)}")

    payrolls = labour.get("payrolls") or {}
    if payrolls.get("status") == "ok":
        change = payrolls.get("change_thousands")
        change_text = f"{float(change):+,.0f}k" if change is not None else "—"
        lines.append(
            f"  Payrolls (PAYEMS): {change_text} in {payrolls.get('as_of')} "
            f"(level {_fmt_number(payrolls.get('level_thousands'))}k)"
        )
    else:
        lines.append(f"  Payrolls: unavailable — {_section_error(payrolls)}")

    inflation = data.get("inflation") or {}
    lines.append("")
    lines.append("Inflation")
    for key, display in (("cpi", "CPI (CPIAUCSL)"), ("core_pce", "Core PCE (PCEPILFE)")):
        section = inflation.get(key) or {}
        if section.get("status") == "ok":
            lines.append(
                f"  {display}: {_fmt_signed(section.get('yoy_pct'), 2, '%')} YoY, "
                f"{_fmt_signed(section.get('mom_pct'), 2, '%')} MoM ({section.get('as_of')})"
            )
        elif section.get("status") == "insufficient_history":
            lines.append(
                f"  {display}: insufficient history — {section.get('reason') or 'need more months'}"
            )
        else:
            lines.append(f"  {display}: unavailable — {_section_error(section)}")

    policy = data.get("policy_rate") or {}
    lines.append("")
    if policy.get("status") == "ok":
        lines.append(
            f"Policy rate (DFF, effective federal funds): {_fmt_number(policy.get('value'))}% "
            f"({policy.get('as_of')})"
        )
    else:
        lines.append(f"Policy rate (DFF): unavailable — {_section_error(policy)}")

    watch = data.get("recession_watch") or {}
    lines.append("")
    lines.append(
        f"Signals: {watch.get('flagged', 0)} of {watch.get('evaluated', 0)} evaluated flagged"
    )
    for signal in watch.get("signals") or []:
        triggered = signal.get("triggered")
        state = (
            "TRIGGERED"
            if triggered is True
            else ("not triggered" if triggered is False else str(signal.get("status")))
        )
        lines.append(f"  {signal.get('name')}: {state} — {signal.get('detail')}")
    lines.append("")
    lines.append(str(data.get("disclosure") or "Not investment advice."))
    return CliResult("\n".join(lines), 0)


def series(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    name = args.get("series")
    if name in (None, ""):
        return CliResult(
            "Usage: eva macro series SERIES [--start DATE] [--end DATE] "
            "[--frequency d|w|m|q|sa|a] [--aggregation avg|sum|eop] [--limit N]",
            1,
        )
    try:
        data = MacroService(ctx.services).series(
            str(name),
            start=args.get("start"),
            end=args.get("end"),
            frequency=args.get("frequency"),
            aggregation=args.get("aggregation"),
            limit=args.get("limit"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "FRED series request failed")

    series_id = data.get("series_id")
    title = data.get("name") or series_id
    units = data.get("units") or "units n/a"
    obs_range = data.get("observation_range") or {}
    header_bits = [
        f"{series_id} — {title} ({units})",
        f"Source: FRED · frequency {data.get('frequency') or 'native'} · "
        f"{data.get('count', 0)} observations · {obs_range.get('start') or '—'}..{obs_range.get('end') or '—'}",
    ]
    if data.get("missing_values"):
        header_bits.append(f"Missing values: {data.get('missing_values')} (shown as —)")
    observations = data.get("observations") or []
    shown = observations[-_DISPLAY_ROWS:]
    rows = [
        [str(item.get("date")), _fmt_number(item.get("value"), 4) if item.get("value") is not None else "—"]
        for item in shown
    ]
    parts = ["\n".join(header_bits)]
    if rows:
        parts.append(_table(["DATE", "VALUE"], rows))
        if len(observations) > len(shown):
            parts.append(
                f"Showing the latest {len(shown)} of {len(observations)} observations; "
                "apply --start/--end or --limit to narrow the fetch."
            )
    else:
        parts.append("No observations returned for that range.")
    parts.append(str(data.get("source_name") or "FRED") + " · not investment advice.")
    return CliResult("\n\n".join(parts), 0)
