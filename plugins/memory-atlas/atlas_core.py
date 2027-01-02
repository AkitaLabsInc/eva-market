"""Memory Atlas core: a holographic graph layer over Eva's library and archive.

Layers, bottom to top:

1. **Extract** — files become editable text: plain/markdown direct, HTML
   stripped, Office/OpenDocument/EPUB documents unpacked from their zip XML,
   PDFs through a best-effort stream extractor (real libraries preferred when
   present), images through ``tesseract`` when available (otherwise recorded
   as needing OCR, never silently dropped).
2. **Chunk** — long texts split into overlapping chunks linked to their file.
3. **Link** — entity nodes (capitalized phrases, [[wikilinks]], frontmatter
   tags, archive keywords), exact-content dedupe, near-duplicate flagging via
   token Jaccard, and rare-token co-occurrence edges between documents.
4. **Layout** — union-find clusters placed deterministically on a sphere
   (golden-angle spiral); every node gets stable x/y/z "holographic"
   coordinates, so the map is explorable and diffs cleanly between runs.
5. **Recall** — multichannel search: FTS5 keyword channel, entity/alias
   channel, graph-walk channel (neighbours of the best seeds, decayed), and a
   recency channel, fused with reciprocal-rank fusion.
6. **Cache** — adjacency rebuilt at ingest; query results and per-node
   context packs (title + neighbour titles) precached in sqlite and
   invalidated whenever the graph changes.

Storage is one sqlite file (``memories/atlas.db`` under the profile) using
only the standard library.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import io
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import time
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,            -- file | chunk | note | entity
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  source_path TEXT NOT NULL DEFAULT '',
  source_id TEXT NOT NULL DEFAULT '',
  sha TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '',
  trust REAL NOT NULL DEFAULT 0.5,
  cluster INTEGER NOT NULL DEFAULT -1,
  x REAL NOT NULL DEFAULT 0, y REAL NOT NULL DEFAULT 0, z REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS nodes_sha ON nodes(sha);
CREATE INDEX IF NOT EXISTS nodes_kind ON nodes(kind);
CREATE TABLE IF NOT EXISTS edges (
  src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL,
  weight REAL NOT NULL DEFAULT 0.5,
  PRIMARY KEY (src, dst, kind)
);
CREATE INDEX IF NOT EXISTS edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
CREATE TABLE IF NOT EXISTS aliases (
  alias TEXT PRIMARY KEY, node_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
  key TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS vectors (
  node_id TEXT PRIMARY KEY, vec TEXT NOT NULL DEFAULT '{}'
);
CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
  title, body, content='nodes', content_rowid='rowid', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS nodes_ai AFTER INSERT ON nodes BEGIN
  INSERT INTO nodes_fts(rowid, title, body) VALUES (new.rowid, new.title, new.body);
END;
CREATE TRIGGER IF NOT EXISTS nodes_au AFTER UPDATE OF title, body ON nodes BEGIN
  INSERT INTO nodes_fts(nodes_fts, rowid, title, body) VALUES ('delete', old.rowid, old.title, old.body);
  INSERT INTO nodes_fts(rowid, title, body) VALUES (new.rowid, new.title, new.body);
END;
CREATE TRIGGER IF NOT EXISTS nodes_ad AFTER DELETE ON nodes BEGIN
  INSERT INTO nodes_fts(nodes_fts, rowid, title, body) VALUES ('delete', old.rowid, old.title, old.body);
END;
"""

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_'/-]{2,}", re.IGNORECASE)
_ENTITY_RE = re.compile(r"\b([A-Z][A-Za-z0-9&.'-]+(?:\s+(?:[A-Z][A-Za-z0-9&.'-]+|de|the|of)){0,3})\b")
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)")
_STOP = set(
    "the and for with that this from have has are was were will would can could should into "
    "then than them they been also its it's not but all any each other more most such only "
    "when where which while about after before between through during without within".split()
)
_TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".rst", ".json", ".csv", ".html", ".htm", ".log", ".text"}
_ZIP_SUFFIXES = {".docx", ".odt", ".xlsx", ".pptx", ".epub"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}


class AtlasError(Exception):
    """User-facing atlas problem."""


def _now() -> float:
    return time.time()


def _node_id(kind: str, key: str) -> str:
    digest = hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:16]
    return f"{kind}:{digest}"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def tokens(text: str) -> set[str]:
    out = set()
    for raw in _TOKEN_RE.findall(text.lower()):
        tok = raw.strip("-/'")
        if len(tok) >= 3 and tok not in _STOP and not tok.isdigit():
            out.add(tok)
    return out


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


# ── text extraction ─────────────────────────────────────────────────────────


class _TextStripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _html_to_text(raw: str) -> str:
    stripper = _TextStripper()
    try:
        stripper.feed(raw)
    except Exception:
        return html_lib.unescape(re.sub(r"<[^>]+>", " ", raw))
    text = " ".join("".join(stripper.parts).split())
    return text


def _zip_xml_text(data: bytes, suffix: str) -> str:
    parts: list[str] = []
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise AtlasError(f"corrupt zip-based document: {exc}") from exc
    names = archive.namelist()
    wanted = {
        ".docx": [n for n in names if n.startswith("word/") and n.endswith(".xml") and "document" in n],
        ".xlsx": [n for n in names if n.startswith("xl/sharedStrings") or (n.startswith("xl/worksheets/") and n.endswith(".xml"))],
        ".pptx": [n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml")],
        ".odt": ["content.xml"] if "content.xml" in names else [],
        ".epub": [n for n in names if n.endswith((".xhtml", ".html", ".htm"))],
    }.get(suffix, [])
    for name in wanted:
        try:
            root = ElementTree.fromstring(archive.read(name))
        except Exception:
            continue
        chunks = []
        for elem in root.iter():
            if elem.tag.rsplit("}", 1)[-1] in ("t", "p") and elem.text:
                chunks.append(elem.text)
        text = " ".join(chunks)
        if suffix in (".epub",):
            text = _html_to_text(text)
        if text.strip():
            parts.append(text)
    return "\n\n".join(parts)


def _pdf_streams_text(data: bytes) -> str:
    """Best-effort PDF text: decompress FlateDecode streams, parse content operators.

    Handles literal and hex strings, Tj/TJ/'/\" showing operators, Td/TD/T* line breaks,
    and ToUnicode CMaps (bfchar/bfrange) for subset fonts.
    """
    import zlib

    streams: list[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.DOTALL):
        raw = match.group(1)
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass  # uncompressed stream — parse as-is
        streams.append(raw.decode("latin-1", "replace"))

    cmap = _pdf_tounicode_map(streams)
    out: list[str] = []
    token_re = re.compile(
        r"\((?:\\.|[^\\()])*\)|<([0-9A-Fa-f][0-9A-Fa-f\s]*)>|\b(Tj|TJ|Td|TD|T\*|'|\")\b"
    )
    for text in streams:
        if "beginbfchar" in text or "beginbfrange" in text:
            continue  # cmap definition stream, not page content
        if not re.search(r"\bBT\b", text):
            continue
        pending: list[str] = []
        for match in token_re.finditer(text):
            token = match.group(0)
            if match.group(2):
                op = match.group(2)
                if op in ("Tj", "TJ", "'", '"'):
                    if op in ("'", '"'):
                        out.append("\n")
                    if pending:
                        out.append("".join(pending))
                        pending = []
                elif op in ("Td", "TD", "T*"):
                    if pending:
                        out.append("".join(pending))
                        pending = []
                    out.append("\n")
            elif token.startswith("<"):
                pending.append(_pdf_hex_decode(match.group(1), cmap))
            elif token.startswith("("):
                pending.append(_pdf_unescape(token[1:-1]))
        if pending:
            out.append("".join(pending))
    joined = " ".join(out)
    joined = re.sub(r"[ \t]{2,}", " ", joined)
    joined = re.sub(r" *\n *", "\n", joined)
    return joined.strip()


def _pdf_tounicode_map(streams: list[str]) -> dict[str, str]:
    """Parse ToUnicode CMaps: bfchar pairs and bfrange ranges (hex keys)."""
    mapping: dict[str, str] = {}
    for text in streams:
        for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.DOTALL):
            for src, dst in re.findall(r"<([0-9A-Fa-f]+)>[ \t]*<([0-9A-Fa-f]+)>", block):
                mapping[src.upper()] = _hex_to_unicode(dst)
        for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.DOTALL):
            for start, end, dst in re.findall(
                r"<([0-9A-Fa-f]+)>[ \t]*<([0-9A-Fa-f]+)>[ \t]*<([0-9A-Fa-f]+)>", block
            ):
                try:
                    lo, hi, base = int(start, 16), int(end, 16), int(dst, 16)
                except ValueError:
                    continue
                for code in range(lo, hi + 1):
                    if hi - lo > 4096:
                        break
                    mapping[format(code, "0{}X".format(len(start)))] = chr(base + (code - lo)) \
                        if base + (code - lo) <= 0x10FFFF else ""
    return {k: v for k, v in mapping.items() if v}


