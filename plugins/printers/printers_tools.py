"""Model-facing tools for the Printers plugin.

The SDK declarations live in ``__init__.py``.  Handlers return JSON values or a
``ToolError`` with a scalar ``reason`` and never include printer API keys.
"""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import printers_service as svc
from .printers_service import PrinterError

logger = logging.getLogger(__name__)


class PrinterParams(ToolParams):
    printer: str | None = Field(
        default=None,
        description="Configured printer name. Optional when exactly one printer is configured.",
    )


class FilesParams(PrinterParams):
    location: str = Field(
        default="local",
        description=(
            "OctoPrint storage location, usually 'local' (default) or 'sdcard'. "
            "Ignored for Moonraker, which always lists the gcodes root."
        ),
    )


class StartParams(PrinterParams):
    file: str = Field(
        description=(
            "Path of the file to print, relative to the storage location, as returned by "
            "printer_files (for example 'Astronaut.gco' or 'parts/bracket.gcode')."
        ),
    )
    location: str = Field(
        default="local",
        description=(
            "OctoPrint storage location, usually 'local' (default) or 'sdcard'. "
            "Ignored for Moonraker, whose start endpoint always uses the gcodes root."
        ),
    )


class PreheatParams(PrinterParams):
    hotend: int | None = Field(
        default=None,
        ge=0,
        le=svc.MAX_HOTEND_TEMP,
        description=(
            "Hotend target temperature in °C (0 turns the heater off). "
            "Omit to leave the hotend unchanged."
        ),
    )
    bed: int | None = Field(
        default=None,
        ge=0,
        le=svc.MAX_BED_TEMP,
        description=(
            "Heated-bed target temperature in °C (0 turns the bed off). "
            "Omit to leave the bed unchanged."
        ),
    )


class GcodeParams(PrinterParams):
    gcode: str = Field(
        description=(
            "One or more G-code lines separated by newlines (for example 'G28\\nM114'). "
            f"At most {svc.MAX_GCODE_LINES} lines and {svc.MAX_GCODE_CHARS} characters."
        ),
    )


def _redact(services: Services, text: str) -> str:
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:
            return text
    return text


def _guard(services: Services, fn) -> Any:
    try:
        return fn()
    except PrinterError as exc:
        return ToolError(_redact(services, str(exc)), {"reason": exc.reason})
    except Exception as exc:  # noqa: BLE001 - tool boundary
        logger.error("printers tool failed (%s)", type(exc).__name__)
        return ToolError(f"Printer request failed ({type(exc).__name__}).")


def list_printers(services: Services) -> Any:
    return _guard(services, lambda: svc.list_printers(services))


def status(services: Services, args: dict) -> Any:
    return _guard(services, lambda: svc.status(services, printer=args.get("printer")))


def files(services: Services, args: dict) -> Any:
    return _guard(
        services,
        lambda: svc.files(
            services,
            printer=args.get("printer"),
            location=args.get("location", "local"),
        ),
    )


def start(services: Services, args: dict) -> Any:
    return _guard(
        services,
        lambda: svc.start_print(
            services,
            args.get("file", ""),
            printer=args.get("printer"),
            location=args.get("location", "local"),
        ),
    )


def pause(services: Services, args: dict) -> Any:
    return _guard(services, lambda: svc.pause(services, printer=args.get("printer")))


def resume(services: Services, args: dict) -> Any:
    return _guard(services, lambda: svc.resume(services, printer=args.get("printer")))


def cancel(services: Services, args: dict) -> Any:
    return _guard(services, lambda: svc.cancel(services, printer=args.get("printer")))


def preheat(services: Services, args: dict) -> Any:
    return _guard(
        services,
        lambda: svc.preheat(
            services,
            hotend=args.get("hotend"),
            bed=args.get("bed"),
            printer=args.get("printer"),
        ),
    )


def gcode(services: Services, args: dict) -> Any:
    return _guard(
        services,
        lambda: svc.send_gcode(services, args.get("gcode", ""), printer=args.get("printer")),
    )
