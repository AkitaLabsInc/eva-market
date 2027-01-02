"""CLI for ``eva webcam list|info|snapshot|clip|status``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .core import WebcamError, WebcamService

ROOT_HELP = (
    "Usage: eva webcam list [--json]\n"
    "       eva webcam info DEVICE [--json]\n"
    "       eva webcam snapshot DEVICE [--size 1280x720] [--json]\n"
    "       eva webcam clip DEVICE [--seconds 5] [--size 1280x720] [--json]\n"
    "       eva webcam status [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("webcam", "Webcams — USB/UVC discovery, probe, snapshot and clip")
    def webcam_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("webcam list", "List USB/UVC webcam devices",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def webcam_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WebcamService(ctx.services).list_devices()
        except WebcamError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if not result["devices"]:
            return CliResult(f"No webcam devices found ({result['platform']}/{result['backend']}).")
        lines = [f"{result['count']} device(s) via {result['backend']} "
                 f"(ffmpeg {'present' if result['ffmpeg_present'] else 'MISSING'}):"]
        for dev in result["devices"]:
            label = dev.get("name") or "(unnamed node)"
            lines.append(f"  {dev['device']}  {label} [{dev.get('kind', 'video')}]")
        if result["notes"]:
            lines.append("Note: " + "; ".join(result["notes"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command("webcam info", "Probe one webcam device",
                        arguments=(CliArgument("device", "Device (/dev/videoN, index or name)"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def webcam_info_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WebcamService(ctx.services).info(str(args.get("device") or ""))
        except WebcamError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['device']} via {result.get('source_tool', 'probe')}"]
        for key in ("driver", "card_type", "bus_info", "driver_version", "video_input",
                    "pixel_format", "input_format", "source"):
            if result.get(key):
                lines.append(f"  {key}: {result[key]}")
        if result.get("width") and result.get("height"):
            lines.append(f"  size: {result['width']}x{result['height']}")
        for stream in result.get("streams", []):
            dims = f" {stream['width']}x{stream['height']}" if stream.get("width") else ""
            lines.append(f"  stream {stream['index']}: {stream['codec_type']} "
                         f"{stream['codec_name']}{dims}")
        return CliResult("\n".join(lines))

    @plugin.cli_command("webcam snapshot", "Grab one PNG frame",
                        arguments=(CliArgument("device", "Device (/dev/videoN, index or name)"),
                                   CliArgument("--size", "Frame size, e.g. 1280x720"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def webcam_snapshot_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WebcamService(ctx.services).snapshot(
                str(args.get("device") or ""), args.get("size"))
        except WebcamError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ snapshot {result['device']} → {result['path']} "
                         f"({result['size_bytes']} bytes)")

    @plugin.cli_command("webcam clip", "Record a short MP4 clip (max 60s)",
                        arguments=(CliArgument("device", "Device (/dev/videoN, index or name)"),
                                   CliArgument("--seconds", "Clip length 1-60", kind=int, default=5),
                                   CliArgument("--size", "Frame size, e.g. 1280x720"),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def webcam_clip_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WebcamService(ctx.services).clip(
                str(args.get("device") or ""),
                int(args["seconds"]) if args.get("seconds") is not None else 5,
                args.get("size"))
        except WebcamError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ clip {result['seconds']}s {result['device']} → {result['path']} "
                         f"({result['size_bytes']} bytes)")

    @plugin.cli_command("webcam status", "ffmpeg, backend, devices and last captures",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def webcam_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = WebcamService(ctx.services).status()
        except WebcamError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"ffmpeg: {result['ffmpeg_version'] or 'MISSING'} ({result['ffmpeg_path']})",
                 f"platform {result['platform']} backend {result['backend']} "
                 f"{'(available)' if result['backend_available'] else '(NOT in this ffmpeg build)'}",
                 f"devices found: {result['devices_found'] if result['devices_found'] is not None else 'n/a'}"
                 + (f" ({', '.join(result['video_nodes'])})" if result["video_nodes"] else ""),
                 f"v4l2-ctl: {'present' if result['v4l2_ctl_present'] else 'absent'}",
                 f"captures dir: {result['captures_dir']}"]
        if result["last_captures"]:
            lines.append("last captures:")
            for cap in result["last_captures"][:5]:
                lines.append(f"  {cap.get('at')} {cap.get('kind')} {cap.get('device')} → {cap.get('path')}")
        return CliResult("\n".join(lines))