def _hex_to_unicode(hex_digits: str) -> str:
    cleaned = re.sub(r"\s+", "", hex_digits or "")
    if not cleaned:
        return ""
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError:
        return ""
    if len(raw) >= 2 and len(raw) % 2 == 0:
        try:
            return raw.decode("utf-16-be")
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1", "replace")


def _pdf_hex_decode(hex_digits: str, cmap: dict[str, str]) -> str:
    cleaned = re.sub(r"\s+", "", hex_digits or "").upper()
    if not cleaned:
        return ""
    if cmap:
        # try the widest codes present in the map, then fall back to bytes
        widths = sorted({len(k) for k in cmap}, reverse=True)
        for width in widths:
            if width and len(cleaned) % width == 0 and all(
                cleaned[i:i + width] in cmap for i in range(0, len(cleaned), width)
            ):
                return "".join(cmap[cleaned[i:i + width]] for i in range(0, len(cleaned), width))
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError:
        return ""
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace")
    if b"\x00" in raw and len(raw) % 2 == 0:
        try:
            return raw.decode("utf-16-be")
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1", "replace")


def _pdf_unescape(text: str) -> str:
    text = text.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
    return re.sub(r"\\([0-7]{1,3})", lambda m: chr(int(m.group(1), 8)), text)


def _with_page_markers(pages: list[str]) -> str:
    parts = []
    for index, page in enumerate(pages, start=1):
        text = (page or "").strip()
        if text:
            parts.append(f"--- page {index} ---\n{text}")
    return "\n\n".join(parts)


def _pdf_to_text(data: bytes) -> str:
    for module_name in ("pypdf", "PyPDF2", "pdfminer.high_level"):
        try:
            module = __import__(module_name, fromlist=["x"])
        except Exception:
            continue
        try:
            if module_name == "pdfminer.high_level":
                raw = module.extract_text(io.BytesIO(data)) or ""
                return _with_page_markers(raw.split("\x0c"))
            reader = module.PdfReader(io.BytesIO(data))
            return _with_page_markers([(page.extract_text() or "") for page in reader.pages])
        except Exception:
            continue
    return _pdf_streams_text(data)


