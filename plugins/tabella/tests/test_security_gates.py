"""Security gates from the upstream catalog review — negative-case tests.

  1. extra_args allowlist (convert.py): only --toc/--number-sections/-V k=v.
  2. WeasyPrint local-only URL fetcher (create.py): model HTML cannot reach the
     network or host filesystem, and data: payloads are magic-checked.
  3. Format-name grammar (convert.py): no `.lua` reader/writer execution.
  4. CSS escaping (create.py): header/footer text cannot escape `content: '...'`.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import load_plugin, make_host


def _create_mod():
    load_plugin()
    return sys.modules["eva_tabella_plugin.create"]


def _convert_mod():
    load_plugin()
    return sys.modules["eva_tabella_plugin.convert"]


def _md(tmp_path):
    p = tmp_path / "src.md"
    p.write_text("# Title\n\nbody text\n", encoding="utf-8")
    return str(p)


# ── Gate 1: pandoc extra_args allowlist ───────────────────────────────────────


@pytest.mark.parametrize("evil", [
    "--lua-filter=evil.lua", "--filter", "./evil.sh", "--template=/etc/passwd",
])
def test_extra_args_rejects_code_exec_vectors(tmp_path, evil):
    convert_mod = _convert_mod()
    with pytest.raises(ValueError, match="unsupported pandoc argument"):
        convert_mod.doc_convert(_md(tmp_path), "html", extra_args=[evil])


def test_extra_args_accepts_the_allowlist(tmp_path, monkeypatch):
    convert_mod = _convert_mod()
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        Path(cmd[cmd.index("-o") + 1]).write_text("<html></html>", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(
        convert_mod.shutil, "which",
        lambda name: "/usr/bin/pandoc" if name == "pandoc" else None,
    )
    monkeypatch.setattr(convert_mod.subprocess, "run", fake_run)
    out = convert_mod.doc_convert(
        _md(tmp_path), "html", extra_args=["--toc", "-Vmargin=1in"]
    )
    assert out.get("success") is True, out
    assert "--toc" in seen[0] and "-Vmargin=1in" in seen[0]


# ── Gate 2: WeasyPrint local-only fetcher ────────────────────────────────────


def test_fetcher_blocks_host_files_and_network():
    pytest.importorskip("weasyprint")
    fetcher = _create_mod()._safe_url_fetcher(None)
    for url in ("file:///etc/passwd", "file://c/evil.svg",
                "http://evil.example/x.png", "https://evil.example/x.css",
                "//evil.example/x.png"):
        with pytest.raises(ValueError, match="blocked"):
            fetcher(url)


def test_fetcher_allows_data_uri():
    pytest.importorskip("weasyprint")
    fetcher = _create_mod()._safe_url_fetcher(None)
    uri = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    result = fetcher(uri)
    assert result is not None


@pytest.mark.parametrize("evil", [
    "data:application/postscript;base64,JSFQUy1BZG9iZQ==",
    "data:application/eps;base64,JSFQUy1BZG9iZQ==",
    "data:image/eps;base64,JSFQUy1BZG9iZQ==",
    "data:text/html;base64,PHNjcmlwdD4=",
    "data:application/octet-stream;base64,AA==",
])
def test_fetcher_rejects_non_image_data_uris(evil):
    pytest.importorskip("weasyprint")
    fetcher = _create_mod()._safe_url_fetcher(None)
    with pytest.raises(ValueError, match="blocked"):
        fetcher(evil)


@pytest.mark.parametrize("payload", [
    "data:image/png;base64,JSFQUy1BZG9iZS0zLjAgRVBTRi0zLjA=",
    "data:image/svg+xml;base64,JSFQUw==",
    "data:image/png,%25!PS-Adobe-3.0",
    "data:image/png;base64,JSFQ\nUy1BZG9iZS0zLjAgRVBTRi0zLjA=",
    "data:image/png;base64,%4A%53%46%51%55%79%31%42%5A%47%39%69",
    "data:image/png;base64,xdDTxg==",
    "data:image/png,%C5%D0%D3%C6",
])
def test_fetcher_rejects_postscript_payload_hidden_in_an_allowed_type(payload):
    pytest.importorskip("weasyprint")
    fetcher = _create_mod()._safe_url_fetcher(None)
    with pytest.raises(ValueError, match="PostScript"):
        fetcher(payload)


def test_fetcher_confines_file_urls_to_the_font_tmp_dir(tmp_path):
    pytest.importorskip("weasyprint")
    fonts = tmp_path / "t_abc"
    sibling = tmp_path / "t_abc_evil"
    fonts.mkdir()
    sibling.mkdir()
    (sibling / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    (fonts / "ok.woff").write_bytes(b"wOF2")

    fetcher = _create_mod()._safe_url_fetcher(SimpleNamespace(tmp_directory=str(fonts)))
    with pytest.raises(ValueError, match="outside the font temp directory"):
        fetcher("file://" + str(sibling / "secret.txt"))


# ── Gate 3: format-name grammar ───────────────────────────────────────────────


@pytest.mark.parametrize("evil", [
    "evil.lua", "/tmp/x.lua", "a b", "'evil'", "markdown+lua.lua",
])
def test_check_format_rejects_lua_readers(evil):
    with pytest.raises(ValueError, match="must be a built-in pandoc format"):
        _convert_mod()._check_format(evil, "from_format")


@pytest.mark.parametrize("good", [
    "pdf", "markdown", "docx", "markdown+tex_math_dollars",
    "markdown-header_attributes",
])
def test_check_format_accepts_builtin_names(good):
    mod = _convert_mod()
    assert mod._FORMAT_RE.match(good), good
    mod._check_format(good, "to_format")


# ── Gate 4: CSS escaping ──────────────────────────────────────────────────────


def test_css_escape_cannot_smuggle_a_newline():
    malicious = "x'\n@font-face { src: url(http://169.254.169.254/x) }"
    escaped = _create_mod()._css_escape(malicious)
    assert "\n" not in escaped, escaped
    assert "'\\n@font-face" not in escaped, escaped
    assert "\\A " in escaped, escaped
