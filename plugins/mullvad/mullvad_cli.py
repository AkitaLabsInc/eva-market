"""``eva mullvad ...`` — command-line interface for Mullvad VPN."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import mullvad_service as svc
from .mullvad_service import MullvadError


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def register(plugin) -> None:
    @plugin.cli_command("mullvad", "Mullvad — Mullvad VPN via the official CLI or WireGuard")
    def mullvad_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva mullvad status | servers | setup [--country CC] [--city CODE] [--hostname HOST] | up | down\n"
            "Set the account first: eva config set --force plugins.entries.mullvad.settings.account_number <16 digits>"
        )

    @plugin.cli_command(
        "mullvad status",
        "Show backend, connection state and configured relay",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def mullvad_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.status(ctx.services)
        except MullvadError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        lines = [f"Mullvad ({info.get('backend')})"]
        if info.get("backend") == "cli":
            lines.append(f"  state:    {info.get('state') or 'unknown'}")
            loc = info.get("location") or {}
            if loc.get("hostname"):
                lines.append(f"  relay:    {loc['hostname']} ({loc.get('city', '')}, {loc.get('country', '')})")
        else:
            lines.append(f"  config:   {info.get('config_path')} ({'written' if info.get('configured') else 'not set up yet'})")
            lines.append(f"  interface:{' up' if info.get('up') else ' down'} ({info.get('interface')})")
            if info.get("device_name"):
                lines.append(f"  device:   {info['device_name']}")
            pick = ", ".join(p for p in (info.get("hostname"), info.get("city"), info.get("country")) if p)
            lines.append(f"  relay:    {pick or '(first active)'}")
        lines.append(f"  account:  {'set' if info.get('account_set') else 'not set'}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "mullvad servers",
        "List relay countries and cities (public Mullvad relay list)",
        arguments=(
            CliArgument("--country", "Only show this two-letter country code"),
            CliArgument("--refresh", "Refetch the relay list", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mullvad_servers(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = svc.servers(ctx.services, refresh=bool(args.get("refresh")))
        except MullvadError as exc:
            return _fail(exc)
        wanted = str(args.get("country") or "").strip().lower()
        if wanted:
            rows = [r for r in rows if r["code"].lower() == wanted]
        if args.get("json"):
            return CliResult(_json(rows))
        if not rows:
            return CliResult("No relays found (check the country code or refresh).")
        lines = [f"Relay countries ({len(rows)})"]
        for row in rows:
            cities = ", ".join(f"{c['code']} ({c['relays']})" for c in row["cities"])
            lines.append(f"  {row['code']} {row['name']}: {cities}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "mullvad setup",
        "Register this host (WireGuard backend) or set account/relay (CLI backend)",
        arguments=(
            CliArgument("--country", "Two-letter country code, e.g. ca"),
            CliArgument("--city", "City code within the country, e.g. yto"),
            CliArgument("--hostname", "Exact relay hostname, e.g. ca-tor-wg-101"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mullvad_setup(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.setup(
                ctx.services,
                country=args.get("country"),
                city=args.get("city"),
                hostname=args.get("hostname"),
            )
        except MullvadError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if row.get("backend") == "cli":
            actions = ", ".join(row.get("actions") or []) or "nothing to change"
            return CliResult(f"✓ Mullvad CLI configured ({actions}) — connect with: eva mullvad up")
        return CliResult(
            f"✓ WireGuard config written: {row['config']}\n"
            f"  relay: {row['relay']} ({row['city']}, {row['country']}) via {row['endpoint']}\n"
            f"  device: {row.get('device_name') or '(registered)'} — bring it up with: eva mullvad up"
        )

    @plugin.cli_command(
        "mullvad up",
        "Connect (CLI backend) or bring the WireGuard interface up",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def mullvad_up(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.up(ctx.services)
        except MullvadError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Mullvad up ({row.get('backend')})")

    @plugin.cli_command(
        "mullvad down",
        "Disconnect (CLI backend) or take the WireGuard interface down",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def mullvad_down(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.down(ctx.services)
        except MullvadError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Mullvad down ({row.get('backend')})")
