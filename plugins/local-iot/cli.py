"""CLI for ``eva iot status|devices|state|power|brightness|color``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import IoTError, IoTStore

ROOT_HELP = (
    "Usage: eva iot status [--json]\n"
    "       eva iot devices [--probe] [--json]\n"
    "       eva iot state DEVICE_ID [--json]\n"
    "       eva iot power DEVICE_ID on|off [--json]\n"
    "       eva iot brightness DEVICE_ID 0-100 [--json]\n"
    "       eva iot color DEVICE_ID R G B [--effect ID] [--json]\n"
    "\n"
    "  status       Configured devices, timeout and safety policy (no hosts or credentials)\n"
    "  devices      List registry entries; --probe reads each device's state\n"
    "  state        Normalized power/brightness/colour/effect for one device\n"
    "  power        Turn one device on or off (state-changing)\n"
    "  brightness   Set brightness 0-100 (Tasmota Dimmer, Shelly Light, WLED bri)\n"
    "  color        Set WLED segment 0 colour R G B (0-255), optional effect id\n"
    "\n"
    "Devices are configured in plugins.entries.local-iot.settings.devices as a JSON\n"
    "array; only private/local IPv4 or .local/.localhost hosts are accepted and tools\n"
    "address devices by id only.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _power_label(value: Any) -> str:
    if value is True:
        return "ON"
    if value is False:
        return "OFF"
    return "?"


def _format_state(state: Mapping[str, Any]) -> str:
    bits = [f"power {_power_label(state.get('power'))}"]
    if state.get("brightness") is not None:
        bits.append(f"brightness {state['brightness']}%")
    color = state.get("color")
    if isinstance(color, list) and len(color) == 3:
        bits.append("color #" + "".join(f"{int(c):02X}" for c in color))
    effect = state.get("effect")
    if isinstance(effect, dict):
        label = f"effect {effect.get('id')}"
        if effect.get("name"):
            label += f" ({effect['name']})"
        bits.append(label)
    summary = state.get("raw_summary")
    if isinstance(summary, dict):
        energy = summary.get("energy")
        if isinstance(energy, dict) and energy.get("power_w") is not None:
            bits.append(f"load {energy['power_w']} W")
        elif summary.get("power_w") is not None:
            bits.append(f"load {summary['power_w']} W")
    return " · ".join(bits)


def _format_status(result: Mapping[str, Any]) -> str:
    kinds = result.get("kinds") or {}
    kind_text = ", ".join(f"{kind}={count}" for kind, count in sorted(kinds.items())) or "none"
    settings = result.get("settings") or {}
    lines = [
        f"Local IoT: {result.get('device_count', 0)} device(s) [{kind_text}] · "
        f"timeout {settings.get('request_timeout_seconds')}s · "
        f"{'https' if settings.get('use_https') else 'http'} · "
        f"dry_run={'true' if settings.get('dry_run') else 'false'} · "
        f"invalid {result.get('invalid_count', 0)}"
    ]
    for device in result.get("devices") or []:
        lines.append(
            f"  {device.get('device_id')} [{device.get('kind')}] {device.get('name')}"
        )
    policy = result.get("policy") or {}
    lines.append(
        "Policy: registry-only ids · private/local hosts only (.local/.localhost) · "
        f"{policy.get('redirects', 'refused')} redirects · credentials never echoed"
    )
    if result.get("config_error"):
        lines.append(f"Config error: {result['config_error']}")
    for error in result.get("config_errors") or []:
        label = error.get("id") or f"#{error.get('index')}"
        lines.append(f"  invalid {label}: {error.get('error')}")
    return "\n".join(lines)


def _format_devices(result: Mapping[str, Any], probe: bool) -> str:
    rows = result.get("devices") or []
    lines = [f"Devices: {result.get('count', 0)}"]
    for row in rows:
        scheme = row.get("scheme") or "http"
        default_port = 443 if scheme == "https" else 80
        authority = row.get("host")
        if row.get("port") not in (None, default_port):
            authority = f"{authority}:{row.get('port')}"
        line = (
            f"  {row.get('device_id')} [{row.get('kind')}] {row.get('name')} — "
            f"{scheme}://{authority}"
            + (" (credentials)" if row.get("has_credentials") else "")
        )
        if probe:
            state = row.get("state")
            if isinstance(state, dict) and state.get("reachable"):
                line += f" · {_format_state(state)}"
            elif isinstance(state, dict):
                line += f" · unreachable: {state.get('error')}"
            else:
                line += " · unreachable"
        lines.append(line)
    for error in result.get("invalid") or []:
        label = error.get("id") or f"#{error.get('index')}"
        lines.append(f"  invalid {label}: {error.get('error')}")
    return "\n".join(lines)


def _format_action(result: Mapping[str, Any]) -> str:
    requested = result.get("requested") or {}
    action = result.get("action")
    device_id = result.get("device_id")
    if result.get("dry_run"):
        return (
            f"Dry run: {device_id} {action} {requested} — dry_run is enabled, "
            "no request was sent."
        )
    if action == "power":
        label = "on" if requested.get("on") else "off"
        head = f"✓ {device_id} power {label}"
    elif action == "brightness":
        head = f"✓ {device_id} brightness {requested.get('brightness')}%"
    elif action == "color":
        rgb = requested.get("rgb") or [0, 0, 0]
        head = f"✓ {device_id} color #{int(rgb[0]):02X}{int(rgb[1]):02X}{int(rgb[2]):02X}"
        if requested.get("effect") is not None:
            head += f" effect {requested['effect']}"
    else:
        head = f"✓ {device_id} {action}"
    state = result.get("state")
    if isinstance(state, dict):
        head += f" · {_format_state(state)}"
    elif result.get("warning"):
        head += f" · warning: {result['warning']}"
    return head


def register(plugin) -> None:
    @plugin.cli_command("iot", "Local IoT — registry-only Tasmota, Shelly and WLED control")
    def iot_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "iot status",
        "Local IoT status, settings and safety policy",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def iot_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = IoTStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Local IoT status failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "iot devices",
        "List configured devices, optionally probing each",
        arguments=(
            CliArgument("--probe", "Fetch each device's current state", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iot_devices_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        probe = bool(args.get("probe"))
        try:
            result = IoTStore(ctx.services).devices(probe=probe)
        except IoTError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Local IoT device listing failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_devices(result, probe))

    @plugin.cli_command(
        "iot state",
        "Read one device's normalized state",
        arguments=(
            CliArgument("device_id", "Device id from the registry"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iot_state_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = IoTStore(ctx.services).state(str(args.get("device_id") or ""))
        except IoTError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Local IoT state lookup failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        if not result.get("reachable"):
            return CliResult(f"✗ {result.get('error') or 'device unreachable'}", 1)
        return CliResult(
            f"✓ {result.get('device_id')} [{result.get('kind')}] {result.get('name')}: "
            f"{_format_state(result)}"
        )

    @plugin.cli_command(
        "iot power",
        "Turn one device on or off",
        arguments=(
            CliArgument("device_id", "Device id from the registry"),
            CliArgument("state", "on or off", choices=("on", "off")),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iot_power_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = IoTStore(ctx.services).power(
                str(args.get("device_id") or ""), args.get("state") == "on"
            )
        except IoTError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Local IoT power change failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_action(result))

    @plugin.cli_command(
        "iot brightness",
        "Set brightness 0-100 on one device",
        arguments=(
            CliArgument("device_id", "Device id from the registry"),
            CliArgument("level", "Brightness percentage 0-100", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iot_brightness_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        level = args.get("level")
        try:
            result = IoTStore(ctx.services).brightness(
                str(args.get("device_id") or ""), level if level is not None else -1
            )
        except IoTError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Local IoT brightness change failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_action(result))

    @plugin.cli_command(
        "iot color",
        "Set WLED segment 0 colour (and optional effect)",
        arguments=(
            CliArgument("device_id", "WLED device id from the registry"),
            CliArgument("r", "Red 0-255", kind=int),
            CliArgument("g", "Green 0-255", kind=int),
            CliArgument("b", "Blue 0-255", kind=int),
            CliArgument("--effect", "Optional WLED effect id 0-255", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def iot_color_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        rgb = [args.get("r"), args.get("g"), args.get("b")]
        try:
            result = IoTStore(ctx.services).color(
                str(args.get("device_id") or ""),
                rgb,
                args.get("effect"),
            )
        except IoTError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(
                f"✗ Local IoT colour change failed ({type(exc).__name__}).", 1
            )
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_action(result))
