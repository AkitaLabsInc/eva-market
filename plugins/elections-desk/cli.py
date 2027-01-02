"""CLI for ``eva elections status|list|voter-info|representatives``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ElectionsError, ElectionsStore

ROOT_HELP = (
    "Usage: eva elections status [--json]\n"
    "       eva elections list [--limit N] [--json]\n"
    "       eva elections voter-info --address ADDR [--election-id ID] [--json]\n"
    "       eva elections representatives --address ADDR [--json]\n"
    "Google Civic Information API v2. Requires google_civic_api_key or GOOGLE_CIVIC_API_KEY.\n"
    "Note: Google turned down the Representatives API on 2025-04-30; that command is legacy."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _int_or_none(value: Any) -> int | None:
    return int(value) if value is not None else None


def _guarded(command: str, fn) -> CliResult:
    try:
        return fn()
    except ElectionsError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary must not leak keys or tracebacks
        return CliResult(f"✗ {command} failed ({type(exc).__name__})", 1)


def _address_line(address: Any) -> str:
    if not isinstance(address, Mapping):
        return "—"
    return address.get("formatted") or "—"


def register(plugin) -> None:
    @plugin.cli_command("elections", "Google Civic Information API voter lookup")
    def elections_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "elections status", "Civic API status, key readiness and availability notes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def elections_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _guarded("elections status", lambda: _status(ctx, args))

    @plugin.cli_command(
        "elections list", "List available elections (limit 1-50)",
        arguments=(
            CliArgument("--limit", "Maximum elections (1-50, default 20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def elections_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _guarded("elections list", lambda: _list(ctx, args))

    @plugin.cli_command(
        "elections voter-info", "Polling places, early/mail voting and contests by address",
        arguments=(
            CliArgument("--address", "U.S. residential address"),
            CliArgument("--election-id", "Optional numeric election id from `elections list`"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def elections_voter_info_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _guarded("elections voter-info", lambda: _voter_info(ctx, args))

    @plugin.cli_command(
        "elections representatives", "Legacy officials lookup (API turned down 2025-04-30)",
        arguments=(
            CliArgument("--address", "U.S. residential address"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def elections_representatives_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _guarded("elections representatives", lambda: _representatives(ctx, args))


def _status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    result = ElectionsStore(ctx.services).status()
    if args.get("json"):
        return CliResult(_json(result))
    key_state = (
        f"configured ({result['key_source']})" if result["key_configured"] else "not configured"
    )
    return CliResult(
        f"Elections Desk: {result['api_base']} · key {key_state} · verified "
        f"{result['verified_on']}\n"
        "  elections/voterinfo documented; representatives API turned down 2025-04-30; "
        "Elections Canada link-only (no clean keyless JSON API verified)."
    )


def _list(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    result = ElectionsStore(ctx.services).list_elections(limit=_int_or_none(args.get("limit")))
    if args.get("json"):
        return CliResult(_json(result))
    lines = [
        f"Google Civic elections: {result['count']} of {result['total']} returned"
        + (" (truncated)" if result["truncated"] else "")
    ]
    if not result["elections"]:
        lines.append("  (none returned)")
    for row in result["elections"]:
        lines.append(
            f"  {row.get('id') or '—'} — {row.get('name') or '(unnamed)'} · "
            f"day {row.get('election_day') or '—'} · {row.get('ocd_division_id') or '—'}"
        )
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    return CliResult("\n".join(lines))


def _voter_info(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    result = ElectionsStore(ctx.services).voter_info(
        address=args.get("address"), election_id=args.get("election_id")
    )
    if args.get("json"):
        return CliResult(_json(result))
    election = result.get("election") or {}
    lines = [
        f"Voter info · {result['address']} · election "
        f"{election.get('name') or result.get('election_id') or '—'}"
        + (f" ({election.get('election_day')})" if election.get("election_day") else "")
    ]
    lines.append(f"  mail_only={result.get('mail_only')}")
    for key, label in (
        ("polling_locations", "Polling locations"),
        ("early_vote_sites", "Early vote sites"),
        ("drop_off_locations", "Drop-off locations"),
    ):
        rows = result[key]
        lines.append(f"  {label}: {len(rows)}")
        for row in rows[:5]:
            hours = f" · {row['polling_hours']}" if row.get("polling_hours") else ""
            lines.append(
                f"    - {row.get('name') or '(unnamed)'} — "
                f"{_address_line(row.get('address'))}{hours}"
            )
        if len(rows) > 5:
            lines.append(f"    … {len(rows) - 5} more (use --json)")
    lines.append(f"  Contests: {len(result['contests'])}")
    for contest in result["contests"][:5]:
        title = contest.get("office") or contest.get("ballot_title") or contest.get("type") or "(contest)"
        names = [c.get("name") for c in contest.get("candidates") or [] if c.get("name")]
        suffix = f" — {', '.join(names[:6])}" if names else ""
        lines.append(f"    - {title}{suffix}")
    if len(result["contests"]) > 5:
        lines.append(f"    … {len(result['contests']) - 5} more (use --json)")
    lines.append(f"  Election officials: {len(result['election_officials'])}")
    links = result.get("voting_links") or {}
    absentee = links.get("absentee_voting_info_urls") or []
    if absentee:
        lines.append(f"  Absentee/mail info: {', '.join(absentee[:3])}")
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    return CliResult("\n".join(lines))


def _representatives(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    result = ElectionsStore(ctx.services).representatives(address=args.get("address"))
    if args.get("json"):
        return CliResult(_json(result))
    lines = [
        f"Representatives · {result['address']} · {result['count']} official(s), "
        f"{len(result['offices'])} office(s)"
    ]
    for official in result["officials"][:10]:
        office_names = ", ".join(
            str(o.get("name")) for o in (official.get("offices") or []) if o.get("name")
        )
        phones = ", ".join(official.get("phones") or [])
        urls = ", ".join(official.get("urls") or [])
        text = f"  - {official.get('name') or '(unnamed)'}"
        if official.get("party"):
            text += f" ({official['party']})"
        if office_names:
            text += f" — {office_names}"
        if phones:
            text += f" · phones: {phones}"
        if urls:
            text += f" · urls: {urls}"
        lines.append(text)
    if len(result["officials"]) > 10:
        lines.append(f"  … {len(result['officials']) - 10} more official(s) (use --json)")
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    return CliResult("\n".join(lines))
