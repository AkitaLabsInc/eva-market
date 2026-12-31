"""Offline tests for the convert lane (pandoc + LaTeX), with stubbed binaries."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import load_plugin, make_host


def _convert_mod():
    load_plugin()
    return sys.modules["eva_tabella_plugin.convert"]


def _utils_mod():
    load_plugin()
    return sys.modules["eva_tabella_plugin.utils"]


needs_pandoc = pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc not installed")


def _write(tmp_path: Path, name: str = "notes.md") -> Path:
    src = tmp_path / name
    src.write_text("# Heading\n\nSome prose.\n", encoding="utf-8")
    return src


def test_hostile_extra_arg_is_rejected_before_the_dependency_check(tmp_path, monkeypatch):
    convert_mod = _convert_mod()
    src = _write(tmp_path)
    monkeypatch.setattr(convert_mod.shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="unsupported pandoc argument"):
        convert_mod.doc_convert(str(src), to_format="docx", extra_args=["--lua-filter=evil.lua"])


def test_format_name_grammar_rejects_lua_readers_and_accepts_builtin_names():
    convert_mod = _convert_mod()
    for evil in ("evil.lua", "/tmp/x.lua", "a b", "'evil'", "markdown+lua.lua"):
        with pytest.raises(ValueError, match="must be a built-in pandoc format"):
            convert_mod._check_format(evil, "from_format")
    for good in ("pdf", "markdown", "docx", "markdown+tex_math_dollars", "markdown-header_attributes"):
        convert_mod._check_format(good, "to_format")


def test_typ_maps_to_typst():
    assert _convert_mod()._infer_format("typ") == "typst"


def test_missing_pandoc_returns_upstream_error_dict(tmp_path, monkeypatch):
    convert_mod = _convert_mod()
    src = _write(tmp_path)
    monkeypatch.setattr(convert_mod.shutil, "which", lambda name: None)
    _module, _services, host = make_host(tmp_path)
    dst = tmp_path / "out.docx"
    with host:
        out = host.call_tool(
            "doc_convert", {"input_path": str(src), "to_format": "docx", "output_path": str(dst)}
        )
    assert out["success"] is False
    assert "pandoc is not installed" in out["error"]
    assert "eva tabella install" in out["error"]
    assert not dst.exists()


def test_missing_latex_for_pdf_target_is_reported(tmp_path, monkeypatch):
    convert_mod = _convert_mod()
    src = _write(tmp_path)
    monkeypatch.setattr(
        convert_mod.shutil, "which", lambda name: "/usr/bin/pandoc" if name == "pandoc" else None
    )
    _module, _services, host = make_host(tmp_path)
    dst = tmp_path / "out.pdf"
    with host:
        out = host.call_tool(
            "doc_convert", {"input_path": str(src), "to_format": "pdf", "output_path": str(dst)}
        )
    assert out["success"] is False
    assert "LaTeX" in out["error"]


def test_pandoc_success_payload_and_argv_list(tmp_path, monkeypatch):
    convert_mod = _convert_mod()
    src = _write(tmp_path)
    dst = tmp_path / "out.docx"
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        out_path = cmd[cmd.index("-o") + 1]
        Path(out_path).write_bytes(b"fake-docx")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(convert_mod.shutil, "which", lambda name: "/usr/bin/pandoc" if name == "pandoc" else None)
    monkeypatch.setattr(convert_mod.subprocess, "run", fake_run)
    _module, _services, host = make_host(tmp_path)
    with host:
        out = host.call_tool(
            "doc_convert",
            {
                "input_path": str(src),
                "to_format": "docx",
                "output_path": str(dst),
                "extra_args": ["--toc", "-Vmargin=1in"],
            },
        )
    assert out["success"] is True, out
    assert out["output_path"] == str(dst.resolve())
    assert out["from_format"] == "markdown"
    assert out["to_format"] == "docx"
    assert out["extracted_text"] is False
    assert out["pdf_engine"] is None
    assert out["message"].startswith(f"MEDIA:{dst.resolve()}")
    cmd, kwargs = calls[0]
    assert cmd[:6] == [
        "pandoc", str(src.resolve()), "-o", str(dst.resolve()), "-f", "markdown",
    ]
    assert cmd[6:] == ["-t", "docx", "--toc", "-Vmargin=1in"]
    assert "shell" not in kwargs
    assert kwargs.get("capture_output") is True


def test_pdf_input_is_extracted_to_temp_markdown_then_removed(tmp_path, monkeypatch):
    convert_mod = _convert_mod()
    src = tmp_path / "source.pdf"
    src.write_bytes(b"%PDF-1.7\n")
    dst = tmp_path / "source.docx"
    seen = {}

    def fake_extract(path):
        return "# Extracted\n\nBody text"

    def fake_run(cmd, **kwargs):
        temp_md = Path(cmd[1])
        seen["temp"] = temp_md
        seen["content"] = temp_md.read_text(encoding="utf-8")
        seen["fmt"] = cmd[cmd.index("-f") + 1]
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"converted")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(convert_mod, "_extract_pdf", fake_extract)
    monkeypatch.setattr(convert_mod.shutil, "which", lambda name: "/usr/bin/pandoc" if name == "pandoc" else None)
    monkeypatch.setattr(convert_mod.subprocess, "run", fake_run)
    _module, _services, host = make_host(tmp_path)
    with host:
        out = host.call_tool(
            "doc_convert", {"input_path": str(src), "to_format": "docx", "output_path": str(dst)}
        )
    assert out["success"] is True, out
    assert out["from_format"] == "pdf"
    assert out["extracted_text"] is True
    assert seen["content"].startswith("# Extracted")
    assert seen["fmt"] == "markdown"
    assert seen["temp"].suffix == ".md"
    assert not seen["temp"].exists()


def test_default_output_path_uses_docs_dir_and_category(tmp_path, monkeypatch):
    convert_mod = _convert_mod()
    docs = tmp_path / "docs"
    monkeypatch.setenv("DOCS_OUTPUT_DIR", str(docs))
    src = _write(tmp_path)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"<html></html>")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(convert_mod.shutil, "which", lambda name: "/usr/bin/pandoc" if name == "pandoc" else None)
    monkeypatch.setattr(convert_mod.subprocess, "run", fake_run)
    _module, _services, host = make_host(tmp_path)
    with host:
        out = host.call_tool(
            "doc_convert", {"input_path": str(src), "to_format": "HTML", "category": "reports"}
        )
    expected = docs.resolve() / "reports" / "notes.html"
    assert out["success"] is True, out
    assert out["output_path"] == str(expected)
    assert expected.is_file()


def test_category_traversal_is_refused_by_library(tmp_path, monkeypatch):
    convert_mod = _convert_mod()
    src = _write(tmp_path)
    monkeypatch.setattr(convert_mod.shutil, "which", lambda name: "/usr/bin/pandoc" if name == "pandoc" else None)
    with pytest.raises(ValueError, match="invalid category"):
        convert_mod.doc_convert(str(src), to_format="html", category="../escape")


def test_hostile_extra_args_via_tool_returns_error_dict(tmp_path):
    _module, _services, host = make_host(tmp_path)
    src = _write(tmp_path)
    dst = tmp_path / "out.html"
    with host:
        out = host.call_tool(
            "doc_convert",
            {
                "input_path": str(src),
                "to_format": "html",
                "output_path": str(dst),
                "extra_args": ["--lua-filter=evil.lua"],
            },
        )
    assert out["success"] is False
    assert "unsupported pandoc argument" in out["error"]
    assert not dst.exists()


def test_output_dir_rule_lives_in_one_place(tmp_path, monkeypatch):
    utils = _utils_mod()
    docs = tmp_path / "docs"
    monkeypatch.setenv("DOCS_OUTPUT_DIR", str(docs))
    assert utils._get_output_dir() == docs
    assert not docs.exists(), "getting the default path must not create it before policy checks"
    assert utils._resolve_output_dir("reports") == docs / "reports"
    assert (docs / "reports").is_dir()


@needs_pandoc
def test_real_pandoc_markdown_to_html(tmp_path):
    convert_mod = _convert_mod()
    src = _write(tmp_path)
    dst = tmp_path / "notes.html"
    out = convert_mod.doc_convert(str(src), to_format="html", output_path=str(dst))
    assert out["success"] is True, out
    assert "Some prose" in dst.read_text(encoding="utf-8")


@needs_pandoc
def test_real_pandoc_typst_input(tmp_path):
    convert_mod = _convert_mod()
    src = tmp_path / "note.typ"
    src.write_text("= Heading\n\nSome prose.\n", encoding="utf-8")
    dst = tmp_path / "note.html"
    out = convert_mod.doc_convert(str(src), to_format="html", output_path=str(dst))
    assert out["success"] is True, out
    assert out["from_format"] == "typst"
