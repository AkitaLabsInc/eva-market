"""``eva printers ...`` — command-line interface for 3D printers."""

from __future__ import annotations

import json
import sys
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import printers_service as svc
from .printers_service import PrinterError

_USAGE = (
    "Use: eva printers list | status | files | start FILE | pause | resume | cancel | "
    "preheat [--hotend C] [--bed C] | gcode CODE | add NAME --kind K --url URL [--api-key-stdin] | remove NAME\n"
    "Every action accepts --printer NAME (optional when one printer is configured) and --json.\n"
    "Configure LAN printers with: eva config set security.allow_private_urls true"
)

_JSON_FLAG = CliArgument("--json", "Machine-readable output", flag=True)
_PRINTER_OPT = CliArgument("--printer", "Configured printer name (optional when only one is configured)")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def _temp_text(reading: Any) -> str:
    if not isinstance(reading, Mapping):
        return "n/a"
    actual = reading.get("actual")
    target = reading.get("target")
    actual_text = "?" if actual is None else f"{actual:g}"
    target_text = "?" if target is None else f"{target:g}"
    return f"{actual_text} / {target_text} °C (actual / target)"


def _status_text(info: Mapping[str, Any]) -> str:
    lines = [f"Printer {info.get('printer')} ({info.get('kind')}) — {info.get('state')}"]
    lines.append(f"  url:     {info.get('url')}")
    raw = info.get("raw_state")
    if raw and str(raw).lower() != str(info.get("state")):
        lines.append(f"  raw:     {raw}")
    if info.get("state_detail"):
        lines.append(f"  detail:  {info.get('state_detail')}")
    job = info.get("job") if isinstance(info.get("job"), Mapping) else {}
    if job.get("file") or job.get("name"):
        line = f"  job:     {job.get('name') or job.get('file')}"
        if job.get("file") and job.get("name") and job.get("file") != job.get("name"):
            line += f" [{job.get('file')}]"
        progress = job.get("progress_pct")
        if progress is not None:
            line += f" — {progress:g}%"
        lines.append(line)
    if job.get("elapsed_seconds") is not None:
        timing = f"  timing:  elapsed {job.get('elapsed_seconds'):g} s"
        if job.get("remaining_seconds") is not None:
            timing += f", remaining {job.get('remaining_seconds'):g} s"
        if job.get("estimated_seconds") is not None:
            timing += f", estimated {job.get('estimated_seconds'):g} s"
        lines.append(timing)
    temps = info.get("temperatures") if isinstance(info.get("temperatures"), Mapping) else {}
    lines.append(f"  hotend:  {_temp_text(temps.get('hotend'))}")
    lines.append(f"  bed:     {_temp_text(temps.get('bed'))}")
    if temps.get("chamber") is not None:
        lines.append(f"  chamber: {_temp_text(temps.get('chamber'))}")
    for note in info.get("notes") or []:
        lines.append(f"  note:    {note}")
    return "\n".join(lines)


def _files_text(info: Mapping[str, Any]) -> str:
    rows = info.get("files") or []
    scope = f"location {info.get('location')}" if "location" in info else f"root {info.get('root')}"
    header = f"Files on {info.get('printer')} ({info.get('kind')}, {scope}) — {info.get('count')}"
    lines = [header]
    for row in rows:
        size = row.get("size")
        size_text = "-" if size is None else str(size)
        modified = f"  {row.get('modified')}" if row.get("modified") else ""
        lines.append(f"  {str(row.get('type') or 'file'):<9} {size_text:>9}  {row.get('path')}{modified}")
    if not rows:
        lines.append("  (no files)")
    return "\n".join(lines)


def _read_api_key(args: Mapping[str, Any]) -> str:
    from_flag = args.get("api_key")
    from_stdin = bool(args.get("api_key_stdin"))
    if from_flag is not None and from_stdin:
        raise PrinterError("Use either --api-key or --api-key-stdin, not both.", reason="invalid_arguments")
    if from_stdin:
        value = sys.stdin.read().strip()
        if not value:
            raise PrinterError("No API key was provided on standard input.", reason="invalid_arguments")
        return value
    if isinstance(from_flag, str):
        return from_flag.strip()
    return ""


