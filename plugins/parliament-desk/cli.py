"""CLI for ``eva parliament status|members|bills|debates|votes``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ParliamentStore, StoreError

ROOT_HELP = (
    "Usage: eva parliament status [--json]\n"
    "       eva parliament members [ca|uk] [--query TEXT] [--riding TEXT] [--house Commons|Lords]\n"
    "                             [--limit N] [--json]\n"
    "       eva parliament bills [ca|us|uk] [--query TEXT] [--session SESSION]\n"
    "                           [--jurisdiction CODE] [--limit N] [--json]\n"
    "       eva parliament debates [ca|uk] [--query TEXT] [--house Commons|Lords]\n"
    "                             [--limit N] [--json]\n"
    "       eva parliament votes [ca|uk] [--query TEXT] [--house Commons|Lords]\n"
    "                           [--limit N] [--json]"
)

_COUNTRY_CHOICES = ("ca", "uk", "us")
_HOUSE_CHOICES = ("Commons", "Lords")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _limit(args: Mapping[str, Any]) -> int | None:
    return int(args["limit"]) if args.get("limit") is not None else None


def register(plugin) -> None:
    @plugin.cli_command("parliament", "Parliament Desk — Canadian, UK and US state parliament data")
    def parliament_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "parliament status", "Sources, coverage, verification notes, settings and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def parliament_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParliamentStore(ctx.services).status()
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        openstates = result["sources"]["openstates"]
        return CliResult(
            "Parliament Desk: OpenParliament (live-verified) · Hansard (live-verified) · "
            f"OpenStates ({'configured' if openstates['configured'] else 'not configured'}) · "
            f"limits {result['limits']['max_limit']} rows, {result['limits']['max_votes_limit']} votes"
        )

    @plugin.cli_command(
        "parliament members", "MPs and members (Canada / UK)",
        arguments=(
            CliArgument("country", "ca (Canadian MPs) or uk (UK Parliament); default ca",
                        choices=_COUNTRY_CHOICES, optional=True),
            CliArgument("--query", "Name search"),
            CliArgument("--riding", "CA riding or province substring"),
            CliArgument("--house", "UK house: Commons (default) or Lords", choices=_HOUSE_CHOICES),
            CliArgument("--limit", "Max members (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parliament_members_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParliamentStore(ctx.services).members(
                str(args.get("country") or "ca"), args.get("query"), args.get("riding"),
                args.get("house"), _limit(args),
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Members — {result['country']} ({result['source']}), "
                 f"{result['count']} of {result['matched']}:"]
        for row in result["members"]:
            party = row.get("party") or "—"
            riding = row.get("riding") or "—"
            lines.append(f"  {row['name']} — {party} — {riding} — {row.get('url') or '—'}")
        if not result["members"]:
            lines.append("  no members matched")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "parliament bills", "Bills (Canada / US states)",
        arguments=(
            CliArgument("country", "ca (default), us (OpenStates key) or uk (unsupported)",
                        choices=_COUNTRY_CHOICES, optional=True),
            CliArgument("--query", "Keyword filter"),
            CliArgument("--session", "CA session, e.g. 45-1"),
            CliArgument("--jurisdiction", "US state code for country=us (e.g. ca, ny)"),
            CliArgument("--limit", "Max bills (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parliament_bills_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParliamentStore(ctx.services).bills(
                str(args.get("country") or "ca"), args.get("query"), args.get("session"),
                args.get("jurisdiction"), _limit(args),
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Bills — {result['country']} ({result['source']}), "
                 f"{result['count']} of {result['matched']}:"]
        for row in result["bills"]:
            lines.append(
                f"  {row.get('number') or row.get('id')} {row.get('title') or ''} — "
                f"{row.get('status') or '—'} — introduced {row.get('introduced') or '—'} — "
                f"{row.get('url') or '—'}"
            )
        if not result["bills"]:
            lines.append("  no bills matched")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "parliament debates", "Debates and speeches (Canada / UK)",
        arguments=(
            CliArgument("country", "ca (default) or uk", choices=("ca", "uk"), optional=True),
            CliArgument("--query", "Keyword filter"),
            CliArgument("--house", "UK house: Commons (default) or Lords", choices=_HOUSE_CHOICES),
            CliArgument("--limit", "Max rows (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parliament_debates_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParliamentStore(ctx.services).debates(
                str(args.get("country") or "ca"), args.get("query"), args.get("house"), _limit(args)
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Debates — {result['country']} ({result['source']}), {result['count']} row(s):"]
        for row in result["debates"]:
            who = row.get("speaker") or row.get("topic") or "—"
            excerpt = row.get("excerpt_short") or ""
            lines.append(f"  {row.get('date') or '—'} {who}: {excerpt} {row.get('url') or ''}".rstrip())
        if not result["debates"]:
            lines.append("  no matching debates")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "parliament votes", "Votes and divisions (Canada / UK)",
        arguments=(
            CliArgument("country", "ca (default) or uk", choices=("ca", "uk"), optional=True),
            CliArgument("--query", "Keyword filter"),
            CliArgument("--house", "UK house: Commons (default) or Lords", choices=_HOUSE_CHOICES),
            CliArgument("--limit", "Max votes (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parliament_votes_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParliamentStore(ctx.services).votes(
                str(args.get("country") or "ca"), args.get("query"), args.get("house"), _limit(args)
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Votes — {result['country']} ({result['source']}), {result['count']} row(s):"]
        for row in result["votes"]:
            lines.append(
                f"  {row.get('date') or '—'} {row.get('subject') or '—'} — {row.get('result') or '—'} "
                f"({row.get('votes_for')}/{row.get('votes_against')}) {row.get('url') or ''}".rstrip()
            )
        if not result["votes"]:
            lines.append("  no matching votes")
        return CliResult("\n".join(lines))
