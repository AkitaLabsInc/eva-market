"""Policy-checked file reads and export writes for whatsapp-tools.

Input files are read only after ``services.policy.check_read`` allows the
resolved path. Output files (Markdown + JSON siblings) are written only after
``services.policy.check_write`` allows each path; a relative output path is
placed under ``services.data_dir`` (the plugin's own data directory).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .errors import WhatsAppError

__all__ = [
    "MAX_READ_BYTES",
    "output_paths",
    "read_export_text",
    "resolve_read_path",
    "resolve_write_path",
    "write_export",
]

# A 25 MiB chat export is far beyond normal usage; guards memory without reading
# an unbounded file into the parser.
MAX_READ_BYTES = 25 * 1024 * 1024


def resolve_read_path(path: Any) -> Path:
    """Expand ``~`` and resolve a read path (relative paths use the working dir)."""
    if not isinstance(path, str) or not path.strip():
        raise WhatsAppError("A file path is required.", "invalid_arguments")
    return Path(os.path.expanduser(path.strip())).resolve()


def resolve_write_path(services: Any, path: Any) -> Path:
    """Resolve an output path; relative paths go under ``services.data_dir``."""
    if not isinstance(path, str) or not path.strip():
        raise WhatsAppError("A file path is required.", "invalid_arguments")
    raw = Path(os.path.expanduser(path.strip()))
    if not raw.is_absolute():
        raw = Path(services.data_dir) / raw
    return raw.resolve()


def read_export_text(
    services: Any, path: Any, *, max_bytes: int = MAX_READ_BYTES
) -> tuple[Path, str]:
    """Read a WhatsApp export file after the read policy allows it."""
    target = resolve_read_path(path)
    denial = services.policy.check_read(str(target))
    if denial:
        raise WhatsAppError(f"Read denied for {target}: {denial}", "read_denied")
    try:
        if not target.exists():
            raise WhatsAppError(f"File not found: {target}", "read_failed")
        if not target.is_file():
            raise WhatsAppError(f"Not a file: {target}", "read_failed")
        size = target.stat().st_size
    except WhatsAppError:
        raise
    except OSError as exc:
        raise WhatsAppError(
            f"Could not read {target}: {exc.strerror or type(exc).__name__}", "read_failed"
        ) from exc
    if size > max_bytes:
        raise WhatsAppError(
            f"{target} is too large to read ({size} bytes; limit {max_bytes}).", "too_large"
        )
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise WhatsAppError(
            f"Could not read {target}: {exc.strerror or type(exc).__name__}", "read_failed"
        ) from exc
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return target, data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise WhatsAppError(f"{target} is not valid UTF-16 text.", "read_failed") from exc
    try:
        return target, data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise WhatsAppError(f"{target} is not valid UTF-8 text.", "read_failed") from exc


def output_paths(target: Path) -> tuple[Path, Path]:
    """Return ``(markdown_path, json_path)`` for a resolved output path.

    A ``.md`` path writes JSON beside it with ``.json``; a ``.json`` path writes
    Markdown beside it with ``.md``; any other suffix gets both siblings.
    """
    suffix = target.suffix.lower()
    if suffix == ".json":
        return target.with_suffix(".md"), target
    if suffix == ".md":
        return target, target.with_suffix(".json")
    return target.with_suffix(".md"), target.with_suffix(".json")


def write_export(
    services: Any,
    out: Any,
    *,
    markdown: str,
    document: dict[str, Any],
) -> dict[str, Any]:
    """Write the Markdown + JSON export to policy-checked paths."""
    base = resolve_write_path(services, out)
    md_path, json_path = output_paths(base)
    for target in (md_path, json_path):
        denial = services.policy.check_write(str(target))
        if denial:
            raise WhatsAppError(f"Write denied for {target}: {denial}", "write_denied")
    md_bytes = markdown.encode("utf-8")
    json_bytes = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        for target, payload in ((md_path, md_bytes), (json_path, json_bytes)):
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(payload)
    except OSError as exc:
        raise WhatsAppError(
            f"Could not write export files: {exc.strerror or type(exc).__name__}", "write_failed"
        ) from exc
    return {
        "written": True,
        "path": str(md_path),
        "json_path": str(json_path),
        "markdown_bytes": len(md_bytes),
        "json_bytes": len(json_bytes),
        "files": [
            {"format": "markdown", "path": str(md_path), "bytes": len(md_bytes)},
            {"format": "json", "path": str(json_path), "bytes": len(json_bytes)},
        ],
    }