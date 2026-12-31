"""Offline tests for the create lane: DOCX/XLSX/PPTX/ODT/PDF builders."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from hermes_sdk import ToolError

from conftest import load_plugin, make_host


def _create_mod():
    load_plugin()
    return sys.modules["eva_tabella_plugin.create"]


# ── DOCX ──────────────────────────────────────────────────────────────────────


def test_doc_create_docx_structured_content_via_host(tmp_path):
    pytest.importorskip("docx")
    from docx import Document

    _module, _services, host = make_host(tmp_path)
    out_path = tmp_path / "report.docx"
    with host:
        out = host.call_tool(
            "doc_create",
            {
                "format": "docx",
                "content": {
                    "sections": [
                        {"type": "heading", "text": "H1", "level": 1},
                        {"type": "text", "text": "ALIAS-PAYLOAD"},
                        {"type": "paragraph", "text": "P1"},
                        {"type": "table", "headers": ["col"], "rows": [["v"]]},
                    ]
                },
                "options": {"title": "Doc Title"},
                "output_path": str(out_path),
            },
        )
    assert out["success"] is True, out
    assert out["format"] == "docx"
    assert out["path"] == str(out_path.resolve())
    assert out["message"].startswith(f"MEDIA:{out_path.resolve()}")
    assert out_path.is_file()

    doc = Document(str(out_path))
    body = "\n".join(p.text for p in doc.paragraphs)
    cells = "\n".join(c.text for t in doc.tables for row in t.rows for c in row.cells)
    assert "H1" in body and "ALIAS-PAYLOAD" in body and "P1" in body
    assert "col" in cells and "v" in cells


def test_doc_create_docx_plain_string_becomes_paragraph(tmp_path):
    pytest.importorskip("docx")
    from docx import Document

    create_mod = _create_mod()
    out_path = tmp_path / "plain.docx"
    result = create_mod.create_document(
        format="docx", content="Just one paragraph.", output_path=str(out_path)
    )
    assert result["success"] is True, result
    texts = [p.text for p in Document(str(out_path)).paragraphs if p.text.strip()]
    assert texts == ["Just one paragraph."]


def test_doc_create_docx_refuses_image_inside_content_when_policy_denies(tmp_path):
    module, _services, host = make_host(tmp_path)
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    from hermes_sdk.testing import FakePolicy

    policy = FakePolicy(denied_reads={str(image.resolve())})
    _module, _services, host = make_host(tmp_path, policy=policy)
    out = tmp_path / "out.docx"
    with host:
        result = host.call_tool(
            "doc_create",
            {
                "format": "docx",
                "content": {"sections": [{"type": "image", "path": str(image)}]},
                "output_path": str(out),
            },
        )
    assert isinstance(result, ToolError)
    assert result.details["status"] == "policy_refused"
    assert not out.exists()


def test_doc_create_missing_python_docx_returns_tool_error(tmp_path, monkeypatch):
    _module, _services, host = make_host(tmp_path)
    monkeypatch.setitem(sys.modules, "docx", None)
    out = tmp_path / "out.docx"
    with host:
        result = host.call_tool(
            "doc_create", {"format": "docx", "content": "hello", "output_path": str(out)}
        )
    assert isinstance(result, ToolError)
    assert result.details["status"] == "missing_dependency"
    assert "python-docx" in result.message
    assert "eva pm repair" in result.message
    assert not out.exists()


# ── ODT / ODS / ODP ───────────────────────────────────────────────────────────


def _odt_cells(path):
    from odf import teletype
    from odf.opendocument import load
    from odf.table import TableCell

    return [teletype.extractText(c) for c in load(path).getElementsByType(TableCell)]


def test_odt_table_keeps_headers_and_rows(tmp_path):
    pytest.importorskip("odf.table")
    p = str(tmp_path / "t.odt")
    r = _create_mod().create_document(
        format="odt",
        output_path=p,
        content={
            "sections": [
                {
                    "type": "table",
                    "headers": ["name", "qty"],
                    "rows": [["widget", 3], ["gadget", 7]],
                }
            ]
        },
    )
    assert r["success"], r
    assert _odt_cells(p) == ["name", "qty", "widget", "3", "gadget", "7"]


def test_odt_table_without_headers_still_carries_rows(tmp_path):
    pytest.importorskip("odf.table")
    p = str(tmp_path / "t2.odt")
    r = _create_mod().create_document(
        format="odt",
        output_path=p,
        content={"sections": [{"type": "table", "rows": [["only", "row"]]}]},
    )
    assert r["success"], r
    assert _odt_cells(p) == ["only", "row"]


def test_odt_table_width_follows_the_widest_row(tmp_path):
    pytest.importorskip("odf.table")
    p = str(tmp_path / "ragged.odt")
    r = _create_mod().create_document(
        format="odt",
        output_path=p,
        content={"sections": [{"type": "table", "rows": [["a", "b"], ["c", "d", "kept"]]}]},
    )
    assert r["success"], r
    assert _odt_cells(p) == ["a", "b", "", "c", "d", "kept"]


def test_odt_table_width_follows_rows_when_headers_are_narrower(tmp_path):
    pytest.importorskip("odf.table")
    p = str(tmp_path / "ragged2.odt")
    r = _create_mod().create_document(
        format="odt",
        output_path=p,
        content={
            "sections": [
                {"type": "table", "headers": ["h1"], "rows": [["x", "y", "kept"]]}
            ]
        },
    )
    assert r["success"], r
    assert _odt_cells(p) == ["h1", "", "", "x", "y", "kept"]


def test_odt_table_none_cell_is_blank_not_the_string_none(tmp_path):
    pytest.importorskip("odf.table")
    p = str(tmp_path / "none.odt")
    r = _create_mod().create_document(
        format="odt",
        output_path=p,
        content={"sections": [{"type": "table", "rows": [[None, "v"]]}]},
    )
    assert r["success"], r
    assert _odt_cells(p) == ["", "v"]


def test_odt_text_alias(tmp_path):
    pytest.importorskip("odf.opendocument")
    from odf import teletype, text as odftext
    from odf.opendocument import load

    p = str(tmp_path / "a.odt")
    r = _create_mod().create_document(
        format="odt",
        content={"sections": [{"type": "text", "text": "ALIAS-PAYLOAD"}]},
        output_path=p,
    )
    assert r["success"], r
    paras = load(p).getElementsByType(odftext.P)
    assert any("ALIAS-PAYLOAD" in teletype.extractText(x) for x in paras)


def test_ods_and_odp_create(tmp_path):
    pytest.importorskip("odf.opendocument")
    create_mod = _create_mod()
    ods = tmp_path / "sheet.ods"
    r = create_mod.create_document(
        format="ods",
        content={"sheets": [{"name": "S1", "data": [["a", "b"], ["c", "d"]]}]},
        output_path=str(ods),
    )
    assert r["success"] and ods.stat().st_size > 0, r
    odp = tmp_path / "deck.odp"
    r = create_mod.create_document(
        format="odp",
        content={"slides": [{"title": "T", "bullets": ["one", "two"]}]},
        output_path=str(odp),
    )
    assert r["success"] and odp.stat().st_size > 0, r


# ── XLSX / PPTX ───────────────────────────────────────────────────────────────


def test_xlsx_create_roundtrip(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    out = tmp_path / "book.xlsx"
    r = _create_mod().create_document(
        format="xlsx",
        content={
            "sheets": [
                {
                    "name": "Data",
                    "data": [["Name", "Value"], ["Widget", 3], ["Total", 0]],
                    "formats": {"A1": "bold", "B1": "bold"},
                    "formulas": {"B3": "=B2*2"},
                }
            ]
        },
        output_path=str(out),
    )
    assert r["success"] is True, r
    wb = openpyxl.load_workbook(out)
    ws = wb.active
    assert ws.title == "Data"
    assert ws["A2"].value == "Widget" and ws["B2"].value == 3
    assert ws["B3"].value == "=B2*2"


def test_pptx_create_roundtrip(tmp_path):
    pptx = pytest.importorskip("pptx")
    out = tmp_path / "deck.pptx"
    r = _create_mod().create_document(
        format="pptx",
        content={"slides": [{"title": "Deck Title", "subtitle": "Sub", "bullets": ["one", "two"]}]},
        output_path=str(out),
    )
    assert r["success"] is True, r
    prs = pptx.Presentation(str(out))
    assert len(prs.slides) == 1
    texts = []
    for shape in prs.slides[0].shapes:
        if shape.has_text_frame:
            texts.append(shape.text)
    assert "Deck Title" in texts


# ── PDF ───────────────────────────────────────────────────────────────────────


def test_pdf_from_html_renders_real_pdf(tmp_path):
    weasyprint = pytest.importorskip("weasyprint")
    create_mod = _create_mod()
    out = tmp_path / "page.pdf"
    html = (
        "<html><head><style>@page{size:A4;margin:1cm} body{font-family:serif}</style></head>"
        "<body><h1>Smoke PDF</h1><p>gtk chain works</p></body></html>"
    )
    try:
        r = create_mod.create_document(format="pdf", content={"html": html}, output_path=str(out))
    except create_mod.MissingDependency as exc:
        pytest.skip(f"weasyprint native libraries unavailable: {exc}")
    assert r["success"] is True, r
    assert out.stat().st_size > 500
    assert out.read_bytes().startswith(b"%PDF")


def test_doc_create_tool_pdf_plain_text(tmp_path):
    pytest.importorskip("weasyprint")
    _module, _services, host = make_host(tmp_path)
    out = tmp_path / "doc.pdf"
    with host:
        try:
            result = host.call_tool(
                "doc_create",
                {
                    "format": "pdf",
                    "content": "Hello PDF",
                    "output_path": str(out),
                    "options": {"page_size": "A4", "footer": "Confidential"},
                },
            )
        except Exception as exc:  # pragma: no cover - native libs missing
            pytest.skip(f"weasyprint unavailable: {exc}")
    if isinstance(result, ToolError) and result.details.get("status") == "missing_dependency":
        pytest.skip(result.message)
    assert isinstance(result, dict) and result["success"] is True, result
    assert out.is_file() and out.read_bytes().startswith(b"%PDF")


def test_doc_create_rejects_unsupported_format(tmp_path):
    # Schema refuses unknown formats; the library also refuses defensively.
    _module, _services, host = make_host(tmp_path)
    from hermes_sdk.tools import ArgumentError

    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("doc_create", {"format": "exe", "content": "x"})
    r = _create_mod().create_document(format="exe", content="x", output_path=str(tmp_path / "x"))
    assert r["success"] is False and "Unsupported format" in r["error"]
