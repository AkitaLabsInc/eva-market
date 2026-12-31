"""Tool handlers for Tabella, adapted for the Eva Python plugin SDK.

Every tool resolves the paths it is about to touch and asks Eva's policy
service first: ``check_read`` for source documents, templates and images, and
``check_write`` for every output path (explicit or defaulted). A refusal fails
closed and nothing is opened, created or executed.

Success results keep the JSON shape of the original tabella MCP tools.
Expected failures that need user action (a missing Python package or external
binary, a policy refusal) return ``ToolError``. Ordinary runtime failures from
the library keep the original ``{"success": False, "error": ...}`` shape.
"""

from __future__ import annotations

from collections.abc import Mapping
import time
from pathlib import Path

from hermes_sdk import ToolError

from . import convert as convert_mod
from . import create as create_mod
from . import read as read_mod
from .utils import MissingDependency, _default_output_path, _get_output_dir

__all__ = ["doc_read", "doc_convert", "doc_create"]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _field(args, name: str, default=None):
    if isinstance(args, Mapping):
        return args.get(name, default)
    return getattr(args, name, default)


def _resolve_path(value) -> Path:
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve()


def _read_refusal(services, path: Path) -> str | None:
    """Eva's read policy for a path; a broken guard fails closed."""
    try:
        return services.policy.check_read(str(path))
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"the read policy could not check this path ({type(exc).__name__}: {exc})"


def _write_refusal(services, path: Path) -> str | None:
    """Eva's write policy for a path; a broken guard fails closed."""
    try:
        return services.policy.check_write(str(path))
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"the write policy could not check this path ({type(exc).__name__}: {exc})"


def _policy_error(action: str, path: Path, refusal: str) -> ToolError:
    return ToolError(
        f"Eva's file policy refuses to {action} {path}: {refusal}. Nothing was run.",
        {"status": "policy_refused", "path": str(path)},
    )


def _missing_error(services, exc: MissingDependency) -> ToolError:
    what = []
    if exc.packages:
        what.append("Python package(s): " + ", ".join(exc.packages))
    if exc.tools:
        what.append("external tool(s): " + ", ".join(exc.tools))
    listing = "; ".join(what) or str(exc)
    detail = f" ({exc.detail})" if exc.detail else ""
    message = (
        f"tabella is missing {listing}{detail}, so nothing ran. "
        "Install the plugin's Python dependencies with `eva pm repair` "
        "(or reinstall with `eva plugins install tabella --force`), then restart Eva."
    )
    if exc.tools or "pandoc" in listing.lower() or "OCR" in (exc.detail or ""):
        message += (
            " For external tools, run `eva tabella install` to see the right "
            "package-manager command for this OS, then re-check with "
            "`eva tabella install --yes`."
        )
    details: dict[str, str | int | float | bool | None] = {"status": "missing_dependency"}
    if exc.packages:
        details["packages"] = ", ".join(exc.packages)
    if exc.tools:
        details["tools"] = ", ".join(exc.tools)
    return ToolError(message, details)


def _content_with_checked_images(services, content):
    """Resolve and policy-check docx image section paths; returns (content, error)."""
    if not isinstance(content, Mapping):
        return content, None
    sections = content.get("sections")
    if not isinstance(sections, list):
        return content, None
    new_sections = []
    changed = False
    for section in sections:
        if (
            isinstance(section, Mapping)
            and section.get("type") == "image"
            and section.get("path")
        ):
            image_path = _resolve_path(section["path"])
            refusal = _read_refusal(services, image_path)
            if refusal:
                return content, _policy_error("read", image_path, refusal)
            if str(section["path"]) != str(image_path):
                section = dict(section)
                section["path"] = str(image_path)
                changed = True
        new_sections.append(section)
    if not changed:
        return content, None
    copied = dict(content)
    copied["sections"] = new_sections
    return copied, None


# --------------------------------------------------------------------------- #
# doc_read
# --------------------------------------------------------------------------- #