def _ocr_image(path: Path) -> tuple[str, str]:
    """OCR: tesseract first, else gocr/ocrad over a netpbm conversion (small installs)."""
    tesseract = shutil.which("tesseract")
    if tesseract:
        try:
            proc = subprocess.run([tesseract, str(path), "stdout"], capture_output=True,
                                  text=True, timeout=120)
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout, "ok"
        except (OSError, subprocess.TimeoutExpired):
            pass
    converters = [shutil.which(name) for name in ("anytopnm", "pngtopnm", "jpegtopnm")]
    converted = None
    for converter in converters:
        if not converter:
            continue
        try:
            proc = subprocess.run([converter, str(path)], capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0 and proc.stdout:
            converted = proc.stdout
            break
    if converted:
        import tempfile
        handle, temp_path = tempfile.mkstemp(suffix=".pnm", prefix="atlas-ocr-")
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(converted)
            for tool, args in (("gocr", ["-i", temp_path]), ("ocrad", [temp_path])):
                binary = shutil.which(tool)
                if not binary:
                    continue
                try:
                    proc = subprocess.run([binary, *args], capture_output=True, text=True, timeout=120)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout, "ok"
        finally:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    return "", "needs_ocr"


def extract_text(path: Path, *, max_bytes: int = 20 * 1024 * 1024) -> tuple[str, str]:
    """Returns (text, status) where status is ok | needs_ocr | unsupported."""
    suffix = path.suffix.lower()
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise AtlasError(f"cannot stat {path}: {exc}") from exc
    if size > max_bytes:
        raise AtlasError(f"{path.name} is {size} bytes, over the {max_bytes}-byte ingest limit")
    data = path.read_bytes()
    if suffix in _TEXT_SUFFIXES:
        text = data.decode("utf-8", "replace")
        if suffix in (".html", ".htm"):
            text = _html_to_text(text)
        return text, "ok"
    if suffix in _ZIP_SUFFIXES:
        return _zip_xml_text(data, suffix), "ok"
    if suffix == ".pdf":
        return _pdf_to_text(data), "ok"
    if suffix in _IMAGE_SUFFIXES:
        return _ocr_image(path)
    return "", "unsupported"


def chunk_text_spans(text: str, *, size: int = 1200, overlap: int = 200) -> list[tuple[str, int, int]]:
    """Chunk like :func:`chunk_text` but keep (start, end) character provenance."""
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    if len(text) <= size:
        return [(text, 0, len(text))]
    chunks: list[tuple[str, int, int]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            break_at = max(text.rfind("\n\n", start, end), text.rfind(". ", start, end))
            if break_at > start + size // 3:
                end = break_at + 1
        chunks.append((text[start:end].strip(), start, end))
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return [(c, s, e) for c, s, e in chunks if c]


def chunk_text(text: str, *, size: int = 1200, overlap: int = 200) -> list[str]:
    return [c for c, _, _ in chunk_text_spans(text, size=size, overlap=overlap)]


_ENTITY_STOP = set("""
the a an this that these those there then they them their theirs we us our ours you your
he she it its it's his her him i me my mine but and or nor for yet so with from of to in on
at by as if when where which who whom whose why how what while after before during between
through under over about into onto also such each some most many more other only just not
no yes is are was were be been being has have had do does did will would can could should
may might must shall please note see use run call try make get set put keep give take
here now then once again still even too very really quite rather than because although
unless until since whether although however therefore moreover further meanwhile
""".split())
_HEAD_RE = re.compile(r"^(?:The|A|An|This|That|These|Those|Our|Their|Your|Its|My|His|Her)\s+")


def extract_entities(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _WIKILINK_RE.finditer(text):
        name = match.group(1).strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            found.append(name)
    for match in _ENTITY_RE.finditer(text):
        name = " ".join(match.group(1).split()).strip(" .,'")
        name = _HEAD_RE.sub("", name).strip(" .,'")
        words = name.split()
        if not words or len(name) < 3:
            continue
        if all(word.lower() in _ENTITY_STOP for word in words):
            continue
        if len(words) == 1 and words[0].lower() in _ENTITY_STOP:
            continue
        if name.lower() not in seen:
            seen.add(name.lower())
            found.append(name)
    return found[:200]


def frontmatter_tags(text: str) -> list[str]:
    if not text.startswith("---"):
        return []
    head = text.split("---", 2)
    if len(head) < 3:
        return []
    tags: list[str] = []
    for line in head[1].splitlines():
        match = re.match(r"\s*tags?\s*:\s*(.+)$", line, re.IGNORECASE)
        if match:
            tags.extend(t.strip(" []\"'") for t in match.group(1).split(",") if t.strip())
    return tags


# ── store ───────────────────────────────────────────────────────────────────


class AtlasStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        cols = {row[1] for row in self.conn.execute("PRAGMA table_info(nodes)")}
        wanted = {
            "span_start": "INTEGER NOT NULL DEFAULT 0",
            "span_end": "INTEGER NOT NULL DEFAULT 0",
            "file_sha": "TEXT NOT NULL DEFAULT ''",
            "mtime": "REAL NOT NULL DEFAULT 0",
            "fsize": "INTEGER NOT NULL DEFAULT 0",
            "pagerank": "REAL NOT NULL DEFAULT 0",
            "valid_from": "REAL NOT NULL DEFAULT 0",
            "valid_to": "REAL NOT NULL DEFAULT 0",
            "page_start": "INTEGER NOT NULL DEFAULT 0",
            "page_end": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, decl in wanted.items():
            if name not in cols:
                self.conn.execute(f"ALTER TABLE nodes ADD COLUMN {name} {decl}")

    def close(self) -> None:
        self.conn.close()

    # -- writes ---------------------------------------------------------------

    def upsert_node(self, *, kind: str, title: str, body: str = "", source_path: str = "",
                    source_id: str = "", tags: Iterable[str] = (), trust: float = 0.5,
                    span_start: int = 0, span_end: int = 0, file_sha: str = "",
                    mtime: float = 0.0, fsize: int = 0, valid_from: float = 0.0,
                    valid_to: float = 0.0, page_start: int = 0, page_end: int = 0) -> str:
        digest = _sha((source_path or source_id or title) + "\0" + title)
        node_id = _node_id(kind, digest)
        now = _now()
        content_sha = _sha(body) if body else ""
        existing = self.conn.execute("SELECT id FROM nodes WHERE id = ?", (node_id,)).fetchone()
        tag_text = " ".join(sorted({str(t).lower() for t in tags if str(t).strip()}))
        if existing:
            self.conn.execute(
                "UPDATE nodes SET title=?, body=?, sha=?, tags=?, trust=?, updated_at=?,"
                " span_start=?, span_end=?, file_sha=?, mtime=?, fsize=?,"
                " valid_from=?, valid_to=?, page_start=?, page_end=? WHERE id=?",
                (title, body, content_sha, tag_text, trust, now,
                 span_start, span_end, file_sha, mtime, fsize,
                 valid_from, valid_to, page_start, page_end, node_id))
        else:
            self.conn.execute(
                "INSERT INTO nodes(id,kind,title,body,source_path,source_id,sha,tags,trust,"
                "created_at,updated_at,span_start,span_end,file_sha,mtime,fsize,"
                "valid_from,valid_to,page_start,page_end)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (node_id, kind, title, body, source_path, source_id, content_sha, tag_text,
                 trust, now, now, span_start, span_end, file_sha, mtime, fsize,
                 valid_from, valid_to, page_start, page_end))
        return node_id

    def add_edge(self, src: str, dst: str, kind: str, weight: float = 0.5) -> None:
        if src == dst:
            return
        self.conn.execute(
            "INSERT INTO nodes(id,kind,title) VALUES (?,?,?) ON CONFLICT(id) DO NOTHING",
            (src, "entity" if src.startswith("entity:") else "note", src.split(":", 1)[-1]),
        )
        self.conn.execute(
            "INSERT INTO nodes(id,kind,title) VALUES (?,?,?) ON CONFLICT(id) DO NOTHING",
            (dst, "entity" if dst.startswith("entity:") else "note", dst.split(":", 1)[-1]),
        )
        self.conn.execute(
            "INSERT INTO edges(src,dst,kind,weight) VALUES (?,?,?,?)"
            " ON CONFLICT(src,dst,kind) DO UPDATE SET weight=MAX(weight, excluded.weight)",
            (src, dst, kind, max(0.0, min(1.0, weight))))

    def add_alias(self, alias: str, node_id: str) -> None:
        alias = alias.strip().lower()
        if alias:
            self.conn.execute(
                "INSERT INTO aliases(alias,node_id) VALUES (?,?) ON CONFLICT(alias) DO NOTHING",
                (alias, node_id))

    def commit(self) -> None:
        self.conn.commit()

    def invalidate_cache(self) -> None:
        self.conn.execute("DELETE FROM cache")
        self.conn.commit()

    def set_cache(self, key: str, payload: Any) -> None:
        self.conn.execute(
            "INSERT INTO cache(key,payload,created_at) VALUES (?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at",
            (key, json.dumps(payload, ensure_ascii=False, default=str), _now()))

    def get_cache(self, key: str) -> Any:
        row = self.conn.execute("SELECT payload FROM cache WHERE key = ?", (key,)).fetchone()
        return json.loads(row["payload"]) if row else None

    # -- reads ----------------------------------------------------------------

    def node(self, node_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()
        return dict(row) if row else None

    def resolve(self, ref: str) -> dict[str, Any] | None:
        """Resolve an id, exact title, alias, or unique title prefix to a node."""
        node = self.node(ref)
        if node:
            return node
        row = self.conn.execute(
            "SELECT node_id FROM aliases WHERE alias = ?", (ref.strip().lower(),)).fetchone()
        if row:
            return self.node(row["node_id"])
        exact = self.conn.execute(
            "SELECT * FROM nodes WHERE lower(title) = ?", (ref.strip().lower(),)).fetchall()
        if len(exact) == 1:
            return dict(exact[0])
        if len(exact) > 1:
            files = [r for r in exact if r["kind"] in ("file", "note")]
            if len(files) == 1:
                return dict(files[0])
        prefix = ref.strip().lower()
        if len(prefix) < 3:
            return None
        rows = self.conn.execute(
            "SELECT * FROM nodes WHERE lower(title) LIKE ? LIMIT 5", (prefix + "%",)).fetchall()
        return dict(rows[0]) if len(rows) == 1 else None

    def neighbours(self, node_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT e.dst AS other, e.kind, e.weight, 'out' AS dir FROM edges e WHERE e.src=?"
            " UNION ALL"
            " SELECT e.src AS other, e.kind, e.weight, 'in' AS dir FROM edges e WHERE e.dst=?",
            (node_id, node_id)).fetchall()
        merged: dict[str, dict[str, Any]] = {}
        for row in rows:
            entry = merged.setdefault(row["other"], {"id": row["other"], "edges": [], "weight": 0.0})
            entry["edges"].append({"kind": row["kind"], "dir": row["dir"], "weight": row["weight"]})
            entry["weight"] = max(entry["weight"], row["weight"])
        out = []
        for node_id_, entry in merged.items():
            node = self.node(node_id_)
            if node:
                entry["title"] = node["title"]
                entry["kind"] = node["kind"]
                out.append(entry)
        out.sort(key=lambda e: -e["weight"])
        return out[:limit]

    def stats(self) -> dict[str, Any]:
        def count(sql):
            return self.conn.execute(sql).fetchone()[0]
        return {
            "nodes": count("SELECT COUNT(*) FROM nodes"),
            "files": count("SELECT COUNT(*) FROM nodes WHERE kind='file'"),
            "chunks": count("SELECT COUNT(*) FROM nodes WHERE kind='chunk'"),
            "notes": count("SELECT COUNT(*) FROM nodes WHERE kind='note'"),
            "entities": count("SELECT COUNT(*) FROM nodes WHERE kind='entity'"),
            "edges": count("SELECT COUNT(*) FROM edges"),
            "aliases": count("SELECT COUNT(*) FROM aliases"),
            "clusters": count("SELECT COUNT(DISTINCT cluster) FROM nodes WHERE cluster >= 0"),
            "cache_entries": count("SELECT COUNT(*) FROM cache"),
        }

    def clusters(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT cluster, COUNT(*) AS n FROM nodes WHERE cluster >= 0 GROUP BY cluster ORDER BY n DESC").fetchall()
        out = []
        for row in rows:
            sample = self.conn.execute(
                "SELECT title FROM nodes WHERE cluster=? ORDER BY trust DESC LIMIT 5",
                (row["cluster"],)).fetchall()
            out.append({"cluster": row["cluster"], "size": row["n"],
                        "sample": [s["title"] for s in sample]})
        return out

    def map_points(self, *, limit: int = 2000) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT id,kind,title,x,y,z,cluster FROM nodes ORDER BY updated_at DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]


# ── layout ──────────────────────────────────────────────────────────────────


def layout(store: AtlasStore) -> dict[str, Any]:
    """Union-find clusters over strong edges; golden-angle sphere placement."""
    rows = store.conn.execute("SELECT id FROM nodes").fetchall()
    parent: dict[str, str] = {r["id"]: r["id"] for r in rows}

    def find(a: str) -> str:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for src, dst in store.conn.execute("SELECT src,dst FROM edges WHERE weight >= 0.5"):
        if src in parent and dst in parent:
            union(src, dst)
    groups: dict[str, list[str]] = {}
    for node_id in parent:
        groups.setdefault(find(node_id), []).append(node_id)
    ordered = sorted(groups.values(), key=lambda g: (-len(g), sorted(g)[0]))
    golden = math.pi * (3 - math.sqrt(5))
    now = _now()
    for cluster_idx, members in enumerate(ordered):
        members.sort()
        # Centre on the sphere (fibonacci), members jittered around it.
        inc = math.acos(1 - 2 * (cluster_idx + 0.5) / max(1, len(ordered)))
        azimuth = golden * cluster_idx
        cx, cy, cz = 10 * math.sin(inc) * math.cos(azimuth), 10 * math.cos(inc), 10 * math.sin(inc) * math.sin(azimuth)
        span = 1.2 + 0.35 * math.sqrt(len(members))
        for n, node_id in enumerate(members):
            h = int(hashlib.sha1(node_id.encode()).hexdigest()[:8], 16)
            ox = ((h % 1000) / 999.0 - 0.5) * 2 * span
            oy = (((h >> 10) % 1000) / 999.0 - 0.5) * 2 * span
            oz = (((h >> 20) % 1000) / 999.0 - 0.5) * 2 * span
            store.conn.execute(
                "UPDATE nodes SET cluster=?, x=?, y=?, z=?, updated_at=? WHERE id=?",
                (cluster_idx, round(cx + ox, 4), round(cy + oy, 4), round(cz + oz, 4), now, node_id))
    try:
        store.conn.execute("INSERT INTO nodes_fts(nodes_fts) VALUES ('rebuild')")
    except sqlite3.Error:
        pass
    store.commit()
    return {"clusters": len(ordered), "nodes": len(parent)}


# ── ingest ──────────────────────────────────────────────────────────────────


def _entity_node(store: AtlasStore, name: str) -> str:
    key = name.strip().lower()
    node_id = _node_id("entity", key)
    if not store.node(node_id):
        store.upsert_node(kind="entity", title=name.strip(), source_id=f"entity:{key}")
        store.add_alias(key, node_id)
    return node_id


def _page_at(text: str, offset: int) -> int:
    """1-based page number for a character offset, from '--- page N ---' markers (0 = unknown)."""
    if "--- page " not in text:
        return 0
    page = 0
    for match in re.finditer(r"--- page (\d+) ---", text[:offset]):
        page = int(match.group(1))
    return page


def ingest_text(store: AtlasStore, *, title: str, text: str, source_path: str = "",
                source_id: str = "", kind: str = "file", tags: Iterable[str] = (),
                chunk_size: int = 1200, file_sha: str = "", mtime: float = 0.0,
                fsize: int = 0, valid_from: float = 0.0, valid_to: float = 0.0) -> dict[str, Any]:
    """Insert one text as a node (chunked when long), link entities, flag near-duplicates.

    Chunks carry their (start, end) character span so recall can cite the source location.
    """
    text = text.strip()
    tag_list = list(tags) + frontmatter_tags(text)
    node_id = store.upsert_node(kind=kind, title=title, body=text[:20000],
                                source_path=source_path, source_id=source_id, tags=tag_list,
                                span_start=0, span_end=len(text), file_sha=file_sha,
                                mtime=mtime, fsize=fsize,
                                valid_from=valid_from, valid_to=valid_to)
    store.commit()
    spans = chunk_text_spans(text, size=chunk_size)
    chunk_ids: list[str] = []
    if len(spans) > 1:
        for index, (chunk, start, end) in enumerate(spans):
            cid = store.upsert_node(kind="chunk", title=f"{title} · part {index + 1}",
                                    body=chunk, source_path=source_path,
                                    source_id=f"{source_id}#chunk{index}",
                                    span_start=start, span_end=end, file_sha=file_sha,
                                    mtime=mtime, fsize=fsize,
                                    page_start=_page_at(text, start),
                                    page_end=_page_at(text, max(start, end - 1)))
            store.add_edge(cid, node_id, "part_of", 0.9)
            chunk_ids.append(cid)
    search_target = chunk_ids[0] if chunk_ids else node_id
    for name in extract_entities(text):
        entity_id = _entity_node(store, name)
        for target in (chunk_ids or [node_id]):
            store.add_edge(target, entity_id, "mentions", 0.6)
        store.add_alias(name, entity_id)
    for tag in tag_list:
        entity_id = _entity_node(store, tag)
        store.add_edge(node_id, entity_id, "tagged", 0.7)
    # Near-duplicate flag: high token overlap with another chunk/note.
    mine = tokens(text)
    if mine:
        candidates = store.conn.execute(
            "SELECT id,title,body FROM nodes WHERE kind IN ('chunk','note','file') AND id != ? LIMIT 400",
            (node_id,)).fetchall()
        for cand in candidates:
            if jaccard(mine, tokens(cand["body"] or cand["title"])) >= 0.85:
                store.add_edge(node_id, cand["id"], "near_duplicate", 0.85)
    store.commit()
    return {"node_id": node_id, "chunks": len(chunk_ids), "search_target": search_target,
            "chars": len(text)}


def link_shared_tokens(store: AtlasStore, *, min_docs: int = 2, max_docs: int = 8,
                       per_node_cap: int = 12) -> int:
    """Edge documents that share rare tokens (2..8 documents), weighted by rarity."""
    rows = store.conn.execute(
        "SELECT id,title,body FROM nodes WHERE kind IN ('file','note','chunk')").fetchall()
    doc_tokens: dict[str, set[str]] = {}
    token_docs: dict[str, list[str]] = {}
    for row in rows:
        toks = tokens((row["body"] or "")[:4000])
        doc_tokens[row["id"]] = toks
        for tok in toks:
            token_docs.setdefault(tok, []).append(row["id"])
    edges_added = 0
    degree: dict[str, int] = {}
    for tok, docs in token_docs.items():
        if not (min_docs <= len(docs) <= max_docs):
            continue
        weight = 0.3 + 0.5 * (1 - (len(docs) - min_docs) / max(1, (max_docs - min_docs)))
        for i, a in enumerate(docs):
            for b in docs[i + 1:]:
                if degree.get(a, 0) >= per_node_cap or degree.get(b, 0) >= per_node_cap:
                    continue
                store.add_edge(a, b, "shares_token", round(weight, 3))
                degree[a] = degree.get(a, 0) + 1
                degree[b] = degree.get(b, 0) + 1
                edges_added += 1
    store.commit()
    return edges_added


def ingest_file(store: AtlasStore, path: Path, *, chunk_size: int = 1200,
                max_bytes: int = 20 * 1024 * 1024, force: bool = False) -> dict[str, Any]:
    stat = path.stat()
    existing = store.conn.execute(
        "SELECT id,file_sha,mtime,fsize FROM nodes WHERE kind='file' AND source_path=?",
        (str(path),)).fetchone()
    if (existing and not force and existing["mtime"] == stat.st_mtime
            and existing["fsize"] == stat.st_size and existing["file_sha"]):
        return {"path": str(path), "node_id": existing["id"], "status": "unchanged",
                "skipped": True, "chunks": 0, "chars": 0, "search_target": existing["id"]}
    raw_sha = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                raw_sha.update(block)
    except OSError as exc:
        raise AtlasError(f"cannot read {path}: {exc}") from exc
    file_sha = raw_sha.hexdigest()
    text, status = extract_text(path, max_bytes=max_bytes)
    result = ingest_text(store, title=path.stem or path.name, text=text,
                         source_path=str(path), source_id=str(path), kind="file",
                         chunk_size=chunk_size, file_sha=file_sha,
                         mtime=stat.st_mtime, fsize=stat.st_size)
    result.update({"path": str(path), "status": status})
    return result


def purge_missing_files(store: AtlasStore, known_sources: Iterable[str]) -> int:
    """Delete nodes (and their edges) for files that vanished from the library."""
    keep = set(str(s) for s in known_sources)
    rows = store.conn.execute(
        "SELECT id,source_path FROM nodes WHERE kind IN ('file','chunk') AND source_path != ''").fetchall()
    removed = 0
    for row in rows:
        source = row["source_path"]
        if source and source not in keep and not os.path.exists(source):
            node_id = row["id"]
            store.conn.execute("DELETE FROM edges WHERE src=? OR dst=?", (node_id, node_id))
            store.conn.execute("DELETE FROM aliases WHERE node_id=?", (node_id,))
            store.conn.execute("DELETE FROM vectors WHERE node_id=?", (node_id,))
            store.conn.execute("DELETE FROM nodes WHERE id=?", (node_id,))
            removed += 1
    if removed:
        store.commit()
    return removed


def ingest_tree(store: AtlasStore, roots: Iterable[Path], *, chunk_size: int = 1200,
                max_bytes: int = 20 * 1024 * 1024, max_files: int = 2000,
                incremental: bool = True) -> dict[str, Any]:
    files: list[Path] = []
    skipped: list[dict[str, str]] = []
    for root in roots:
        if not root.exists():
            skipped.append({"path": str(root), "reason": "does not exist"})
            continue
        candidates = [root] if root.is_file() else sorted(
            p for p in root.rglob("*") if p.is_file()
            and p.suffix.lower() in (_TEXT_SUFFIXES | _ZIP_SUFFIXES | _IMAGE_SUFFIXES | {".pdf"}))
        for candidate in candidates:
            if len(files) >= max_files:
                skipped.append({"path": str(candidate), "reason": "max_files reached"})
                break
            files.append(candidate)
    ingested = []
    unchanged = 0
    errors = []
    for path in files:
        try:
            row = ingest_file(store, path, chunk_size=chunk_size, max_bytes=max_bytes,
                              force=not incremental)
            if row.get("skipped"):
                unchanged += 1
            ingested.append(row)
        except AtlasError as exc:
            errors.append({"path": str(path), "error": str(exc)})
        except Exception as exc:  # keep the sweep going
            errors.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
    purged = purge_missing_files(store, [str(p) for p in files]) if files else 0
    changed = [r for r in ingested if not r.get("skipped")]
    linked = link_shared_tokens(store) if changed else 0
    layout(store)
    store.invalidate_cache()
    return {"files_seen": len(files), "ingested": len(changed), "unchanged": unchanged,
            "purged": purged, "token_edges": linked,
            "needs_ocr": [r["path"] for r in ingested if r.get("status") == "needs_ocr"],
            "unsupported": [r["path"] for r in ingested if r.get("status") == "unsupported"],
            "skipped": skipped, "errors": errors}


def ingest_archive_db(store: AtlasStore, db_path: Path) -> dict[str, Any]:
    """Import Eva Echo's archive entries as note nodes (read-only on the archive)."""
    if not db_path.is_file():
        return {"notes": 0, "reason": "archive.db not found"}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT title, body, tags, sha FROM entries").fetchall()
        keyword_rows = []
        try:
            keyword_rows = conn.execute("SELECT note, keyword FROM keywords").fetchall()
        except sqlite3.Error:
            keyword_rows = []
    finally:
        conn.close()
    by_title = {str(r["note"]).lower(): str(r["keyword"]) for r in keyword_rows}
    count = 0
    for row in rows:
        tags = [t.strip() for t in str(row["tags"] or "").replace(";", ",").split(",") if t.strip()]
        if by_title.get(str(row["title"]).lower()):
            tags.append(by_title[str(row["title"]).lower()])
        ingest_text(store, title=str(row["title"]), text=str(row["body"] or ""),
                    source_id=f"archive:{row['sha'] or row['title']}", kind="note", tags=tags)
        count += 1
    link_shared_tokens(store)
    layout(store)
    store.invalidate_cache()
    return {"notes": count}


# ── multichannel recall ─────────────────────────────────────────────────────


def _rrf(rankings: list[list[str]], *, k: int = 60,
         weights: list[float] | None = None) -> dict[str, float]:
    scores: dict[str, float] = {}
    for index, ranking in enumerate(rankings):
        weight = weights[index] if weights and index < len(weights) else 1.0
        for rank, node_id in enumerate(ranking):
            scores[node_id] = scores.get(node_id, 0.0) + weight / (k + rank + 1)
    return scores


_QUERY_STOP = _STOP | {
    "how", "what", "which", "who", "when", "where", "why", "does", "do", "did", "is", "are",
    "was", "were", "be", "been", "much", "many", "there", "their", "about", "tell", "me",
    "our", "my", "your", "its", "his", "her", "an", "a", "of", "in", "on", "to", "it",
}


def _fts_query(text: str) -> str:
    raw = _TOKEN_RE.findall(text.lower())
    terms = [t for t in raw if len(t.strip("-'")) >= 2 and t not in _QUERY_STOP]
    if not terms:  # every word was a stopword — fall back to the raw terms
        terms = [t for t in raw if len(t.strip("-'")) >= 2]
    return " OR ".join(f'"{t.strip(chr(34))}"' for t in terms[:12]) if terms else ""


def search(store: AtlasStore, query: str, *, limit: int = 10) -> dict[str, Any]:
    cache_key = "q:" + hashlib.sha1(query.lower().strip().encode()).hexdigest()
    cached = store.get_cache(cache_key)
    if cached is not None:
        return cached
    rankings: list[list[str]] = []
    channel_hits: dict[str, list[str]] = {}

    fts = _fts_query(query)
    if fts:
        try:
            rows = store.conn.execute(
                "SELECT rowid, bm25(nodes_fts, 10.0, 1.0) AS score FROM nodes_fts WHERE nodes_fts MATCH ?"
                " ORDER BY score LIMIT 50", (fts,)).fetchall()
            id_by_rowid = {r["rowid"]: r["id"] for r in store.conn.execute("SELECT rowid,id FROM nodes")}
            hits = [id_by_rowid[r["rowid"]] for r in rows if r["rowid"] in id_by_rowid]
        except sqlite3.Error:
            hits = []
        channel_hits["fts"] = hits
        rankings.append(hits)

    entity_hits: list[str] = []
    try:
        ensure_vectors(store, limit=400)
        vector_hits = vector_rank(store, query, limit=50)
    except sqlite3.Error:
        vector_hits = []
    channel_hits["vector"] = vector_hits
    rankings.append(vector_hits)

    for phrase in [query.strip()] + extract_entities(query):
        row = store.conn.execute(
            "SELECT node_id FROM aliases WHERE alias = ?", (phrase.strip().lower(),)).fetchone()
        if row:
            entity_hits.append(row["node_id"])
    for node_id in list(entity_hits):
        for edge in store.neighbours(node_id, limit=20):
            if edge["id"] not in entity_hits:
                entity_hits.append(edge["id"])
    channel_hits["entity"] = entity_hits[:50]
    rankings.append(channel_hits["entity"])

    # weights: fts 1.0 · vector 0.6 · entity 0.5 · graph 0.5 · recent 0.3
    fused = _rrf(rankings, weights=[3.0, 0.5, 0.6, 0.3, 0.25][:len(rankings)]) if rankings else {}
    graph_hits: list[str] = []
    seeds = [node_id for node_id, _ in sorted(fused.items(), key=lambda kv: -kv[1])[:5]]
    seen = set(seeds)
    frontier = list(seeds)
    for _depth in range(2):
        nxt: list[str] = []
        for node_id in frontier:
            for edge in store.neighbours(node_id, limit=15):
                if edge["id"] not in seen:
                    seen.add(edge["id"])
                    graph_hits.append(edge["id"])
                    nxt.append(edge["id"])
        frontier = nxt
    channel_hits["graph"] = graph_hits[:50]
    rankings.append(graph_hits)

    qtokens = tokens(query)
    recent_rows = store.conn.execute(
        "SELECT id,title,body,created_at FROM nodes WHERE kind IN ('file','note','chunk')"
        " ORDER BY created_at DESC LIMIT 200").fetchall()
    recent_hits = [
        r["id"] for r in recent_rows
        if not qtokens or (tokens(r["title"]) & qtokens) or (tokens((r["body"] or "")[:500]) & qtokens)
    ]
    channel_hits["recent"] = recent_hits[:50]
    rankings.append(recent_hits)

    fused = _rrf(rankings, weights=[3.0, 0.5, 0.6, 0.3, 0.25][:len(rankings)])
    # fold chunk scores into their parent note/file so the note wins when both match
    parents: dict[str, str] = {}
    for src, dst in store.conn.execute("SELECT src, dst FROM edges WHERE kind = 'part_of'"):
        parents[src] = dst
    boosted: dict[str, float] = dict(fused)
    parent_best: dict[str, float] = {}
    for node_id, score in fused.items():
        parent = parents.get(node_id)
        if parent and score > parent_best.get(parent, 0.0):
            parent_best[parent] = score
    for parent, best in parent_best.items():
        boosted[parent] = boosted.get(parent, 0.0) + 0.45 * best
    kind_weight = {"note": 1.0, "file": 1.0, "chunk": 0.8, "entity": 0.55}
    qnorm = tokens(query)
    ranked_pairs = []
    for node_id, score in boosted.items():
        node = store.node(node_id)
        if not node:
            continue
        title_tokens = tokens(node["title"] or "")
        overlap = len(qnorm & title_tokens) / len(qnorm) if qnorm and title_tokens else 0.0
        weight = kind_weight.get(node["kind"], 0.7) * (1.0 + 2.0 * overlap)
        ranked_pairs.append((score * weight, node_id))
    ranked_pairs.sort(key=lambda pair: -pair[0])
    results = []
    for score, node_id in ranked_pairs[:limit]:
        node = store.node(node_id)
        if not node:
            continue
        results.append({
            "id": node_id, "kind": node["kind"], "title": node["title"],
            "score": round(score, 6), "cluster": node["cluster"],
            "channels": [name for name, hits in channel_hits.items() if node_id in hits],
            "snippet": " ".join((node["body"] or "")[:300].split()),
            "source_path": node["source_path"],
            "span": [node["span_start"], node["span_end"]] if node["kind"] == "chunk" or node["span_end"] else None,
        })
    payload = {"query": query, "results": results,
               "channels": {name: len(hits) for name, hits in channel_hits.items()}}
    store.set_cache(cache_key, payload)
    store.commit()
    return payload


def precache(store: AtlasStore, *, limit: int = 5000) -> dict[str, Any]:
    """Precompute per-node context packs (self + neighbour titles) for fast recall."""
    rows = store.conn.execute(
        "SELECT id,title,kind FROM nodes ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
    packed = 0
    for row in rows:
        neighbours = store.neighbours(row["id"], limit=12)
        store.set_cache(f"ctx:{row['id']}", {
            "id": row["id"], "title": row["title"], "kind": row["kind"],
            "neighbours": [{"id": n["id"], "title": n.get("title", ""), "weight": n["weight"]} for n in neighbours],
        })
        packed += 1
    store.commit()
    return {"packed": packed}


# ── entity hygiene ──────────────────────────────────────────────────────────


def cleanup_entities(store: AtlasStore) -> dict[str, Any]:
    """Remove junk and orphan entity nodes (stopword phrases, zero-edge leftovers)."""
    rows = store.conn.execute("SELECT id,title FROM nodes WHERE kind='entity'").fetchall()
    removed = 0
    for row in rows:
        title = (row["title"] or "").strip()
        words = title.lower().split()
        junk = (not words) or len(title) < 3 or all(w in _ENTITY_STOP for w in words)
        if not junk:
            edges = store.conn.execute(
                "SELECT COUNT(*) FROM edges WHERE src=? OR dst=?", (row["id"], row["id"])).fetchone()[0]
            junk = edges == 0
        if junk:
            store.conn.execute("DELETE FROM edges WHERE src=? OR dst=?", (row["id"], row["id"]))
            store.conn.execute("DELETE FROM aliases WHERE node_id=?", (row["id"],))
            store.conn.execute("DELETE FROM vectors WHERE node_id=?", (row["id"],))
            store.conn.execute("DELETE FROM nodes WHERE id=?", (row["id"],))
            removed += 1
    # aliases that still point at missing nodes
    store.conn.execute(
        "DELETE FROM aliases WHERE node_id NOT IN (SELECT id FROM nodes)")
    if removed:
        store.commit()
        layout(store)
        store.invalidate_cache()
    return {"removed": removed}


# ── graph algorithms ────────────────────────────────────────────────────────


def compute_pagerank(store: AtlasStore, *, iterations: int = 24, damping: float = 0.85) -> dict[str, Any]:
    """Weighted undirected PageRank over all edges; stored in nodes.pagerank."""
    ids = [r["id"] for r in store.conn.execute("SELECT id FROM nodes")]
    if not ids:
        return {"nodes": 0}
    rank = {node_id: 1.0 / len(ids) for node_id in ids}
    adjacency: dict[str, dict[str, float]] = {node_id: {} for node_id in ids}
    weight_of: dict[str, float] = {node_id: 0.0 for node_id in ids}
    for row in store.conn.execute("SELECT src,dst,weight FROM edges"):
        src, dst, weight = row["src"], row["dst"], max(0.05, float(row["weight"]))
        if src not in adjacency or dst not in adjacency:
            continue
        adjacency[src][dst] = adjacency[src].get(dst, 0.0) + weight
        adjacency[dst][src] = adjacency[dst].get(src, 0.0) + weight
        weight_of[src] += weight
        weight_of[dst] += weight
    base = (1.0 - damping) / len(ids)
    for _ in range(iterations):
        new = {}
        dangling = 0.0
        for node_id in ids:
            if weight_of[node_id] <= 0:
                dangling += rank[node_id]
                continue
            new[node_id] = 0.0
        for node_id in ids:
            total = weight_of[node_id]
            if total <= 0:
                continue
            share = damping * rank[node_id] / total
            for other, weight in adjacency[node_id].items():
                new[other] = new.get(other, 0.0) + share * weight
        spread = damping * dangling / len(ids)
        for node_id in ids:
            rank[node_id] = base + spread + new.get(node_id, 0.0)
    for node_id, value in rank.items():
        store.conn.execute("UPDATE nodes SET pagerank=? WHERE id=?", (round(value, 10), node_id))
    store.commit()
    top = sorted(rank.items(), key=lambda kv: -kv[1])[:10]
    top_rows = []
    for node_id, value in top:
        node = store.node(node_id)
        if node:
            top_rows.append({"id": node_id, "title": node["title"], "kind": node["kind"],
                             "pagerank": round(value, 6)})
    return {"nodes": len(ids), "top": top_rows}


def find_path(store: AtlasStore, start_ref: str, end_ref: str, *, max_depth: int = 6) -> dict[str, Any]:
    """Shortest undirected path between two nodes (BFS), returned as titles + edge kinds."""
    start = store.resolve(start_ref)
    end = store.resolve(end_ref)
    if not start or not end:
        raise AtlasError(f"could not resolve {'start' if not start else 'end'} node "
                         f"({start_ref!r} → {end_ref!r})")
    if start["id"] == end["id"]:
        return {"path": [{"id": start["id"], "title": start["title"], "kind": start["kind"]}],
                "edges": [], "length": 0}
    parent: dict[str, tuple[str, str]] = {}
    frontier = [start["id"]]
    seen = {start["id"]}
    depth = 0
    while frontier and depth < max_depth:
        depth += 1
        nxt: list[str] = []
        for node_id in frontier:
            for edge in store.neighbours(node_id, limit=100):
                other = edge["id"]
                if other in seen:
                    continue
                seen.add(other)
                kind = edge["edges"][0]["kind"] if edge.get("edges") else ""
                parent[other] = (node_id, kind)
                if other == end["id"]:
                    chain = [other]
                    kinds = []
                    cursor = other
                    while cursor in parent:
                        prev, edge_kind = parent[cursor]
                        kinds.append(edge_kind)
                        chain.append(prev)
                        cursor = prev
                    chain.reverse()
                    kinds.reverse()
                    nodes = []
                    for node_id_ in chain:
                        node = store.node(node_id_)
                        if node:
                            nodes.append({"id": node_id_, "title": node["title"], "kind": node["kind"]})
                    return {"path": nodes, "edges": kinds, "length": len(kinds)}
                nxt.append(other)
        frontier = nxt
    raise AtlasError(f"no path within {max_depth} hops between {start['title']!r} and {end['title']!r}")


# ── vector channel (local TF-IDF hashed embeddings) ─────────────────────────

VEC_DIM = 192
VECTOR_MODEL = "tfidf-hash-v1"


def _tf_tokens(text: str) -> dict[str, float]:
    counts: dict[str, float] = {}
    for raw in _TOKEN_RE.findall((text or "").lower()):
        tok = raw.strip("-/'")
        if len(tok) >= 3 and tok not in _STOP and not tok.isdigit():
            counts[tok] = counts.get(tok, 0.0) + 1.0
    return counts


def compute_idf(store: AtlasStore) -> dict[str, float]:
    """Corpus IDF over file/chunk/note nodes; cached under the 'idf' cache key."""
    rows = store.conn.execute(
        "SELECT title, body FROM nodes WHERE kind IN ('file','chunk','note')").fetchall()
    total = len(rows) or 1
    df: dict[str, int] = {}
    for row in rows:
        for tok in _tf_tokens((row["title"] or "") + " " + (row["body"] or "")[:4000]):
            df[tok] = df.get(tok, 0) + 1
    idf = {tok: round(math.log((total + 1) / (count + 1)) + 1.0, 4) for tok, count in df.items()}
    store.set_cache("idf", idf)
    store.commit()
    return idf


def embed_text(text: str, idf: dict[str, float] | None = None) -> dict[str, float]:
    """Deterministic local TF-IDF feature-hash embedding (tokens + bigrams), L2-normalised."""
    counts = _tf_tokens(text)
    if not counts:
        return {}
    weights: dict[int, float] = {}
    for tok, tf in counts.items():
        weight = (1.0 + math.log(tf)) * (idf.get(tok, 1.0) if idf else 1.0)
        bucket = hash_token(tok) % VEC_DIM
        weights[bucket] = weights.get(bucket, 0.0) + weight
    toks = sorted(counts)
    for i in range(len(toks) - 1):
        bigram = toks[i] + "_" + toks[i + 1]
        boost = (idf.get(toks[i], 1.0) + idf.get(toks[i + 1], 1.0)) / 2.0 if idf else 1.0
        bucket = hash_token(bigram) % VEC_DIM
        weights[bucket] = weights.get(bucket, 0.0) + 0.6 * boost
    norm = math.sqrt(sum(v * v for v in weights.values())) or 1.0
    return {str(k): round(v / norm, 6) for k, v in weights.items()}


def hash_token(token: str) -> int:
    digest = hashlib.md5(token.encode("utf-8", "replace")).hexdigest()
    return int(digest[:8], 16)


def cosine(left: dict[str, float], right: dict[str, float]) -> float:
    if not left or not right:
        return 0.0
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right.get(key, 0.0) for key, value in left.items())


def _vector_idf(store: AtlasStore) -> dict[str, float]:
    cached = store.get_cache("idf")
    if isinstance(cached, dict) and cached:
        return cached
    return compute_idf(store)


def ensure_vectors(store: AtlasStore, *, limit: int | None = None, rebuild: bool = False) -> int:
    """Build missing (or all) node vectors with the current model and corpus IDF."""
    if rebuild or store.get_cache("vector_model") != VECTOR_MODEL:
        store.conn.execute("DELETE FROM vectors")
        store.conn.commit()
        store.set_cache("vector_model", VECTOR_MODEL)
        store.commit()
        idf = compute_idf(store)
    else:
        idf = _vector_idf(store)
    rows = store.conn.execute(
        "SELECT n.id, n.title, n.body FROM nodes n"
        " LEFT JOIN vectors v ON v.node_id = n.id"
        " WHERE v.node_id IS NULL AND n.kind IN ('file','chunk','note')"
        + (" LIMIT ?" if limit else ""),
        ((limit,) if limit else ())).fetchall()
    built = 0
    for row in rows:
        vec = embed_text((row["title"] or "") + "\n" + (row["body"] or ""), idf)
        store.conn.execute(
            "INSERT INTO vectors(node_id,vec) VALUES (?,?) ON CONFLICT(node_id) DO UPDATE SET vec=excluded.vec",
            (row["id"], json.dumps(vec)))
        built += 1
    if built:
        store.commit()
    return built


def vector_rank(store: AtlasStore, query: str, *, limit: int = 50) -> list[str]:
    qvec = embed_text(query, _vector_idf(store))
    if not qvec:
        return []
    scored: list[tuple[float, str]] = []
    for row in store.conn.execute("SELECT node_id, vec FROM vectors"):
        try:
            vec = json.loads(row["vec"])
        except (ValueError, TypeError):
            continue
        score = cosine(qvec, vec)
        if score > 0.22:
            scored.append((score, row["node_id"]))
    scored.sort(key=lambda pair: -pair[0])
    return [node_id for _, node_id in scored[:limit]]


# ── obsidian export ─────────────────────────────────────────────────────────


def export_obsidian(store: AtlasStore, out_dir: Path, *, limit: int = 5000) -> dict[str, Any]:
    """Write the atlas as a folder of markdown notes with wikilinks and frontmatter."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = store.conn.execute(
        "SELECT * FROM nodes WHERE kind IN ('file','note') ORDER BY cluster, title LIMIT ?",
        (limit,)).fetchall()
    written = 0
    for row in rows:
        safe = re.sub(r"[^\w \-.()]", "_", row["title"]).strip() or "untitled"
        filename = f"{safe}.md"
        neighbours = store.neighbours(row["id"], limit=30)
        links = []
        for edge in neighbours:
            if edge.get("kind") in ("entity", "chunk"):
                continue
            target = re.sub(r"[^\w \-.()]", "_", edge.get("title", "")).strip()
            if target:
                links.append(f"- [[{target}]] ({edge['weight']:.2f})")
        tags = [t for t in (row["tags"] or "").split() if t]
        front = ["---", f"title: {row['title']}", f"kind: {row['kind']}",
                 f"cluster: {row['cluster']}", f"source_path: {row['source_path']}",
                 "tags: [" + ", ".join(tags) + "]", "---", ""]
        body = [line for line in front]
        body.append("# " + row["title"])
        body.append("")
        text = row["body"] or ""
        body.append(text[:15000])
        if links:
            body.append("")
            body.append("## Linked")
            body.extend(links)
        (out_dir / filename).write_text("\n".join(body) + "\n", encoding="utf-8")
        written += 1
    index = ["# Memory Atlas", "", f"{len(rows)} notes exported.", ""]
    for cluster in store.clusters()[:60]:
        index.append(f"## Cluster {cluster['cluster']} ({cluster['size']})")
        for title in cluster["sample"]:
            safe = re.sub(r"[^\w \-.()]", "_", title).strip()
            index.append(f"- [[{safe}]]")
        index.append("")
    (out_dir / "index.md").write_text("\n".join(index), encoding="utf-8")
    return {"exported": written, "dir": str(out_dir)}


# ── Echo versioned facts (temporal history) ─────────────────────────────────


def ingest_archive_facts(store: AtlasStore, db_path: Path) -> dict[str, Any]:
    """Import Eva Echo's versioned slot facts as note nodes with supersession edges."""
    if not db_path.is_file():
        return {"facts": 0, "reason": "archive.db not found"}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        try:
            rows = conn.execute(
                "SELECT slot, version, title, body, tags, trust, origin, valid_from, valid_to"
                " FROM facts ORDER BY slot, version").fetchall()
        except sqlite3.Error:
            return {"facts": 0, "reason": "no facts table"}
    finally:
        conn.close()
    imported = 0
    conflicts = 0
    previous: dict[str, str] = {}
    previous_body: dict[str, str] = {}
    conflict_list: list[dict[str, Any]] = []
    for row in rows:
        slot = str(row["slot"] or "")
        version = row["version"]
        title = str(row["title"] or slot or "fact")
        body = str(row["body"] or "")
        window = []
        if row["valid_from"]:
            window.append(f"valid_from: {row['valid_from']}")
        if row["valid_to"]:
            window.append(f"valid_to: {row['valid_to']}")
        if window:
            body = body + "\n" + "\n".join(window)
        tags = [t for t in str(row["tags"] or "").replace(",", " ").split() if t]
        if slot:
            tags.append(f"slot:{slot}")
        trust = row["trust"] if row["trust"] is not None else 0.5
        try:
            trust = float(trust)
        except (TypeError, ValueError):
            trust = 0.5
        try:
            valid_from = float(row["valid_from"] or 0)
        except (TypeError, ValueError):
            valid_from = 0.0
        try:
            valid_to = float(row["valid_to"] or 0)
        except (TypeError, ValueError):
            valid_to = 0.0
        result = ingest_text(
            store, title=f"{title} (v{version})", text=body,
            source_id=f"archive-fact:{slot}:{version}", kind="note", tags=tags,
            valid_from=valid_from, valid_to=valid_to)
        node_id = result["node_id"]
        if slot and slot in previous:
            store.add_edge(previous[slot], node_id, "supersedes", 0.9)
            old_body = previous_body.get(slot, "")
            new_tokens, old_tokens = tokens(body), tokens(old_body)
            if old_tokens and new_tokens and jaccard(old_tokens, new_tokens) < 0.6:
                store.add_edge(previous[slot], node_id, "conflict", 0.8)
                conflicts += 1
                conflict_list.append({
                    "slot": slot, "from_version": version,
                    "detail": "content changed materially between versions",
                })
        if slot:
            previous[slot] = node_id
            previous_body[slot] = body
        imported += 1
    store.commit()
    return {"facts": imported, "conflicts": conflicts, "conflict_list": conflict_list}


def find_conflicts(store: AtlasStore) -> list[dict[str, Any]]:
    """Versioned fact slots whose successive versions differ materially (conflict edges)."""
    rows = store.conn.execute(
        "SELECT e.src, e.dst, e.weight FROM edges e WHERE e.kind = 'conflict' ORDER BY e.weight DESC"
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        older, newer = store.node(row["src"]), store.node(row["dst"])
        if not older or not newer:
            continue
        slots = [t for t in (newer["tags"] or "").split() if t.startswith("slot:")]
        out.append({
            "slot": slots[0][5:] if slots else "",
            "older": {"id": older["id"], "title": older["title"], "valid_from": older["valid_from"]},
            "newer": {"id": newer["id"], "title": newer["title"], "valid_from": newer["valid_from"]},
            "weight": row["weight"],
        })
    return out


# ── interactive map export (self-contained HTML) ────────────────────────────

_VIZ_CLUSTER_COLOURS = [
    "#60a5fa", "#f472b6", "#34d399", "#fbbf24", "#a78bfa", "#f87171",
    "#2dd4bf", "#fb923c", "#93c5fd", "#c084fc", "#4ade80", "#facc15",
]


def render_map_html(store: AtlasStore, out_path: Path, *, limit: int = 2000) -> dict[str, Any]:
    """Write a standalone HTML page that draws the atlas on a canvas (drag to rotate)."""
    points = store.map_points(limit=limit)
    if not points:
        raise AtlasError("atlas is empty — run `eva atlas ingest` first")
    clusters = store.clusters()
    size = {c["cluster"]: c["size"] for c in clusters}
    payload = []
    for point in points:
        if point["kind"] == "entity" and size.get(point["cluster"], 0) < 2:
            continue  # keep the map readable: drop singleton entity noise
        payload.append({
            "id": point["id"], "title": point["title"], "kind": point["kind"],
            "x": point["x"], "y": point["y"], "z": point["z"], "c": point["cluster"],
        })
    colours = {str(c["cluster"]): _VIZ_CLUSTER_COLOURS[i % len(_VIZ_CLUSTER_COLOURS)]
               for i, c in enumerate(clusters)}
    data = json.dumps({"points": payload, "colours": colours},
                      ensure_ascii=False, separators=(",", ":"))
    html = _VIZ_TEMPLATE.replace("__DATA__", data).replace("__TITLE__", "Memory Atlas")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return {"path": str(out_path), "points": len(payload), "clusters": len(clusters)}


_VIZ_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>__TITLE__</title>
<style>
html,body{margin:0;height:100%;background:#0b1020;color:#e6e9f2;font-family:system-ui,sans-serif;overflow:hidden}
canvas{display:block;width:100vw;height:100vh;cursor:grab}
#hud{position:fixed;left:14px;top:12px;font-size:13px;line-height:1.4;pointer-events:none;opacity:.9}
#hud b{font-size:15px}
#tip{position:fixed;pointer-events:none;background:#111827;border:1px solid #374151;border-radius:6px;
     padding:5px 8px;font-size:12px;display:none;max-width:340px;z-index:5}
#search{position:fixed;right:14px;top:12px;background:#111827;border:1px solid #374151;color:#e6e9f2;
     border-radius:6px;padding:6px 9px;font-size:13px;width:220px}
#legend{position:fixed;left:14px;bottom:12px;font-size:11px;opacity:.75}
</style></head><body>
<canvas id="c"></canvas>
<div id="hud"><b>Memory Atlas</b><br><span id="count"></span><br>drag to rotate · wheel to zoom · hover a point</div>
<input id="search" placeholder="search nodes…" autocomplete="off">
<div id="tip"></div><div id="legend"></div>
<script>
const DATA = __DATA__;
const pts = DATA.points;
const canvas = document.getElementById('c'), ctx = canvas.getContext('2d');
const tip = document.getElementById('tip'), search = document.getElementById('search');
const KIND_R = {file: 3.2, note: 3.2, chunk: 1.9, entity: 2.4};
let yaw = 0.6, pitch = -0.25, zoom = 1, dragging = false, lastX = 0, lastY = 0, cx = 0, cy = 0, hover = null;
/* redraw on interaction only; press R to reset the view */
let filter = '';
function resize(){ canvas.width = innerWidth * devicePixelRatio; canvas.height = innerHeight * devicePixelRatio;
  ctx.setTransform(devicePixelRatio,0,0,devicePixelRatio,0,0); }
addEventListener('resize', () => { resize(); draw(); }); resize();
const R = () => Math.min(innerWidth, innerHeight) * 0.42 * zoom;
function rotate(p){
  const x1 = p.x * Math.cos(yaw) - p.z * Math.sin(yaw);
  const z1 = p.x * Math.sin(yaw) + p.z * Math.cos(yaw);
  const y1 = p.y * Math.cos(pitch) - z1 * Math.sin(pitch);
  const z2 = p.y * Math.sin(pitch) + z1 * Math.cos(pitch);
  return [x1, y1, z2];
}
function project(p){
  const [x, y, z] = rotate(p);
  const d = 30 / (30 + z);
  return {sx: innerWidth/2 + x * R() * d / 6, sy: innerHeight/2 - y * R() * d / 6 + cy, d, z};
}
function draw(){
  ctx.clearRect(0, 0, innerWidth, innerHeight);
  const q = filter.toLowerCase();
  const drawn = pts.map(p => ({p, ...project(p)}));
  drawn.sort((a, b) => b.z - a.z);
  for (const item of drawn){
    const p = item.p;
    const match = !q || p.title.toLowerCase().includes(q);
    const colour = DATA.colours[p.c] || '#94a3b8';
    const r = (KIND_R[p.kind] || 2.2) * item.d * 1.1 * (match ? 1 : 0.25);
    ctx.beginPath();
    ctx.arc(item.sx, item.sy, Math.max(0.7, r), 0, 6.2832);
    ctx.fillStyle = match ? colour : '#334155';
    ctx.globalAlpha = match ? 0.9 : 0.25;
    ctx.fill();
    ctx.globalAlpha = 1;
    if (p.kind === 'file' || p.kind === 'note'){
      if (!q || match){ 
        ctx.fillStyle = match && q ? '#f8fafc' : '#9ca3af';
        ctx.font = (q && match ? 'bold 12px ' : '11px ') + 'system-ui,sans-serif';
        ctx.fillText(p.title.slice(0, 42), item.sx + 6, item.sy + 3);
      }
    }
  }
  document.getElementById('count').textContent =
    pts.length + ' nodes · ' + Object.keys(DATA.colours).length + ' clusters';
}
canvas.addEventListener('mousedown', e => { dragging = true; lastX = e.clientX; lastY = e.clientY; canvas.style.cursor = 'grabbing'; });
window.addEventListener('keydown', e => { if (e.key === 'r' || e.key === 'R'){ yaw = 0.6; pitch = -0.25; zoom = 1; draw(); } });
addEventListener('mouseup', () => { dragging = false; canvas.style.cursor = 'grab'; });
addEventListener('mousemove', e => {
  if (dragging){
    yaw += (e.clientX - lastX) * 0.008; pitch += (e.clientY - lastY) * 0.008;
    pitch = Math.max(-1.5, Math.min(1.5, pitch));
    lastX = e.clientX; lastY = e.clientY;
    draw();
  } else {
    // hover hit-test
    let best = null, bestD = 14;
    for (const p of pts){
      const pr = project(p);
      const dx = e.clientX - pr.sx, dy = e.clientY - pr.sy;
      const dist = Math.hypot(dx, dy);
      if (dist < bestD){ bestD = dist; best = p; }
    }
    if (best){ tip.style.display = 'block'; tip.style.left = (e.clientX + 12) + 'px'; tip.style.top = (e.clientY + 12) + 'px';
      tip.textContent = best.kind + ' · ' + best.title; } else tip.style.display = 'none';
    if ((best && best.id) !== (hover && hover.id)){ hover = best; draw(); }
  }
});
canvas.addEventListener('wheel', e => { e.preventDefault(); zoom *= e.deltaY < 0 ? 1.1 : 0.9; zoom = Math.max(0.3, Math.min(6, zoom)); draw(); }, {passive: false});
search.addEventListener('input', e => { filter = e.target.value.trim(); draw(); });
draw();
</script></body></html>
"""


 # ── entity merging ──────────────────────────────────────────────────────────

def _entity_key(title: str) -> str:
    words = re.sub(r"[^a-z0-9 ]+", " ", (title or "").lower()).split()
    out = []
    for word in words:
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return " ".join(out)


def merge_entities(store: AtlasStore) -> dict[str, Any]:
    """Merge entity nodes that differ only by case, punctuation or pluralisation.

    The canonical node is the one with the most edges (ties: shortest title).
    Edges, aliases and vectors of merged nodes move to the canonical node.
    """
    rows = store.conn.execute("SELECT id, title FROM nodes WHERE kind='entity'").fetchall()
    groups: dict[str, list[dict]] = {}
    for row in rows:
        key = _entity_key(row["title"])
        if not key:
            continue
        groups.setdefault(key, []).append({"id": row["id"], "title": row["title"]})
    merged = 0
    merges: list[dict[str, Any]] = []
    for key, members in groups.items():
        if len(members) < 2:
            continue
        def degree(member):
            return store.conn.execute(
                "SELECT COUNT(*) FROM edges WHERE src=? OR dst=?", (member["id"], member["id"])).fetchone()[0]
        members.sort(key=lambda m: (-degree(m),
                                    -sum(1 for ch in m["title"] if ch.isupper()),
                                    len(m["title"]), m["title"]))
        canonical = members[0]
        for other in members[1:]:
            for edge in store.conn.execute(
                    "SELECT src, dst, kind, weight FROM edges WHERE src=? OR dst=?",
                    (other["id"], other["id"])).fetchall():
                new_src = canonical["id"] if edge["src"] == other["id"] else edge["src"]
                new_dst = canonical["id"] if edge["dst"] == other["id"] else edge["dst"]
                if new_src == new_dst:
                    continue
                store.conn.execute(
                    "INSERT INTO edges(src,dst,kind,weight) VALUES (?,?,?,?)"
                    " ON CONFLICT(src,dst,kind) DO UPDATE SET weight=MAX(weight, excluded.weight)",
                    (new_src, new_dst, edge["kind"], edge["weight"]))
            store.conn.execute("DELETE FROM edges WHERE src=? OR dst=?", (other["id"], other["id"]))
            store.conn.execute("UPDATE aliases SET node_id=? WHERE node_id=?", (canonical["id"], other["id"]))
            store.conn.execute("DELETE FROM vectors WHERE node_id=?", (other["id"],))
            store.conn.execute("DELETE FROM nodes WHERE id=?", (other["id"],))
            merged += 1
        merges.append({"key": key, "canonical": canonical["title"],
                       "merged_titles": [m["title"] for m in members[1:]]})
    if merged:
        store.commit()
        layout(store)
        store.invalidate_cache()
    return {"merged": merged, "groups": merges}
