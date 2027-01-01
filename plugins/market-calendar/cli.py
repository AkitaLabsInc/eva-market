"""CLI handlers for ``eva mkt-calendar agenda | fomc | releases | earnings | dividends | reminders``."""

from __future__ import annotations

from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult, ToolError

from .tools import (
    AgendaParams,
    DividendsParams,
    EarningsParams,
    FomcParams,
    ReleasesParams,
    RemindersParams,
    handle_agenda,
    handle_dividends,
    handle_earnings,
    handle_fomc,
    handle_releases,
    handle_reminders,
)

ROOT_HELP = (
    "Usage: eva mkt-calendar agenda [--start DATE] [--days N] [--include LIST]\n"
    "       eva mkt-calendar fomc [--lookahead-days N] [--lookback-days N]\n"
    "       eva mkt-calendar releases [--start DATE] [--end DATE] [--days-ahead N] [--release NAME]\n"
    "       eva mkt-calendar earnings [--start DATE] [--end DATE] [--days-ahead N] [--symbol SYM]\n"
    "       eva mkt-calendar dividends [--start DATE] [--end DATE] [--days-ahead N] [--symbol SYM] [--no-yield]\n"
    "       eva mkt-calendar reminders [list|create|delete] [--kind fomc|earnings|custom] ...\n"
    "  agenda     Merged upcoming window: FOMC + US macro releases + Nasdaq earnings + dividends by day\n"
    "  fomc       Federal Reserve FOMC meeting dates with statement/minutes notes\n"
    "  releases   FRED US macro release calendar (needs EVA_FINANCE_FRED_API_KEY)\n"
    "  earnings   Nasdaq earnings calendar for a date range\n"
    "  dividends  Nasdaq dividend calendar for a date range (yield via per-symbol lookup)\n"
    "  reminders  List, create or delete one-shot Eva cron reminders"
)

_MAX_EVENTS_PER_CATEGORY = 5
_MAX_LINES = 140


def _redacted(ctx: CliContext, text: str) -> str:
    redaction = getattr(ctx.services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(str(text))
        except Exception:
            return str(text)
    return str(text)


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _run(ctx: CliContext, params_cls, kwargs: dict[str, Any], handler) -> dict[str, Any] | CliResult:
    try:
        params = params_cls(**kwargs)
    except Exception as exc:  # noqa: BLE001 - pydantic validation boundary
        return CliResult(_redacted(ctx, f"Invalid arguments: {exc}"), 1)
    try:
        result = handler(ctx.services, params)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(_redacted(ctx, f"Request failed ({type(exc).__name__})."), 1)
    if isinstance(result, ToolError):
        return CliResult(_redacted(ctx, result.message), 1)
    if not isinstance(result, dict):
        return CliResult("Unexpected result from the calendar service.", 1)
    return result


def _fmt_money(value: Any) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    for threshold, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(number) >= threshold:
            return f"${number / threshold:.2f}{suffix}"
    return f"${number:,.2f}"


def _fmt_num(value: Any, places: int = 2) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{places}f}"
    except (TypeError, ValueError):
        return str(value)