def doc_read(services, args) -> object:
    path_text = _field(args, "path")
    if not path_text or not str(path_text).strip():
        return ToolError("I need a 'path' pointing at a document.")

    path = _resolve_path(path_text)
    refusal = _read_refusal(services, path)
    if refusal:
        return _policy_error("read", path, refusal)

    max_chars = _field(args, "max_chars", 1_000_000)
    extract_images = _field(args, "extract_images", True)
    try:
        text = read_mod.read(
            str(path),
            max_chars=max_chars,
            extract_images=bool(extract_images) if extract_images is not None else True,
        )
    except MissingDependency as exc:
        return _missing_error(services, exc)
    except Exception as exc:  # noqa: BLE001 - same shape as the upstream tool
        return {
            "success": False,
            "path": str(path_text),
            "error": f"{type(exc).__name__}: {exc}",
        }

    return {
        "success": True,
        "path": str(path_text),
        "text": text,
        "length": len(text),
        "message": f"Read {len(text)} chars from {path_text}",
    }


# --------------------------------------------------------------------------- #
# doc_convert
# --------------------------------------------------------------------------- #


def doc_convert(services, args) -> object:
    input_text = _field(args, "input_path")
    to_format = _field(args, "to_format")
    if not input_text or not str(input_text).strip():
        return ToolError("I need an 'input_path' pointing at the source document.")
    if not to_format or not str(to_format).strip():
        return ToolError("I need a 'to_format' (e.g. pdf, docx, html, markdown).")

    src = _resolve_path(input_text)
    refusal = _read_refusal(services, src)
    if refusal:
        return _policy_error("read", src, refusal)

    tgt_fmt = str(to_format).lower()
    output_text = _field(args, "output_path")
    if output_text and str(output_text).strip():
        out_file = _resolve_path(output_text)
    else:
        try:
            out_file = _default_output_path(
                src, tgt_fmt, _field(args, "category")
            ).resolve()
        except ValueError as exc:
            return ToolError(str(exc), {"status": "bad_request"})

    refusal = _write_refusal(services, out_file)
    if refusal:
        return _policy_error("write", out_file, refusal)

    try:
        return convert_mod.doc_convert(
            input_path=str(src),
            to_format=str(to_format),
            from_format=_field(args, "from_format"),
            output_path=str(out_file),
            extra_args=_field(args, "extra_args"),
            category=None,
        )
    except MissingDependency as exc:
        return _missing_error(services, exc)
    except Exception as exc:  # noqa: BLE001 - ValueError from hostile args, etc.
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------------- #
# doc_create
# --------------------------------------------------------------------------- #


def doc_create(services, args) -> object:
    fmt = _field(args, "format")
    if not fmt or not str(fmt).strip():
        return ToolError("I need a 'format' (docx, xlsx, pptx, pdf, odt, ods or odp).")
    fmt = str(fmt).lower()
    has_content = ("content" in args) if isinstance(args, Mapping) else hasattr(args, "content")
    if not has_content:
        return ToolError("I need 'content' (plain text, HTML, or a structured dict).")
    content = _field(args, "content")

    output_text = _field(args, "output_path")
    if output_text and str(output_text).strip():
        out_file = _resolve_path(output_text)
    else:
        out_file = (_get_output_dir() / f"doc_{int(time.time())}.{fmt}").resolve()

    template = None
    template_text = _field(args, "template")
    if template_text and str(template_text).strip():
        template_path = _resolve_path(template_text)
        refusal = _read_refusal(services, template_path)
        if refusal:
            return _policy_error("read", template_path, refusal)
        template = str(template_path)

    content, content_error = _content_with_checked_images(services, content)
    if content_error is not None:
        return content_error

    refusal = _write_refusal(services, out_file)
    if refusal:
        return _policy_error("write", out_file, refusal)

    try:
        return create_mod.create_document(
            format=fmt,
            content=content,
            output_path=str(out_file),
            template=template,
            options=_field(args, "options"),
        )
    except MissingDependency as exc:
        return _missing_error(services, exc)
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}
