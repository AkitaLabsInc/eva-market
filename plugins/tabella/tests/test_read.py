"""Offline tests for the read lane: text, Office fallbacks, OCR stubs, PDF engines."""

from __future__ import annotations

import os
import stat
import sys
import zipfile
from pathlib import Path

import pytest

from hermes_sdk import ToolError

from conftest import load_plugin, make_host


def _read_mod():
    load_plugin()
    return sys.modules["eva_tabella_plugin.read"]


def _fake_binary(directory: Path, name: str, script: str) -> Path:
    path = directory / name
    path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _block(monkeypatch, *names: str) -> None:
    for name in names:
        monkeypatch.setitem(sys.modules, name, None)


# ── plain text and small fixes ────────────────────────────────────────────────


def test_binary_file_is_refused_not_mangled(tmp_path):
    blob = tmp_path / "image.png"
    blob.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    with pytest.raises(RuntimeError, match="binary"):
        _read_mod()._read_text(str(blob))


def test_windows_1252_text_still_reads(tmp_path):
    f = tmp_path / "legacy.txt"
    f.write_bytes("caf\xe9 na\xefve".encode("cp1252"))
    assert _read_mod()._read_text(str(f)).startswith("caf")


def test_utf8_bom_is_stripped(tmp_path):
    f = tmp_path / "bom.txt"
    f.write_bytes(b"\xef\xbb\xbfhello")
    assert _read_mod()._read_text(str(f)) == "hello"


def test_doc_read_of_plain_text_does_not_need_any_engine(tmp_path, monkeypatch):
    _block(monkeypatch, "anydoc", "liteparse")
    _module, _services, host = make_host(tmp_path)
    src = tmp_path / "notes.md"
    src.write_text("# Title\n\nSome prose.\n", encoding="utf-8")
    with host:
        out = host.call_tool("doc_read", {"path": str(src)})
    assert out["success"] is True
    assert out["text"] == "# Title\n\nSome prose.\n"
    assert out["length"] == len(out["text"])


# ── Office reading: anydoc primary, pure-Python fallbacks ────────────────────


def test_anydoc_is_preferred_when_it_returns_text(tmp_path, monkeypatch):
    read_mod = _read_mod()
    src = tmp_path / "doc.docx"
    src.write_bytes(b"PK\x03\x04")
    monkeypatch.setattr(read_mod, "_run_anydoc", lambda path: "# From anydoc\n\nbody")
    assert "From anydoc" in read_mod.read(str(src))


