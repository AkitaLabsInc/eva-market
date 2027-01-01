"""``eva unifi ...`` — read-only command-line interface for UniFi Network."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import unifi_service as svc
from .unifi_service import UnifiError

ROOT_HELP = (
    "Usage: eva unifi sites | devices [--site S] | clients [--site S] | "
    "networks [--site S] | lookup QUERY [--site S]\n"
    "  Configure the console: eva config set --force plugins.entries.unifi-network.settings.unifi_host 192.168.1.1\n"
    "  API key: add UNIFI_API_KEY=<key> to the profile .env (path: eva config env-path)\n"
    "  Self-signed console: set verify_tls false only if you accept the risk (results carry a warning).\n"
    "  Read-only Integration API: https://<console>/proxy/network/integration/v1 (no writes).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def _append_warnings(lines: list[str], warnings: list[str]) -> None:
    for warning in warnings or []:
        lines.append(f"⚠ {warning}")


def _site_line(site: Mapping[str, Any]) -> str:
    return f"{site.get('name') or '(unnamed)'} [{site.get('internalReference') or '-'}] {site.get('id') or ''}".rstrip()


def register(plugin) -> None:
    @plugin.cli_command(
        "unifi", "UniFi Network — read-only console insights (local Integration API)"
    )
    def unifi_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP)

    @plugin.cli_command(
        "unifi sites",
        "List the sites configured on the UniFi console",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def unifi_sites_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.sites(ctx.services)
        except UnifiError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        lines = [f"Sites ({info['count']})"]
        if not info["sites"]:
            lines.append("  (none)")
        for site in info["sites"]:
            lines.append(f"  {_site_line(site)}")
        _append_warnings(lines, info.get("warnings", []))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "unifi devices",
        "List adopted devices (gateways, switches, access points) for a site",
        arguments=(
            CliArgument("--site", "Site name, internalReference, or UUID"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def unifi_devices_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.devices(ctx.services, site=args.get("site"))
        except UnifiError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        site = info["site"]
        lines = [
            f"Site: {_site_line(site)}",
            f"Devices ({info['count']})",
        ]
        if not info["devices"]:
            lines.append("  (none)")
        for device in info["devices"]:
            line = (
                f"  {device['name'] or device['id']} [{device['state'] or 'UNKNOWN'}] "
                f"{device['model'] or '?'} ip={device['ipAddress'] or '-'} "
                f"mac={device['macAddress'] or '-'}"
            )
            if device["firmwareVersion"]:
                line += f" fw={device['firmwareVersion']}"
            lines.append(line)
        _append_warnings(lines, info.get("warnings", []))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "unifi clients",
        "List client devices currently connected to a site",
        arguments=(
            CliArgument("--site", "Site name, internalReference, or UUID"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def unifi_clients_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.clients(ctx.services, site=args.get("site"))
        except UnifiError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        site = info["site"]
        lines = [
            f"Site: {_site_line(site)}",
            f"Connected clients ({info['count']})",
        ]
        if not info["clients"]:
            lines.append("  (none)")
        for client in info["clients"]:
            line = (
                f"  {client['name'] or client['id']} ({client['type'] or 'UNKNOWN'}) "
                f"ip={client['ipAddress'] or '-'} mac={client['macAddress'] or '-'}"
            )
            if client["connectedAt"]:
                line += f" since={client['connectedAt']}"
            lines.append(line)
        _append_warnings(lines, info.get("warnings", []))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "unifi networks",
        "List networks (VLANs) configured on a site",
        arguments=(
            CliArgument("--site", "Site name, internalReference, or UUID"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def unifi_networks_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.networks(ctx.services, site=args.get("site"))
        except UnifiError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        site = info["site"]
        lines = [
            f"Site: {_site_line(site)}",
            f"Networks ({info['count']})",
        ]
        if not info["networks"]:
            lines.append("  (none)")
        for network in info["networks"]:
            vlan = (
                f"VLAN {network['vlanId']}"
                if network.get("vlanId") is not None
                else "no VLAN"
            )
            state = "enabled" if network.get("enabled") else "disabled"
            lines.append(
                f"  {network['name'] or network['id']}  {vlan}  "
                f"{network['management'] or '?'}  {state}"
            )
        _append_warnings(lines, info.get("warnings", []))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "unifi lookup",
        "Look up a connected client by name, IP, MAC address, or client id",
        arguments=(
            CliArgument("query", "Client name (substring), IP, MAC address, or UUID"),
            CliArgument("--site", "Limit the lookup to this site"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def unifi_lookup_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.client_lookup(
                ctx.services, str(args.get("query") or ""), site=args.get("site")
            )
        except UnifiError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        matches = info["matches"]
        if not matches:
            lines = [f"No connected client matches {info['query']!r}."]
            _append_warnings(lines, info.get("warnings", []))
            return CliResult("\n".join(lines), status=1)
        suffix = " (truncated)" if info.get("truncated") else ""
        lines = [f"{info['count']} match(es) for {info['query']!r}{suffix}"]
        for match in matches:
            line = (
                f"  {match['name'] or match['id']} ({match['type'] or 'UNKNOWN'}) "
                f"ip={match['ipAddress'] or '-'} mac={match['macAddress'] or '-'} "
                f"site={match['siteName'] or match['siteId']} matchedBy={match['matchedBy']}"
            )
            if match.get("detailUnavailable"):
                line += " [detail unavailable]"
            lines.append(line)
        _append_warnings(lines, info.get("warnings", []))
        return CliResult("\n".join(lines))
