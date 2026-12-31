"""PDF Shrink for Eva — hit a size limit without wrecking the document.

Declares two tools (toolset ``pdf``, names kept from the community plugin) and
the bundled ``pdf-shrink`` skill. Nothing heavy is imported here: the engine
(pikepdf, PDFium) loads on first tool call, so installing or disabling the
plugin never slows Eva down and a missing dependency surfaces as a clear tool
error rather than a plugin that refuses to load.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall, ToolParams
from pydantic import Field

from . import tools as _tools

plugin = Plugin()

TOOLSET = "pdf"


# ── model inputs (the old tool JSON schemas as strict grouped parameters) ──────


class ShrinkParams(ToolParams, extra="ignore"):
    path: str = Field(
        description=(
            "Path to the source PDF. Absolute paths are best; '~' is expanded. "
            "The file is only ever read."
        )
    )
    target_size: str = Field(
        description=(
            "The size limit to fit under, e.g. '2 MB', '500 KB', '1.5 mb', or a "
            "byte count. Decimal units, the way upload forms quote them: "
            "2 MB = 2,000,000 bytes."
        )
    )
    output_path: str | None = Field(
        default=None,
        description=(
            "Where to write the compressed copy. Optional — the default is next "
            "to the original when that folder is writable, otherwise the current "
            "working directory; the result reports the real path. Must not "
            "already exist; the tool refuses to overwrite a file. Must end in "
            ".pdf, and must be a folder Eva is allowed to write to."
        ),
    )
    aggressive: bool | str = Field(
        default=False,
        description=(
            "Allow the last-resort setting (72 DPI / JPEG quality 36). Only use "
            "when the user would rather have a small file than a crisp one — "
            "scanned text gets noticeably rough below 88 DPI."
        ),
    )
    drop_attachments: bool | str = Field(
        default=False,
        description=(
            "Also remove files embedded inside the PDF (attachments such as "
            "spreadsheets or archives). Only when the user agrees to lose them; "
            "the report names how much this recovers."
        ),
    )
    show_preview: bool | str = Field(
        default=True,
        description=(
            "Render a before/after comparison image of page 1 so the user can "
            "judge quality. Default true."
        ),
    )


class InspectParams(ToolParams, extra="ignore"):
    path: str = Field(description="Path to the PDF to survey. Read-only.")


# ── tools (toolset name kept: `pdf`) ──────────────────────────────────────────


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗜️",
    summary="Shrink a PDF to a target size, locally, without touching the original",
)
def pdf_shrink(ctx: ToolCall, args: ShrinkParams) -> object:
    """Shrink a PDF so it fits under a size limit (for example 2 MB), working
    entirely on this machine — no upload, no API key. Writes a NEW file and
    never modifies the original; an existing output path is refused rather
    than overwritten. Images are downsampled on a measured quality ladder
    until the file fits; the best quality that still fits wins. If the
    limit cannot be reached without making the document unreadable, the
    tool says so, reports the smallest safe size, and saves the best safe
    copy when it is meaningfully smaller. Returns JSON with the output
    path, before/after sizes, the quality used, and a message ready to
    show the user. When the JSON carries a 'preview_image' path, put that
    path in your reply on its own line as MEDIA:<path> so the user sees the
    before/after comparison."""
    return _tools.pdf_shrink(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Explain why a PDF is large and how far it can shrink",
)
def pdf_inspect(ctx: ToolCall, args: InspectParams) -> object:
    """Report why a PDF is large and how much it can shrink, without changing
    anything. Lists the biggest images, their effective print resolution,
    fonts, embedded attachments and duplicates, then gives a verdict
    (images dominate / images not reclaimable / vector-heavy / already
    small). Use it before pdf_shrink when the user asks 'why is this file so
    big?' or 'can this get to 2 MB?'."""
    return _tools.pdf_inspect(ctx.services, args)


plugin.skill(
    "pdf-shrink",
    "skills/pdf-shrink/SKILL.md",
    "Shrink a PDF under a size limit locally; report honestly when impossible.",
)

__all__ = ["plugin"]
