"""Minutes export: Markdown, print-ready HTML and pure-stdlib PDF.

When a path is given the bytes are written after ``services.policy.check_write``
allows it; the content is always returned for inline use (text for Markdown and
HTML, base64 for PDF).
"""

from __future__ import annotations

import base64
import re
from typing import Any

from . import conf
from .doc import minutes_to_blocks, markdown_to_blocks, markdown_to_html, render_html, render_markdown
from .errors import MinutesError
from .files import write_bytes
from .model import load_minutes
from .pdf import count_pages, render_pdf

__all__ = ["export_minutes", "PDF_NOTE"]

PDF_NOTE = (
    "PDF 1.4 written by the plugin's pure-stdlib writer: Helvetica / Helvetica-Bold "
    "(standard 14 Type 1 fonts, WinAnsiEncoding), real selectable text, wrapped lines, "
    "headings, bullets and page numbers. Characters outside Windows-1252 are substituted "
    "with '?'. No images, no OCR, no embedded fonts, no compression."
)


def _page_size(services: Any, override: str | None) -> str:
    value = override if override else conf.get_str(services, "pdf_page_size", "A4")
    key = str(value or "A4").strip().lower()
    mapping = {"a4": "A4", "letter": "Letter", "us-letter": "Letter"}
    if key not in mapping:
        raise ValueError("page_size must be A4 or Letter")
    return mapping[key]


def _font_size(services: Any, override: float | None) -> float:
    value = override if override is not None else conf.get_float(services, "pdf_font_size", 10.5)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("font_size must be a number between 6 and 24") from exc
    if not 6.0 <= number <= 24.0:
        raise ValueError("font_size must be between 6 and 24 points")
    return number


def _margin(services: Any) -> float:
    value = conf.get_float(services, "pdf_margin_points", 54.0)
    if not 20.0 <= value <= 120.0:
        raise ValueError("pdf_margin_points setting must be between 20 and 120")
    return value


def _title_from_markdown(markdown_text: str) -> str:
    for line in markdown_text.splitlines():
        match = re.match(r"^#\s+(.*)$", line.strip())
        if match:
            return match.group(1).strip()
    return "Minutes"


def export_minutes(
    services: Any,
    *,
    minutes: Any = None,
    markdown: str | None = None,
    format: str = "markdown",  # noqa: A002 - public tool argument name
    path: str | None = None,
    page_size: str | None = None,
    font_size: float | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Render minutes (canonical object/YAML/JSON) or markdown and optionally write it."""
    fmt = str(format or "markdown").strip().lower()
    if fmt not in {"markdown", "html", "pdf"}:
        raise MinutesError("format must be markdown, html or pdf.", "invalid_arguments")
    if minutes is not None and markdown is not None:
        raise MinutesError("Give either minutes or markdown, not both.", "invalid_arguments")
    if minutes is None and (markdown is None or not str(markdown).strip()):
        raise MinutesError("Give minutes (JSON/YAML) or markdown text.", "invalid_arguments")

    page = _page_size(services, page_size)
    size = _font_size(services, font_size)
    margin = _margin(services)

    resolved_minutes: dict[str, Any] | None = None
    if minutes is not None:
        resolved_minutes = load_minutes(minutes)
        doc_title = str(title or resolved_minutes.get("title") or "Minutes")
        markdown_text = render_markdown(resolved_minutes)
        html_text = render_html(resolved_minutes, page_size=page)
        blocks = minutes_to_blocks(resolved_minutes)
        created = str(resolved_minutes.get("generated_at") or "")
    else:
        markdown_text = str(markdown)
        doc_title = str(title or _title_from_markdown(markdown_text))
        html_text = markdown_to_html(markdown_text, title=doc_title, page_size=page)
        blocks = markdown_to_blocks(markdown_text)
        created = None

    result: dict[str, Any] = {
        "format": fmt,
        "title": doc_title,
        "path": None,
        "written": False,
        "size_bytes": 0,
        "content": None,
        "content_base64": None,
        "encoding": "utf-8",
        "source": "minutes" if resolved_minutes is not None else "markdown",
        "warnings": [],
        "disclosure": (
            "Exported deterministically from the supplied minutes. The PDF contains selectable "
            "text from the standard Helvetica fonts (see pdf.note); no content is verified and "
            "this is not legal advice."
        ),
    }

    if fmt == "markdown":
        data = markdown_text.encode("utf-8")
        result["content"] = markdown_text
    elif fmt == "html":
        data = html_text.encode("utf-8")
        result["content"] = html_text
        result["print_ready"] = True
    else:
        try:
            data = render_pdf(
                blocks,
                title=doc_title,
                page_size=page,
                font_size=size,
                margin=margin,
                created=created or None,
            )
        except ValueError as exc:
            raise MinutesError(str(exc), "invalid_arguments") from exc
        result["content_base64"] = base64.b64encode(data).decode("ascii")
        result["encoding"] = "application/pdf"
        result["pdf"] = {
            "pages": count_pages(data),
            "page_size": page,
            "font_size": size,
            "margin_points": margin,
            "fonts": ["Helvetica", "Helvetica-Bold"],
            "selectable_text": True,
            "note": PDF_NOTE,
        }

    result["size_bytes"] = len(data)
    if path:
        target = write_bytes(services, str(path), data)
        result["path"] = str(target)
        result["written"] = True

    return result
