"""CLI for ``eva roku status|devices|apps|launch|key|search``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import RokuError, RokuStore

ROOT_HELP = (
    "Usage: eva roku status [--json]\n"
    "       eva roku devices [--probe] [--json]\n"
    "       eva roku apps DEVICE_ID [--json]\n"
    "       eva roku launch DEVICE_ID APP [--json]\n"
    "       eva roku key DEVICE_ID KEY [--json]\n"
    "       eva roku search DEVICE_ID QUERY [--type movie|tv-show|person|channel|game] [--json]\n"
    "\n"
    "  status       Configured Roku count/ids/names, timeout and safety policy (no network)\n"
    "  devices      List registry entries; --probe reads each Roku's device-info\n"
    "  apps         List installed apps for one Roku (GET /query/apps)\n"
    "  launch       Launch an app (state-changing); APP is an app id when numeric or\n"
    "               'dev', otherwise an app name matched case-insensitively\n"
    "  key          Send an allowlisted remote key press (state-changing; PowerOff is\n"
    "               disruptive)\n"
    "  search       Send a legacy ECP search request (state-changing; removed as of Roku\n"
    "               OS 12.0 and may be rejected by newer devices)\n"
    "\n"
    "Rokus are configured in plugins.entries.roku-remote.settings.devices as a JSON\n"
    "array; only private/local IPv4 or .local/.localhost hosts are accepted and tools\n"
    "address devices by id only. ECP is plain HTTP on port 8060 on the local network.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Roku Remote {what} failed ({type(exc).__name__}).", 1)


def _format_info(info: Mapping[str, Any]) -> str:
    bits: list[str] = []
    friendly = info.get("friendly_name")
    model = info.get("model_name")
    if friendly or model:
        if friendly and model and friendly != model:
            bits.append(f"{friendly} ({model})")
        else:
            bits.append(str(friendly or model))
    if info.get("serial_number"):
        bits.append(f"serial {info['serial_number']}")
    if info.get("software_version"):
        bits.append(f"sw {info['software_version']}")
    if info.get("power_mode"):
        bits.append(f"power {info['power_mode']}")
    if info.get("is_tv") is True:
        bits.append("Roku TV")
    return " · ".join(bits) or "device-info ok"


def _format_status(result: Mapping[str, Any]) -> str:
    settings = result.get("settings") or {}
    ecp = result.get("ecp") or {}
    ids = ", ".join(result.get("device_ids") or []) or "none"
    lines = [
        f"Roku Remote: {result.get('device_count', 0)} device(s) [{ids}] · "
        f"timeout {settings.get('request_timeout_seconds')}s · "
        f"port {ecp.get('default_port', 8060)} · "
        f"invalid {result.get('invalid_count', 0)}"
    ]
    for device in result.get("devices") or []:
        lines.append(f"  {device.get('device_id')} — {device.get('name')}")
    policy = result.get("policy") or {}
    lines.append(
        f"Policy: registry-only ids · private/local hosts only ({', '.join(policy.get('allowed_hostnames') or [])}) · "
        f"{policy.get('transport', 'http on private/local LAN only')} · "
        f"{policy.get('redirects', 'refused')} redirects · launch/key/search change the TV"
    )
    if result.get("config_error"):
        lines.append(f"Config error: {result['config_error']}")
    for error in result.get("config_errors") or []:
        label = error.get("id") or f"#{error.get('index')}"
        lines.append(f"  invalid {label}: {error.get('error')}")
    return "\n".join(lines)


def _format_devices(result: Mapping[str, Any], probe: bool) -> str:
    rows = result.get("devices") or []
    lines = [f"Roku devices: {result.get('count', 0)}"]
    for row in rows:
        line = (
            f"  {row.get('device_id')} {row.get('name')} — "
            f"{row.get('url') or row.get('host')}"
        )
        if probe:
            info = row.get("info")
            if isinstance(info, dict) and info.get("reachable"):
                line += f" · {_format_info(info)}"
            elif isinstance(info, dict):
                line += f" · unreachable: {info.get('error')}"
            else:
                line += " · unreachable"
        lines.append(line)
    for error in result.get("invalid") or []:
        label = error.get("id") or f"#{error.get('index')}"
        lines.append(f"  invalid {label}: {error.get('error')}")
    return "\n".join(lines)


def _format_apps(result: Mapping[str, Any]) -> str:
    rows = result.get("apps") or []
    lines = [f"Apps: {result.get('count', 0)}"]
    for app in rows:
        line = f"  {app.get('id')}  {app.get('name')}"
        if app.get("version"):
            line += f" · version {app['version']}"
        if app.get("type"):
            line += f" · {app['type']}"
        lines.append(line)
    if result.get("skipped"):
        lines.append(f"  ({result['skipped']} malformed app entries skipped)")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("roku", "Roku Remote — local-network Roku ECP control")
    def roku_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "roku status",
        "Roku Remote status, settings and safety policy",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def roku_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RokuStore(ctx.services).status()
        except RokuError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "roku devices",
        "List configured Rokus, optionally probing each with device-info",
        arguments=(
            CliArgument("--probe", "Fetch /query/device-info from each Roku", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def roku_devices_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        probe = bool(args.get("probe"))
        try:
            result = RokuStore(ctx.services).devices(probe=probe)
        except RokuError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("device listing", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_devices(result, probe))

    @plugin.cli_command(
        "roku apps",
        "List installed apps on one Roku",
        arguments=(
            CliArgument("device_id", "Roku id from the registry"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def roku_apps_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RokuStore(ctx.services).apps(str(args.get("device_id") or ""))
        except RokuError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("app listing", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_apps(result))

    @plugin.cli_command(
        "roku launch",
        "Launch an app by id or case-insensitive name (state-changing)",
        arguments=(
            CliArgument("device_id", "Roku id from the registry"),
            CliArgument("app", "App id (numeric or 'dev') or app name"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def roku_launch_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        raw = str(args.get("app") or "").strip()
        try:
            store = RokuStore(ctx.services)
            if raw.isdigit() or raw.lower() == "dev":
                result = store.launch(str(args.get("device_id") or ""), app_id=raw)
            else:
                result = store.launch(str(args.get("device_id") or ""), app_name=raw)
        except RokuError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("app launch", exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result.get("app_name"):
            return CliResult(
                f"✓ {result['device_id']} launched {result['app_name']} "
                f"(app {result['app_id']})"
            )
        return CliResult(f"✓ {result['device_id']} launch sent (app {result['app_id']})")

    @plugin.cli_command(
        "roku key",
        "Send an allowlisted remote key press (state-changing)",
        arguments=(
            CliArgument("device_id", "Roku id from the registry"),
            CliArgument("key", "Allowlisted key name, e.g. Home, Select, VolumeUp"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def roku_key_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RokuStore(ctx.services).key(
                str(args.get("device_id") or ""), str(args.get("key") or "")
            )
        except RokuError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("key press", exc)
        if args.get("json"):
            return CliResult(_json(result))
        text = f"✓ {result['device_id']} key {result['key']}"
        if result.get("note"):
            text += f" · {result['note']}"
        return CliResult(text)

    @plugin.cli_command(
        "roku search",
        "Send a legacy ECP search request (state-changing; may be unsupported)",
        arguments=(
            CliArgument("device_id", "Roku id from the registry"),
            CliArgument("query", "Search title text"),
            CliArgument(
                "--type",
                "Search type: movie (default), tv-show, person, channel or game",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def roku_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RokuStore(ctx.services).search(
                str(args.get("device_id") or ""),
                str(args.get("query") or ""),
                args.get("type") or "movie",
            )
        except RokuError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        text = (
            f"✓ {result['device_id']} search sent: '{result['query']}' "
            f"(type {result['search_type']})"
        )
        if result.get("note"):
            text += f" · note: {result['note']}"
        return CliResult(text)