def test_docx_fallback_reads_heading_paragraph_and_table(tmp_path, monkeypatch):
    docx = pytest.importorskip("docx")
    from docx import Document

    path = tmp_path / "report.docx"
    doc = Document()
    doc.add_heading("Quarterly Report", level=1)
    doc.add_paragraph("Body text for the NetBSD fixture.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Item"
    table.cell(0, 1).text = "Qty"
    table.cell(1, 0).text = "Widget"
    table.cell(1, 1).text = "42"
    doc.save(str(path))

    _block(monkeypatch, "anydoc", "liteparse")
    _module, _services, host = make_host(tmp_path)
    with host:
        out = host.call_tool("doc_read", {"path": str(path)})
    assert out["success"] is True, out
    assert "# Quarterly Report" in out["text"]
    assert "Body text for the NetBSD fixture." in out["text"]
    assert "| Item | Qty |" in out["text"]
    assert "| Widget | 42 |" in out["text"]
    assert out["length"] == len(out["text"])


def test_xlsx_fallback_reads_sheets(tmp_path, monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Prices"
    ws["A1"] = "Name"
    ws["B1"] = "Value"
    ws["A2"] = "Widget"
    ws["B2"] = 42
    path = tmp_path / "book.xlsx"
    wb.save(path)

    _block(monkeypatch, "anydoc", "liteparse")
    read_mod = _read_mod()
    text = read_mod.read(str(path))
    assert "## Prices" in text
    assert "Widget" in text and "42" in text


def test_pptx_fallback_reads_slides(tmp_path, monkeypatch):
    pptx = pytest.importorskip("pptx")
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Deck Title"
    slide.placeholders[1].text = "Bullet one"
    path = tmp_path / "deck.pptx"
    prs.save(str(path))

    _block(monkeypatch, "anydoc", "liteparse")
    text = _read_mod().read(str(path))
    assert "## Slide 1" in text
    assert "Deck Title" in text
    assert "Bullet one" in text


def test_odt_fallback_reads_heading_and_table(tmp_path, monkeypatch):
    pytest.importorskip("odf")
    load_plugin()
    create_mod = sys.modules["eva_tabella_plugin.create"]
    path = tmp_path / "doc.odt"
    result = create_mod.create_document(
        format="odt",
        content={
            "sections": [
                {"type": "heading", "text": "ODT Title", "level": 1},
                {"type": "table", "headers": ["A", "B"], "rows": [["x", "y"]]},
            ]
        },
        output_path=str(path),
    )
    assert result["success"], result

    _block(monkeypatch, "anydoc", "liteparse")
    text = _read_mod().read(str(path))
    assert "# ODT Title" in text
    assert "| A | B |" in text
    assert "| x | y |" in text


def test_csv_and_epub_fallbacks_use_only_the_stdlib(tmp_path, monkeypatch):
    _block(monkeypatch, "anydoc", "liteparse")
    csv_path = tmp_path / "data.csv"
    csv_path.write_text("name,qty\nwidget,3\ngadget,7\n", encoding="utf-8")
    text = _read_mod().read(str(csv_path))
    assert "| name | qty |" in text and "| gadget | 7 |" in text

    epub_path = tmp_path / "book.epub"
    with zipfile.ZipFile(epub_path, "w") as archive:
        archive.writestr("OEBPS/ch1.xhtml", "<html><body><h1>Chapter One</h1><p>Hello epub</p></body></html>")
    text = _read_mod().read(str(epub_path))
    assert "Chapter One" in text and "Hello epub" in text


def test_docx_read_without_python_docx_or_anydoc_explains_what_is_missing(tmp_path, monkeypatch):
    path = tmp_path / "report.docx"
    path.write_bytes(b"PK\x03\x04")
    _block(monkeypatch, "anydoc", "liteparse", "docx", "tesseract")
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    (tmp_path / "empty-bin").mkdir()
    _module, _services, host = make_host(tmp_path)
    with host:
        out = host.call_tool("doc_read", {"path": str(path)})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "missing_dependency"
    assert "python-docx" in out.message


# ── images and OCR ────────────────────────────────────────────────────────────


def test_image_ocr_falls_back_to_tesseract_argv_list(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args_file = tmp_path / "tesseract.args"
    _fake_binary(
        bin_dir,
        "tesseract",
        f'printf "%s\\n" "$@" > {args_file}\necho "SCANNED HELLO 42"\n',
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    _block(monkeypatch, "anydoc", "liteparse")
    image = tmp_path / "scan.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")

    _module, _services, host = make_host(tmp_path)
    with host:
        out = host.call_tool("doc_read", {"path": str(image)})
    assert out["success"] is True, out
    assert "SCANNED HELLO 42" in out["text"]
    recorded = args_file.read_text(encoding="utf-8").splitlines()
    assert recorded[:2] == [str(image), "stdout"]


def test_image_without_ocr_engine_returns_tool_error(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    _block(monkeypatch, "anydoc", "liteparse", "tesseract")
    image = tmp_path / "scan.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    _module, _services, host = make_host(tmp_path)
    with host:
        out = host.call_tool("doc_read", {"path": str(image)})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "missing_dependency"
    assert "tesseract" in out.message
    assert "eva tabella install" in out.message


# ── PDF lane ──────────────────────────────────────────────────────────────────


def test_pdf_uses_pdftotext_when_anydoc_and_pymupdf_are_absent(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args_file = tmp_path / "pdftotext.args"
    _fake_binary(
        bin_dir,
        "pdftotext",
        f'printf "%s\\n" "$@" > {args_file}\nprintf "PDF text layer\\n"\n',
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    _block(monkeypatch, "anydoc", "pymupdf", "fitz", "liteparse")
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    text = _read_mod().read(str(pdf))
    assert "PDF text layer" in text
    recorded = args_file.read_text(encoding="utf-8").splitlines()
    assert recorded == ["-layout", str(pdf), "-"]


def test_scanned_pdf_falls_back_to_pdftoppm_and_tesseract(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_binary(
        bin_dir,
        "pdftotext",
        'exit 1\n',  # text layer missing
    )
    # pdftoppm <opts> <pdf> <prefix>  -> create <prefix>-1.png
    _fake_binary(
        bin_dir,
        "pdftoppm",
        'for last; do :; done\nprintf "\\211PNG\\r\\n\\032\\n" > "${last}-1.png"\nexit 0\n',
    )
    _fake_binary(bin_dir, "tesseract", 'echo "OCR PAGE TEXT"\n')
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    _block(monkeypatch, "anydoc", "pymupdf", "fitz", "liteparse")
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    text = _read_mod().read(str(pdf))
    assert "OCR PAGE TEXT" in text


def test_pdf_with_no_engine_returns_tool_error(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    _block(monkeypatch, "anydoc", "pymupdf", "fitz", "liteparse", "tesseract")
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    _module, _services, host = make_host(tmp_path)
    with host:
        out = host.call_tool("doc_read", {"path": str(pdf)})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "missing_dependency"
    assert "PDF" in out.message
    assert "firecrawl-anydoc" in out.message or "pdftotext" in out.message
