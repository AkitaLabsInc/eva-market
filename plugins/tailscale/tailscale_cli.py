"""``eva tailscale ...`` — command-line interface for the Tailscale plugin."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import tailscale_service as svc
from .tailscale_service import TailscaleError


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def _human_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


def _status_text(info: dict) -> str:
    if not info.get("installed"):
        return (
            "Tailscale is not installed — install the tailscale package "
            "(NetBSD: pkgin install tailscale; FreeBSD: pkg install tailscale; Linux: your package manager)."
        )
    lines = [f"Tailscale {info.get('version') or '(version unknown)'} — {info.get('backend_state')}"]
    if info.get("error"):
        lines.append(f"  error: {info['error']}")
        return "\n".join(lines)
    if info.get("hostname"):
        dns = f" ({info['dns_name']})" if info.get("dns_name") else ""
        lines.append(f"  host:     {info['hostname']}{dns}")
    if info.get("ips"):
        lines.append(f"  ips:      {', '.join(info['ips'])}")
    if info.get("tailnet"):
        lines.append(f"  tailnet:  {info['tailnet']}")
    exit_node = info.get("exit_node")
    if exit_node:
        label = exit_node.get("hostname") or exit_node.get("id") or "(unknown)"
        state = "online" if exit_node.get("online") else "offline"
        lines.append(f"  exit:     {label} ({state})")
    else:
        lines.append("  exit:     none")
    lines.append(f"  peers:    {info.get('peer_count', 0)} ({info.get('peers_online', 0)} online)")
    if info.get("health"):
        lines.append(f"  health:   {'; '.join(info['health'])}")
    if info.get("auth_url"):
        lines.append(f"  login:    {info['auth_url']}")
    return "\n".join(lines)


def _device_line(row: dict) -> str:
    marks = []
    if row.get("is_self"):
        marks.append("self")
    if row.get("exit_node_option"):
        marks.append("exit-node")
    if row.get("exit_node"):
        marks.append("using-exit-node")
    suffix = f" [{', '.join(marks)}]" if marks else ""
    state = "online" if row.get("online") else "offline"
    if row.get("last_seen"):
        state += f" (last seen {row['last_seen']})"
    return (
        f"  {row.get('hostname') or '(unnamed)'}  {row.get('dns_name') or '-'}  "
        f"{', '.join(row.get('ips') or []) or '-'}  {row.get('os') or 'unknown'}  {state}{suffix}"
    )


def _serve_status_text(row: dict) -> str:
    entries = row.get("entries") or []
    tcp_rows = row.get("tcp") or []
    if not entries and not tcp_rows:
        return "No Tailscale serve configuration."
    lines = ["Tailscale serve configuration:"]
    for entry in entries:
        target = (
            entry.get("proxy")
            or entry.get("path")
            or entry.get("redirect")
            or ("text" if entry.get("text") else "")
        )
        lines.append(f"  {entry['mount']} on {entry['host']} -> {target or '(text)'}")
    for tcp_row in tcp_rows:
        proto = "https" if tcp_row.get("https") else "http" if tcp_row.get("http") else "tcp"
        target = tcp_row.get("tcp_forward") or ""
        lines.append(f"  {proto} port {tcp_row['port']}" + (f" -> {target}" if target else ""))
    return "\n".join(lines)


def _exit_node_text(row: dict) -> str:
    current = row.get("current")
    nodes = row.get("exit_nodes") or []
    lines: list[str] = []
    if current:
        label = current.get("hostname") or current.get("id") or "unknown"
        ips = f" ({', '.join(current.get('ips') or [])})" if current.get("ips") else ""
        suffix = "" if current.get("online") else " [offline]"
        lines.append(f"Current exit node: {label}{ips}{suffix}")
    else:
        lines.append("Current exit node: none")
    if not nodes:
        lines.append("No exit-node candidates advertised on this tailnet.")
    else:
        lines.append(f"Exit-node candidates ({len(nodes)}):")
        for node in nodes:
            flags = []
            if node.get("selected"):
                flags.append("selected")
            if not node.get("online"):
                flags.append("offline")
            suffix = f" [{', '.join(flags)}]" if flags else ""
            lines.append(
                f"  {node.get('hostname') or '(unnamed)'}  {', '.join(node.get('ips') or []) or '-'}{suffix}"
            )
    return "\n".join(lines)


def _ping_text(row: dict) -> str:
    if not row.get("ok"):
        return f"✗ ping {row.get('target')}: {row.get('error') or 'no reply'}"
    kind = "direct" if row.get("direct") else "relayed"
    lines = [
        f"✓ {row['target']}: {row['pongs']} pong(s), {kind}, last {row['latency_ms']:g} ms"
    ]
    for pong in row.get("results") or []:
        lines.append(
            f"  pong from {pong['node']} ({pong['ip']}) via {pong['via']} in {pong['latency_ms']:g}ms"
        )
    return "\n".join(lines)


def _up_text(row: dict) -> str:
    if row.get("status_error"):
        return f"✓ Tailscale up requested (state unavailable: {row['status_error']})"
    state = row.get("backend_state") or "unknown"
    online = " [online]" if row.get("online") else ""
    label = row.get("hostname") or "(hostname unchanged)"
    ips = ", ".join(row.get("ips") or [])
    line = f"✓ Tailscale up — {state}{online} as {label}" + (f" ({ips})" if ips else "")
    if row.get("auth_url"):
        line += f"\n  login: {row['auth_url']}"
    return line


def register(plugin) -> None:
    @plugin.cli_command(
        "tailscale",
        "Tailscale — tailnet status, devices, ping, serve, up/down, exit node and file send",
    )
    def tailscale_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva tailscale status | devices | ping TARGET | serve [status|reset|TARGET] | "
            "up | down | exit-node [list|use TARGET|clear] | send PATH DEVICE\n"
            "`up` defaults come from plugins.entries.tailscale.settings.*; the optional auth key "
            "lives in the EVA_TAILSCALE_AUTHKEY secret (eva plugins configure tailscale)."
        )

    @plugin.cli_command(
        "tailscale status",
        "Show tailnet backend state, this device, exit node and peer counts",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def tailscale_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.status(ctx.services)
        except TailscaleError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info), status=1 if info.get("error") else 0)
        return CliResult(_status_text(info), status=1 if info.get("error") else 0)

    @plugin.cli_command(
        "tailscale devices",
        "List this device and tailnet peers",
        arguments=(
            CliArgument("--online", "Only devices currently online", flag=True),
            CliArgument("--tag", "Only devices carrying this ACL tag, e.g. tag:server"),
            CliArgument("--no-self", "Exclude this host", flag=True),
            CliArgument("--query", "Filter by hostname, DNS name or IP substring"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tailscale_devices(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.devices(
                ctx.services,
                online_only=bool(args.get("online")),
                tag=str(args.get("tag") or ""),
                include_self=not bool(args.get("no_self")),
                query=str(args.get("query") or ""),
            )
        except TailscaleError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if not row["devices"]:
            return CliResult("No devices matched.")
        lines = [f"Devices ({row['count']} of {row['total']})"]
        lines.extend(_device_line(device) for device in row["devices"])
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "tailscale ping",
        "Ping a peer at the Tailscale layer and show the route",
        arguments=(
            CliArgument("target", "Peer hostname, MagicDNS name or Tailscale IP"),
            CliArgument("--count", "Number of pings, 1-100", kind=int),
            CliArgument("--timeout", "Per-ping timeout in seconds", kind=float),
            CliArgument("--no-until-direct", "Keep pinging after a direct path is found", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tailscale_ping(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.ping(
                ctx.services,
                str(args.get("target") or ""),
                count=args.get("count"),
                timeout_seconds=args.get("timeout"),
                until_direct=not bool(args.get("no_until_direct")),
            )
        except TailscaleError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row), status=0 if row.get("ok") else 1)
        return CliResult(_ping_text(row), status=0 if row.get("ok") else 1)

    @plugin.cli_command(
        "tailscale serve",
        "Show, add (tailnet-only, background) or reset Tailscale Serve handlers",
        arguments=(
            CliArgument(
                "target",
                "status (default), reset, or a local target such as 3000 or http://localhost:3000",
                optional=True,
            ),
            CliArgument("--https", "Expose over HTTPS on this port", kind=int),
            CliArgument("--http", "Expose over HTTP on this port", kind=int),
            CliArgument("--set-path", "Mount path such as /app (optional)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tailscale_serve(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        target = args.get("target")
        https_port = args.get("https")
        http_port = args.get("http")
        try:
            if target is None or str(target).strip().lower() == "status":
                if https_port is not None or http_port is not None:
                    return CliResult("✗ --https/--http need a serve target", status=1)
                row = svc.serve(ctx.services, action="status")
                if args.get("json"):
                    return CliResult(_json(row))
                return CliResult(_serve_status_text(row))
            if str(target).strip().lower() == "reset":
                row = svc.serve(ctx.services, action="reset")
                if args.get("json"):
                    return CliResult(_json(row))
                return CliResult("✓ Tailscale serve configuration reset.")
            if https_port is not None and http_port is not None:
                return CliResult("✗ use either --https or --http, not both", status=1)
            mode = "http" if http_port is not None else "https" if https_port is not None else None
            port = http_port if http_port is not None else https_port
            row = svc.serve(
                ctx.services,
                action="serve",
                target=str(target),
                mode=mode,
                port=port,
                set_path=str(args.get("set_path") or ""),
            )
        except TailscaleError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        where = f" on {row['mode']} port {row['port']}" if row.get("port") else ""
        return CliResult(
            f"✓ Serving {row['target']}{where} within the tailnet (background). "
            "This is tailnet-only, not the public internet."
        )

    @plugin.cli_command(
        "tailscale up",
        "Connect to the tailnet (tailscale up), with flags from settings or arguments",
        arguments=(
            CliArgument("--hostname", "Hostname to request"),
            CliArgument("--accept-routes", "Accept routes advertised by other nodes", flag=True),
            CliArgument("--exit-node", "Exit node to use: hostname, IP or auto:any"),
            CliArgument("--advertise-exit-node", "Offer this node as an exit node", flag=True),
            CliArgument("--advertise-routes", "Comma-separated CIDR routes to advertise"),
            CliArgument("--advertise-tags", "Comma-separated ACL tags to request"),
            CliArgument("--ssh", "Run the Tailscale SSH server", flag=True),
            CliArgument("--shields-up", "Refuse incoming connections", flag=True),
            CliArgument(
                "--exit-node-allow-lan-access",
                "Allow LAN access while using an exit node",
                flag=True,
            ),
            CliArgument("--reset", "Reset unspecified settings to their defaults", flag=True),
            CliArgument("--timeout", "Seconds to wait for Running, 1-300", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tailscale_up(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.up(
                ctx.services,
                hostname=args.get("hostname"),
                accept_routes=True if args.get("accept_routes") else None,
                exit_node=args.get("exit_node"),
                advertise_exit_node=True if args.get("advertise_exit_node") else None,
                advertise_routes=args.get("advertise_routes"),
                advertise_tags=args.get("advertise_tags"),
                ssh=True if args.get("ssh") else None,
                shields_up=True if args.get("shields_up") else None,
                exit_node_allow_lan_access=(
                    True if args.get("exit_node_allow_lan_access") else None
                ),
                reset=bool(args.get("reset")),
                timeout_seconds=args.get("timeout"),
            )
        except TailscaleError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(_up_text(row))

    @plugin.cli_command(
        "tailscale down",
        "Disconnect from the tailnet (tailscale down)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def tailscale_down(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.down(ctx.services)
        except TailscaleError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        state = row.get("backend_state")
        return CliResult("✓ Tailscale down" + (f" — {state}" if state else ""))

    @plugin.cli_command(
        "tailscale exit-node",
        "List exit-node candidates, select one, or clear the selection",
        arguments=(
            CliArgument(
                "action",
                "list (default), use or clear",
                choices=("list", "use", "clear"),
                default="list",
                optional=True,
            ),
            CliArgument("target", "Exit node hostname, IP or auto:any (for use)", optional=True),
            CliArgument(
                "--allow-lan-access",
                "Allow LAN access while using the exit node",
                flag=True,
                negatable=True,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tailscale_exit_node(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        action = str(args.get("action") or "list")
        target = str(args.get("target") or "")
        try:
            row = svc.exit_node(
                ctx.services,
                action=action,
                target=target,
                allow_lan_access=args.get("allow_lan_access"),
            )
        except TailscaleError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if action == "list":
            return CliResult(_exit_node_text(row))
        if action == "use":
            state = "" if row.get("verified") is not False else " (not confirmed by status)"
            return CliResult(f"✓ Exit node set to {row['exit_node']}{state}")
        state = "" if row.get("verified") is not False else " (not confirmed by status)"
        return CliResult(f"✓ Exit node cleared{state}")

    @plugin.cli_command(
        "tailscale send",
        "Send a local file to a tailnet device (Taildrop)",
        arguments=(
            CliArgument("path", "Local file path to send"),
            CliArgument("device", "Destination Tailscale device hostname or IP"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def tailscale_send(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.send(
                ctx.services,
                str(args.get("path") or ""),
                str(args.get("device") or ""),
            )
        except TailscaleError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(
            f"✓ Sent {row['path'].rsplit('/', 1)[-1]} ({_human_size(row['size_bytes'])}) to {row['device']}"
        )
