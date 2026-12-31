# Tabella for Eva

Read, convert and create documents without leaving your machine.

Native first-party [Eva](../../README.md) SDK plugin adapted from
[`dyiapanis/tabella`](https://github.com/dyiapanis/tabella) (MIT, by
D Yiapanis). The original MIT license is kept in [`LICENSE`](LICENSE).

## Tools (`doc` toolset)

| Tool | What it does |
|------|--------------|
| `doc_read` | Extract text from `.docx`/`.xlsx`/`.pptx`/`.odt`/`.ods`/`.odp`, PDFs, EPUB, RTF, CSV and plain text. OCRs images and scanned PDFs. |
| `doc_convert` | Convert between formats with pandoc (`markdown → pdf/docx/html/odt/epub`, etc.). PDF inputs are extracted first, then converted. |
| `doc_create` | Create `.docx`, `.xlsx`, `.pptx`, `.pdf`, `.odt`, `.ods`, `.odp` from structured JSON, plain text, or raw HTML/CSS (PDF via WeasyPrint). |

Tool parameters and success payloads match the upstream tabella tool surface.
`doc_read_meta` and `doc_edit_pdf` from the portable package are not exposed
here (see [Changes from upstream](#changes-from-upstream)).

## Install

Install the plugin as usual (`eva plugins install tabella --enable`), then
check the external tools it shells out to:

```bash
eva tabella install          # report only; prompts before installing anything
eva tabella install --yes    # install missing external tools without prompting
```

`eva tabella install` reports every external binary, the optional poppler
fallbacks, and the Python packages, then installs missing external tools with
the package manager for this OS:

| OS | Command |
|----|---------|
| NetBSD | `pkgin install pandoc tesseract texlive-collection-latex` |
| FreeBSD | `pkg install pandoc tesseract texlive-full` |
| Linux (Debian/Ubuntu) | `sudo apt-get install -y pandoc tesseract-ocr texlive-xetex` |
| macOS | `brew install pandoc tesseract` and `brew install --cask basictex` |

Python dependencies are declared in [`pyproject.toml`](pyproject.toml) and are
installed by Eva's plugin manager (`eva pm repair` repairs a missing one after
a restart). They are imported lazily, so validation, `doctor` and plugin
discovery never install or execute anything.

### What runs where

| Dependency | Purpose | NetBSD / FreeBSD notes |
|-----------|---------|------------------------|
| `python-docx`, `openpyxl`, `python-pptx`, `odfpy` | create + pure-Python read fallback | pure-Python wheels install from PyPI |
| `weasyprint` | HTML/CSS → PDF | pure-Python wheel; needs system pango/cairo (pkgsrc `pango`, `cairo`) |
| `firecrawl-anydoc` | primary Office/PDF reader | no NetBSD/FreeBSD wheel; **skipped by environment markers**; fallbacks used instead |
| `liteparse` | OCR engine | no NetBSD/FreeBSD wheel; **skipped by environment markers**; tesseract fallback used instead |
| `pandoc` | conversion | system binary on PATH |
| `xelatex`/`pdflatex` | PDF output through pandoc | system binary on PATH |
| `tesseract` | OCR for images / scanned PDFs | system binary on PATH |
| `pdftotext`, `pdftoppm` | optional PDF text/render fallbacks | poppler utilities on PATH |

On NetBSD/FreeBSD, `doc_read` still works for DOCX, XLSX, PPTX, ODT/ODS/ODP,
CSV, EPUB and RTF through pure-Python readers; PDF text extraction uses
`firecrawl-anydoc` if you have it, else PyMuPDF if installed, else `pdftotext`;
OCR uses `liteparse` if present, else `tesseract` (and `pdftoppm` + `tesseract`
for scanned PDF pages).

## Disclosure

- **Runs locally.** No network access, no telemetry, no credentials, no plugin
  settings or key files written.
- **Subprocesses, always as argv lists (never a shell):** `pandoc` and a TeX
  engine (`xelatex`/`pdflatex`) for `doc_convert`; `tesseract` for the image /
  scanned-PDF OCR fallback; `pdftotext` and `pdftoppm` when present for PDF
  fallbacks; and, only when you run `eva tabella install --yes` (or confirm the
  prompt), the OS package manager (`pkgin`, `pkg`, `apt-get` or `brew`).
- **Files read:** only the document, template and docx image paths passed to a
  tool. Each is checked with Eva's `services.policy.check_read` first.
- **Files written:** only the output path passed to a tool, or the default
  path (`DOCS_OUTPUT_DIR`, else `~/Documents/doc_<ts>.<fmt>` /
  `<stem>.<target>`), checked with `services.policy.check_write` first.
- **Temporary files:** extracted PDF Markdown and OCR page images go to the
  system temp directory (`TMPDIR` via `tempfile`) and are deleted.
- **No automatic downloads:** the first-run `setup.sh`/venv bootstrap and the
  optional HTTP MCP server from the portable package are removed. Python
  dependencies come from Eva's plugin manager; external tools only from the
  explicit `eva tabella install` command.
- The pandoc `extra_args` allowlist (`--toc`, `--number-sections`, `-Vkey=value`)
  and format-name grammar are kept, as are the WeasyPrint URL-fetcher gates:
  model-supplied HTML cannot reach the network or host filesystem.

## Changes from upstream

- Native Eva SDK `Plugin()` with `@plugin.tool` handlers instead of
  `plugin.json` + `mcp.json` + stdio/HTTP MCP servers.
- Only the three tools `doc_read`, `doc_convert`, `doc_create` are exposed
  (`doc_read_meta` and `doc_edit_pdf` were dropped; PyMuPDF is no longer a
  dependency, though a PyMuPDF install is still used for PDF reading if present).
- The `setup.sh` / `requirements-pinned.txt` venv bootstrap was removed in
  favour of lazy imports, declared pure-Python dependencies and clear
  `ToolError` messages.
- External tools (pandoc, tesseract, TeX) are never installed silently:
  `eva tabella install` reports them and asks before invoking a package
  manager.
- Added pure-Python readers (DOCX/XLSX/PPTX/ODT/ODS/ODP/CSV/EPUB/RTF),
  `pdftotext`/`pdftoppm` fallbacks and direct `tesseract` OCR so NetBSD and
  FreeBSD remain functional without the Rust read wheels.
- Every tool call checks Eva's read/write policy on the paths involved.

## Development / tests

From the Eva checkout:

```bash
uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/tabella/tests -q
```

Add the pure-Python document libraries so the real DOCX/ODT/PDF tests run
instead of skipping:

```bash
uv run --with pytest --with python-docx --with openpyxl --with python-pptx \
  --with odfpy --with weasyprint --no-project python -m pytest \
  /srv/eva-market/plugins/tabella/tests -q
```

On NetBSD, if `uv run --with pytest` cannot add pydantic to its ephemeral
environment, reuse Eva's install venv site-packages via `PYTHONPATH`:

```bash
SP=$(ls -d /srv/eva-home/installs/*/environments/*/venv/lib/python3.14/site-packages | head -1)
cd /srv/eva-market/plugins/tabella && \
  PYTHONPATH=/srv/eva-agent:$SP uv run --python /usr/pkg/bin/python3.14 --with pytest pytest -q tests
```

Tests that need `pandoc`, `tesseract` or a TeX engine skip cleanly when the
binary is not installed; the rest run offline against `TestHost`/`FakeServices`.
