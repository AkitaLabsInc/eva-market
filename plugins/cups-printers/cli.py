"""CLI handlers for ``eva cups status|list|info|print|jobs|cancel|enable|disable|set-default``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import cups_core as core
from .cups_core import CupsError

ROOT_HELP = (
    "Usage: eva cups status [--json]\n"
    "       eva cups list [--json]\n"
    "       eva cups info PRINTER [--json]\n"
    "       eva cups print FILE [--printer P] [--copies N] [--options k=v,k=v]\n"
    "                             [--confirm] [--json]\n"
    "       eva cups jobs [--printer P] [--json]\n"
    "       eva cups cancel (--job ID [--printer P] | --printer P --all) [--confirm] [--json]\n"
    "       eva cups enable PRINTER [--confirm] [--json]\n"
    "       eva cups disable PRINTER [--confirm] [--json]\n"
    "       eva cups set-default PRINTER [--confirm] [--json]\n"
    "\n"
    "Paper printers via CUPS (lpstat/lp/cancel/cupsenable…). For 3D printers\n"
    "(OctoPrint/Moonraker) use `eva printers` instead. Mutating commands\n"
    "(print/cancel/enable/disable/set-default) require --confirm."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: CupsError, args: Mapping[str, Any]) -> CliResult:
    if args.get("json"):
        return CliResult(_json({"error": str(exc), "reason": exc.reason}), 1)
    return CliResult(f"✗ {exc}", 1)


def _parse_options(text: Any) -> dict[str, str] | None:
    if not text:
        return None
    out: dict[str, str] = {}
    for chunk in str(text).split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            raise CupsError(f"invalid --options entry {chunk!r}: expected key=value", reason="bad_request")
        key, _, value = chunk.partition("=")
        out[key.strip()] = value.strip()
    return out


def register(plugin) -> None:
    @plugin.cli_command("cups", "CUPS Printers — paper printers via CUPS")
    def cups_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("cups status", "CUPS scheduler reachability, default printer, queues",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def cups_status(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = core.status(ctx.services)
        except CupsError as exc:
            return _fail(exc, args)
        if args.get("json"):
            return CliResult(_json(result))
        if not result["cups_client_present"]:
            return CliResult(f"✗ CUPS client tools not found (lpstat missing)\n  {result['detail']}", 1)
        if not result["server_reachable"]:
            return CliResult(
                f"✗ CUPS scheduler not reachable: {result['scheduler_raw'] or 'lpstat -r gave no output'}"
                + (f"\n  {result['detail']}" if result["detail"] else ""), 1)
        return CliResult(
            f"CUPS scheduler running · default {result['default_printer'] or '-'} · "
            f"{result['printer_count'] if result['printer_count'] is not None else '?'} printer(s)")

    @plugin.cli_command("cups list", "List CUPS printers",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def cups_list(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = core.list_printers(ctx.services)
        except CupsError as exc:
            return _fail(exc, args)
        if args.get("json"):
            return CliResult(_json(result))
        if not result["printers"]:
            return CliResult("No CUPS printers configured.")
        lines = [f"{result['count']} printer(s), default {result['default_printer'] or '-'}:"]
        for row in result["printers"]:
            mark = " (default)" if row.get("is_default") else ""
            state = row["state"] + (f" job {row['current_job']}" if row.get("current_job") else "")
            lines.append(f"  {row['name']}{mark}: {'enabled' if row['enabled'] else 'disabled'}, {state}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "cups info", "Details and lpoptions defaults for one printer",
        arguments=(CliArgument("printer", "CUPS queue name"),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def cups_info(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = core.info(ctx.services, str(args.get("printer") or ""))
        except CupsError as exc:
            return _fail(exc, args)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['printer']}: {result['model'] or 'unknown model'}"]
        details = result["lpstat_long"].get("details") or {}
        for key in ("description", "location", "connection", "content_types"):
            if details.get(key):
                lines.append(f"  {key}: {details[key]}")
        lines.append(f"  media (paper) default: {result['paper_default'] or '-'}")
        lines.append(f"  sides default: {result['sides_default'] or '-'}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "cups print", "Print a file (requires --confirm)",
        arguments=(
            CliArgument("file", "File to print (plugin data dir, profile home or workspace)"),
            CliArgument("--printer", "CUPS queue name (default: CUPS default)"),
            CliArgument("--copies", "Copies (1-99)", kind=int, default=1),
            CliArgument("--options", "Comma-separated allowlisted k=v options, e.g. media=iso_a4_210x297mm,sides=one-sided"),
            CliArgument("--confirm", "Actually print (side effect: paper/toner)", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def cups_print(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        copies = args.get("copies")
        try:
            options = _parse_options(args.get("options"))
            result = core.print_file(
                ctx.services, file=str(args.get("file") or ""), printer=args.get("printer"),
                copies=1 if copies is None else copies, options=options,
                confirm=bool(args.get("confirm")))
        except CupsError as exc:
            return _fail(exc, args)
        if args.get("json"):
            return CliResult(_json(result))
        job = f" job {result['job_id']}" if result.get("job_id") else ""
        return CliResult(f"✓ printing {result['file']} on {result['printer']}{job} "
                         f"(copies {result['copies']})")

    @plugin.cli_command(
        "cups jobs", "List queued print jobs",
        arguments=(CliArgument("--printer", "Only this queue"),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def cups_jobs(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = core.jobs(ctx.services, printer=args.get("printer"))
        except CupsError as exc:
            return _fail(exc, args)
        if args.get("json"):
            return CliResult(_json(result))
        if not result["jobs"]:
            return CliResult("No queued jobs.")
        lines = [f"{result['count']} job(s) via {result['source']}:"]
        for job in result["jobs"]:
            where = job.get("printer") or result.get("printer") or "-"
            when = job.get("submitted") or job.get("status") or "-"
            lines.append(f"  {job['job_id']} on {where} owner {job['owner']} "
                         f"{job['size_bytes']} bytes ({when})")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "cups cancel", "Cancel a job or all jobs on a queue (requires --confirm)",
        arguments=(
            CliArgument("--job", "Job id, e.g. office-printer-12 (or a number with --printer)"),
            CliArgument("--printer", "CUPS queue name"),
            CliArgument("--all", "Cancel all jobs on the queue", flag=True),
            CliArgument("--confirm", "Actually cancel (side effect)", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def cups_cancel(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = core.cancel_job(
                ctx.services, job_id=args.get("job"), printer=args.get("printer"),
                all_jobs=bool(args.get("all")), confirm=bool(args.get("confirm")))
        except CupsError as exc:
            return _fail(exc, args)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ cancelled {result['cancelled']}")

    def _printer_action(fn, done: str):
        def handler(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
            try:
                result = fn(ctx.services, printer=str(args.get("printer") or ""),
                            confirm=bool(args.get("confirm")))
            except CupsError as exc:
                return _fail(exc, args)
            if args.get("json"):
                return CliResult(_json(result))
            return CliResult(f"✓ {done} {result['printer']}")
        return handler

    plugin.cli_command(
        "cups enable", "Enable a printer queue (requires --confirm)",
        arguments=(CliArgument("printer", "CUPS queue name"),
                   CliArgument("--confirm", "Actually enable the queue", flag=True),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )(_printer_action(lambda s, printer, confirm: core.set_enabled(s, printer=printer, enabled=True, confirm=confirm), "enabled"))

    plugin.cli_command(
        "cups disable", "Disable a printer queue (requires --confirm)",
        arguments=(CliArgument("printer", "CUPS queue name"),
                   CliArgument("--confirm", "Actually disable the queue", flag=True),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )(_printer_action(lambda s, printer, confirm: core.set_enabled(s, printer=printer, enabled=False, confirm=confirm), "disabled"))

    plugin.cli_command(
        "cups set-default", "Set the CUPS default printer (requires --confirm)",
        arguments=(CliArgument("printer", "CUPS queue name"),
                   CliArgument("--confirm", "Actually change the default", flag=True),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )(_printer_action(core.set_default, "default printer is now"))
