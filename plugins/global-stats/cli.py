"""CLI for ``eva global status|countries|indicators|data``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import GlobalError, GlobalStore

ROOT_HELP = (
    "Usage: eva global status [--json]\n"
    "       eva global countries [--query TEXT] [--limit N] [--json]\n"
    "       eva global indicators [--source wb|who] [--query TEXT] [--limit N] [--json]\n"
    "       eva global data --country CAN --indicator CODE [--source wb|who]\n"
    "                        [--year-from YYYY] [--year-to YYYY] [--limit N] [--json]\n"
    "\n"
    "  status       World Bank + WHO GHO endpoints, limits, attribution and caveats (no network)\n"
    "  countries    World Bank countries/aggregates (filter by name, ISO2/ISO3, region, income)\n"
    "  indicators   World Bank or WHO GHO indicator codes\n"
    "  data         Observations for one ISO3 country and indicator code\n"
    "\n"
    "  limits: countries 1-100 · indicators 1-50 · data 1-20 (most recent), years 1900-2100.\n"
    "  World Bank codes (e.g. NY.GDP.MKTP.CD) and WHO GHO codes (e.g. WHOSIS_000001) are not\n"
    "  interchangeable. Data are annual/periodic with publication lag — not real-time.\n"
    "  World Bank data CC BY 4.0; WHO GHO © WHO (verify WHO terms; non-commercial reuse).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result.get("sources") or {}
    wb = sources.get("world_bank") or {}
    who = sources.get("who") or {}
    limits = result.get("limits") or {}
    attribution = result.get("attribution") or {}
    wb_attr = attribution.get("world_bank") or {}
    who_attr = attribution.get("who") or {}
    return (
        f"Global Stats (World Bank + WHO GHO, keyless) · timeout {result.get('timeout_seconds')}s · "
        f"countries ≤{limits.get('countries_max_limit')} · indicators ≤{limits.get('indicators_max_limit')} · "
        f"data ≤{limits.get('data_max_limit')}\n"
        f"  World Bank: {wb.get('base_url')} ({wb.get('data_frequency')}; "
        f"{limits.get('wb_indicator_catalog_observed')} indicators; no server-side text search)\n"
        f"  WHO GHO:    {who.get('base_url')} ({who.get('data_frequency')}; "
        f"{limits.get('who_indicator_catalog_observed')} indicators; OData)\n"
        f"  attribution: World Bank — {wb_attr.get('licence')} · WHO GHO — {who_attr.get('licence')}\n"
        f"  caveat: annual/periodic data lag and are not real-time; WB and WHO codespaces differ."
    )


def _format_countries(result: Mapping[str, Any]) -> str:
    header = (
        f"World Bank countries: {result.get('count')} of {result.get('total_matched')}"
        f" matched / {result.get('total_countries')} total"
    )
    if result.get("query"):
        header += f" (query '{result.get('query')}')"
    rows = result.get("countries") or []
    if not rows:
        return f"{header}\n  No countries matched.\n  {result.get('attribution')}"
    lines = [header]
    for row in rows:
        bits = [row.get("iso3") or "---", row.get("iso2") or "--", str(row.get("name") or "—")]
        meta = []
        if row.get("region"):
            meta.append(str(row["region"]))
        if row.get("income_level"):
            meta.append(str(row["income_level"]))
        line = "  " + "  ".join(bits)
        if meta:
            line += " — " + " · ".join(meta)
        lines.append(line)
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(lines)


def _format_indicators(result: Mapping[str, Any]) -> str:
    source = str(result.get("source") or "wb").upper()
    header = (
        f"{source} indicators: {result.get('count')} of {result.get('total_matched')} matched"
        f" / {result.get('total_catalog') if result.get('total_catalog') is not None else '?'} catalog"
    )
    if result.get("query"):
        header += f" (query '{result.get('query')}')"
    if result.get("search_scope"):
        header += f" [{result.get('search_scope')}]"
    rows = result.get("indicators") or []
    if not rows:
        return f"{header}\n  No indicators found. {result.get('note')}\n  {result.get('attribution')}"
    lines = [header]
    for row in rows:
        line = f"  {row.get('code')} — {row.get('name')}"
        if row.get("topic"):
            line += f" [{row['topic']}]"
        lines.append(line)
    if result.get("note"):
        lines.append("  " + str(result["note"]))
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(lines)


def _value_line(entry: Mapping[str, Any]) -> str:
    if entry.get("display") is not None:
        value = f"{_dash(entry.get('value'))} ({entry['display']})"
    else:
        value = str(_dash(entry.get("value")))
    bits = [f"{entry.get('year')}: {value}"]
    if entry.get("dim1"):
        bits.append(str(entry["dim1"]))
    if entry.get("unit"):
        bits.append(str(entry["unit"]))
    if entry.get("status"):
        bits.append(str(entry["status"]))
    return "  " + " · ".join(bits)


def _format_data(result: Mapping[str, Any]) -> str:
    source = str(result.get("source") or "wb").upper()
    header = (
        f"{source} data: {result.get('country')} ({result.get('iso3')}) · "
        f"{result.get('indicator_code')} — {_dash(result.get('indicator_name'))} · "
        f"{result.get('count')} value(s)"
    )
    rows = result.get("values") or []
    if not rows:
        return f"{header}\n  {result.get('note')}\n  {result.get('attribution')}"
    lines = [header]
    for entry in rows:
        lines.append(_value_line(entry))
    if result.get("note"):
        lines.append("  " + str(result["note"]))
    for note in result.get("notes") or []:
        lines.append("  " + str(note))
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("global", "Global Stats — World Bank and WHO Global Health Observatory indicators")
    def global_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "global status",
        "World Bank and WHO GHO endpoints, limits, attribution and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def global_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GlobalStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "global countries",
        "List World Bank countries and aggregates",
        arguments=(
            CliArgument("--query", "Filter over ISO2/ISO3, name, region or income level"),
            CliArgument("--limit", "Max countries (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def global_countries_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GlobalStore(ctx.services).countries(
                args.get("query"),
                limit=args.get("limit") if args.get("limit") is not None else None,
            )
        except GlobalError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Global Stats country list failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_countries(result))

    @plugin.cli_command(
        "global indicators",
        "Find World Bank or WHO GHO indicator codes",
        arguments=(
            CliArgument("--source", "Source catalog: wb or who", choices=("wb", "who")),
            CliArgument("--query", "Exact code, curated term (wb) or substring (who)"),
            CliArgument("--limit", "Max indicators (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def global_indicators_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GlobalStore(ctx.services).indicators(
                args.get("source") or "wb",
                args.get("query"),
                limit=args.get("limit") if args.get("limit") is not None else None,
            )
        except GlobalError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Global Stats indicator lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_indicators(result))

    @plugin.cli_command(
        "global data",
        "Fetch indicator observations for one ISO3 country",
        arguments=(
            CliArgument("--source", "Data source: wb or who", choices=("wb", "who")),
            CliArgument("--country", "3-letter ISO3 country code, e.g. CAN"),
            CliArgument("--indicator", "Indicator code (WB and WHO codespaces differ)"),
            CliArgument("--year-from", "First year (1900-2100)", kind=int),
            CliArgument("--year-to", "Last year (1900-2100)", kind=int),
            CliArgument("--limit", "Max most-recent values (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def global_data_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        country = args.get("country")
        indicator = args.get("indicator")
        if not country or not indicator:
            return CliResult("✗ --country and --indicator are required.", 1)
        try:
            result = GlobalStore(ctx.services).data(
                args.get("source") or "wb",
                country=country,
                indicator=indicator,
                year_from=args.get("year_from") if args.get("year_from") is not None else None,
                year_to=args.get("year_to") if args.get("year_to") is not None else None,
                limit=args.get("limit") if args.get("limit") is not None else None,
            )
        except GlobalError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Global Stats data lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_data(result))
