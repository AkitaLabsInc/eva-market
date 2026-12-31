"""documents.read — read documents via anydoc, pure-Python fallbacks, or OCR.

Engines, in order:
  - Plain text (.txt, .md, .json, .py, .yaml, ...) → direct file read.
  - Office formats (DOCX/DOCM, XLSX/XLSM, PPTX, ODT/ODS/ODP, CSV, EPUB, RTF)
    → anydoc when installed (GitHub-Flavored Markdown), else a pure-Python
    fallback built on python-docx / openpyxl / python-pptx / odfpy or the
    standard library. This keeps reads working on NetBSD/FreeBSD, where the
    Rust wheels for firecrawl-anydoc and liteparse do not exist.
  - PDFs → anydoc (text layer), PyMuPDF if installed, `pdftotext` (poppler)
    if on PATH, then OCR through LiteParse or `pdftoppm` + `tesseract`.
  - Images → LiteParse OCR, else `tesseract` directly.

Only argv lists reach subprocesses; temporary OCR pages go to the system temp
directory via tempfile and are removed.
"""

from __future__ import annotations

import csv
import importlib.util
import re
import shutil
import subprocess
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Optional

from .utils import MissingDependency

# ── Format classification ────────────────────────────────────────────────────

TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".json", ".html", ".htm",
    ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".rst", ".fountain", ".log", ".py", ".js", ".ts", ".css",
}

# Image formats that need OCR (LiteParse + Tesseract).
IMAGE_SUFFIXES = {
    ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".gif",
}

OFFICE_FALLBACK_SUFFIXES = {
    ".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".odt", ".ods", ".odp",
    ".csv", ".epub", ".rtf",
}


