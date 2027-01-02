"""CLI for ``eva boxing status|schedule|results|boxer``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_DAYS,
    DEFAULT_LIMIT,
    DEFAULT_WHEN,
    MAX_DAYS,
    MAX_LIMIT,
    MIN_DAYS,
    WHEN_VALUES,
    BoxingError,
    BoxingStore,
)

ROOT_HELP = (
    "Usage: eva boxing status [--json]\n"
    "       eva boxing schedule [--when today|tonight|weekend|30d] [--country US]\n"
    "                           [--division hea] [--limit N] [--json]\n"
    "       eva boxing results [--days N] [--country US] [--division hea]\n"
    "                          [--limit N] [--json]\n"
    "       eva boxing boxer [--query TEXT | --id ID] [--limit N] [--json]\n"
    "\n"
    "  status    Boxerbook source, key readiness, limits and caveats (no network)\n"
    "  schedule  Upcoming boxing cards (when=today|tonight|weekend|30d; UTC start times)\n"
    "  results   Completed bouts from the last 1-14 days with sources/confirmation\n"
    "  boxer     Boxer search (keyless basic fields); full card by id/slug needs a key\n"
    "\n"
    "Boxerbook is keyless for schedule, results and name search (60 req/min and 50/day per\n"
    "IP). A free API key (setting boxerbook_api_key or env BOXERBOOK_API_KEY) unlocks boxer\n"
    "lookups by id/slug (nickname, stance, height, reach, rating). Sanctioning bodies vary,\n"
    "records may lag and nothing here is betting advice.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _fighters_text(fighters: list[dict[str, Any]]) -> str:
    parts = []
    for fighter in fighters or []:
        name = fighter.get("name") or "?"
        record = fighter.get("record")
        parts.append(f"{name} ({record})" if record else name)
    return " vs ".join(parts) if parts else "fighters TBA"


def _bout_meta(bout: Mapping[str, Any]) -> str:
    bits: list[str] = []
    if bout.get("title"):
        bits.append(str(bout["title"]))
    weight = bout.get("weight_class") or bout.get("division")
    if weight:
        bits.append(str(weight))
    if bout.get("scheduled_rounds"):
        bits.append(f"{bout['scheduled_rounds']} rounds")
    if bout.get("main_event"):
        bits.append("main event")
    return " · ".join(bits)


def _where(bout: Mapping[str, Any]) -> str:
    return ", ".join(str(x) for x in (bout.get("venue"), bout.get("city"), bout.get("country")) if x)


def register(plugin) -> None:
    @plugin.cli_command("boxing", "Boxing schedule, results and boxer profiles via Boxerbook")
    def boxing_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "boxing status",
        "Boxerbook source, key readiness, limits and caveats (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def boxing_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BoxingStore(ctx.services).status()
        except BoxingError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"boxing status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        auth = result["auth"]
        if auth["key_configured"]:
            key_line = f"API key configured ({auth['source']}) — boxer lookup by id/slug enabled"
        else:
            key_line = (
                "no API key — keyless schedule, results and name search only (boxer lookup by id/slug "
                f"returns key_required; free key: {auth['free_key_url']})"
            )
        limits = result["limits"]
        lines = [
            f"Boxing Desk: {result['source']} · verified {result['verified_at']} · timeout {result['timeout_seconds']:.0f}s",
            f"  base: {result['base_url']} · openapi: {result['docs']['openapi']}",
            f"  auth: {key_line} · setting {auth['setting']} · env {', '.join(auth['env_names'])}",
            f"  rate limits: keyless 60 req/min and 50/day per IP · lists <=50 rows · window cap 400 bouts (truncated) · "
            f"keyed free plan is personal/testing only",
            f"  schedule: when {', '.join(limits['schedule']['when'])} · limit {limits['schedule']['limit_default']}/{limits['schedule']['limit_max']}",
            f"  results: days {limits['results']['days_min']}-{limits['results']['days_max']} (default {limits['results']['days_default']}) · "
            f"limit {limits['results']['limit_default']}/{limits['results']['limit_max']}",
            f"  caveats: sanctioning bodies vary; records may lag; results carry confirmation status; "
            f"no arbitrary date ranges; not betting advice",
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "boxing schedule",
        "Upcoming boxing cards via Boxerbook",
        arguments=(
            CliArgument("--when", "Schedule window", choices=WHEN_VALUES, default=DEFAULT_WHEN),
            CliArgument("--country", "ISO 3166-1 alpha-2 country code (e.g. US, GB)"),
            CliArgument("--division", "Boxerbook division code (e.g. hea, wel, w_fea)"),
            CliArgument("--limit", f"Maximum bouts (1-{MAX_LIMIT})", kind=int, default=DEFAULT_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def boxing_schedule_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BoxingStore(ctx.services).schedule(
                args.get("when") or DEFAULT_WHEN,
                country=args.get("country"),
                division=args.get("division"),
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_LIMIT,
            )
        except BoxingError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"boxing schedule failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Boxing schedule [{result['when']}]: {result['count']} of {result['total_bouts']} bouts "
            f"({result.get('from') or '?'} → {result.get('to') or '?'}) — fetched {result['fetched_at']}"
            + (" · TRUNCATED (narrow with --country or --division)" if result.get("truncated") else "")
        ]
        for bout in result.get("bouts") or []:
            when_bits = " · ".join(str(x) for x in (bout.get("date"), bout.get("start_utc")) if x)
            meta = _bout_meta(bout)
            where = _where(bout)
            line = f"  {when_bits} {_fighters_text(bout.get('fighters') or [])}"
            if meta:
                line += f"\n      {meta}"
            if where:
                line += f" · {where}"
            if bout.get("broadcaster"):
                line += f" · TV: {bout['broadcaster']}"
            if bout.get("url"):
                line += f"\n      {bout['url']}"
            lines.append(line)
        if not result.get("bouts"):
            lines.append("  No upcoming bouts returned for this window/filter (try --when 30d).")
        lines.append("")
        lines.append("Times are UTC (start_utc); date is the local card date. Broadcasters and cards can change; not betting advice.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "boxing results",
        "Recent boxing results via Boxerbook",
        arguments=(
            CliArgument("--days", f"Days back 1-{MAX_DAYS} (default {DEFAULT_DAYS})", kind=int, default=DEFAULT_DAYS),
            CliArgument("--country", "ISO 3166-1 alpha-2 country code (e.g. US, GB)"),
            CliArgument("--division", "Boxerbook division code (e.g. hea, wel, w_fea)"),
            CliArgument("--limit", f"Maximum bouts (1-{MAX_LIMIT})", kind=int, default=DEFAULT_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def boxing_results_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = BoxingStore(ctx.services).results(
                args.get("days") if args.get("days") is not None else DEFAULT_DAYS,
                country=args.get("country"),
                division=args.get("division"),
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_LIMIT,
            )
        except BoxingError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"boxing results failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Boxing results [last {result['days']} day(s)]: {result['count']} of {result['total_results']} bouts "
            f"({result.get('from') or '?'} → {result.get('to') or '?'}) — fetched {result['fetched_at']}"
            + (" · TRUNCATED (narrow with --days/--country/--division)" if result.get("truncated") else "")
        ]
        for bout in result.get("bouts") or []:
            winner = bout.get("winner") or "result unknown"
            result_text = f" ({bout['result']})" if bout.get("result") else ""
            meta = _bout_meta(bout)
            line = f"  {bout.get('date') or 'date?'} {winner}{result_text} — {_fighters_text(bout.get('fighters') or [])}"
            if meta:
                line += f"\n      {meta}"
            if bout.get("confirmation"):
                line += f" · confirmation: {bout['confirmation']}"
            if bout.get("sources_total"):
                line += f" · {bout['sources_total']} source(s)"
            if bout.get("url"):
                line += f"\n      {bout['url']}"
            lines.append(line)
        if not result.get("bouts"):
            lines.append("  No completed bouts returned for this window/filter (try --days 14).")
        lines.append("")
        lines.append("Results are provisional until confirmed; confirmation reflects Boxerbook's source status. Not betting advice.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "boxing boxer",
        "Boxer search (keyless) or full boxer card (key required)",
        arguments=(
            CliArgument("--query", "Boxer name search text (2-80 chars)"),
            CliArgument("--id", "Boxerbook boxer id or slug (requires API key)"),
            CliArgument("--limit", f"Maximum search candidates (1-{MAX_LIMIT})", kind=int, default=DEFAULT_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def boxing_boxer_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        ident = args.get("id")
        if not query and not ident:
            return CliResult("✗ Provide --query NAME or --id ID.", 1)
        try:
            result = BoxingStore(ctx.services).boxer(
                query=query,
                id=ident,
                limit=args.get("limit") if args.get("limit") is not None else DEFAULT_LIMIT,
            )
        except BoxingError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"boxing boxer failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        boxer = result["boxer"]
        lines = [f"{boxer.get('name') or '(unknown)'}" + (f" — {boxer['nickname']}" if boxer.get("nickname") else "")]
        detail_bits = [
            ("record", boxer.get("record")),
            ("division", boxer.get("weight_class") or boxer.get("division")),
            ("country", boxer.get("country")),
            ("stance", boxer.get("stance")),
            ("height", boxer.get("height")),
            ("reach", boxer.get("reach")),
        ]
        rendered = [f"{label}: {value}" for label, value in detail_bits if value]
        if rendered:
            lines.append(f"  {' · '.join(rendered)}")
        if boxer.get("record_detail") and boxer["record_detail"].get("ko") is not None:
            lines.append(f"  knockouts: {boxer['record_detail']['ko']}")
        if boxer.get("next_fight"):
            nf = boxer["next_fight"]
            lines.append(
                f"  next fight: {nf.get('date') or 'date?'} vs {nf.get('opponent') or 'TBA'}"
                + (f" · {nf['url']}" if nf.get("url") else "")
            )
        if boxer.get("profile_url"):
            lines.append(f"  profile: {boxer['profile_url']}")
        lines.append(f"  matched by: {result.get('matched_by')} · {result.get('count', 1)} candidate(s)")
        if result.get("detail_limited"):
            lines.append("  limited: " + str(result.get("note")))
        else:
            candidates = result.get("candidates") or []
            if candidates:
                lines.append("  other matches:")
                for item in candidates:
                    if item.get("name") == boxer.get("name") and item.get("id") == boxer.get("id"):
                        continue
                    lines.append(
                        f"    - {item.get('name')} ({item.get('record') or 'record n/a'}) · {item.get('profile_url') or '—'}"
                    )
        return CliResult("\n".join(lines))
