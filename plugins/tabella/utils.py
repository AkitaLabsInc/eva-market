"""Shared helpers for the Tabella document plugin.

Owns output-directory resolution, category-path validation and the
``MissingDependency`` error used to turn a lazy import failure into a clear
tool error.
"""

from __future__ import annotations

import os
from pathlib import Path


class MissingDependency(RuntimeError):
    """A Python package or external binary this operation needs is unavailable.

    ``packages`` are PyPI distribution names (``python-docx``, ``weasyprint``);
    ``tools`` are executable names (``tesseract``, ``pandoc``). The plugin's tool
    layer catches this and returns a ToolError naming what is missing and how to
    install it. Nothing is downloaded or started automatically.
    """

    def __init__(
        self,
        packages: list[str] | tuple[str, ...] = (),
        tools: list[str] | tuple[str, ...] = (),
        detail: str = "",
    ) -> None:
        self.packages = list(packages)
        self.tools = list(tools)
        self.detail = detail
        parts = []
        if self.packages:
            parts.append("Python package(s): " + ", ".join(self.packages))
        if self.tools:
            parts.append("external tool(s): " + ", ".join(self.tools))
        message = "; ".join(parts) or "a required dependency is unavailable"
        if detail:
            message += f" ({detail})"
        super().__init__(message)


def _get_output_dir() -> Path:
    """Resolve the default output directory for generated documents.

    Uses DOCS_OUTPUT_DIR when set, otherwise ~/Documents. This function does
    *not* create the directory: callers check Eva's write policy on the final
    path first, then the library creates the parent folder when it writes.
    """
    d = os.environ.get("DOCS_OUTPUT_DIR")
    if d:
        return Path(d).expanduser()
    return Path.home() / "Documents"


def _is_in_output_dir(path: Path) -> bool:
    """Check whether *path* sits under the configured output directory."""
    try:
        resolved = path.expanduser().resolve()
        user_dir = _get_output_dir().resolve()
        return resolved != user_dir and user_dir in resolved.parents
    except Exception:
        return False


def _check_category(category: str | None) -> str | None:
    """Validate an optional category subfolder.

    A category must be a relative folder name (or nested relative path) under
    the configured output directory; absolute paths and ``..`` components are
    rejected so the category cannot escape it.
    """
    if not category:
        return None
    raw = str(category).strip()
    if not raw:
        return None
    p = Path(raw)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(
            f"invalid category {category!r}: must be a relative folder under "
            "the output directory (no absolute paths or '..')"
        )
    return raw


def _default_output_path(src: Path, tgt_fmt: str, category: str | None = None) -> Path:
    """Default output path for a conversion, without creating directories."""
    base = _get_output_dir()
    checked = _check_category(category)
    if checked:
        base = base / checked
    return base / f"{src.stem}.{tgt_fmt}"


def _resolve_output_dir(category: str | None = None) -> Path:
    """Return the output directory with optional category subfolder, created."""
    base = _get_output_dir()
    checked = _check_category(category)
    out = base / checked if checked else base
    out.mkdir(parents=True, exist_ok=True)
    return out
