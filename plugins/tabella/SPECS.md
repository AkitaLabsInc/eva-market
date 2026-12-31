# tabella — Specifications (Eva SDK plugin)

Native Eva SDK plugin adapted from `dyiapanis/tabella` (MIT). Three modules,
each with its own engine(s), exposed as the `doc` toolset:

### Read (`read.py`)

Multi-engine dispatch — anydoc primary, pure-Python fallback, OCR fallback:

| Format | Engine | Output | Speed |
|--------|--------|--------|-------|
| DOCX, DOCM | anydoc, else python-docx | GitHub-Flavored Markdown | ~4ms |
| XLSX, XLSM | anydoc, else openpyxl | Markdown tables | ~4ms |
| PPTX | anydoc, else python-pptx | Markdown (slides) | ~4ms |
| ODT, ODS, ODP | anydoc, else odfpy | Markdown (OpenDocument) | ~4ms |
| CSV, EPUB, RTF | anydoc, else stdlib | Markdown / text | instant |
| DOC, XLS, XLSB, PPT, PPS, POT | anydoc | Markdown | ~4ms |
| PDF (text layer) | anydoc, PyMuPDF, or `pdftotext` | Markdown/text | ~4ms |
| PDF (scanned) | LiteParse, else `pdftoppm` + `tesseract` | Plain text | ~1-5s |
| JPG, PNG, TIFF, WEBP | LiteParse, else `tesseract` | Plain text | ~1-5s |
| TXT, MD, JSON, PY, YAML... | Direct read | Raw text | instant |

Dispatch logic:
1. Plain text extension → direct file read (no subprocess)
2. Image extension → OCR (liteparse if installed, else tesseract on PATH)
3. PDF → anydoc / PyMuPDF / pdftotext; if empty/failed, OCR lane
4. Office format → anydoc; if unavailable/failed, pure-Python fallback; then OCR

Tool: `doc_read(path, max_chars, extract_images)`

### Create (`create.py`)

Structured JSON or raw HTML/CSS → document:

| Format | Engine | Input |
|--------|--------|-------|
| DOCX | python-docx | Structured JSON (sections, tables, images) |
| XLSX | openpyxl | Structured JSON (sheets, rows, styles) |
| PPTX | python-pptx | Structured JSON (slides, layouts) |
| PDF | weasyprint | Structured JSON → HTML, or raw HTML/CSS |
| ODT | odfpy | Structured JSON |
| ODS | odfpy | Structured JSON |
| ODP | odfpy | Structured JSON |

PDF generation supports two modes:
- **Document-style**: structured JSON with pages/elements → HTML → PDF
- **Visual-style**: `content={"html": "<html>...</html>"}` with full CSS
  (Grid, Flexbox, gradients, themed colors, custom fonts) → PDF

Tool: `doc_create(format, content, output_path, template, options)`

### Convert (`convert.py`)

Pandoc-based format conversion:

- Markdown → PDF (via xelatex/pdflatex)
- Markdown → DOCX, HTML, ODT, EPUB
- Any pandoc-supported format pair
- PDF inputs are extracted through the read lane first, then converted

Tool: `doc_convert(input_path, to_format, from_format, output_path, extra_args, category)`

### Dependencies

Python packages (declared in `pyproject.toml`, imported lazily):

- `python-docx` — DOCX create/read fallback
- `openpyxl` — XLSX create/read fallback
- `python-pptx` — PPTX create/read fallback
- `odfpy` — ODT/ODS/ODP create/read fallback
- `weasyprint` — HTML/CSS → PDF (needs pango/cairo system libraries)
- `firecrawl-anydoc` — primary Office/PDF reader (Linux/macOS/Windows wheels)
- `liteparse` — OCR for scanned PDFs and images (Linux/macOS/Windows wheels)

External binaries (discovered on PATH, argv lists only):

- `pandoc` — conversion
- `xelatex` / `pdflatex` — PDF output via pandoc
- `tesseract` — OCR fallback for images and (with `pdftoppm`) scanned PDFs
- optional: `pdftotext`, `pdftoppm` (poppler) for PDF fallbacks

`eva tabella install` reports the state of all of the above and installs
missing external tools with the OS package manager (pkgin / pkg / apt-get /
brew) after a prompt, or immediately with `--yes`.

### Environment Variables

| Variable | Purpose | Default |
|----------|---------|---------|
| `DOCS_OUTPUT_DIR` | Default output directory for generated documents | `~/Documents` |
