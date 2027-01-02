"""CLI for ``eva drug status|search|shortages|label|interactions``."""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import DrugError, DrugStore

ROOT_HELP = (
    "Usage: eva drug status [--json]\n"
    "       eva drug search QUERY [--source all|canada|us] [--limit N] [--json]\n"
    "       eva drug shortages [QUERY] [--limit N] [--json]\n"
    "       eva drug label [QUERY] [--setid UUID] [--limit N] [--json]\n"
    "       eva drug interactions --names A,B [--names C] [--json]\n"
    "       eva drug interactions --rxcuis 11289,5640 [--json]\n"
    "\n"
    "  status         Sources, limits, timeout and disclaimers (no network)\n"
    "  search         Health Canada DPD and/or U.S. DailyMed drug product search\n"
    "  shortages      Health Product Shortages Canada reports (account required)\n"
    "  label          DailyMed label sections and uses (top match or --setid)\n"
    "  interactions   Drug Interactions label text for 2-8 drugs (RxNorm + openFDA)\n"
    "\n"
    "Informational only — not medical advice; no dosing advice is provided.\n"
    "Verify with a pharmacist or physician. RxNav's pairwise interaction API is\n"
    "retired (2024-01-02, HTTP 404); drug interactions returns FDA label text.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _split_multi(values: Any) -> list[str]:
    """Flatten repeatable, comma-separated CLI options into a list."""
    if values is None:
        return []
    items: Sequence[Any] = values if isinstance(values, (list, tuple)) else [values]
    out: list[str] = []
    for item in items:
        for part in str(item).split(","):
            text = part.strip()
            if text and text not in out:
                out.append(text)
    return out


def _format_status(result: Mapping[str, Any]) -> str:
    settings = result["settings"]
    shortages = result["sources"]["canada_shortages"]
    lines = [
        f"Drug Desk {result['version']} · timeout {result['timeout_seconds']}s · "
        f"search limit ≤{result['limits']['search_results_max']} · "
        f"shortage limit ≤{result['limits']['shortage_results_max']}",
        f"  coverage: {result['coverage']}",
        "  sources:",
        f"    canada-dpd     {result['sources']['canada_dpd']['base_url']} (keyless, "
        "drugproduct/?brandname= or ?din=)",
        f"    us-dailymed    {result['sources']['us_dailymed']['base_url']} "
        "(keyless, spls.json + spls/{setid}.xml)",
        f"    canada-shortages {shortages['base_url']} (account required; "
        f"configured={shortages['configured']})",
        f"    rxnorm         {result['sources']['rxnorm']['base_url']} (keyless; "
        "interaction endpoints retired 2024-01-02)",
        f"    openfda        {result['sources']['openfda']['endpoint']} (keyless; "
        "Drug Interactions label text)",
        "  disclaimers:",
    ]
    for line in result["disclaimers"]:
        lines.append(f"    - {line}")
    return "\n".join(lines)


def _format_result(row: Mapping[str, Any]) -> str:
    name = row.get("name") or "(unnamed)"
    bits = [name]
    if row.get("din"):
        bits.append(f"DIN {row['din']}")
    if row.get("company"):
        bits.append(str(row["company"]))
    if row.get("class_name"):
        bits.append(str(row["class_name"]))
    if row.get("published_date"):
        bits.append(str(row["published_date"]))
    if row.get("source"):
        bits.append(str(row["source"]))
    lines = ["  " + " · ".join(bits)]
    if row.get("source_url"):
        lines.append(f"    {row['source_url']}")
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    lines = [
        f"Search {result['query']!r} ({result['source']}): {result['count']} result(s)"
    ]
    for row in result["results"]:
        lines.append(_format_result(row))
    for error in result.get("errors") or []:
        lines.append(f"  ! {error['source']}: {error['message']}")
    if result.get("note"):
        lines.append(f"  note: {result['note']}")
    lines.append("  Informational only — not medical advice; verify with a pharmacist.")
    return "\n".join(lines)


def _format_shortages(result: Mapping[str, Any]) -> str:
    head = f"Shortage reports"
    if result.get("query"):
        head += f" for {result['query']!r}"
    head += (
        f": {result['count']} shown"
        + (f" of {result['total']}" if result.get("total") is not None else "")
    )
    lines = [head]
    for row in result["shortages"]:
        bits = [str(row.get("drug") or "(unnamed drug)")]
        if row.get("company"):
            bits.append(str(row["company"]))
        if row.get("strength"):
            bits.append(str(row["strength"]))
        if row.get("dosage_form"):
            bits.append(str(row["dosage_form"]))
        if row.get("status"):
            bits.append(str(row["status"]))
        if row.get("type"):
            bits.append(str(row["type"]))
        if row.get("tier"):
            bits.append(f"tier {row['tier']}")
        if row.get("start_date"):
            bits.append(f"start {row['start_date']}")
        if row.get("estimated_end"):
            bits.append(f"est. end {row['estimated_end']}")
        lines.append("  " + " · ".join(bits))
    lines.append(
        "  Source: Health Product Shortages Canada — manufacturer reports can lag; "
        "confirm with your pharmacy."
    )
    return "\n".join(lines)


def _format_label(result: Mapping[str, Any]) -> str:
    lines = [str(result.get("title") or f"DailyMed label {result.get('setid')}")]
    meta = [f"setid {result.get('setid')}"]
    if result.get("manufacturer"):
        meta.append(str(result["manufacturer"]))
    if result.get("effective_date"):
        meta.append(f"effective {result['effective_date']}")
    lines.append("  " + " · ".join(meta))
    if result.get("uses_short"):
        lines.append(f"  uses: {result['uses_short']}")
    for key, text in (result.get("sections") or {}).items():
        snippet = str(text)
        if len(snippet) > 240:
            snippet = snippet[:239].rstrip() + "…"
        lines.append(f"  {key}: {snippet}")
    if result.get("truncated"):
        lines.append("  (sections truncated)")
    if result.get("matches"):
        lines.append(f"  DailyMed matches ({len(result['matches'])}):")
        for hit in result["matches"]:
            lines.append(
                f"    {hit.get('setid')} · {hit.get('published_date') or '—'} · "
                f"{hit.get('title') or '(untitled)'}"
            )
    lines.append(f"  source: {result.get('url')}")
    lines.append(
        "  FDA-approved U.S. labeling; not medical advice, no dosing advice — "
        "ask a pharmacist or physician."
    )
    return "\n".join(lines)


def _format_interactions(result: Mapping[str, Any]) -> str:
    lines = ["Interaction label text (not a pairwise checker)"]
    for drug in result["drugs"]:
        bits = [str(drug.get("name") or drug.get("input"))]
        if drug.get("rxcui"):
            bits.append(f"RxCUI {drug['rxcui']}")
        if not drug.get("resolved"):
            bits.append("unresolved")
        lines.append("  " + " · ".join(bits))
    for item in result["interactions"]:
        text = str(item.get("description") or "")
        snippet = text if len(text) <= 600 else text[:599].rstrip() + "…"
        lines.append(f"  [{item.get('drug')}] {snippet}")
    for item in result.get("missing") or []:
        lines.append(f"  missing: {item.get('drug')} ({item.get('reason')})")
    for error in result.get("errors") or []:
        lines.append(f"  ! {error.get('drug')}: {error.get('message')}")
    lines.append(f"  {result.get('note', '')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("drug", "Drug Desk — DPD, shortages, DailyMed labels and interaction text")
    def drug_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "drug status",
        "Drug Desk sources, limits and disclaimers",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def drug_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DrugStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "drug search",
        "Search Health Canada DPD and/or U.S. DailyMed",
        arguments=(
            CliArgument("query", "Drug name, brand name or 8-digit DIN"),
            CliArgument("--source", "all, canada or us", default="all"),
            CliArgument("--limit", "Max results (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def drug_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DrugStore(ctx.services).search(
                args.get("query"),
                source=args.get("source") or "all",
                limit=args.get("limit"),
            )
        except DrugError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "drug shortages",
        "Health Product Shortages Canada reports (account required)",
        arguments=(
            CliArgument("query", "Optional drug name or DIN", optional=True),
            CliArgument("--limit", "Max reports (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def drug_shortages_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DrugStore(ctx.services).shortages(
                query=args.get("query"), limit=args.get("limit")
            )
        except DrugError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_shortages(result))

    @plugin.cli_command(
        "drug label",
        "DailyMed label sections and uses",
        arguments=(
            CliArgument("query", "Drug name to search on DailyMed", optional=True),
            CliArgument("--setid", "DailyMed SPL setid UUID"),
            CliArgument("--limit", "Max search matches (1-10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def drug_label_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DrugStore(ctx.services).label(
                query=args.get("query"),
                setid=args.get("setid"),
                limit=args.get("limit"),
            )
        except DrugError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_label(result))

    @plugin.cli_command(
        "drug interactions",
        "Drug Interactions label text for 2-8 drugs (RxNorm + openFDA)",
        arguments=(
            CliArgument("--names", "Comma list of drug names (repeatable)", repeat=True),
            CliArgument("--rxcuis", "Comma list of RxCUIs (repeatable)", repeat=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def drug_interactions_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        names = _split_multi(args.get("names"))
        rxcuis = _split_multi(args.get("rxcuis"))
        try:
            result = DrugStore(ctx.services).interactions(
                names=names or None, rxcuis=rxcuis or None
            )
        except DrugError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_interactions(result))
