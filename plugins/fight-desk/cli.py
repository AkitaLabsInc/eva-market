"""CLI for ``eva fight status|events|card|news|wrestler|promotions``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_DAYS,
    DEFAULT_LIMIT,
    MAX_DAYS,
    MAX_LIMIT,
    NEWS_DEFAULT_LIMIT,
    NEWS_MAX_LIMIT,
    PROMOTIONS,
    WRESTLER_DEFAULT_LIMIT,
    WRESTLER_MAX_LIMIT,
    WRESTLING_PROMOTIONS,
    FightError,
    FightStore,
)

ROOT_HELP = (
    "Usage: eva fight status [--json]\n"
    "       eva fight events [--promotion ufc|wwe|aew|tna|all] [--from-date YYYY-MM-DD]\n"
    "                        [--to-date YYYY-MM-DD] [--days N] [--limit N] [--json]\n"
    "       eva fight card --promotion ufc|wwe|aew|tna --event TEXT [--json]\n"
    "       eva fight news [--promotion ufc|wwe|aew|tna|all] [--limit N] [--json]\n"
    "       eva fight wrestler --promotion wwe|aew|tna [--query TEXT | --slug SLUG]\n"
    "                          [--limit N] [--json]\n"
    "       eva fight promotions [--json]\n"
    "\n"
    "  status      Sources, host note, coverage, limits and caveats (no network)\n"
    "  events      Dated UFC + WWE/AEW/TNA event listings for a date window\n"
    "  card        UFC card (bouts/fighters) or wrestling event listing\n"
    "  news        UFC news (ESPN) + WWE/AEW/TNA editorial posts\n"
    "  wrestler    Wrestling profile with stats and recent indexed matches\n"
    "  promotions  Covered promotions and official links (no network)\n"
    "\n"
    "UFC data is keyless ESPN; WWE/AEW/TNA data is the unofficial keyless smackdownonyou.com\n"
    "API (may change). Boxing is not covered — use `eva boxing ...`. Cards change and\n"
    "results may be provisional; verify with the promotion before acting.\n"
)

PROMO_CHOICES = tuple(PROMOTIONS) + ("all",)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _line_event(event: Mapping[str, Any]) -> str:
    promotion = str(event.get("promotion") or "?").upper()
    date = event.get("date") or "date?"
    name = event.get("name") or "(unnamed event)"
    where_bits = [bit for bit in (event.get("venue"), event.get("city"), event.get("country")) if bit]
    where = f" — {', '.join(where_bits)}" if where_bits else ""
    status = f" · {event['status']}" if event.get("status") else ""
    stale = " · stale listing" if event.get("stale") else ""
    line = f"  [{promotion}] {date} {name}{where}{status}{stale}"
    if event.get("url"):
        line += f"\n      {event['url']}"
    return line


def register(plugin) -> None:
    @plugin.cli_command("fight", "UFC + WWE/AEW/TNA events, cards, news and wrestler profiles")
    def fight_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "fight status",
        "fight-desk sources, coverage, limits and caveats (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def fight_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FightStore(ctx.services).status()
        except FightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fight status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        espn = result["sources"]["espn_ufc"]
        smack = result["sources"]["smackdownonyou"]
        limits = result["limits"]
        lines = [
            f"Fight Desk: {result['source']} · verified {result['verified_at']} · timeout {result['timeout_seconds']:.0f}s",
            f"  ESPN UFC (keyless): {espn['base_url']}",
            f"    host note: site.api.espn.com returned HTTP 403 from this host; site.web.api.espn.com returned HTTP 200 (same path).",
            f"  smackdownonyou (keyless, unofficial): {smack['base_url']} · OpenAPI {smack['openapi_url']}",
            f"  coverage: {', '.join(result['coverage']['promotions'])} · boxing: not covered (use boxing-desk)",
            f"  limits: events days {limits['events']['days_default']} (max {limits['events']['days_max']}), "
            f"limit {limits['events']['limit_default']}/{limits['events']['limit_max']} · "
            f"news {limits['news']['limit_default']}/{limits['news']['limit_max']} · "
            f"wrestler matches {limits['wrestler']['limit_default']}/{limits['wrestler']['limit_max']}",
            f"  caveats: cards change; results provisional; smackdownonyou is third-party and may change; wrestling event detail has no match card.",
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "fight events",
        "Dated UFC + WWE/AEW/TNA event listings",
        arguments=(
            CliArgument("--promotion", "Promotion filter", choices=PROMO_CHOICES, default="all"),
            CliArgument("--from-date", "Start date YYYY-MM-DD (default today UTC)"),
            CliArgument("--to-date", "End date YYYY-MM-DD (default from_date + days)"),
            CliArgument("--days", f"Window length in days (1-{MAX_DAYS})", kind=int, default=DEFAULT_DAYS),
            CliArgument("--limit", f"Maximum events (1-{MAX_LIMIT})", kind=int, default=DEFAULT_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fight_events_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FightStore(ctx.services).events(
                args.get("promotion") or "all",
                from_date=args.get("from_date"),
                to_date=args.get("to_date"),
                days=args.get("days") if args.get("days") is not None else DEFAULT_DAYS,
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_LIMIT,
            )
        except FightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fight events failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Fight events [{result['promotion']}]: {result['count']} of {result['total']} "
            f"({result['from_date']} → {result['to_date']}) — fetched {result['fetched_at']}"
        ]
        for event in result.get("events") or []:
            lines.append(_line_event(event))
        if not result.get("events"):
            lines.append("  No events matched this window/promotion; widen --days or try --promotion all.")
        lines.append("")
        lines.append("Cards change and wrestling listings are third-party; confirm with the promotion's official page.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "fight card",
        "UFC card or wrestling event listing",
        arguments=(
            CliArgument("--promotion", "Promotion", choices=PROMOTIONS),
            CliArgument("--event", "UFC event id/name substring, or wrestling slug/title substring"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fight_card_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        promotion = args.get("promotion")
        event = args.get("event")
        if not promotion:
            return CliResult("✗ --promotion is required (ufc, wwe, aew or tna).", 1)
        if not event:
            return CliResult("✗ --event is required (event id, slug, or name substring).", 1)
        try:
            result = FightStore(ctx.services).card(str(promotion), str(event))
        except FightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fight card failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        ev = result["event"]
        lines = [f"Fight card [{str(result['promotion']).upper()}]: {ev.get('name') or '(unnamed)'}"]
        meta_bits = [bit for bit in (ev.get("date"), ev.get("start_utc"), ev.get("venue"), ev.get("city"), ev.get("country")) if bit]
        if meta_bits:
            lines.append(f"  {' · '.join(str(bit) for bit in meta_bits)}")
        if ev.get("time_label"):
            lines.append(f"  time: {ev['time_label']} ({ev.get('time_context') or 'as listed by the organizer'})")
        if ev.get("status"):
            lines.append(f"  status: {ev['status']}" + (" · stale listing" if ev.get("stale") else ""))
        if ev.get("url"):
            lines.append(f"  listing: {ev['url']}")
        if ev.get("official_url"):
            lines.append(f"  official: {ev['official_url']}")
        if result.get("match_note"):
            lines.append(f"  match: {result['match_note']}")
        if result.get("matches_available"):
            lines.append(f"  bouts: {result.get('bout_count', 0)}")
            for bout in result.get("bouts") or []:
                fighters = bout.get("fighters") or []
                names = " vs ".join(
                    f"{fighter.get('name')} ({fighter.get('record') or 'record n/a'})" for fighter in fighters
                ) or "fighters TBD"
                tags = []
                if bout.get("weight_class"):
                    tags.append(str(bout["weight_class"]))
                if bout.get("main_event"):
                    tags.append("main event")
                tag = f"[{' · '.join(tags)}] " if tags else ""
                line = f"    {bout.get('order', '?')}. {tag}{names}"
                if bout.get("status"):
                    line += f" — {bout['status']}"
                if bout.get("result"):
                    line += f" (winner: {bout['result']})"
                lines.append(line)
        else:
            lines.append("  bouts: not provided by the smackdownonyou event detail endpoint (matches_available=false).")
            lines.append("  See the listing or official page for the announced card; cards are subject to change.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "fight news",
        "UFC news + WWE/AEW/TNA editorial posts",
        arguments=(
            CliArgument("--promotion", "Promotion filter", choices=PROMO_CHOICES, default="all"),
            CliArgument("--limit", f"Maximum items (1-{NEWS_MAX_LIMIT})", kind=int, default=NEWS_DEFAULT_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fight_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FightStore(ctx.services).news(
                args.get("promotion") or "all",
                limit=args.get("limit") if args.get("limit") is not None else NEWS_DEFAULT_LIMIT,
            )
        except FightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fight news failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Fight news [{result['promotion']}]: {result['count']} of {result['total']} — fetched {result['fetched_at']}"
        ]
        for item in result.get("news") or []:
            line = f"  [{str(item.get('promotion') or '?').upper()}] {item.get('date') or 'date?'} — {item.get('title')}"
            if item.get("summary_short"):
                line += f"\n      {item['summary_short']}"
            if item.get("url"):
                line += f"\n      {item['url']}"
            lines.append(line)
        if not result.get("news"):
            lines.append("  No news items returned.")
        lines.append("")
        lines.append("UFC items are ESPN headlines; wrestling items are third-party editorial posts, not official announcements.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "fight wrestler",
        "Wrestler profile, stats and recent indexed matches",
        arguments=(
            CliArgument("--promotion", "Wrestling promotion", choices=WRESTLING_PROMOTIONS, default="wwe"),
            CliArgument("--query", "Wrestler name search text"),
            CliArgument("--slug", "Exact wrestler slug"),
            CliArgument("--limit", f"Recent matches (1-{WRESTLER_MAX_LIMIT})", kind=int, default=WRESTLER_DEFAULT_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fight_wrestler_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FightStore(ctx.services).wrestler(
                args.get("promotion") or "wwe",
                query=args.get("query"),
                slug=args.get("slug"),
                limit=args.get("limit") if args.get("limit") is not None else WRESTLER_DEFAULT_LIMIT,
            )
        except FightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fight wrestler failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        profile = result["wrestler"]
        lines = [
            f"{profile['name']}" + (f" — {profile['nickname']}" if profile.get("nickname") else "")
            + f" [{str(result['promotion']).upper()}]",
        ]
        if profile.get("legacy_promotion") or profile.get("current_promotions"):
            lines.append(
                f"  legacy label: {profile.get('legacy_promotion') or '—'} · current: {', '.join(profile.get('current_promotions') or []) or '—'}"
            )
        if profile.get("profile_url"):
            lines.append(f"  profile: {profile['profile_url']}")
        stats = profile.get("stats")
        if stats:
            lines.append(
                f"  stats ({stats.get('scope', 'indexed_matches')}): {stats.get('total', 0)} matches · "
                f"{stats.get('wins', 0)}W-{stats.get('losses', 0)}L-{stats.get('draws', 0)}D"
            )
        matches = profile.get("recent_matches") or []
        lines.append(f"  recent indexed matches: {len(matches)} of {profile.get('matches_total', len(matches))}")
        for match in matches:
            bits = [bit for bit in (match.get("date"), match.get("event"), match.get("opponents")) if bit]
            line = f"    - {' · '.join(str(bit) for bit in bits)}"
            if match.get("result"):
                line += f" → {match['result']}"
            lines.append(line)
        if result.get("matched_by") and result.get("query"):
            lines.append(f"  matched by: {result['matched_by']} (promotion filter matches historic promotions too)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "fight promotions",
        "Covered promotions and official links (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def fight_promotions_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FightStore(ctx.services).promotions()
        except FightError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"fight promotions failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = ["Fight Desk promotions:"]
        for item in result.get("promotions") or []:
            lines.append(f"  [{item['slug']}] {item.get('name')} — {item.get('full_name')} · {item.get('source')}")
            lines.append(f"      official: {item.get('official_url')} · events: {item.get('events_url')}")
        for item in result.get("not_covered") or []:
            lines.append(f"  not covered: {item.get('name')} — {item.get('note')}")
        return CliResult("\n".join(lines))
