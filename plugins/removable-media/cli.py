"""CLI handlers for ``eva media list|info|mount|unmount|inventory|analyze|status``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import media as _media
from .media import MediaError

ROOT_HELP = (
    "Usage: eva media list [--json]\n"
    "       eva media info TARGET [--json]\n"
    "       eva media mount --device DEV --mountpoint DIR [--fstype TYPE] [--rw] --confirm [--json]\n"
    "       eva media unmount TARGET --confirm [--json]\n"
    "       eva media inventory PATH [--max-entries N] [--max-seconds N] [--json]\n"
    "       eva media analyze PATH [--max-media N] [--max-seconds N] [--hash-manifest] [--json]\n"
    "       eva media status [--json]\n"
    "\n"
    "Read-only by default. Mounts are read-only unless --rw is given, and mount/unmount\n"
    "always require --confirm. System mountpoints (/, /srv, home ...) and the boot disk\n"
    "are refused. Never formats, partitions or fscks anything."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: MediaError) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _auto_analyze(ctx: CliContext) -> bool:
    try:
        raw = getattr(ctx.services, "settings", None)
        return bool(raw.get("auto_analyze_on_mount", False)) if raw is not None else False
    except Exception:
        return False


def _data_dir(ctx: CliContext):
    value = getattr(ctx.services, "data_dir", None)
    return str(value) if value else None


def register(plugin) -> None:
    @plugin.cli_command("media", "Removable media — list, mount, inventory, analyze")
    def media_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("media list", "Enumerate disks/partitions and mounts",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def media_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _media.list_media()
        except MediaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['disk_count']} disk(s) ({result['source']}), "
                 f"{result['mount_count']} mount(s), boot: {', '.join(result['boot_devices']) or '-'}"]
        for d in result["disks"]:
            lines.append(f"  {d.get('device') or d.get('name')} {d.get('type') or ''} "
                         f"{d.get('size') or ''} {d.get('fstype') or ''} {d.get('label') or ''}")
        for m in result["mounts"]:
            lines.append(f"  mounted {m['device']} on {m['mountpoint']} ({m['fstype']})")
        for note in result.get("notes") or []:
            lines.append(f"  note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command("media info", "Filesystem info for a mountpoint or device",
                        arguments=(CliArgument("target", "Mountpoint or /dev/... device"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def media_info_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _media.info_media(str(args.get("target") or ""))
        except MediaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"{result['target']}: device={result['device']} mount={result['mountpoint']} "
            f"type={result['filesystem_type']} mounted={result['mounted']} "
            f"size={result['size_bytes']} free={result['free_bytes']}")

    @plugin.cli_command("media mount", "Mount a device (read-only by default, requires --confirm)",
                        arguments=(
                            CliArgument("--device", "Device, e.g. /dev/sd0d (required)"),
                            CliArgument("--mountpoint", "Existing directory to mount on (required)"),
                            CliArgument("--fstype", "msdos|vfat|exfat|ext2|ntfs|udf|cd9660 ..."),
                            CliArgument("--rw", "Mount read-write (default is read-only)", flag=True),
                            CliArgument("--read-only", "Mount read-only (the default)", flag=True),
                            CliArgument("--confirm", "Actually run mount", flag=True),
                            CliArgument("--json", "Machine-readable output", flag=True),
                        ))
    def media_mount_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _media.mount_media(
                str(args.get("device") or ""), str(args.get("mountpoint") or ""),
                fstype=args.get("fstype"), read_only=not bool(args.get("rw")),
                confirm=bool(args.get("confirm")),
                auto_analyze=_auto_analyze(ctx), data_dir=_data_dir(ctx))
        except MediaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ mounted {result['device']} on {result['mountpoint']} "
                         f"({'ro' if result['read_only'] else 'rw'})")

    @plugin.cli_command("media unmount", "Sync then unmount (requires --confirm)",
                        arguments=(
                            CliArgument("target", "Mountpoint or /dev/... device"),
                            CliArgument("--confirm", "Actually run sync+umount", flag=True),
                            CliArgument("--json", "Machine-readable output", flag=True),
                        ))
    def media_unmount_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _media.unmount_media(str(args.get("target") or ""),
                                          confirm=bool(args.get("confirm")))
        except MediaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ synced and unmounted {result['target']}")

    @plugin.cli_command("media inventory", "Walk a mounted tree and summarise it",
                        arguments=(
                            CliArgument("path", "Directory to walk"),
                            CliArgument("--max-entries", "Max files+dirs visited", kind=int),
                            CliArgument("--max-seconds", "Wall-clock cap (seconds)", kind=int),
                            CliArgument("--json", "Machine-readable output", flag=True),
                        ))
    def media_inventory_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _media.inventory_media(
                str(args.get("path") or ""),
                max_entries=int(args["max_entries"]) if args.get("max_entries") is not None else 10000,
                max_seconds=int(args["max_seconds"]) if args.get("max_seconds") is not None else 30)
        except MediaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"{result['path']}: {result['total_files']} file(s), {result['total_dirs']} dir(s), "
            f"{result['total_bytes']} bytes"
            + (" (truncated)" if result["truncated"] else ""))

    @plugin.cli_command("media analyze", "ffprobe media files, flag suspicious, optional hash manifest",
                        arguments=(
                            CliArgument("path", "Directory to scan"),
                            CliArgument("--max-media", "Max files to ffprobe", kind=int),
                            CliArgument("--max-seconds", "Wall-clock cap (seconds)", kind=int),
                            CliArgument("--max-entries", "Max files+dirs visited", kind=int),
                            CliArgument("--hash-manifest", "SHA-256 probed files into the plugin data dir", flag=True),
                            CliArgument("--json", "Machine-readable output", flag=True),
                        ))
    def media_analyze_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _media.analyze_media(
                str(args.get("path") or ""),
                max_media=int(args["max_media"]) if args.get("max_media") is not None else 50,
                max_seconds=int(args["max_seconds"]) if args.get("max_seconds") is not None else 120,
                max_entries=int(args["max_entries"]) if args.get("max_entries") is not None else 10000,
                hash_manifest=bool(args.get("hash_manifest")), data_dir=_data_dir(ctx))
        except MediaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['media_count']} media file(s) probed "
                 f"(total duration {result['total_duration_seconds']}s), "
                 f"{result['suspicious_count']} suspicious (report-only)"]
        if result.get("manifest_path"):
            lines.append(f"  manifest: {result['manifest_path']} "
                         f"({result['manifest_count']} hashed, {result['duplicate_group_count']} dup group(s))")
        for s in result["suspicious"][:10]:
            lines.append(f"  ⚠ {s['path']} ({', '.join(s['reasons'])})")
        return CliResult("\n".join(lines))

    @plugin.cli_command("media status", "Available media tools and mount helpers on this host",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def media_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        settings = ({"auto_analyze_on_mount": _auto_analyze(ctx)} if _auto_analyze(ctx) else {})
        result = _media.tool_status(settings=settings)
        if args.get("json"):
            return CliResult(_json(result))
        present = [n for n, p in result["tools"].items() if p]
        missing = [n for n, p in result["tools"].items() if not p]
        return CliResult(f"platform={result['platform']} tools present: {', '.join(present) or '-'}\n"
                         f"  missing: {', '.join(missing) or '-'} · "
                         f"auto_analyze_on_mount={result['auto_analyze_on_mount']}")
