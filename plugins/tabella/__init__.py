"""Tabella for Eva — read, convert and create documents locally.

Native Eva SDK plugin adapted from ``dyiapanis/tabella`` (MIT). Declares three
tools in the ``doc`` toolset:

  - ``doc_read``     extract text from documents (Office, PDF, text, OCR)
  - ``doc_convert``  convert between formats with pandoc (and a TeX engine for PDF)
  - ``doc_create``   create .docx/.xlsx/.pptx/.pdf/.odt/.ods/.odp from JSON/HTML

Heavy libraries and external binaries are loaded lazily on first tool call, so
importing the plugin (validation, doctor, discovery) never downloads or
executes anything. Missing packages surface as a clear ToolError naming what is
missing and how to install it. ``eva tabella install`` reports external tools
and installs them through the OS package manager after a prompt (or ``--yes``).
"""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolParams,
)
from pydantic import Field

from . import cli as _cli
from . import tools as _tools

plugin = Plugin()

TOOLSET = "doc"


# ── model inputs (the tabella MCP input schemas as typed parameters) ──────────


class ReadParams(ToolParams, extra="ignore"):
    path: str = Field(description="Absolute path to the document.")
    max_chars: int = Field(
        default=1_000_000,
        description="Maximum characters to return.",
    )
    extract_images: bool = Field(
        default=True,
        description="Extract text from images via OCR (LiteParse + Tesseract).",
    )


class ConvertParams(ToolParams, extra="ignore"):
    input_path: str = Field(description="Absolute path to the source document.")
    to_format: str = Field(
        description="Target format: pdf, docx, html, odt, epub, etc.",
    )
    from_format: str | None = Field(
        default=None,
        description=(
            "Optional source format hint (e.g. markdown, html). Pandoc infers "
            "from extension if omitted."
        ),
    )
    output_path: str | None = Field(
        default=None,
        description=(
            "Optional absolute output path. Defaults to the documents directory "
            "(DOCS_OUTPUT_DIR or ~/Documents)."
        ),
    )
    extra_args: list[str] | None = Field(
        default=None,
        description=(
            "Optional extra pandoc CLI flags. Only --toc, --number-sections and "
            "-Vkey=value are accepted."
        ),
    )
    category: str | None = Field(
        default=None,
        description="Optional subfolder under documents/ (e.g. 'reports').",
    )


class CreateParams(ToolParams, extra="ignore"):
    format: Literal["docx", "xlsx", "pptx", "pdf", "odt", "ods", "odp"] = Field(
        description="Output document format.",
    )
    content: str | dict[str, Any] = Field(
        description=(
            "Document content. Accepts plain text, HTML, or a structured dict "
            "(format-specific schema)."
        ),
    )
    output_path: str | None = Field(
        default=None,
        description=(
            "Absolute path for the output file. Defaults to the documents "
            "directory."
        ),
    )
    template: str | None = Field(
        default=None,
        description=(
            "Optional template path — honored by docx (.docx/.dotx) and pptx "
            "(.pptx/.potx) creation: styles, theme, headers/footers and slide "
            "layouts load from the file. Ignored by every other format."
        ),
    )
    options: dict[str, Any] | None = Field(
        default=None,
        description="Optional format-specific options (title, page_size, auto_size, etc.)",
    )


# ── tools (toolset: doc) ──────────────────────────────────────────────────────


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Read and extract text from a document",
)
def doc_read(ctx: ToolCall, args: ReadParams) -> object:
    """Read and extract text from documents. Uses anydoc for office formats
    (DOCX, XLSX, PPTX, ODT, RTF, EPUB, PDF → Markdown) when available, with
    pure-Python fallbacks for DOCX, XLSX, PPTX, ODT/ODS/ODP, CSV, EPUB and RTF;
    uses LiteParse or tesseract for OCR of scanned PDFs and images; plain text
    files read directly. Returns JSON with success, path, text, length and a
    message."""
    return _tools.doc_read(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔄",
    summary="Convert a document between formats with pandoc",
)
def doc_convert(ctx: ToolCall, args: ConvertParams) -> object:
    """Convert documents between formats (PDF, DOCX, HTML, ODT, EPUB, etc.)
    using pandoc + LaTeX. Requires system pandoc and a TeX engine (xelatex or
    pdflatex) for PDF output; run `eva tabella install` to see the install
    command for this OS. PDF inputs are read first (text layer, or OCR for
    scans) and converted from the extracted Markdown. Returns JSON with
    success, output_path, from_format, to_format, pdf_engine and a message
    whose first line is MEDIA:<path>."""
    return _tools.doc_convert(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📝",
    summary="Create a document from structured JSON, text or HTML/CSS",
)
def doc_create(ctx: ToolCall, args: CreateParams) -> object:
    """Create .docx, .xlsx, .pptx, .pdf, .odt, .ods, or .odp documents. For
    PDFs: pass structured JSON for document-style output, or pass
    {"html": "<html>...</html>"} with full CSS (Grid, Flexbox, gradients,
    themes) for visual/print-ready PDFs via WeasyPrint. Supports page_size,
    header, footer, page_numbers options. Returns JSON with success, path,
    format and a message whose first line is MEDIA:<path>."""
    return _tools.doc_create(ctx.services, args)


# ── CLI: `eva tabella ...` ────────────────────────────────────────────────────


@plugin.cli_command("tabella", "Tabella document tools (read, convert, create)")
def tabella_cli(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_group(ctx, args)


@plugin.cli_command(
    "tabella install",
    "Report external tools/Python packages and install missing external tools",
    arguments=(
        CliArgument(
            "--yes",
            flag=True,
            aliases=("-y",),
            help=(
                "Install missing external tools without prompting (uses pkgin, "
                "pkg, apt-get or brew depending on this OS)."
            ),
        ),
    ),
)
def tabella_install(ctx: CliContext, args) -> CliResult:
    return _cli.cmd_install(ctx, args)


__all__ = ["plugin"]