def _source_line(sources: Mapping[str, Any]) -> str:
    parts = []
    for name, entry in sources.items():
        status = entry.get("status")
        if status == "ok":
            parts.append(f"{name} ok ({entry.get('count', 0)})")
        elif status == "partial":
            parts.append(f"{name} partial ({entry.get('count', 0)})")
        else:
            reason = entry.get("reason") or status
            parts.append(f"{name} {status} ({reason})")
    return "Sources: " + ", ".join(parts) if parts else "Sources: none"


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def agenda(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    out = _run(
        ctx,
        AgendaParams,
        {
            "start": _clean(args.get("start")),
            "days": args.get("days"),
            "include": _clean(args.get("include")),
        },
        handle_agenda,
    )
    if isinstance(out, CliResult):
        return out
    window = out.get("window") or {}
    lines = [
        f"Market agenda — {window.get('start')} → {window.get('end')} "
        f"({window.get('days')} days), as of {out.get('as_of')}",
        _source_line(out.get("sources") or {}),
        "",
    ]
    days = out.get("days") or []
    if not days:
        lines.append("No calendar events in this window.")
    truncated = False
    for day in days:
        if len(lines) >= _MAX_LINES:
            truncated = True
            break
        counts = day.get("counts") or {}
        summary = ", ".join(
            f"{name} {counts.get(name, 0)}"
            for name in ("fomc", "releases", "earnings", "dividends")
            if counts.get(name)
        )
        lines.append(f"{day.get('weekday')} {day.get('date')} — {day.get('event_count')} event(s){' (' + summary + ')' if summary else ''}")
        grouped: dict[str, list[dict[str, Any]]] = {}
        for event in day.get("events") or []:
            grouped.setdefault(str(event.get("category")), []).append(event)
        for category in ("fomc", "releases", "earnings", "dividends"):
            events = grouped.get(category) or []
            show = events[:_MAX_EVENTS_PER_CATEGORY] if category in ("earnings", "dividends") else events
            for event in show:
                if len(lines) >= _MAX_LINES:
                    truncated = True
                    break
                extra = ""
                if category == "earnings":
                    bits = []
                    if event.get("time_of_day"):
                        bits.append(str(event["time_of_day"]))
                    if event.get("eps_forecast") is not None:
                        bits.append(f"EPS est {_fmt_num(event['eps_forecast'])}")
                    if event.get("market_cap") is not None:
                        bits.append(f"mkt cap {_fmt_money(event['market_cap'])}")
                    extra = f" — {', '.join(bits)}" if bits else ""
                elif category == "dividends":
                    bits = []
                    if event.get("dividend") is not None:
                        bits.append(f"${_fmt_num(event['dividend'], 4).rstrip('0').rstrip('.')}")
                    if event.get("pay_date"):
                        bits.append(f"pay {event['pay_date']}")
                    extra = f" — {', '.join(bits)}" if bits else ""
                elif category == "fomc":
                    bits = []
                    if event.get("sep"):
                        bits.append("SEP")
                    if event.get("status"):
                        bits.append(str(event["status"]))
                    extra = f" — {', '.join(bits)}" if bits else ""
                lines.append(f"  [{category}] {event.get('title')}{extra}")
            if category in ("earnings", "dividends") and len(events) > len(show):
                lines.append(f"  ... +{len(events) - len(show)} more {category}")
        lines.append("")
    if truncated:
        lines.append("(output truncated; use the calendar_agenda tool for the complete JSON)")
    counts = out.get("counts") or {}
    lines.append(
        "Totals: "
        + ", ".join(
            f"{name} {counts.get(name, 0)}"
            for name in ("fomc", "releases", "earnings", "dividends")
        )
        + f", all {counts.get('total', 0)}"
    )
    for note in out.get("notes") or []:
        lines.append(f"Note: {note}")
    return CliResult("\n".join(lines).rstrip(), 0)


def fomc(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    out = _run(
        ctx,
        FomcParams,
        {
            "lookahead_days": args.get("lookahead_days"),
            "lookback_days": args.get("lookback_days"),
        },
        handle_fomc,
    )
    if isinstance(out, CliResult):
        return out
    window = out.get("window") or {}
    lines = [
        f"FOMC meetings — {window.get('start')} → {window.get('end')} (as of {out.get('as_of')})",
        f"Source: {out.get('source_name')} ({out.get('source_url')})",
    ]
    next_meeting = out.get("next_meeting")
    if next_meeting:
        lines.append(
            f"Next: {next_meeting.get('label')} ({next_meeting.get('status')}, "
            f"in {next_meeting.get('days_until')} day(s) to statement day)"
        )
    lines.append("")
    meetings = out.get("meetings") or []
    if not meetings:
        lines.append("No FOMC meetings in this window.")
    for meeting in meetings:
        bits = [meeting.get("status") or ""]
        if meeting.get("sep"):
            bits.append("SEP")
        statement = "statement yes" if meeting.get("statement_available") else "statement no"
        minutes = "minutes yes" if meeting.get("minutes_available") else "minutes no"
        if meeting.get("minutes_released"):
            minutes += f" (released {meeting['minutes_released']})"
        lines.append(
            f"{meeting.get('start_date')}..{meeting.get('end_date')}  {meeting.get('label')}  "
            f"[{' / '.join(bits)}; {statement}; {minutes}]"
        )
        if meeting.get("note"):
            lines.append(f"    note: {meeting['note']}")
        if meeting.get("statement_url"):
            lines.append(f"    statement: {meeting['statement_url']}")
        if meeting.get("minutes_url"):
            lines.append(f"    minutes: {meeting['minutes_url']}")
    lines.append("")
    lines.append(
        f"{out.get('upcoming_count', 0)} upcoming / {out.get('past_count', 0)} past in window "
        f"({out.get('count', 0)} total)"
    )
    for note in out.get("notes") or []:
        lines.append(f"Note: {note}")
    return CliResult("\n".join(lines).rstrip(), 0)


def releases(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    out = _run(
        ctx,
        ReleasesParams,
        {
            "start": _clean(args.get("start")),
            "end": _clean(args.get("end")),
            "days_ahead": args.get("days_ahead"),
            "days_back": args.get("days_back"),
            "release": _clean(args.get("release")),
            "limit": args.get("limit"),
        },
        handle_releases,
    )
    if isinstance(out, CliResult):
        return out
    window = out.get("window") or {}
    lines = [
        f"US macro releases — {window.get('start')} → {window.get('end')} (as of {out.get('as_of')})",
        f"Source: {out.get('source_name')}",
    ]
    filt = out.get("filter") or {}
    if filt.get("release"):
        lines.append(f"Filter: {filt.get('release')}")
    lines.append("")
    rows = out.get("releases") or []
    if not rows:
        lines.append("No releases matched.")
    for row in rows:
        label = (row.get("label") or "").ljust(8)
        lines.append(
            f"{row.get('date')}  {label} {row.get('release_name')}  "
            f"(release_id {row.get('release_id')}, {row.get('days_until')}d)"
        )
    if out.get("truncated"):
        lines.append(f"... showing {out.get('returned')} of {out.get('count')}")
    for note in out.get("notes") or []:
        lines.append(f"Note: {note}")
    return CliResult("\n".join(lines).rstrip(), 0)


def earnings(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    out = _run(
        ctx,
        EarningsParams,
        {
            "start": _clean(args.get("start")),
            "end": _clean(args.get("end")),
            "days_ahead": args.get("days_ahead"),
            "symbol": _clean(args.get("symbol")),
            "limit": args.get("limit"),
        },
        handle_earnings,
    )
    if isinstance(out, CliResult):
        return out
    window = out.get("window") or {}
    lines = [
        f"Nasdaq earnings — {window.get('start')} → {window.get('end')} "
        f"({window.get('days')} day(s)), as of {out.get('as_of')}",
        f"Source: {out.get('source_name')}",
    ]
    if out.get("symbol"):
        lines.append(f"Symbol: {out.get('symbol')}")
    lines.append("")
    rows = out.get("earnings") or []
    if not rows:
        lines.append("No earnings listed.")
    for row in rows[:60]:
        when = row.get("time_of_day") or "time n/a"
        eps = _fmt_num(row.get("eps_forecast")) if row.get("eps_forecast") is not None else "n/a"
        lines.append(
            f"{row.get('date')}  {str(row.get('symbol')):<6} {str(row.get('name'))[:38]:<38} "
            f"{when:<13} EPS {eps:>8}  cap {_fmt_money(row.get('market_cap'))}"
        )
    if len(rows) > 60:
        lines.append(f"... {len(rows) - 60} more row(s); use the calendar_earnings tool for all.")
    if out.get("truncated"):
        lines.append(f"... showing {out.get('returned')} of {out.get('count')}")
    for err in out.get("errors") or []:
        lines.append(f"Unavailable {err.get('date')}: {err.get('message')}")
    for note in out.get("notes") or []:
        lines.append(f"Note: {note}")
    return CliResult("\n".join(lines).rstrip(), 0)


def dividends(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    include_yield = False if args.get("no_yield") else None
    out = _run(
        ctx,
        DividendsParams,
        {
            "start": _clean(args.get("start")),
            "end": _clean(args.get("end")),
            "days_ahead": args.get("days_ahead"),
            "symbol": _clean(args.get("symbol")),
            "include_yield": include_yield,
            "limit": args.get("limit"),
        },
        handle_dividends,
    )
    if isinstance(out, CliResult):
        return out
    window = out.get("window") or {}
    lines = [
        f"Nasdaq dividends — {window.get('start')} → {window.get('end')} "
        f"({window.get('days')} day(s)), as of {out.get('as_of')}",
        f"Source: {out.get('source_name')}",
    ]
    if out.get("symbol"):
        lines.append(f"Symbol: {out.get('symbol')}")
    lines.append("")
    rows = out.get("dividends") or []
    if not rows:
        lines.append("No dividends listed.")
    for row in rows[:60]:
        amount = row.get("dividend")
        amount_text = _fmt_num(amount, 4).rstrip("0").rstrip(".") if amount is not None else "—"
        yield_value = row.get("yield")
        yield_text = f"{_fmt_num(yield_value)}%" if yield_value is not None else "—"
        lines.append(
            f"{row.get('date')}  {str(row.get('symbol')):<6} {str(row.get('name'))[:34]:<34} "
            f"div ${amount_text:<8} pay {str(row.get('pay_date') or '—'):<10} yield {yield_text}"
        )
    if len(rows) > 60:
        lines.append(f"... {len(rows) - 60} more row(s); use the calendar_dividends tool for all.")
    if out.get("truncated"):
        lines.append(f"... showing {out.get('returned')} of {out.get('count')}")
    lookups = out.get("yield_lookups") or {}
    if lookups.get("enabled"):
        lines.append(
            f"Yield lookups: {lookups.get('looked_up', 0)} fetched, "
            f"{lookups.get('available', 0)} rows with yield, "
            f"{lookups.get('errors', 0)} errors (limit {lookups.get('lookup_limit', 0)} symbols)"
        )
    for err in out.get("errors") or []:
        lines.append(f"Unavailable {err.get('date')}: {err.get('message')}")
    for note in out.get("notes") or []:
        lines.append(f"Note: {note}")
    return CliResult("\n".join(lines).rstrip(), 0)


def reminders(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    action = _clean(args.get("action")) or "list"
    out = _run(
        ctx,
        RemindersParams,
        {
            "action": action,
            "kind": _clean(args.get("kind")),
            "symbol": _clean(args.get("symbol")),
            "date": _clean(args.get("date")),
            "time": _clean(args.get("time")),
            "title": _clean(args.get("title")),
            "minutes_before": args.get("minutes_before"),
            "reminder_id": _clean(args.get("id")),
            "deliver": _clean(args.get("deliver")),
            "days_ahead": args.get("days_ahead"),
        },
        handle_reminders,
    )
    if isinstance(out, CliResult):
        return out
    if action == "create":
        reminder = out.get("reminder") or {}
        lines = [
            f"Created reminder {reminder.get('job_id')}: {reminder.get('title')}",
            f"  When: {reminder.get('event_date')} {reminder.get('event_time')} "
            f"({reminder.get('timezone')})",
            f"  Cron: {reminder.get('schedule')} | state {reminder.get('state')} | "
            f"next {reminder.get('next_run_at')} | deliver {reminder.get('deliver')}",
            f"  Job name: {reminder.get('name')}",
        ]
        for note in out.get("notes") or []:
            lines.append(f"Note: {note}")
        return CliResult("\n".join(lines), 0)
    if action == "delete":
        reminder = out.get("reminder") or {}
        return CliResult(
            f"Deleted reminder {reminder.get('job_id')}: {reminder.get('title')}", 0
        )
    rows = out.get("reminders") or []
    if not rows:
        return CliResult(
            "No market-calendar reminders. Create one with "
            "`eva mkt-calendar reminders create --kind fomc`.",
            0,
        )
    lines = [f"Market-calendar reminders ({out.get('count', len(rows))}):", ""]
    for row in rows:
        lines.append(
            f"{row.get('job_id')}  {str(row.get('state') or ''):<10} "
            f"next {row.get('next_run_at') or '—'}  [{row.get('kind')}] {row.get('title')}"
        )
        if row.get("symbol"):
            lines.append(f"    symbol {row.get('symbol')}  event {row.get('event_date')} {row.get('event_time')}")
        lines.append(f"    name: {row.get('name')}  deliver: {row.get('deliver')}")
    for note in out.get("notes") or []:
        lines.append(f"Note: {note}")
    return CliResult("\n".join(lines), 0)