def register(plugin) -> None:
    @plugin.cli_command("printers", "3D printers — OctoPrint and Moonraker/Klipper control")
    def printers_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(_USAGE)

    @plugin.cli_command(
        "printers list",
        "List configured printers (does not contact them)",
        arguments=(_JSON_FLAG,),
    )
    def printers_list(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            payload = svc.list_printers(ctx.services)
        except PrinterError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(payload))
        if not payload["printers"]:
            return CliResult(
                "No printers configured. Add one:\n"
                "  eva printers add NAME --kind octoprint|moonraker --url URL --api-key-stdin"
            )
        lines = [f"Printers ({payload['count']}, source: {payload['source']})"]
        for row in payload["printers"]:
            key = "key set" if row["api_key_set"] else "no key"
            tls = "verify TLS" if row["verify_tls"] else "TLS unverified"
            lines.append(f"  {row['name']}  {row['kind']}  {row['url']}  ({key}, {tls})")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "printers status",
        "Show state, job progress and temperatures",
        arguments=(_PRINTER_OPT, _JSON_FLAG),
    )
    def printers_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.status(ctx.services, printer=args.get("printer"))
        except PrinterError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        return CliResult(_status_text(info))

    @plugin.cli_command(
        "printers files",
        "List files stored on a printer",
        arguments=(
            _PRINTER_OPT,
            CliArgument("--location", "OctoPrint storage location (default local; ignored for Moonraker)", default="local"),
            _JSON_FLAG,
        ),
    )
    def printers_files(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            info = svc.files(
                ctx.services,
                printer=args.get("printer"),
                location=args.get("location") or "local",
            )
        except PrinterError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(info))
        return CliResult(_files_text(info))

    @plugin.cli_command(
        "printers start",
        "Start printing a file already stored on the printer",
        arguments=(
            CliArgument("file", "File path as listed by `eva printers files`"),
            _PRINTER_OPT,
            CliArgument("--location", "OctoPrint storage location (default local; ignored for Moonraker)", default="local"),
            _JSON_FLAG,
        ),
    )
    def printers_start(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.start_print(
                ctx.services,
                args.get("file", ""),
                printer=args.get("printer"),
                location=args.get("location") or "local",
            )
        except PrinterError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        where = row.get("location") or row.get("root")
        return CliResult(f"✓ Start requested for '{row['file']}' on {row['printer']} ({row['kind']}, {where})")

    def _action_command(action: str):
        def handler(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
            try:
                row = svc.job_action(ctx.services, action, printer=args.get("printer"))
            except PrinterError as exc:
                return _fail(exc)
            if args.get("json"):
                return CliResult(_json(row))
            verbs = {"pause": "Pause requested", "resume": "Resume requested", "cancel": "Cancel requested"}
            return CliResult(f"✓ {verbs[action]} for {row['printer']} ({row['kind']})")

        return handler

    @plugin.cli_command(
        "printers pause",
        "Pause the current print",
        arguments=(_PRINTER_OPT, _JSON_FLAG),
    )
    def printers_pause(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _action_command("pause")(ctx, args)

    @plugin.cli_command(
        "printers resume",
        "Resume a paused print",
        arguments=(_PRINTER_OPT, _JSON_FLAG),
    )
    def printers_resume(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _action_command("resume")(ctx, args)

    @plugin.cli_command(
        "printers cancel",
        "Cancel the current print",
        arguments=(_PRINTER_OPT, _JSON_FLAG),
    )
    def printers_cancel(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return _action_command("cancel")(ctx, args)

    @plugin.cli_command(
        "printers preheat",
        "Set hotend and/or bed target temperatures",
        arguments=(
            _PRINTER_OPT,
            CliArgument("--hotend", "Hotend target in °C (0 turns it off)", kind=int),
            CliArgument("--bed", "Bed target in °C (0 turns it off)", kind=int),
            _JSON_FLAG,
        ),
    )
    def printers_preheat(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.preheat(
                ctx.services,
                hotend=args.get("hotend"),
                bed=args.get("bed"),
                printer=args.get("printer"),
            )
        except PrinterError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        targets = row.get("targets") or {}
        parts = []
        if "hotend" in targets:
            parts.append(f"hotend {targets['hotend']} °C")
        if "bed" in targets:
            parts.append(f"bed {targets['bed']} °C")
        return CliResult(f"✓ Preheat sent to {row['printer']} ({row['kind']}): {', '.join(parts)}")

    @plugin.cli_command(
        "printers gcode",
        "Send raw G-code lines to a printer",
        arguments=(
            CliArgument("code", "G-code text; separate multiple lines with newlines"),
            _PRINTER_OPT,
            _JSON_FLAG,
        ),
    )
    def printers_gcode(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.send_gcode(ctx.services, args.get("code", ""), printer=args.get("printer"))
        except PrinterError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Sent {len(row['lines'])} G-code line(s) to {row['printer']} ({row['kind']})")

    @plugin.cli_command(
        "printers add",
        "Add or update a printer in printers.json",
        arguments=(
            CliArgument("name", "Short printer name used by the tools"),
            CliArgument("--kind", "Printer dialect: octoprint or moonraker"),
            CliArgument("--url", "Base URL (OctoPi, OctoEverywhere shared connection, or Moonraker)"),
            CliArgument("--api-key", "API key (visible in shell history; prefer --api-key-stdin)"),
            CliArgument("--api-key-stdin", "Read the API key from standard input", flag=True),
            CliArgument("--no-verify-tls", "Do not verify the TLS certificate for this https printer", flag=True),
            _JSON_FLAG,
        ),
    )
    def printers_add(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        kind = args.get("kind")
        url = args.get("url")
        if kind not in svc.KINDS:
            return _fail(PrinterError("--kind must be 'octoprint' or 'moonraker'.", reason="invalid_arguments"))
        if not isinstance(url, str) or not url.strip():
            return _fail(PrinterError("--url is required.", reason="invalid_arguments"))
        try:
            api_key = _read_api_key(args)
            row = svc.add_printer(
                ctx.services,
                name=args.get("name", ""),
                kind=kind,
                url=url,
                api_key=api_key,
                verify_tls=not bool(args.get("no_verify_tls")),
            )
        except PrinterError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        verb = "Updated" if row["replaced"] else "Added"
        note = ""
        if row["printer"]["kind"] == "octoprint" and not row["printer"]["api_key_set"]:
            note = " (OctoPrint usually needs an API key; set one with --api-key-stdin)"
        return CliResult(f"✓ {verb} printer '{row['printer']['name']}' in {row['path']} ({row['count']} configured){note}")

    @plugin.cli_command(
        "printers remove",
        "Remove a printer from printers.json",
        arguments=(CliArgument("name", "Printer name to remove"), _JSON_FLAG),
    )
    def printers_remove(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.remove_printer(ctx.services, args.get("name", ""))
        except PrinterError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Removed printer '{row['removed']['name']}' ({row['count']} remaining) in {row['path']}")