def _has_module(name: str) -> bool:
    """Whether a module can be imported (False for blocked/None sys.modules entries)."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


# ── anydoc (primary engine) ──────────────────────────────────────────────────

def _run_anydoc(path: str, timeout: int = 60) -> str:
    """Convert a document to Markdown using anydoc.

    Returns the Markdown text, or empty string if the document has no
    extractable text (e.g. scanned PDF without OCR). Raises ImportError,
    which callers turn into a missing-dependency report.
    """
    import anydoc
    md = anydoc.to_markdown(path)
    return md or ""


# ── LiteParse (OCR engine) ───────────────────────────────────────────────────

def _run_liteparse(path: str, extract_images: bool = True, timeout: int = 120) -> Dict[str, Any]:
    """Parse a document using LiteParse with OCR enabled."""
    try:
        from liteparse import LiteParse, ParseResult
    except ImportError as exc:
        raise MissingDependency(["liteparse"], detail="OCR engine") from exc

    parser = LiteParse(ocr_enabled=extract_images, output_format="text")
    result = parser.parse(path)
    text = ""
    if isinstance(result, ParseResult):
        text = getattr(result, "text", None) or getattr(result, "markdown", None) or ""
    elif isinstance(result, str):
        text = result
    else:
        text = str(result)
    return {
        "text": text,
        "metadata": getattr(result, "metadata", {}) if hasattr(result, "metadata") else {},
    }


# ── Plain text fast path ─────────────────────────────────────────────────────

def _read_text(path: str, max_chars: Optional[int] = None) -> str:
    """Read a text file, or refuse it as binary.

    UTF-8 (BOM tolerated), then cp1252 for the Windows-era latin-1 case, and a
    NUL byte means it was never text.
    """
    data = Path(path).read_bytes()
    if b"\x00" in data[:8192]:
        raise RuntimeError(f"{path} looks binary (NUL bytes) — not a text file")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise RuntimeError(f"{path} is not UTF-8 or Windows-1252 text")
    return text[:max_chars] if max_chars else text


# ── Pure-Python office fallbacks ─────────────────────────────────────────────

def _markdown_table(rows: list[list[str]]) -> str:
    """Render a rectangular-ish list of rows as a GitHub-flavoured Markdown table."""
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    padded = [list(r) + [""] * (width - len(r)) for r in rows]
    header = padded[0]
    out = ["| " + " | ".join(_cell(c) for c in header) + " |",
           "| " + " | ".join("---" for _ in header) + " |"]
    for row in padded[1:]:
        out.append("| " + " | ".join(_cell(c) for c in row) + " |")
    return "\n".join(out)


def _cell(value: Any) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def _docx_to_markdown(path: str) -> str:
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:
        raise MissingDependency(
            ["python-docx"],
            detail="reading .docx without firecrawl-anydoc",
        ) from exc

    doc = Document(str(path))
    lines: list[str] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name if para.style is not None else "") or ""
            if style.startswith("Heading"):
                digits = "".join(ch for ch in style if ch.isdigit()) or "1"
                level = min(max(int(digits), 1), 6)
                lines.append("#" * level + " " + text)
            elif style == "Title":
                lines.append("# " + text)
            elif style.startswith("List"):
                lines.append("- " + text)
            else:
                lines.append(text)
        elif tag == "tbl":
            table = Table(child, doc)
            rows = [[cell.text for cell in row.cells] for row in table.rows]
            if rows:
                lines.append(_markdown_table(rows))
    return "\n\n".join(lines)


def _xlsx_to_markdown(path: str) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise MissingDependency(
            ["openpyxl"],
            detail="reading .xlsx without firecrawl-anydoc",
        ) from exc

    wb = load_workbook(str(path), read_only=True, data_only=True)
    try:
        parts: list[str] = []
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only=True):
                if row is None:
                    continue
                values = ["" if v is None else str(v) for v in row]
                if any(v.strip() for v in values):
                    rows.append(values)
            if not rows:
                continue
            title = ws.title or "Sheet"
            parts.append(f"## {title}\n\n{_markdown_table(rows)}")
        return "\n\n".join(parts)
    finally:
        wb.close()


def _pptx_to_markdown(path: str) -> str:
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise MissingDependency(
            ["python-pptx"],
            detail="reading .pptx without firecrawl-anydoc",
        ) from exc

    prs = Presentation(str(path))
    parts: list[str] = []
    for idx, slide in enumerate(prs.slides, 1):
        lines = [f"## Slide {idx}"]
        title_shape = slide.shapes.title
        if title_shape is not None and title_shape.has_text_frame:
            title = title_shape.text.strip()
            if title:
                lines.append(f"### {title}")
        for shape in slide.shapes:
            if title_shape is not None and shape is title_shape:
                continue
            if getattr(shape, "has_text_frame", False):
                text = shape.text.strip()
                if text and text not in lines:
                    lines.append(text)
            if getattr(shape, "has_table", False):
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                if rows:
                    lines.append(_markdown_table(rows))
        parts.append("\n\n".join(lines))
    return "\n\n".join(parts)


def _odf_to_markdown(path: str, suffix: str) -> str:
    try:
        from odf import teletype
        from odf.opendocument import load
        from odf.table import Table, TableCell, TableRow
        from odf.text import H, P
    except ImportError as exc:
        raise MissingDependency(
            ["odfpy"],
            detail="reading OpenDocument files without firecrawl-anydoc",
        ) from exc

    doc = load(str(path))

    def tag_of(node: Any) -> str:
        qname = getattr(node, "qname", None)
        return qname[1] if isinstance(qname, tuple) and len(qname) > 1 else ""

    def table_rows(table: Any) -> list[list[str]]:
        rows: list[list[str]] = []
        for tr in table.getElementsByType(TableRow):
            cells = [teletype.extractText(tc) for tc in tr.getElementsByType(TableCell)]
            if any(c.strip() for c in cells):
                rows.append(cells)
        return rows

    parts: list[str] = []
    if suffix == ".odt":
        for child in doc.text.childNodes:
            tag = tag_of(child)
            if tag == "h":
                level = child.getAttribute("outlinelevel") or "1"
                try:
                    level = min(max(int(level), 1), 6)
                except (TypeError, ValueError):
                    level = 1
                text = teletype.extractText(child).strip()
                if text:
                    parts.append("#" * level + " " + text)
            elif tag == "p":
                text = teletype.extractText(child).strip()
                if text:
                    parts.append(text)
            elif tag == "table":
                rows = table_rows(child)
                if rows:
                    parts.append(_markdown_table(rows))
    elif suffix == ".ods":
        for child in doc.spreadsheet.childNodes:
            if tag_of(child) != "table":
                continue
            rows = table_rows(child)
            if rows:
                name = child.getAttribute("name") or "Sheet"
                parts.append(f"## {name}\n\n{_markdown_table(rows)}")
    elif suffix == ".odp":
        slide_no = 0
        for child in doc.presentation.childNodes:
            if tag_of(child) != "page":
                continue
            slide_no += 1
            texts = []
            for para in child.getElementsByType(P):
                text = teletype.extractText(para).strip()
                if text:
                    texts.append(text)
            for heading in child.getElementsByType(H):
                text = teletype.extractText(heading).strip()
                if text:
                    texts.append(text)
            if texts:
                parts.append(f"## Slide {slide_no}\n\n" + "\n\n".join(texts))
    return "\n\n".join(parts)


def _csv_to_markdown(path: str) -> str:
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = [row for row in csv.reader(fh) if any(cell.strip() for cell in row)]
    return _markdown_table(rows)


class _TextCollector(HTMLParser):
    BLOCK_TAGS = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "blockquote", "pre",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag in self.BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.chunks.append(data)

    def text(self) -> str:
        raw = "".join(self.chunks)
        lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def _epub_to_markdown(path: str) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(path) as archive:
        names = sorted(
            n for n in archive.namelist()
            if n.lower().endswith((".xhtml", ".html", ".htm"))
        )
        for name in names:
            try:
                markup = archive.read(name).decode("utf-8", errors="replace")
            except OSError:
                continue
            collector = _TextCollector()
            collector.feed(markup)
            text = collector.text()
            if text:
                parts.append(text)
    return "\n\n".join(parts)


def _rtf_to_text(path: str) -> str:
    raw = Path(path).read_bytes().decode("latin-1", errors="replace")

    def _hex(match: re.Match[str]) -> str:
        try:
            return bytes([int(match.group(1), 16)]).decode("cp1252", errors="replace")
        except ValueError:
            return ""

    raw = re.sub(r"\\'([0-9a-fA-F]{2})", _hex, raw)
    raw = raw.replace("\\par", "\n").replace("\\line", "\n")
    raw = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", raw)
    raw = raw.replace("{", "").replace("}", "")
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
    return "\n".join(line for line in lines if line)


def _fallback_office(path: str, suffix: str) -> Optional[str]:
    """Read an office/text format without anydoc; None when no fallback exists."""
    if suffix in (".docx", ".docm"):
        return _docx_to_markdown(path)
    if suffix in (".xlsx", ".xlsm"):
        return _xlsx_to_markdown(path)
    if suffix == ".pptx":
        return _pptx_to_markdown(path)
    if suffix in (".odt", ".ods", ".odp"):
        return _odf_to_markdown(path, suffix)
    if suffix == ".csv":
        return _csv_to_markdown(path)
    if suffix == ".epub":
        return _epub_to_markdown(path)
    if suffix == ".rtf":
        return _rtf_to_text(path)
    return None


# ── OCR helpers ──────────────────────────────────────────────────────────────

def _tesseract_text(tesseract: str, image: Path, timeout: int = 120) -> str:
    result = subprocess.run(
        [tesseract, str(image), "stdout"],
        capture_output=True, text=True, timeout=timeout,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"tesseract exited {result.returncode}: {result.stderr.strip()[:300]}"
        )
    return result.stdout or ""


def _ocr_image(path: str) -> str:
    errors: list[str] = []
    liteparse_present = _has_module("liteparse")
    if liteparse_present:
        try:
            data = _run_liteparse(path, extract_images=True)
            text = data.get("text") or ""
            if text.strip():
                return text
            errors.append("liteparse returned no text")
        except Exception as exc:  # noqa: BLE001 - fall through to tesseract
            errors.append(f"liteparse: {type(exc).__name__}: {exc}")
    tesseract = shutil.which("tesseract")
    if tesseract:
        try:
            text = _tesseract_text(tesseract, Path(path))
            if text.strip():
                return text
            errors.append("tesseract returned no text")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"tesseract: {type(exc).__name__}: {exc}")
    else:
        errors.append("tesseract is not on PATH")
    if not liteparse_present and not tesseract:
        raise MissingDependency(
            ["liteparse"], ["tesseract"],
            detail="OCR for images and scanned PDFs (" + "; ".join(errors) + ")",
        )
    raise RuntimeError("OCR produced no text: " + "; ".join(errors))


def _ocr_pdf_pages(path: str, max_pages: Optional[int] = None) -> str:
    """Render PDF pages with pdftoppm and OCR each with tesseract (argv lists only)."""
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if not pdftoppm or not tesseract:
        return ""
    with tempfile.TemporaryDirectory(prefix="tabella-ocr-") as tmp:
        prefix = Path(tmp) / "page"
        cmd = [pdftoppm, "-png", "-r", "150"]
        if max_pages:
            cmd.extend(["-f", "1", "-l", str(max_pages)])
        cmd.extend([path, str(prefix)])
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if result.returncode != 0:
            raise RuntimeError(
                f"pdftoppm exited {result.returncode}: {result.stderr.strip()[:300]}"
            )
        pages = sorted(Path(tmp).glob("page-*.png"))
        texts = []
        for image in pages:
            text = _tesseract_text(tesseract, image)
            if text.strip():
                texts.append(text)
        return "\n\n".join(texts)


# ── PDF lane ─────────────────────────────────────────────────────────────────

def _pdf_to_text(path: str, extract_images: bool = True, max_pages: Optional[int] = None) -> str:
    errors: list[str] = []
    engines_seen = 0

    # 1. anydoc (text layer)
    try:
        text = _run_anydoc(path)
        engines_seen += 1
        if text.strip():
            return text
        errors.append("anydoc returned no text")
    except ImportError as exc:
        errors.append(f"anydoc is not installed ({exc})")
    except Exception as exc:  # noqa: BLE001 - fall through to next engine
        engines_seen += 1
        errors.append(f"anydoc: {type(exc).__name__}: {exc}")

    # 2. PyMuPDF when installed
    fitz = None
    try:
        import pymupdf as fitz  # type: ignore[no-redef]
    except ImportError:
        try:
            import fitz  # type: ignore[no-redef]
        except ImportError:
            fitz = None
    if fitz is not None:
        engines_seen += 1
        try:
            doc = fitz.open(str(path))
            try:
                count = len(doc)
                if max_pages:
                    count = min(count, max_pages)
                text = "\n\n".join(doc[i].get_text() for i in range(count))
            finally:
                doc.close()
            if text.strip():
                return text
            errors.append("pymupdf returned no text")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"pymupdf: {type(exc).__name__}: {exc}")

    # 3. pdftotext (poppler) when on PATH
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        engines_seen += 1
        try:
            result = subprocess.run(
                [pdftotext, "-layout", path, "-"],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout
            errors.append(
                f"pdftotext exited {result.returncode}: {result.stderr.strip()[:200]}"
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"pdftotext: {type(exc).__name__}: {exc}")

    # 4. OCR lane for scanned PDFs
    if extract_images:
        liteparse_present = _has_module("liteparse")
        if liteparse_present:
            engines_seen += 1
            try:
                data = _run_liteparse(path, extract_images=True)
                text = data.get("text") or ""
                if text.strip():
                    return text
                errors.append("liteparse returned no text")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"liteparse: {type(exc).__name__}: {exc}")
        if shutil.which("pdftoppm") and shutil.which("tesseract"):
            engines_seen += 1
            try:
                text = _ocr_pdf_pages(path, max_pages=max_pages)
                if text.strip():
                    return text
                errors.append("pdftoppm+tesseract returned no text")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"pdftoppm+tesseract: {type(exc).__name__}: {exc}")

    if engines_seen == 0:
        raise MissingDependency(
            ["firecrawl-anydoc"],
            ["pdftotext", "tesseract"],
            detail=(
                "no PDF text extractor or OCR engine is available on this host "
                "(" + "; ".join(errors) + ")"
            ),
        )
    raise RuntimeError("could not extract text from PDF: " + "; ".join(errors))


# ── Main dispatch ────────────────────────────────────────────────────────────

def read(path: str, max_chars: Optional[int] = None, extract_images: bool = True,
         max_pages: Optional[int] = None) -> str:
    """Extract text from a document.

    Dispatch:
      1. Plain text → direct file read (fast path)
      2. Images → OCR (liteparse, else tesseract)
      3. PDFs → anydoc / PyMuPDF / pdftotext, then OCR when needed
      4. Office formats → anydoc, else pure-Python fallback, then OCR
    """
    suffix = Path(path).suffix.lower()

    # 1. Plain text fast path
    if suffix in TEXT_SUFFIXES:
        return _read_text(path, max_chars)

    # 2. Images → OCR
    if suffix in IMAGE_SUFFIXES:
        if not extract_images:
            return ""
        text = _ocr_image(path)
        return text[:max_chars] if max_chars else text

    # 3. PDFs have their own multi-engine lane.
    if suffix == ".pdf":
        text = _pdf_to_text(path, extract_images=extract_images, max_pages=max_pages)
        return text[:max_chars] if max_chars else text

    # 4. Office formats + unknown extensions → anydoc first, then fallback.
    text = ""
    anydoc_missing = not _has_module("anydoc")
    anydoc_error: Optional[str] = None
    if anydoc_missing:
        anydoc_error = "anydoc is not installed"
    else:
        try:
            text = _run_anydoc(path)
        except Exception as exc:  # noqa: BLE001 - fallback boundary
            anydoc_error = f"{type(exc).__name__}: {exc}"

    fallback_error: Optional[str] = None
    fallback_ok = False
    if not text.strip():
        try:
            fallback = _fallback_office(path, suffix)
        except MissingDependency as exc:
            if anydoc_missing:
                raise MissingDependency(
                    exc.packages,
                    detail=f"{exc.detail or exc}; firecrawl-anydoc is also unavailable",
                ) from exc
            if not anydoc_error:
                raise
            fallback_error = str(exc)
        except Exception as exc:  # noqa: BLE001 - corrupt fallback still tries OCR
            fallback_error = f"{type(exc).__name__}: {exc}"
        else:
            if fallback is not None:
                fallback_ok = True
                text = fallback

    # 5. No text yet → OCR fallback (scanned documents / images misnamed).
    if not text.strip() and not fallback_ok:
        try:
            text = _ocr_image(path)
        except MissingDependency as ocr_missing:
            if anydoc_missing and suffix not in OFFICE_FALLBACK_SUFFIXES:
                raise MissingDependency(
                    ["firecrawl-anydoc"],
                    detail=f"no built-in reader for {suffix or 'this type'} and OCR is unavailable",
                ) from ocr_missing
            if suffix in OFFICE_FALLBACK_SUFFIXES and fallback_error:
                raise RuntimeError(
                    f"could not read {path}: anydoc: {anydoc_error or 'no text'}; "
                    f"fallback: {fallback_error}; OCR: {ocr_missing}"
                ) from ocr_missing
            if anydoc_error:
                raise RuntimeError(
                    f"anydoc failed: {anydoc_error}; OCR fallback also failed: {ocr_missing}"
                ) from ocr_missing
            raise RuntimeError(f"both anydoc and OCR returned no text: {ocr_missing}") from ocr_missing
        except Exception as ocr_err:  # noqa: BLE001
            if anydoc_error:
                raise RuntimeError(
                    f"anydoc failed: {anydoc_error}; OCR fallback also failed: {ocr_err}"
                ) from ocr_err
            raise RuntimeError(
                f"both anydoc and OCR returned no text: {ocr_err}"
            ) from ocr_err

    if max_chars:
        text = text[:max_chars]
    return text
