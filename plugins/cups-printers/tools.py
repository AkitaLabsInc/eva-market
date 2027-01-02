"""Model-facing parameter models and tool handlers for the cups-printers plugin.

These are paper printers through CUPS (toolset ``cups``, tools ``cups_*``) —
not the 3D-printer ``printers`` plugin (OctoPrint/Moonraker, ``printer_*``).
"""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .cups_core import CupsError
from . import cups_core as core


class CupsStatusParams(ToolParams):
    """No arguments."""


class CupsListParams(ToolParams):
    """No arguments."""


class CupsInfoParams(ToolParams):
    printer: str = Field(description="CUPS queue name, e.g. 'office-printer'.")


class CupsPrintParams(ToolParams):
    file: str = Field(description="File to print; must be under the plugin data dir, profile home or workspace.")
    printer: str | None = Field(default=None, description="CUPS queue name (default: the CUPS default printer).")
    copies: int = Field(default=1, description="Number of copies, 1-99.")
    options: dict[str, str] | None = Field(
        default=None,
        description="Allowlisted lp -o options, e.g. {\"media\": \"iso_a4_210x297mm\", \"sides\": \"two-sided-long-edge\", \"fit-to-page\": \"true\"}.")
    confirm: bool = Field(default=False, description="Must be true: printing is a side effect (paper and toner).")


class CupsJobsParams(ToolParams):
    printer: str | None = Field(default=None, description="Only this queue's jobs (default: all queues).")


class CupsCancelParams(ToolParams):
    job_id: str | None = Field(
        default=None,
        description="Job to cancel: '<printer>-<number>' (e.g. 'office-printer-12') or a bare number with printer=.")
    printer: str | None = Field(default=None, description="Queue name (required with a numeric job_id, or with all=true).")
    all: bool = Field(default=False, description="Cancel every job on the printer (cancel -a).")
    confirm: bool = Field(default=False, description="Must be true: cancelling a job is a side effect.")


class CupsPrinterParams(ToolParams):
    printer: str = Field(description="CUPS queue name.")
    confirm: bool = Field(default=False, description="Must be true: this changes the printer state.")


def _error(exc: CupsError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services, args: CupsStatusParams) -> object:
    try:
        return core.status(services)
    except CupsError as exc:
        return _error(exc)


def list_printers(services: Services, args: CupsListParams) -> object:
    try:
        return core.list_printers(services)
    except CupsError as exc:
        return _error(exc)


def info(services: Services, args: CupsInfoParams) -> object:
    try:
        return core.info(services, args.printer)
    except CupsError as exc:
        return _error(exc)


def print_file(services: Services, args: CupsPrintParams) -> object:
    try:
        return core.print_file(services, file=args.file, printer=args.printer,
                               copies=args.copies, options=args.options, confirm=args.confirm)
    except CupsError as exc:
        return _error(exc)


def jobs(services: Services, args: CupsJobsParams) -> object:
    try:
        return core.jobs(services, printer=args.printer)
    except CupsError as exc:
        return _error(exc)


def cancel(services: Services, args: CupsCancelParams) -> object:
    try:
        return core.cancel_job(services, job_id=args.job_id, printer=args.printer,
                               all_jobs=args.all, confirm=args.confirm)
    except CupsError as exc:
        return _error(exc)


def enable(services: Services, args: CupsPrinterParams) -> object:
    try:
        return core.set_enabled(services, printer=args.printer, enabled=True, confirm=args.confirm)
    except CupsError as exc:
        return _error(exc)


def disable(services: Services, args: CupsPrinterParams) -> object:
    try:
        return core.set_enabled(services, printer=args.printer, enabled=False, confirm=args.confirm)
    except CupsError as exc:
        return _error(exc)


def set_default(services: Services, args: CupsPrinterParams) -> object:
    try:
        return core.set_default(services, printer=args.printer, confirm=args.confirm)
    except CupsError as exc:
        return _error(exc)
