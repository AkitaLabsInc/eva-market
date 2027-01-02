"""CLI for ``eva phone list|info|files|pull|screenshot|status``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .service import PhoneError, list_phones, phone_files, phone_info, phone_pull, phone_screenshot, phone_status

ROOT_HELP = (
    "Usage: eva phone list [--json]\n"
    "       eva phone info [--serial SERIAL] [--platform auto|android|ios] [--json]\n"
    "       eva phone files PATH [--serial SERIAL] [--platform auto|android|ios] [--limit N] [--json]\n"
    "       eva phone pull DEVICE_PATH [--local LOCAL_PATH] [--serial SERIAL]\n"
    "                    [--platform auto|android|ios] --confirm [--json]\n"
    "       eva phone screenshot [--serial SERIAL] [--platform auto|android|ios] [--json]\n"
    "       eva phone status [--json]\n"
    "\n"
    "USB phones via fixed adb / libimobiledevice commands. Pulling phone content\n"
    "onto this host requires --confirm. Local destinations stay inside the plugin\n"
    "data dir / profile home unless allow_external_destinations is set."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: PhoneError, as_json: bool = False) -> CliResult:
    if as_json:
        return CliResult(_json({"error": str(exc), "reason": exc.reason}), 1)
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("phone", "USB phones — Android (adb) and iOS (libimobiledevice)")
    def phone_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("phone list", "List connected USB phones",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def phone_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        as_json = bool(args.get("json"))
        try:
            result = list_phones(ctx.services)
        except PhoneError as exc:
            return _fail(exc, as_json)
        if as_json:
            return CliResult(_json(result))
        if not result["phones"]:
            return CliResult("No phones found. Connect a phone over USB (unlocked) and try again.")
        lines = [f"{result['count']} phone(s):"]
        for phone in result["phones"]:
            extras = " ".join(f"{k}={phone[k]}" for k in ("model", "product", "device") if phone.get(k))
            lines.append(f"  {phone['serial']} [{phone['platform']}/{phone['state']}] {extras}".rstrip())
        for note in result["notes"]:
            lines.append(f"  note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command("phone info", "Model and OS version of a connected phone",
                        arguments=(CliArgument("--serial", "Device serial/UDID"),
                                   CliArgument("--platform", "auto|android|ios", default="auto"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def phone_info_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        as_json = bool(args.get("json"))
        try:
            result = phone_info(ctx.services, serial=args.get("serial"),
                                platform=str(args.get("platform") or "auto"))
        except PhoneError as exc:
            return _fail(exc, as_json)
        if as_json:
            return CliResult(_json(result))
        label = result.get("model") or result.get("product_type") or "unknown model"
        version = result.get("android_version") or result.get("ios_version") or "?"
        extra = result.get("manufacturer") or ""
        return CliResult(f"{result['platform']} {label} {extra} · OS {version} · serial {result.get('serial')}")

    @plugin.cli_command("phone files", "List a directory on the phone",
                        arguments=(CliArgument("path", "Absolute directory on the phone, e.g. /sdcard"),
                                   CliArgument("--serial", "Device serial"),
                                   CliArgument("--platform", "auto|android|ios", default="auto"),
                                   CliArgument("--limit", "Max entries (hard cap applies)", kind=int),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def phone_files_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        as_json = bool(args.get("json"))
        try:
            result = phone_files(ctx.services, path=str(args.get("path") or "/sdcard"),
                                 serial=args.get("serial"),
                                 limit=int(args["limit"]) if args.get("limit") is not None else None,
                                 platform=str(args.get("platform") or "auto"))
        except PhoneError as exc:
            return _fail(exc, as_json)
        if as_json:
            return CliResult(_json(result))
        lines = [f"{result['count']} entr{'y' if result['count'] == 1 else 'ies'} in {result['path']}"
                 + (" (truncated)" if result["truncated"] else "") + ":"]
        lines += [f"  {name}" for name in result["entries"]]
        return CliResult("\n".join(lines))

    @plugin.cli_command("phone pull", "Pull a phone path to this host (requires --confirm)",
                        arguments=(CliArgument("device_path", "Absolute path on the phone"),
                                   CliArgument("--local", "Local destination (file path or existing dir)"),
                                   CliArgument("--serial", "Device serial"),
                                   CliArgument("--platform", "auto|android|ios", default="auto"),
                                   CliArgument("--confirm", "Confirm copying phone content to this host", flag=True),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def phone_pull_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        as_json = bool(args.get("json"))
        try:
            result = phone_pull(ctx.services,
                                device_path=str(args.get("device_path") or ""),
                                local_path=args.get("local"), serial=args.get("serial"),
                                confirm=bool(args.get("confirm")),
                                platform=str(args.get("platform") or "auto"))
        except PhoneError as exc:
            return _fail(exc, as_json)
        if as_json:
            return CliResult(_json(result))
        return CliResult(f"✓ pulled {result['device_path']} → {result['local_path']} ({result['size_bytes']} bytes)")

    @plugin.cli_command("phone screenshot", "Screenshot an Android phone into the plugin data dir",
                        arguments=(CliArgument("--serial", "Device serial"),
                                   CliArgument("--platform", "auto|android|ios", default="auto"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def phone_screenshot_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        as_json = bool(args.get("json"))
        try:
            result = phone_screenshot(ctx.services, serial=args.get("serial"),
                                      platform=str(args.get("platform") or "auto"))
        except PhoneError as exc:
            return _fail(exc, as_json)
        if as_json:
            return CliResult(_json(result))
        return CliResult(f"✓ screenshot saved to {result['path']} ({result['size_bytes']} bytes)")

    @plugin.cli_command("phone status", "Host tool availability (adb, libimobiledevice, fallbacks)",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def phone_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = phone_status(ctx.services)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"platform {result['platform']} · android_ready={result['android_ready']} "
                 f"ios_ready={result['ios_ready']}"]
        for name, info in result["tools"].items():
            if info["available"]:
                version = f" — {info['version']}" if info.get("version") else ""
                lines.append(f"  ✓ {name} ({info['path']}){version}")
            else:
                lines.append(f"  ✗ {name} missing — {info['install_hint']}")
        return CliResult("\n".join(lines))
