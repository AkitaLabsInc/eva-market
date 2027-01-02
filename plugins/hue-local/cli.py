"""CLI for ``eva hue status|lights|control|groups``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import HueError, HueStore

ROOT_HELP = (
    "Usage: eva hue status [--json]\n"
    "       eva hue lights [--json]\n"
    "       eva hue control LIGHT_ID [--on on|off] [--brightness 0-100]\n"
    "                           [--rgb R,G,B] [--color-temp-kelvin K] [--dry-run] [--json]\n"
    "       eva hue groups [--json]\n"
    "\n"
    "  status       Bridge configured state, guard policy, timeout and discovery note\n"
    "  lights       List normalized lights (id, name, on, brightness_pct, reachable, type, model)\n"
    "  control      State-changing: set on, brightness, rgb or colour temperature, then re-read\n"
    "  groups       List normalized groups (id, name, lights, on, brightness_pct)\n"
    "\n"
    "hue_bridge_ip must be a private/local IPv4 address (10/8, 172.16/12, 192.168/16,\n"
    "127/8, 169.254/16) or a .local/.localhost hostname; public IPs, IPv6 and URLs are\n"
    "rejected. hue_username is never printed. Discovery is never used.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _format_light(light: Mapping[str, Any]) -> str:
    bits: list[str] = []
    on = light.get("on")
    bits.append("on" if on is True else "off" if on is False else "state unknown")
    if light.get("brightness_pct") is not None:
        bits.append(f"brightness {light['brightness_pct']}%")
    reachable = light.get("reachable")
    if reachable is True:
        bits.append("reachable")
    elif reachable is False:
        bits.append("unreachable")
    meta = " ".join(str(v) for v in (light.get("type"), light.get("model")) if v)
    line = f"  {light.get('id')} {light.get('name') or '(unnamed)'} — " + " · ".join(bits)
    if meta:
        line += f" · {meta}"
    return line


def _format_status(result: Mapping[str, Any]) -> str:
    if result.get("bridge_configured"):
        head = (
            f"Hue Local: bridge configured ({result.get('bridge_ip')}) · "
            f"username configured ({result.get('username_source')})"
        )
    else:
        head = (
            f"Hue Local: bridge not configured · username "
            f"{'configured' if result.get('username_configured') else 'not configured'}"
        )
    lines = [
        head
        + f" · timeout {result.get('request_timeout_seconds')}s · "
        f"dry_run={'true' if result.get('dry_run') else 'false'}"
    ]
    if result.get("config_error"):
        lines.append(f"Config error: {result['config_error']}")
    if result.get("note"):
        lines.append(f"  {result['note']}")
    guard = result.get("guard") or {}
    lines.append(
        "Policy: private/local hosts only ("
        + ", ".join(guard.get("accepted_hosts") or [])
        + f") · {guard.get('scheme', 'http')} · redirects {guard.get('redirects', 'refused')} · "
        f"{guard.get('max_body_bytes')} byte cap · username never printed"
    )
    discovery = result.get("discovery") or {}
    if discovery.get("note"):
        lines.append(f"Discovery: {discovery['note']}")
    return "\n".join(lines)


def _format_control(result: Mapping[str, Any]) -> str:
    light_id = result.get("light_id")
    if result.get("dry_run"):
        return (
            f"Dry run: light {light_id} {result.get('requested')} — dry_run is enabled, "
            "no request was sent to the bridge."
        )
    applied = result.get("applied") or {}
    bits: list[str] = []
    if "on" in applied:
        bits.append("on" if applied["on"] else "off")
    if "bri" in applied:
        bits.append(f"bri {applied['bri']}")
    if "xy" in applied:
        xy = applied["xy"]
        bits.append(f"xy [{xy[0]}, {xy[1]}]")
    if "ct" in applied:
        bits.append(f"ct {applied['ct']} mired")
    head = f"✓ light {light_id} updated (" + ", ".join(bits) + ")"
    light = result.get("light")
    if isinstance(light, dict):
        state_bits: list[str] = []
        if light.get("on") is not None:
            state_bits.append("on" if light["on"] else "off")
        if light.get("brightness_pct") is not None:
            state_bits.append(f"{light['brightness_pct']}%")
        if light.get("reachable") is False:
            state_bits.append("unreachable")
        if state_bits:
            head += " · now " + " · ".join(state_bits)
    elif result.get("warning"):
        head += f" · warning: {result['warning']}"
    return head


def _format_groups(result: Mapping[str, Any]) -> str:
    rows = result.get("groups") or []
    lines = [f"Groups: {result.get('count', 0)}"]
    for group in rows:
        bits: list[str] = []
        on = group.get("on")
        if on is not None:
            bits.append("on" if on else "off")
        if group.get("brightness_pct") is not None:
            bits.append(f"brightness {group['brightness_pct']}%")
        lights = group.get("lights")
        if isinstance(lights, list):
            bits.append("lights " + (",".join(lights) if lights else "none"))
        lines.append(
            f"  {group.get('id')} {group.get('name') or '(unnamed)'} — " + " · ".join(bits)
        )
    return "\n".join(lines)


def _parse_rgb(raw: Any) -> list[int] | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        parts = [part.strip() for part in str(raw).split(",")]
    if len(parts) != 3:
        raise HueError(
            "rgb must be R,G,B with three integers from 0 to 255.", reason="invalid_args"
        )
    values: list[int] = []
    for part in parts:
        try:
            values.append(int(part))
        except (TypeError, ValueError):
            raise HueError(
                "rgb must be R,G,B with three integers from 0 to 255.", reason="invalid_args"
            ) from None
    return values


def register(plugin) -> None:
    @plugin.cli_command("hue", "Hue Local — private-network Philips Hue control (v1 LAN API)")
    def hue_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "hue status",
        "Hue Local status, settings and safety policy",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def hue_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = HueStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Hue Local status failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "hue lights",
        "List normalized Hue lights",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def hue_lights_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = HueStore(ctx.services).lights()
        except HueError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Hue light listing failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        rows = result.get("lights") or []
        if not rows:
            return CliResult("No lights returned by the bridge.")
        return CliResult(
            "\n".join([f"Lights: {result.get('count', 0)}"] + [_format_light(row) for row in rows])
        )

    @plugin.cli_command(
        "hue control",
        "Set on, brightness, rgb or colour temperature on one light",
        arguments=(
            CliArgument("light_id", "Numeric Hue light id"),
            CliArgument("--on", "Turn the light on or off", choices=("on", "off")),
            CliArgument("--brightness", "Brightness percentage 0-100", kind=int),
            CliArgument("--rgb", "RGB colour as R,G,B (0-255 each)"),
            CliArgument("--color-temp-kelvin", "Colour temperature 2000-6535 K", kind=int),
            CliArgument("--dry-run", "Preview without sending to the bridge", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def hue_control_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        on_arg = args.get("on")
        on = None if on_arg is None else (on_arg == "on")
        try:
            rgb = _parse_rgb(args.get("rgb"))
            result = HueStore(ctx.services).control(
                str(args.get("light_id") or ""),
                on=on,
                brightness=args.get("brightness"),
                rgb=rgb,
                color_temp_kelvin=args.get("color_temp_kelvin"),
                dry_run=True if args.get("dry_run") else None,
            )
        except HueError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Hue light control failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_control(result))

    @plugin.cli_command(
        "hue groups",
        "List normalized Hue groups",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def hue_groups_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = HueStore(ctx.services).groups()
        except HueError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Hue group listing failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_groups(result))
