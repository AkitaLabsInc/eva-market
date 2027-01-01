"""A small pure-standard-library PDF writer for Minutes exports.

It emits PDF 1.4 with the standard Helvetica and Helvetica-Bold Type 1 fonts
(WinAnsiEncoding, no font embedding) and real, selectable text operators — no
images, no OCR, no third-party dependency. Pagination is A4 or Letter with
wrapped text, headings, bullets, numbered items and simple rules. Characters
outside Windows-1252 are substituted with ``?`` (the PDF is honest about it in
the export result).
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Any

__all__ = ["PAGE_SIZES", "count_pages", "pdf_media_box", "render_pdf"]

PAGE_SIZES: dict[str, tuple[float, float]] = {
    "A4": (595.28, 841.89),
    "Letter": (612.0, 792.0),
}

_HELVETICA_CHARS = (
    " !\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`"
    "abcdefghijklmnopqrstuvwxyz{|}~"
)
_HELVETICA_WIDTHS = (
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556,
    278, 278, 584, 584, 584, 556, 1015,
    667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667,
    778, 722, 667, 611, 722, 667, 944, 667, 667, 611,
    278, 278, 278, 469, 556, 333,
    556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556,
    556, 333, 500, 278, 556, 500, 722, 500, 500, 500,
    334, 260, 334, 584,
)
_HELVETICA_BOLD_CHARS = _HELVETICA_CHARS
_HELVETICA_BOLD_WIDTHS = (
    278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278,
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556,
    333, 333, 584, 584, 584, 611, 975,
    722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667,
    778, 722, 667, 611, 722, 667, 944, 667, 667, 611,
    333, 278, 333, 584, 556, 333,
    556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611,
    611, 389, 556, 333, 611, 556, 778, 556, 556, 500,
    389, 280, 389, 584,
)
_FONT_WIDTHS = {
    False: dict(zip(_HELVETICA_CHARS, _HELVETICA_WIDTHS)),
    True: dict(zip(_HELVETICA_BOLD_CHARS, _HELVETICA_BOLD_WIDTHS)),
}
_WIDE_WIDTHS = {
    "—": 1000, "–": 556, "•": 350, "·": 278, "…": 1000, "‘": 222, "’": 222,
    "“": 333, "”": 333, "€": 556, "\u00a0": 278, "§": 556, "°": 400,
}
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def _encodable(char: str) -> bool:
    try:
        char.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


def _char_width(char: str, size: float, bold: bool) -> float:
    widths = _FONT_WIDTHS[bold]
    if char in widths:
        return widths[char] * size / 1000.0
    if char in _WIDE_WIDTHS:
        return _WIDE_WIDTHS[char] * size / 1000.0
    if char in ("\t", "\n", "\r"):
        return 278 * size / 1000.0
    if not _encodable(char):
        char = "?"
    return widths.get(char, 556) * size / 1000.0


def text_width(text: str, size: float, bold: bool = False) -> float:
    """Width in points of a string set in Helvetica (or Helvetica-Bold)."""
    return sum(_char_width(char, size, bold) for char in text)


def _parse_runs(text: str) -> list[tuple[str, bool]]:
    """Split ``**bold**`` markup into (text, bold) runs; strip stray markdown stars/backticks."""
    cleaned = str(text or "").replace("`", "")
    runs: list[tuple[str, bool]] = []
    position = 0
    for match in _BOLD_RE.finditer(cleaned):
        if match.start() > position:
            plain = cleaned[position : match.start()]
            runs.append((plain, False))
        runs.append((match.group(1), True))
        position = match.end()
    if position < len(cleaned):
        runs.append((cleaned[position:], False))
    # Single-star emphasis: drop the markers, keep the words.
    fixed: list[tuple[str, bool]] = []
    for chunk, bold in runs:
        chunk = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?!\*)", r"\1", chunk)
        if chunk:
            fixed.append((chunk, bold))
    return fixed or [("", False)]


def _tokenise(runs: list[tuple[str, bool]]) -> list[tuple[str, bool, bool]]:
    tokens: list[tuple[str, bool, bool]] = []
    pending_space = False
    for text, bold in runs:
        if not text:
            continue
        for piece in re.split(r"(\s+)", text):
            if not piece:
                continue
            if piece.isspace():
                pending_space = True
                continue
            tokens.append((piece, bold, pending_space))
            pending_space = False
    return tokens


def _wrap_runs(
    runs: list[tuple[str, bool]],
    size: float,
    *,
    first_width: float,
    rest_width: float,
) -> list[list[tuple[str, bool]]]:
    """Greedy word wrap with runs; returns lines of (text, bold) runs."""
    lines: list[list[tuple[str, bool]]] = []
    current: list[tuple[str, bool]] = []
    current_width = 0.0
    space_w = _char_width(" ", size, False)
    limit = max(first_width, space_w * 4)

    def push_piece(text: str, bold: bool) -> None:
        nonlocal current_width
        if not text:
            return
        if current and current[-1][1] == bold:
            current[-1] = (current[-1][0] + text, bold)
        else:
            current.append((text, bold))
        current_width += text_width(text, size, bold)

    def newline() -> None:
        nonlocal current, current_width, limit
        lines.append(current)
        current = []
        current_width = 0.0
        limit = max(rest_width, space_w * 4)

    def fit_chars(word: str, available: float, bold: bool) -> str:
        chunk = ""
        used = 0.0
        for char in word:
            char_w = _char_width(char, size, bold)
            if chunk and used + char_w > available:
                break
            chunk += char
            used += char_w
        return chunk or word[:1]

    tokens = _tokenise(runs)
    for word, bold, space_before in tokens:
        add_space = space_before and bool(current) and not current[-1][0].endswith(" ")
        word_w = text_width(word, size, bold)
        needed = (space_w if add_space else 0.0) + word_w
        if current_width + needed <= limit:
            if add_space:
                push_piece(" ", False)
            push_piece(word, bold)
            continue
        if current:
            newline()
        # Empty line now; split the word if it is wider than a whole line.
        remaining = word
        while remaining and text_width(remaining, size, bold) > limit:
            chunk = fit_chars(remaining, limit, bold)
            push_piece(chunk, bold)
            remaining = remaining[len(chunk):]
            if remaining:
                newline()
        if remaining:
            push_piece(remaining, bold)
    if current or not lines:
        lines.append(current)
    return lines


def _encode_run(text: str) -> bytes:
    """Encode text for a PDF literal string (cp1252, escaped)."""
    raw = text.encode("cp1252", "replace")
    out = bytearray()
    for byte in raw:
        if byte in (0x28, 0x29, 0x5C):  # ( ) backslash
            out.append(0x5C)
            out.append(byte)
        elif byte < 0x20:
            out.append(0x20)
        else:
            out.append(byte)
    return bytes(out)


class _Page:
    def __init__(self) -> None:
        self.texts: list[tuple[float, float, list[tuple[str, bool]], float, tuple[float, float, float]]] = []
        self.rules: list[tuple[float, float, float, float, tuple[float, float, float]]] = []


def _created_date(created: str | None) -> str:
    if created:
        match = re.match(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})", created)
        if match:
            return "D:" + "".join(match.groups()) + "Z"
    return "D:" + time.strftime("%Y%m%d%H%M%S", time.gmtime()) + "Z"


def render_pdf(
    blocks: list[Mapping[str, Any]],
    *,
    title: str = "",
    page_size: str = "A4",
    font_size: float = 10.5,
    margin: float = 54.0,
    created: str | None = None,
) -> bytes:
    """Lay out blocks and return PDF file bytes."""
    size_key = str(page_size or "A4")
    if size_key not in PAGE_SIZES:
        raise ValueError(f"page_size must be one of {', '.join(PAGE_SIZES)}")
    try:
        base_size = float(font_size)
        margin_pt = float(margin)
    except (TypeError, ValueError) as exc:
        raise ValueError("font_size and margin must be numbers") from exc
    if not 6.0 <= base_size <= 24.0:
        raise ValueError("font_size must be between 6 and 24 points")
    if not 20.0 <= margin_pt <= 120.0:
        raise ValueError("margin must be between 20 and 120 points")
    width, height = PAGE_SIZES[size_key]
    content_width = width - 2 * margin_pt
    bottom_limit = margin_pt + 24.0
    top_y = height - margin_pt

    pages: list[_Page] = [_Page()]
    state = {"y": top_y, "page": pages[0]}

    def new_page() -> None:
        page = _Page()
        pages.append(page)
        state["page"] = page
        state["y"] = top_y

    def draw_runs(x: float, baseline: float, runs: list[tuple[str, bool]], size: float, color: tuple[float, float, float]) -> None:
        state["page"].texts.append((x, baseline, runs, size, color))

    def emit(
        runs: list[tuple[str, bool]],
        *,
        size: float,
        leading: float,
        color: tuple[float, float, float],
        indent: float = 0.0,
        hang: float = 0.0,
        prefix: str | None = None,
        prefix_bold: bool = False,
        space_before: float = 0.0,
        space_after: float = 0.0,
    ) -> None:
        if space_before and state["y"] < top_y:
            state["y"] -= space_before
        prefix_width = text_width(prefix, size, prefix_bold) if prefix else 0.0
        lines = _wrap_runs(
            runs,
            size,
            first_width=content_width - indent - prefix_width,
            rest_width=content_width - indent - hang,
        )
        for line_index, line in enumerate(lines):
            if line_index == 0 and prefix:
                if line and line[0][1] == prefix_bold:
                    line = [(prefix + line[0][0], prefix_bold)] + line[1:]
                else:
                    line = [(prefix, prefix_bold)] + line
            if state["y"] - leading < bottom_limit:
                new_page()
            baseline = state["y"] - size
            x = margin_pt + indent + (hang if line_index > 0 else 0.0)
            draw_runs(x, baseline, line, size, color)
            state["y"] -= leading
        state["y"] -= space_after

    ink = (0.08, 0.11, 0.20)
    muted = (0.38, 0.42, 0.51)
    heading_color = (0.07, 0.13, 0.28)

    for block in blocks:
        kind = str(block.get("kind") or "paragraph")
        if kind == "title":
            size = max(18.0, round(base_size * 1.85, 1))
            emit(
                [(str(block.get("text") or ""), True)],
                size=size,
                leading=size * 1.2,
                color=(0.05, 0.09, 0.21),
                space_after=8.0,
            )
        elif kind == "meta":
            value = str(block.get("value") or "")
            runs = [(f"{block.get('label')}: ", True), (value, False)] if value else [(f"{block.get('label')}: ", True)]
            emit(runs, size=base_size * 0.93, leading=base_size * 1.35, color=muted, space_after=2.0)
        elif kind == "heading":
            size = round(base_size * 1.28, 1)
            if state["y"] - size * 1.4 < bottom_limit:
                new_page()
            state["y"] -= 8.0 if state["y"] < top_y else 0.0
            baseline = state["y"] - size
            runs = [(str(block.get("text") or ""), True)]
            draw_runs(margin_pt, baseline, runs, size, heading_color)
            state["y"] -= size * 1.35
            # thin rule under the heading
            state["page"].rules.append(
                (margin_pt, state["y"] + 2.5, width - margin_pt, state["y"] + 2.5, (0.84, 0.86, 0.90))
            )
            state["y"] -= 7.0
        elif kind == "paragraph":
            emit(
                _parse_runs(block.get("text") or ""),
                size=base_size,
                leading=base_size * 1.42,
                color=muted if block.get("muted") else ink,
                space_after=5.0,
            )
        elif kind == "bullet":
            level = max(0, int(block.get("level") or 0))
            emit(
                _parse_runs(block.get("text") or ""),
                size=base_size,
                leading=base_size * 1.4,
                color=ink,
                indent=8.0 + level * 14.0,
                hang=11.0,
                prefix="•  ",
                space_after=2.5,
            )
        elif kind == "numbered":
            level = max(0, int(block.get("level") or 0))
            prefix = f"{block.get('number') or '1'}. "
            emit(
                _parse_runs(block.get("text") or ""),
                size=base_size,
                leading=base_size * 1.4,
                color=ink,
                indent=8.0 + level * 14.0,
                hang=max(11.0, text_width(prefix, base_size, False)),
                prefix=prefix,
                space_after=2.5,
            )
        elif kind == "item":
            emit(
                [(str(block.get("title") or ""), True)],
                size=base_size,
                leading=base_size * 1.38,
                color=ink,
                space_before=4.0,
                space_after=1.0,
            )
            detail = str(block.get("detail") or "")
            if detail:
                emit(
                    [(detail, False)],
                    size=base_size * 0.9,
                    leading=base_size * 1.32,
                    color=muted,
                    indent=12.0,
                    space_after=4.0,
                )
        elif kind == "timeline":
            runs: list[tuple[str, bool]] = []
            timestamp = block.get("timestamp")
            speaker = block.get("speaker")
            if timestamp:
                runs.append((f"{timestamp}  ", True))
            if speaker:
                runs.append((f"{speaker}: ", True))
            runs.extend(_parse_runs(block.get("text") or ""))
            emit(
                runs,
                size=base_size,
                leading=base_size * 1.4,
                color=ink,
                indent=8.0,
                hang=0.0,
                space_after=3.0,
            )
        elif kind == "rule":
            if state["y"] - 10 < bottom_limit:
                new_page()
            state["y"] -= 5.0
            state["page"].rules.append(
                (margin_pt, state["y"], width - margin_pt, state["y"], (0.84, 0.86, 0.90))
            )
            state["y"] -= 8.0
        elif kind == "footer":
            emit(
                [(str(block.get("text") or ""), False)],
                size=base_size * 0.82,
                leading=base_size * 1.32,
                color=muted,
                space_before=10.0,
            )
        else:
            emit(_parse_runs(block.get("text") or ""), size=base_size, leading=base_size * 1.42, color=ink, space_after=5.0)

    # Page footers: title left, "Page i of N" right.
    page_count = len(pages)
    footer_size = 8.0
    footer_color = (0.52, 0.56, 0.63)
    for number, page in enumerate(pages, 1):
        left = f"Eva Minutes · {title}".strip(" ·")
        available = content_width * 0.66
        while left and text_width(left, footer_size, False) > available:
            left = left[:-1]
        if left and len(left) < len(f"Eva Minutes · {title}".strip(" ·")):
            left = left.rstrip() + "…"
        if left:
            page.texts.append((margin_pt, 26.0, [(left, False)], footer_size, footer_color))
        right = f"Page {number} of {page_count}"
        right_x = width - margin_pt - text_width(right, footer_size, False)
        page.texts.append((right_x, 26.0, [(right, False)], footer_size, footer_color))

    # ── PDF objects ──
    objects: list[bytes] = [b"", b""]  # 1 Catalog, 2 Pages (filled in below)

    def add_object(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_regular = add_object(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    font_bold = add_object(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
    )
    info_title = _encode_run(title or "Minutes")
    info = (
        b"<< /Title (" + info_title + b") /Producer (Eva Minutes 0.1.0) /Creator (Eva Minutes) "
        b"/CreationDate (" + _created_date(created).encode("ascii") + b") >>"
    )
    info_object = add_object(info)

    page_objects: list[int] = []
    for page in pages:
        ops: list[str] = ["BT"]
        for x, baseline, runs, size, color in page.texts:
            cursor = x
            for text_part, bold in runs:
                if not text_part:
                    continue
                font = "F2" if bold else "F1"
                ops.append(f"{color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg")
                ops.append(f"/{font} {size:.2f} Tf")
                ops.append(f"1 0 0 1 {cursor:.2f} {baseline:.2f} Tm")
                escaped = _encode_run(text_part)
                ops.append("(" + escaped.decode("latin-1") + ") Tj")
                cursor += text_width(text_part, size, bold)
        ops.append("ET")
        for x1, y1, x2, y2, color in page.rules:
            ops.append(
                f"q {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} RG 0.6 w "
                f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S Q"
            )
        stream = ("\n".join(ops) + "\n").encode("latin-1")
        content_index = add_object(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"
        )
        page_dict = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width:.2f} {height:.2f}] "
            f"/Resources << /Font << /F1 {font_regular} 0 R /F2 {font_bold} 0 R >> >> "
            f"/Contents {content_index} 0 R >>"
        ).encode("ascii")
        page_objects.append(add_object(page_dict))

    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{index} 0 R" for index in page_objects)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_objects)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0] * (len(objects) + 1)
    for index, body in enumerate(objects, 1):
        offsets[index] = len(out)
        out += f"{index} 0 obj\n".encode("ascii")
        out += body
        out += b"\nendobj\n"
    xref_position = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for index in range(1, len(objects) + 1):
        out += f"{offsets[index]:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info {info_object} 0 R >>\n"
        f"startxref\n{xref_position}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def count_pages(pdf_bytes: bytes) -> int:
    """Number of page objects in a PDF produced by :func:`render_pdf`."""
    return len(re.findall(rb"/Type /Page /Parent", pdf_bytes or b""))


def pdf_media_box(pdf_bytes: bytes) -> tuple[float, float] | None:
    """Return ``(width, height)`` of the first page's MediaBox, if present."""
    match = re.search(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", pdf_bytes or b"")
    if match is None:
        return None
    return float(match.group(1)), float(match.group(2))
