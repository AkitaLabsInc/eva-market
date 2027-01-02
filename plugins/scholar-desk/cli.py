"""CLI for ``eva scholar status|search|detail|author``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DETAIL_SOURCES,
    MAX_LIMIT,
    MAX_QUERY_CHARS,
    MAX_YEAR,
    MIN_YEAR,
    SOURCES,
    SORTS,
    ScholarError,
    ScholarStore,
)

ROOT_HELP = (
    "Usage: eva scholar status [--json]\n"
    "       eva scholar search QUERY [--source all|openalex|pubmed|europepmc]\n"
    "              [--from-year N] [--to-year N] [--sort relevance|cited] [--limit N] [--json]\n"
    "       eva scholar detail ID [--source openalex|pubmed|europepmc] [--json]\n"
    "       eva scholar author [AUTHOR_ID] [--query NAME] [--limit N] [--no-works] [--json]\n"
    "\n"
    "  status    Sources, endpoints, limits, polite-pool notes and caveats (no network)\n"
    "  search    Search OpenAlex, PubMed and/or Europe PMC; merges/dedupes by DOI/PMID\n"
    "  detail    One paper by OpenAlex id/DOI, PubMed PMID or Europe PMC id\n"
    "  author    OpenAlex author search by name or one author's profile/top works\n"
    "\n"
    "Keyless. Citation counts vary by source; OpenAlex search is filtered to type:article;\n"
    "preprints appear upstream; no paywall bypass (metadata and links only).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result["limits"]
    return (
        f"Scholar Desk (OpenAlex + PubMed + Europe PMC, keyless) · timeout "
        f"{result['timeout_seconds']}s · search limit ≤{limits['search_limit_max']} "
        f"(default {limits['default_search_limit']})\n"
        f"  OpenAlex works:    {result['sources']['openalex_search']['endpoint']}\n"
        f"  OpenAlex work:     {result['sources']['openalex_work']['endpoint']}\n"
        f"  OpenAlex authors:  {result['sources']['openalex_author_search']['endpoint']} · "
        f"{result['sources']['openalex_author']['endpoint']}\n"
        f"  PubMed esearch:    {result['sources']['pubmed_esearch']['endpoint']}\n"
        f"  PubMed esummary:   {result['sources']['pubmed_esummary']['endpoint']}\n"
        f"  PubMed efetch:     {result['sources']['pubmed_efetch']['endpoint']}\n"
        f"  Europe PMC search: {result['sources']['europepmc_search']['endpoint']}\n"
        f"  polite pool: descriptive User-Agent always; OpenAlex mailto optional; "
        f"NCBI asks ≤3 req/s keyless\n"
        f"  caveats: not all literature; citation counts vary; no paywall bypass"
    )


def _format_search_row(row: Mapping[str, Any], index: int) -> str:
    authors = ", ".join(row.get("authors") or []) or "—"
    bits = [f"{index}. {row.get('title') or '(untitled)'}"]
    bits.append(authors)
    if row.get("year") is not None:
        bits.append(str(row["year"]))
    if row.get("venue"):
        bits.append(str(row["venue"]))
    if row.get("cited_by") is not None:
        bits.append(f"cited {row['cited_by']}")
    lines = ["  " + " · ".join(bits)]
    ident = f"{_dash(row.get('source'))}:{_dash(row.get('id'))}"
    if row.get("doi"):
        ident += f" · doi:{row['doi']}"
    if row.get("pmid"):
        ident += f" · pmid:{row['pmid']}"
    lines.append("      " + ident)
    if row.get("open_access_url"):
        lines.append(f"      oa: {row['open_access_url']}")
    if row.get("url"):
        lines.append(f"      url: {row['url']}")
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    counts = result.get("counts") or {}
    count_text = " · ".join(f"{name}={value}" for name, value in counts.items()) or "none"
    year_text = ""
    if result.get("from_year") is not None or result.get("to_year") is not None:
        year_text = f" · years {_dash(result.get('from_year'))}–{_dash(result.get('to_year'))}"
    lines = [
        f"Search {result['query']!r} ({result['source']}, sort={result['sort']}{year_text}): "
        f"{result['count']} upstream match(es) [{count_text}], showing {result['returned']} "
        f"(limit {result['limit']})"
    ]
    if result.get("partial"):
        lines.append("  partial results — source error(s):")
        for error in result.get("errors") or []:
            lines.append(f"    - {error.get('source')}: {error.get('message')}")
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    if not result["results"]:
        lines.append("  No results found.")
    for index, row in enumerate(result["results"], start=1):
        lines.append(_format_search_row(row, index))
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    authors = ", ".join(result.get("authors") or []) or "—"
    lines = [f"{result.get('title') or '(untitled)'} — {authors}"]
    lines.append(
        f"  source: {_dash(result.get('source'))} · id: {_dash(result.get('id'))} · "
        f"year: {_dash(result.get('year'))} · venue: {_dash(result.get('venue'))}"
    )
    ids = []
    if result.get("doi"):
        ids.append(f"doi:{result['doi']}")
    if result.get("pmid"):
        ids.append(f"pmid:{result['pmid']}")
    if result.get("pmcid"):
        ids.append(f"pmcid:{result['pmcid']}")
    if ids:
        lines.append("  ids: " + " · ".join(ids))
    if result.get("cited_by") is not None:
        lines.append(f"  cited by: {result['cited_by']}")
    if result.get("open_access_url"):
        lines.append(f"  open access: {result['open_access_url']}")
    if result.get("abstract_short"):
        cut = " (truncated)" if result.get("abstract_truncated") else ""
        lines.append(f"  abstract{cut} ({result.get('abstract_chars')} chars): {result['abstract_short']}")
    else:
        lines.append("  abstract: —")
    if result.get("abstract_note"):
        lines.append(f"  abstract note: {result['abstract_note']}")
    if result.get("topics"):
        lines.append("  topics: " + ", ".join(str(value) for value in result["topics"]))
    if result.get("concepts"):
        lines.append("  concepts: " + ", ".join(str(value) for value in result["concepts"]))
    if result.get("url"):
        lines.append(f"  url: {result['url']}")
    return "\n".join(lines)


def _format_author(result: Mapping[str, Any]) -> str:
    if result.get("query") is not None:
        lines = [
            f"Authors matching {result['query']!r}: {result['count']} found, "
            f"showing {result['returned']} (limit {result['limit']})"
        ]
        for row in result["results"]:
            bits = [str(row.get("name") or "(unnamed)"), _dash(row.get("id"))]
            if row.get("institution"):
                bits.append(str(row["institution"]))
            if row.get("works_count") is not None:
                bits.append(f"{row['works_count']} works")
            if row.get("cited_by_count") is not None:
                bits.append(f"cited {row['cited_by_count']}")
            if row.get("orcid"):
                bits.append(str(row["orcid"]))
            lines.append("  " + " · ".join(bits))
        return "\n".join(lines)
    lines = [f"{result.get('name') or '(unnamed author)'} — {_dash(result.get('id'))}"]
    if result.get("institution"):
        lines.append(f"  institution: {result['institution']}")
    if result.get("institutions"):
        lines.append("  institutions: " + ", ".join(str(v) for v in result["institutions"]))
    if result.get("orcid"):
        lines.append(f"  orcid: {result['orcid']}")
    if result.get("works_count") is not None:
        lines.append(f"  works: {result['works_count']}")
    if result.get("cited_by_count") is not None:
        lines.append(f"  cited by: {result['cited_by_count']}")
    for work in result.get("top_works") or []:
        bits = [str(work.get("title") or "(untitled)")]
        if work.get("year") is not None:
            bits.append(str(work["year"]))
        if work.get("cited_by") is not None:
            bits.append(f"cited {work['cited_by']}")
        lines.append("  work: " + " · ".join(bits))
    if result.get("url"):
        lines.append(f"  url: {result['url']}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("scholar", "Scholar Desk — OpenAlex, PubMed and Europe PMC literature search")
    def scholar_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "scholar status",
        "Sources, limits, polite-pool notes and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def scholar_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ScholarStore(ctx.services).status()
        except (ScholarError, Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "scholar search",
        "Search OpenAlex, PubMed and/or Europe PMC",
        arguments=(
            CliArgument("query", f"Search text (1-{MAX_QUERY_CHARS} characters)"),
            CliArgument("--source", "all, openalex, pubmed or europepmc (default all)", choices=SOURCES),
            CliArgument("--from-year", f"Lower publication year ({MIN_YEAR}-{MAX_YEAR})", kind=int),
            CliArgument("--to-year", f"Upper publication year ({MIN_YEAR}-{MAX_YEAR})", kind=int),
            CliArgument("--sort", "relevance or cited (default relevance)", choices=SORTS),
            CliArgument("--limit", f"Maximum results (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def scholar_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ScholarStore(ctx.services).search(
                args.get("query"),
                source=args.get("source") or "all",
                from_year=args.get("from_year"),
                to_year=args.get("to_year"),
                sort=args.get("sort") or "relevance",
                limit=args.get("limit"),
            )
        except (ScholarError, Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "scholar detail",
        "One paper by OpenAlex id/DOI, PubMed PMID or Europe PMC id",
        arguments=(
            CliArgument("id", "OpenAlex work id, DOI, PubMed PMID or Europe PMC id"),
            CliArgument("--source", "openalex, pubmed or europepmc (inferred when omitted)", choices=DETAIL_SOURCES),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def scholar_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ScholarStore(ctx.services).detail(args.get("id"), source=args.get("source"))
        except (ScholarError, Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))

    @plugin.cli_command(
        "scholar author",
        "OpenAlex author search or author profile with top works",
        arguments=(
            CliArgument("author_id", "OpenAlex author id (A...)", optional=True),
            CliArgument("--query", "Author name to search (omit author_id)"),
            CliArgument("--limit", f"Maximum matches or top works (1-{MAX_LIMIT})", kind=int),
            CliArgument("--no-works", "Skip fetching the author's top works", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def scholar_author_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ScholarStore(ctx.services).author(
                args.get("author_id"),
                query=args.get("query"),
                limit=args.get("limit"),
                include_works=not bool(args.get("no_works")),
            )
        except (ScholarError, Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_author(result))


__all__ = ["ROOT_HELP", "register"]
