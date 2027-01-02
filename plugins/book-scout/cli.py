"""CLI for ``eva book status|search|detail|author``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import BookError, BookStore, MAX_LIMIT, SOURCES

ROOT_HELP = (
    "Usage: eva book status [--json]\n"
    "       eva book search QUERY [--source all|openlibrary|gutenberg] [--limit N] [--json]\n"
    "       eva book detail ID [--source openlibrary|gutenberg] [--json]\n"
    "       eva book author [AUTHOR_ID] [--query NAME] [--limit N] [--no-works] [--json]\n"
    "\n"
    "  status    Sources, limits, timeout, attribution notes and caveats (no network)\n"
    "  search    Search Open Library and/or Project Gutenberg (Gutendex), max 25\n"
    "  detail    One book: Open Library work key (/works/OL...W) or Gutenberg number\n"
    "  author    One Open Library author (/authors/OL...A) or find authors by name\n"
    "\n"
    "Keyless. Open Library is a community-edited catalogue; Project Gutenberg ebooks\n"
    "are public domain in the United States only (copyright varies by country).\n"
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
        f"Book Scout (Open Library + Gutendex, keyless) · timeout "
        f"{result['timeout_seconds']}s · search limit ≤{limits['search_limit_max']} "
        f"(default {limits['default_search_limit']})\n"
        f"  Open Library search: {result['sources']['openlibrary_search']['endpoint']} "
        f"(q, limit, fields)\n"
        f"  Open Library work:   {result['sources']['openlibrary_work']['endpoint']}\n"
        f"  Open Library author: {result['sources']['openlibrary_author']['endpoint']}\n"
        f"  Gutenberg search:    {result['sources']['gutenberg_search']['endpoint']} "
        f"(search, languages=en, page) · {limits['gutenberg_page_size']} per page\n"
        f"  attribution: Open Library — https://openlibrary.org · Project Gutenberg — "
        f"https://www.gutenberg.org (public domain in the US; check local copyright)"
    )


def _format_search_row(row: Mapping[str, Any]) -> str:
    title = row.get("title") or "(untitled)"
    authors = ", ".join(row.get("authors") or []) or "—"
    bits = [str(row.get("source") or "—"), str(row.get("id") or "—"), title, authors]
    if row.get("year") is not None:
        bits.append(str(row["year"]))
    if row.get("language"):
        bits.append(str(row["language"]))
    if row.get("editions") is not None:
        bits.append(f"{row['editions']} edition(s)")
    lines = ["  " + " · ".join(bits)]
    if row.get("isbn"):
        lines.append("      isbn: " + ", ".join(str(value) for value in row["isbn"]))
    if row.get("subjects"):
        lines.append("      subjects: " + ", ".join(str(value) for value in row["subjects"]))
    if row.get("read_url"):
        lines.append(f"      read: {row['read_url']}")
    if row.get("cover_url"):
        lines.append(f"      cover: {row['cover_url']}")
    if row.get("source_url"):
        lines.append(f"      source: {row['source_url']}")
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    counts = result.get("counts") or {}
    count_text = " · ".join(f"{name}={value}" for name, value in counts.items()) or "none"
    lines = [
        f"Search {result['query']!r} ({result['source']}): {result['count']} match(es) "
        f"[{count_text}], showing {result['returned']} (limit {result['limit']})"
    ]
    if result.get("partial"):
        lines.append("  partial results — source error(s):")
        for error in result.get("errors") or []:
            lines.append(f"    - {error.get('source')}: {error.get('message')}")
    if not result["results"]:
        lines.append("  No books found.")
    for row in result["results"]:
        lines.append(_format_search_row(row))
    lines.append(f"  {result['attribution']}")
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    title = result.get("title") or "(untitled)"
    authors = ", ".join(result.get("authors") or []) or "—"
    lines = [f"{title} — {authors}"]
    lines.append(f"  source: {_dash(result.get('source'))} · id: {_dash(result.get('id'))}")
    if result["source"] == "openlibrary":
        lines.append(
            f"  first publish year: {_dash(result.get('first_publish_year'))} · "
            f"edition count: {_dash(result.get('edition_count'))}"
        )
        if result.get("description"):
            cut = " (truncated)" if result.get("description_truncated") else ""
            lines.append(f"  description{cut}: {result['description']}")
        if result.get("subjects"):
            lines.append("  subjects: " + ", ".join(result["subjects"]))
        if result.get("publishers"):
            lines.append("  publishers: " + ", ".join(result["publishers"]))
        if result.get("isbn"):
            lines.append("  isbn: " + ", ".join(result["isbn"]))
        for edition in result.get("editions") or []:
            years = f" ({edition['publish_date']})" if edition.get("publish_date") else ""
            lines.append(f"  edition: {_dash(edition.get('key'))} — {_dash(edition.get('title'))}{years}")
    else:
        lines.append(
            f"  language: {_dash(result.get('language'))} · media type: "
            f"{_dash(result.get('media_type'))} · downloads: {_dash(result.get('download_count'))} "
            f"· copyright: {_dash(result.get('copyright'))}"
        )
        if result.get("description"):
            cut = " (truncated)" if result.get("description_truncated") else ""
            lines.append(f"  description{cut}: {result['description']}")
        if result.get("bookshelves"):
            lines.append("  bookshelves: " + ", ".join(result["bookshelves"]))
        if result.get("subjects"):
            lines.append("  subjects: " + ", ".join(result["subjects"]))
        for mime, url in sorted((result.get("formats") or {}).items()):
            lines.append(f"  format: {mime} → {url}")
    if result.get("cover_url"):
        lines.append(f"  cover: {result['cover_url']}")
    if result.get("read_url"):
        lines.append(f"  read: {result['read_url']}")
    links = result.get("links") or []
    for link in links:
        lines.append(f"  link: {_dash(link.get('title'))} — {_dash(link.get('url'))}")
    lines.append(f"  source page: {_dash(result.get('source_url'))}")
    lines.append(f"  {result.get('attribution')}")
    return "\n".join(lines)


def _format_author(result: Mapping[str, Any]) -> str:
    if result.get("query") is not None:
        lines = [
            f"Authors matching {result['query']!r}: {result['count']} found, "
            f"showing {result['returned']} (limit {result['limit']})"
        ]
        for row in result["results"]:
            bits = [str(row.get("name") or "(unnamed)"), str(row.get("id") or "—")]
            if row.get("work_count") is not None:
                bits.append(f"{row['work_count']} work(s)")
            if row.get("top_work"):
                bits.append(f"top: {row['top_work']}")
            lines.append("  " + " · ".join(bits))
        lines.append(f"  {result['attribution']}")
        return "\n".join(lines)
    lines = [f"{result.get('name') or '(unnamed author)'} — {_dash(result.get('id'))}"]
    if result.get("birth_date") or result.get("death_date"):
        lines.append(
            f"  life: {_dash(result.get('birth_date'))} – {_dash(result.get('death_date'))}"
        )
    if result.get("role"):
        lines.append(f"  role: {result['role']}")
    if result.get("bio"):
        cut = " (truncated)" if result.get("bio_truncated") else ""
        lines.append(f"  bio{cut}: {result['bio']}")
    if result.get("work_count") is not None:
        lines.append(f"  works: {result['work_count']}")
    for work in result.get("works_top") or []:
        lines.append(f"  work: {_dash(work.get('key'))} — {_dash(work.get('title'))}")
    if result.get("photo_url"):
        lines.append(f"  photo: {result['photo_url']}")
    lines.append(f"  source page: {_dash(result.get('source_url'))}")
    lines.append(f"  {result.get('attribution')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("book", "Book Scout — Open Library and Project Gutenberg discovery")
    def book_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "book status",
        "Sources, limits, timeout, attribution notes and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def book_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BookStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "book search",
        "Search Open Library and/or Project Gutenberg (Gutendex)",
        arguments=(
            CliArgument("query", "Search text"),
            CliArgument(
                "--source",
                f"all, openlibrary or gutenberg (default all)",
                choices=SOURCES,
            ),
            CliArgument("--limit", f"Maximum results (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def book_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BookStore(ctx.services).search(
                args.get("query"),
                limit=args.get("limit"),
                source=args.get("source") or "all",
            )
        except BookError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "book detail",
        "One book: Open Library work key or Gutenberg ebook number",
        arguments=(
            CliArgument("id", "Open Library work key (/works/OL...W) or Gutenberg number"),
            CliArgument("--source", "openlibrary or gutenberg (inferred when omitted)", choices=("openlibrary", "gutenberg")),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def book_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BookStore(ctx.services).detail(
                args.get("id"), source=args.get("source")
            )
        except BookError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))

    @plugin.cli_command(
        "book author",
        "Open Library author profile or author search",
        arguments=(
            CliArgument("author_id", "Open Library author key (/authors/OL...A)", optional=True),
            CliArgument("--query", "Author name to search (omit author_id)"),
            CliArgument("--limit", f"Maximum works or matches (1-{MAX_LIMIT})", kind=int),
            CliArgument("--no-works", "Skip fetching the author's works", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def book_author_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            author_id = args.get("author_id")
            query = args.get("query")
            if args.get("no_works"):
                include_works = False
            else:
                include_works = True
            result = BookStore(ctx.services).author(
                author_id,
                query=query,
                limit=args.get("limit"),
                include_works=include_works,
            )
        except BookError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_author(result))


__all__ = [
    "ROOT_HELP",
    "register",
]
