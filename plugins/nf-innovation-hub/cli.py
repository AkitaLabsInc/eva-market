"""CLI for ``eva nf-innovation-hub status|events|programs|contact|tour|news|updates|search``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_EVENT_LIMIT,
    DEFAULT_NEWS_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    MAX_EVENT_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_SEARCH_LIMIT,
    RankinError,
    RankinStore,
)

ROOT_HELP = (
    "Usage: eva nf-innovation-hub status [--json]\n"
    "       eva nf-innovation-hub events [--limit N] [--upcoming-only|--no-upcoming-only] [--json]\n"
    "       eva nf-innovation-hub programs [--json]\n"
    "       eva nf-innovation-hub contact [--json]\n"
    "       eva nf-innovation-hub tour [--json]\n"
    "       eva nf-innovation-hub news [--limit N] [--json]\n"
    "       eva nf-innovation-hub updates [--json]\n"
    "       eva nf-innovation-hub search <query> [--limit N] [--json]\n"
    "\n"
    "  status    Site reachability + counts (upcoming events, programs, latest news)\n"
    "  events    Upcoming Hub events parsed from the /events/ MEC cards\n"
    "  programs  Hub programs with apply links (wp-json pages)\n"
    "  contact   Hours, phone, address, department contacts, form categories, socials\n"
    "  tour      Tour spaces, time options and form fields (read-only; booking is on the Hub site)\n"
    "  news      Latest media-article posts (wp-json)\n"
    "  updates   Digest: next 3 events + latest 3 news (for morning briefs)\n"
    "  search    Search the Hub site (wp-json search)\n"
    "\n"
    "Read-only: only HTTPS GETs to nfinnovationhub.ca; Hub forms are never submitted.\n"
    "Every subcommand accepts --json for machine-readable output.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _limit_arg(args: Mapping[str, Any], *, default: int, maximum: int) -> tuple[int | None, str | None]:
    raw = args.get("limit")
    if raw is None:
        return default, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, f"limit must be an integer between 1 and {maximum}."
    if value < 1 or value > maximum:
        return None, f"limit must be between 1 and {maximum}."
    return value, None


def _run(ctx: CliContext, fn) -> tuple[Any, CliResult | None]:
    try:
        return fn(RankinStore(ctx.services)), None
    except RankinError as exc:
        return None, _fail(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return None, CliResult(f"✗ rankin command failed ({type(exc).__name__})", 1)


def register(plugin) -> None:
    @plugin.cli_command("nf-innovation-hub", "Niagara Falls Rankin Innovation Hub front-desk reader")
    def nf_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "nf-innovation-hub status",
        "Hub site reachability and counts",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nf_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result, failure = _run(ctx, lambda store: store.status())
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Rankin Hub: {'reachable' if result['reachable'] else 'UNREACHABLE'} · "
            f"upcoming events {result['upcoming_events']} · programs {result['programs']} · "
            f"latest news {result['latest_news_date'] or '—'} · checked {result['checked_at']}"
        ]
        for name, section in (result.get("sections") or {}).items():
            state = "ok" if section.get("ok") else "failed"
            extra = ""
            if name == "events" and section.get("ok"):
                extra = f" · upcoming {section.get('upcoming_count')}"
            elif name == "programs" and section.get("ok"):
                extra = f" · count {section.get('count')}"
            elif name == "news" and section.get("ok"):
                extra = f" · latest {section.get('latest_date') or '—'}"
            lines.append(f"  {name}: {state}{extra} · fetched {section.get('fetched_at') or '—'}")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        settings = result.get("settings") or {}
        lines.append(
            f"  cache_ttl {settings.get('cache_ttl_seconds')}s · "
            f"timeout {settings.get('request_timeout_seconds')}s · host nfinnovationhub.ca only"
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nf-innovation-hub events",
        "Upcoming Hub events parsed from the /events/ MEC cards",
        arguments=(
            CliArgument("--limit", f"Maximum events (1-{MAX_EVENT_LIMIT})", kind=int, default=DEFAULT_EVENT_LIMIT),
            CliArgument("--upcoming-only", "Only upcoming events (default on)", flag=True, negatable=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nf_events_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        limit, problem = _limit_arg(args, default=DEFAULT_EVENT_LIMIT, maximum=MAX_EVENT_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        upcoming = args.get("upcoming_only")
        upcoming_only = True if upcoming is None else bool(upcoming)
        result, failure = _run(
            ctx, lambda store: store.events(upcoming_only=upcoming_only, limit=limit)
        )
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Hub events: {result['count']} shown ({result['total_on_page']} on page) · "
            f"fetched {result['fetched_at']}"
        ]
        for event in result.get("events") or []:
            when = event.get("starts_at") or event.get("date_label") or "—"
            line = f"  [{when}] {event['title']}"
            if event.get("time_label"):
                line += f" · {event['time_label']}"
            lines.append(line)
            details = event.get("venue") or "—"
            if event.get("organizer"):
                details += f" · {event['organizer']}"
            lines.append(f"      {details} — {event.get('url') or '—'}")
            if event.get("excerpt"):
                lines.append(f"      {event['excerpt']}")
        if not result.get("events"):
            lines.append("  No events found on the page right now.")
        if result.get("stale"):
            lines.append("  (stale cache served — see --json for cache_error)")
        elif result.get("cached"):
            lines.append("  (cached reading — see --json for cache_age_seconds)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nf-innovation-hub programs",
        "Hub programs with apply links",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nf_programs_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result, failure = _run(ctx, lambda store: store.programs())
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Hub programs: {result['count']} · fetched {result['fetched_at']}"]
        for program in result.get("programs") or []:
            lines.append(f"  {program['name']} — {program['url']}")
            if program.get("excerpt"):
                lines.append(f"      {program['excerpt']}")
            lines.append(
                f"      apply: {program.get('apply_url') or '— none found —'}"
            )
        if not result.get("programs"):
            lines.append("  No program pages found in wp-json pages right now.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nf-innovation-hub contact",
        "Hub hours, phone, address, department contacts and form categories",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nf_contact_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result, failure = _run(ctx, lambda store: store.contact())
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Hub contact (parsed live from /contact/, fetched {result['fetched_at']}):",
            f"  hours: {result.get('hours') or '—'}",
            f"  phone: {result.get('phone') or '—'}",
            f"  address: {result.get('address') or '—'}",
            "  departments:",
        ]
        for dept in result.get("departments") or []:
            role = f" — {dept['role']}" if dept.get("role") else ""
            email = dept.get("email") or "—"
            lines.append(f"    {dept['name']}{role}: {email}")
        if not result.get("departments"):
            lines.append("    (none parsed)")
        categories = result.get("form_categories") or []
        lines.append(f"  form categories: {', '.join(categories) or '—'}")
        socials = result.get("socials") or []
        lines.append(
            "  socials: "
            + (", ".join(f"{s.get('network') or 'link'} {s['url']}" for s in socials) or "—")
        )
        lines.append("  Contacting the Hub happens on the Hub site — this tool is read-only.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nf-innovation-hub tour",
        "Tour spaces, time options and form fields (read-only)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nf_tour_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result, failure = _run(ctx, lambda store: store.tour())
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Book a tour: {result['booking_url']} (fetched {result['fetched_at']})",
            f"  spaces: {', '.join(result.get('spaces') or []) or '—'}",
            f"  preferred time: {', '.join(result.get('preferred_time_options') or []) or '—'}",
            "  form fields:",
        ]
        for field in result.get("form_fields") or []:
            req = " *" if field.get("required") else ""
            opts = ""
            if field.get("options"):
                opts = f" [{', '.join(field['options'])}]"
            lines.append(
                f"    {field.get('label') or field.get('name') or field.get('type')}{req}"
                f" ({field.get('type')}){opts}"
            )
        if not result.get("form_fields"):
            lines.append("    (none parsed)")
        lines.append("  Booking happens on the Hub site — this tool never submits the form.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nf-innovation-hub news",
        "Latest Hub media-article posts",
        arguments=(
            CliArgument("--limit", f"Maximum posts (1-{MAX_NEWS_LIMIT})", kind=int, default=DEFAULT_NEWS_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nf_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        limit, problem = _limit_arg(args, default=DEFAULT_NEWS_LIMIT, maximum=MAX_NEWS_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        result, failure = _run(ctx, lambda store: store.news(limit=limit))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Hub news: {result['count']} article(s) · fetched {result['fetched_at']}"]
        for item in result.get("news") or []:
            lines.append(f"  [{item.get('date') or '—'}] {item['title']}")
            if item.get("excerpt"):
                lines.append(f"      {item['excerpt']}")
            lines.append(f"      {item['link']}")
        if not result.get("news"):
            lines.append("  No media-article posts returned.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nf-innovation-hub updates",
        "Digest: next 3 events + latest 3 news",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nf_updates_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result, failure = _run(ctx, lambda store: store.updates())
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Hub updates (fetched {result['fetched_at']}):"]
        lines.append("  Next events:")
        for event in result.get("next_events") or []:
            when = event.get("starts_at") or event.get("date_label") or "—"
            lines.append(f"    [{when}] {event['title']} — {event.get('url') or '—'}")
        if not result.get("next_events"):
            lines.append("    (none)")
        lines.append("  Latest news:")
        for item in result.get("latest_news") or []:
            lines.append(f"    [{item.get('date') or '—'}] {item['title']} — {item['link']}")
        if not result.get("latest_news"):
            lines.append("    (none)")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nf-innovation-hub search",
        "Search the Hub site via wp-json",
        arguments=(
            CliArgument("query", "Site search terms", optional=True),
            CliArgument("--limit", f"Maximum results (1-{MAX_SEARCH_LIMIT})", kind=int, default=DEFAULT_SEARCH_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nf_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return CliResult("✗ query is required.", 1)
        limit, problem = _limit_arg(args, default=DEFAULT_SEARCH_LIMIT, maximum=MAX_SEARCH_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        result, failure = _run(ctx, lambda store: store.search(str(query), limit=limit))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Hub search {result['query']!r}: {result['count']} result(s) · fetched {result['fetched_at']}"]
        for item in result.get("results") or []:
            kind = item.get("subtype") or item.get("type") or "—"
            lines.append(f"  {item['title']} ({kind}) — {item['url']}")
        if not result.get("results"):
            lines.append("  No results.")
        return CliResult("\n".join(lines))
