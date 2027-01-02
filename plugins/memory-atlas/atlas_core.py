"""Local extraction, graph storage and recall for Memory Atlas.

SQLite FTS5, hashed TF-IDF, entity aliases, graph neighbours and recency
contribute to search. The active view excludes historical Echo evidence.
The full graph remains available for explicit version and source inspection.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from contextlib import closing, contextmanager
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

if __package__:
    from . import atlas_notes as notes
else:
    import atlas_notes as notes

SCHEMA = notes.SCHEMA + """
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
CREATE INDEX IF NOT EXISTS nodes_source_path ON nodes(source_path);
CREATE INDEX IF NOT EXISTS nodes_source_id ON nodes(source_id);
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
CREATE INDEX IF NOT EXISTS aliases_node ON aliases(node_id);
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
# Generated Echo and Atlas reports can replay the questions used to measure recall.
_ECHO_REPORTS = {"archive-curator.md", "archive-inbox.jsonl", "memory-eval.md",
                 "memory-eval-history.jsonl", ".distill-state.json", "atlas-eval.md"}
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


def _sheet_text(archive: zipfile.ZipFile) -> str:
    """Resolve cells through sharedStrings and retain inline text and cached numeric values."""
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        table = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
        shared = ["".join(si.itertext()) for si in table.findall("{*}si")]
    rows = []
    for name in archive.namelist():
        if not name.startswith("xl/worksheets/") or not name.endswith(".xml"):
            continue
        sheet = ElementTree.fromstring(archive.read(name))
        for row in sheet.iterfind(".//{*}row"):
            values = []
            for cell in row.findall("{*}c"):
                value = cell.findtext("{*}v", default="")
                if cell.get("t") == "s" and value.isdecimal():
                    index = int(value)
                    value = shared[index] if index < len(shared) else ""
                elif cell.get("t") == "inlineStr":
                    value = "".join(t.text or "" for t in cell.iterfind(".//{*}t"))
                values.append(value)
            if any(values):
                rows.append("\t".join(values))
    return "\n".join(rows)


def _zip_xml_text(data: bytes, suffix: str) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if suffix == ".xlsx":
                return _sheet_text(archive)
            names = archive.namelist()
            wanted = {
                ".docx": [n for n in names if n == "word/document.xml"],
                ".pptx": [n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)],
                ".odt": ["content.xml"] if "content.xml" in names else [],
                ".epub": [n for n in names if n.lower().endswith((".xhtml", ".html", ".htm"))],
            }[suffix]
            if suffix == ".pptx":
                wanted.sort(key=lambda n: int(re.search(r"\d+", n)[0]))
            parts = []
            for name in wanted:
                raw = archive.read(name)
                if suffix == ".epub":
                    parts.append(_html_to_text(raw.decode("utf-8", "replace")))
                    continue
                root = ElementTree.fromstring(raw)
                for element in root.iter():
                    if element.tag.rsplit("}", 1)[-1] in ("p", "h"):
                        parts.append("".join(element.itertext()).strip())
            return "\n".join(part for part in parts if part)
    except (zipfile.BadZipFile, ElementTree.ParseError, RuntimeError) as exc:
        raise AtlasError(f"cannot read {suffix} document: {exc}") from exc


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
    return _extract(path, suffix, path.read_bytes())


def _extract(path: Path, suffix: str, data: bytes) -> tuple[str, str]:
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
    if size < 1:
        raise AtlasError("chunk size must be positive")
    overlap = min(max(0, overlap), size // 3)
    if not text.strip():
        return []
    chunks: list[tuple[str, int, int]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            break_at = max(text.rfind("\n\n", start, end), text.rfind(". ", start, end))
            if break_at > start + size // 3:
                end = break_at + 1
        raw = text[start:end]
        chunk = raw.strip()
        if chunk:
            left = start + len(raw) - len(raw.lstrip())
            chunks.append((chunk, left, left + len(chunk)))
        if end >= len(text):
            break
        start = end - min(overlap, (end - start) // 2)
    return chunks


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
    return notes.properties(text)[0]


# ── store ───────────────────────────────────────────────────────────────────


# Memory Atlas project direction · Shaun Ollivierre, CEO of Akita Labs Inc.
# Keep answers traceable to the local documents and decisions that support them.
class AtlasStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self._batch_depth = 0
        self.conn.executescript(SCHEMA)
        self._migrate()
        # Historical nodes are still inspectable by id, on the map and in conflict reports.
        self.conn.execute("""
            CREATE TEMP VIEW current_nodes AS
            SELECT rowid AS rid, * FROM nodes n WHERE n.historical=0 AND
              (n.kind!='entity' OR EXISTS (
                 SELECT 1 FROM edges e JOIN nodes owner ON owner.id=e.src
                 WHERE e.dst=n.id AND owner.historical=0 AND owner.kind!='entity'))
        """)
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
            "chunk_chars": "INTEGER NOT NULL DEFAULT 0",
            "extraction": "TEXT NOT NULL DEFAULT ''",
            "historical": "INTEGER NOT NULL DEFAULT 0",
            "origin": "TEXT NOT NULL DEFAULT ''",
        }
        for name, decl in wanted.items():
            if name not in cols:
                self.conn.execute(f"ALTER TABLE nodes ADD COLUMN {name} {decl}")

        if "historical" not in cols:
            self.conn.execute("UPDATE nodes SET historical=1 WHERE valid_to != 0")
            self.conn.execute("DELETE FROM cache")

    @contextmanager
    def batch(self):
        """Persist a whole document or Echo snapshot together, including cache invalidation."""
        self.conn.execute("SAVEPOINT atlas_update")
        self._batch_depth += 1
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK TO atlas_update")
            raise
        finally:
            self._batch_depth -= 1
            self.conn.execute("RELEASE atlas_update")

    def remove_nodes(self, ids: Iterable[str]) -> int:
        targets = [(node_id,) for node_id in ids]
        if targets:
            notes.forget(self.conn, targets)
            self.conn.executemany("DELETE FROM edges WHERE src=? OR dst=?", [(n, n) for n, in targets])
            self.conn.executemany("DELETE FROM aliases WHERE node_id=?", targets)
            self.conn.executemany("DELETE FROM vectors WHERE node_id=?", targets)
            self.conn.executemany("DELETE FROM nodes WHERE id=?", targets)
            self.invalidate_cache()
        return len(targets)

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
        if not self._batch_depth:
            self.conn.commit()

    def invalidate_cache(self) -> None:
        self.conn.execute("DELETE FROM cache")
        self.commit()

    def set_cache(self, key: str, payload: Any) -> None:
        self.conn.execute(
            "INSERT INTO cache(key,payload,created_at) VALUES (?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at",
            (key, json.dumps(payload, ensure_ascii=False, default=str), _now()))

    def get_cache(self, key: str) -> Any:
        row = self.conn.execute("SELECT payload FROM cache WHERE key = ?", (key,)).fetchone()
        if row:
            try:
                return json.loads(row["payload"])
            except (TypeError, ValueError):
                return None
        return None

    # -- reads ----------------------------------------------------------------

    def node(self, node_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()
        return dict(row) if row else None

    def resolve(self, ref: str) -> dict[str, Any] | None:
        """Resolve an id, exact title, alias, or unique title prefix to a node."""
        node = self.node(ref)
        if node:
            return node
        documents = notes.candidates(self.conn, ref)
        if len(documents) == 1:
            return self.node(documents[0])
        if documents:
            raise AtlasError(f"Multiple notes match {ref!r}. Use a file path or an Atlas node ID.")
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

    def neighbours(self, node_id: str, *, limit: int = 50, current: bool = False) -> list[dict[str, Any]]:
        source = "current_nodes" if current else "nodes"
        rows = self.conn.execute(
            "SELECT n.id,n.title,n.kind AS node_kind,e.kind,e.weight,e.dir FROM ("
            " SELECT dst AS other,kind,weight,'out' AS dir FROM edges WHERE src=? UNION ALL"
            " SELECT src AS other,kind,weight,'in' AS dir FROM edges WHERE dst=?) AS e "
            f"JOIN {source} n ON n.id=e.other ORDER BY e.weight DESC,n.id,e.kind",
            (node_id, node_id))
        merged: dict[str, dict[str, Any]] = {}
        for row in rows:
            if len(merged) >= limit and row["id"] not in merged:
                continue
            entry = merged.setdefault(row["id"], {"id": row["id"], "title": row["title"],
                                      "kind": row["node_kind"], "weight": row["weight"], "edges": []})
            entry["edges"].append({"kind": row["kind"], "dir": row["dir"], "weight": row["weight"]})
        return list(merged.values())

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
            "note_aliases": count("SELECT COUNT(*) FROM note_names WHERE kind='alias'"),
            "resolved_links": count("SELECT COUNT(*) FROM note_refs WHERE dst IS NOT NULL"),
            "unresolved_links": count("SELECT COUNT(*) FROM note_refs WHERE dst IS NULL"),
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
    # Title/body triggers maintain FTS. Coordinate-only writes need no index rebuild.
    store.conn.execute("DELETE FROM cache WHERE key LIKE 'q:%' OR key LIKE 'ctx:%' OR key IN ('pack_summary','graph_summary')")
    store.commit()
    return {"clusters": len(ordered), "nodes": len(parent)}


# ── ingest ──────────────────────────────────────────────────────────────────


def _entity_node(store: AtlasStore, name: str) -> str:
    key = name.strip().lower()
    found = store.conn.execute(
        "SELECT n.id,n.title,n.source_id FROM aliases a JOIN nodes n ON n.id=a.node_id WHERE a.alias=?",
        (key,)).fetchone()
    if found:
        # Old builds linked a hash-shaped placeholder instead of the node they inserted.
        if not found["source_id"] and found["title"] == found["id"].partition(":")[2]:
            store.conn.execute("UPDATE nodes SET title=?,source_id=? WHERE id=?",
                               (name.strip(), f"entity:{key}", found["id"]))
        return found["id"]
    node_id = store.upsert_node(kind="entity", title=name.strip(), source_id=f"entity:{key}")
    store.add_alias(key, node_id)
    return node_id


def _add_mentions(store: AtlasStore, target: str, text: str) -> None:
    for name in extract_entities(text):
        store.add_edge(target, _entity_node(store, name), "mentions", 0.6)


def ingest_text(store: AtlasStore, *, title: str, text: str, source_path: str = "",
                source_id: str = "", kind: str = "file", tags: Iterable[str] = (),
                chunk_size: int = 1200, file_sha: str = "", mtime: float = 0.0,
                fsize: int = 0, valid_from: float = 0.0, valid_to: float = 0.0,
                historical: bool = False, trust: float = 0.5, origin: str = "",
                extraction: str = "ok", library_root: Path | None = None) -> dict[str, Any]:
    """Replace one document and its derived graph in a single SQLite transaction."""
    property_tags, note_aliases = notes.properties(text)
    tag_list = list(tags) + property_tags
    spans = chunk_text_spans(text, size=chunk_size)
    pages = [(match.start(), int(match[1])) for match in re.finditer(r"--- page (\d+) ---", text)]

    def page(offset: int) -> int:
        index = bisect_right(pages, (offset, math.inf))
        return pages[index - 1][1] if index else 0

    def write(part_kind: str, label: str, body: str, sid: str, start: int, end: int) -> str:
        nid = store.upsert_node(kind=part_kind, title=label, body=body, source_path=source_path,
                                source_id=sid, tags=tag_list if part_kind != "chunk" else (),
                                span_start=start, span_end=end, file_sha=file_sha,
                                mtime=mtime, fsize=fsize, valid_from=valid_from,
                                valid_to=valid_to, trust=trust, page_start=page(start),
                                page_end=page(max(start, end - 1)))
        store.conn.execute("UPDATE nodes SET historical=?,origin=?,chunk_chars=?,extraction=? WHERE id=?",
                           (int(historical), origin, chunk_size, extraction, nid))
        _add_mentions(store, nid, body)
        return nid

    with store.batch():
        if source_path:
            existing = store.conn.execute("SELECT id FROM nodes WHERE source_path=?", (source_path,))
        elif source_id:
            existing = store.conn.execute("SELECT id FROM nodes WHERE source_id=? OR "
                                          "(kind='chunk' AND substr(source_id,1,?)=?)",
                                          (source_id, len(source_id)+6, source_id+"#chunk"))
        else:
            existing = store.conn.execute("SELECT id FROM nodes WHERE title=? AND kind=? AND source_id='' "
                                          "AND source_path=''", (title, kind))
        store.remove_nodes(row[0] for row in existing)
        node_id = write(kind, title, text[:20000], source_id, 0, len(text))
        if kind == "file" and source_path and Path(source_path).suffix.lower() in notes.MARKDOWN:
            source = Path(source_path)
            notes.record(store.conn, node_id, source, library_root or source.parent, text, note_aliases)
        chunk_ids = []
        if len(spans) > 1:
            for index, (chunk, start, end) in enumerate(spans):
                cid = write("chunk", f"{title} · part {index + 1}", chunk,
                            f"{source_id}#chunk{index}", start, end)
                store.add_edge(cid, node_id, "part_of", 0.9)
                chunk_ids.append(cid)
        for tag in tag_list:
            if tag.strip():
                store.add_edge(node_id, _entity_node(store, tag), "tagged", 0.7)
        mine = tokens(text)
        if mine and not historical:
            for cand in store.conn.execute(
                    "SELECT id,title,body FROM nodes WHERE kind IN ('note','file') AND id!=? "
                    "AND historical=0 LIMIT 400", (node_id,)):
                if jaccard(mine, tokens(cand["body"] or cand["title"])) >= 0.85:
                    store.add_edge(node_id, cand["id"], "near_duplicate", 0.85)
        store.invalidate_cache()
    return {"node_id": node_id, "chunks": len(chunk_ids), "search_target": (chunk_ids or [node_id])[0],
            "chars": len(text)}


def link_shared_tokens(store: AtlasStore, *, min_docs: int = 2, max_docs: int = 8,
                       per_node_cap: int = 12) -> int:
    """Edge documents that share rare tokens (2..8 documents), weighted by rarity."""
    store.conn.execute("DELETE FROM edges WHERE kind='shares_token'")
    rows = store.conn.execute(
        "SELECT id,substr(body,1,4000) AS body FROM nodes WHERE kind IN ('file','note','chunk') "
        "AND historical=0 ORDER BY id")
    token_docs: dict[str, list[str]] = {}
    for row in rows:
        toks = tokens((row["body"] or "")[:4000])
        for tok in sorted(toks):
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
                max_bytes: int = 20 * 1024 * 1024, force: bool = False,
                library_root: Path | None = None) -> dict[str, Any]:
    try:
        stat = path.stat()
        if stat.st_size > max_bytes:
            raise AtlasError(f"{path.name} exceeds the {max_bytes}-byte ingest limit")
        with path.open("rb") as stream:
            data = stream.read(max_bytes + 1)
    except OSError as exc:
        raise AtlasError(f"cannot read {path}: {exc}") from exc
    if len(data) > max_bytes:
        raise AtlasError(f"{path.name} exceeds the {max_bytes}-byte ingest limit")
    file_sha = hashlib.sha256(data).hexdigest()
    existing = store.conn.execute(
        "SELECT n.id,n.file_sha,n.chunk_chars,n.extraction,d.root FROM nodes n "
        "LEFT JOIN note_documents d ON d.id=n.id WHERE n.kind='file' AND n.source_path=?",
        (str(path),)).fetchone()
    same = (existing and not force and existing["file_sha"] == file_sha
            and existing["chunk_chars"] == chunk_size)
    if path.suffix.lower() in notes.MARKDOWN:
        if existing and existing["root"] and path.is_relative_to(existing["root"]):
            previous = Path(existing["root"])
            # A targeted rescan of a subfolder should not move it out of the vault.
            if library_root is None or (library_root.is_relative_to(previous)
                                        and not (library_root / ".obsidian").is_dir()):
                library_root = previous
        same = same and existing["root"] == str(library_root or path.parent)
    # An unavailable OCR engine may have been installed since the last run.
    if same and existing["extraction"] != "needs_ocr":
        status = existing["extraction"]
        text = ""
    else:
        text, status = _extract(path, path.suffix.lower(), data)
    if same and existing["extraction"] == status:
        return {"path": str(path), "node_id": existing["id"], "status": status if status != "ok" else "unchanged",
                "skipped": True, "chunks": 0, "chars": 0, "search_target": existing["id"]}
    result = ingest_text(store, title=path.stem or path.name, text=text,
                         source_path=str(path), source_id=str(path), kind="file",
                         chunk_size=chunk_size, file_sha=file_sha, extraction=status,
                         mtime=stat.st_mtime, fsize=stat.st_size, library_root=library_root)
    result.update({"path": str(path), "status": status, "replaced": existing is not None})
    return result


def purge_missing_files(store: AtlasStore, known_sources: Iterable[str], *,
                        roots: Iterable[Path] | None = None) -> int:
    """Only purge confirmed deletions under roots scanned on this run."""
    keep = set(known_sources)
    reports = {str(store.db_path.absolute().parent / name) for name in _ECHO_REPORTS}
    scope = None if roots is None else tuple(roots)
    missing = []
    for source, in store.conn.execute("SELECT DISTINCT source_path FROM nodes "
                                      "WHERE kind IN ('file','chunk') AND source_path!=''"):
        path = Path(source)
        if source in keep or (scope is not None and not any(path.is_relative_to(r) for r in scope)):
            continue
        ignored = any(notes.IGNORED.intersection(path.relative_to(root).parts[:-1])
                      for root in scope or () if path.is_relative_to(root))
        if source not in reports and not ignored:
            try:
                path.stat()
            except FileNotFoundError:
                pass  # Confirmed deletion in the current scan.
            except OSError:
                continue
            else:
                continue
        missing.extend(r[0] for r in store.conn.execute("SELECT id FROM nodes WHERE source_path=?", (source,)))
    with store.batch():
        return store.remove_nodes(missing)


def ingest_tree(store: AtlasStore, roots: Iterable[Path], *, chunk_size: int = 1200,
                max_bytes: int = 20 * 1024 * 1024, max_files: int = 2000,
                incremental: bool = True, finalize: bool = True) -> dict[str, Any]:
    files: dict[Path, Path] = {}
    skipped: list[dict[str, str]] = []
    scanned = []
    reports = {store.db_path.absolute().parent / name for name in _ECHO_REPORTS}
    suffixes = _TEXT_SUFFIXES | _ZIP_SUFFIXES | _IMAGE_SUFFIXES | {".pdf"}
    for root in roots:
        root = root.absolute()
        if not root.exists():
            skipped.append({"path": str(root), "reason": "does not exist"})
            continue
        scanned.append(root)
        for candidate, scope in notes.library_files(root, suffixes):
            if candidate in files or candidate in reports:
                continue
            if len(files) >= max_files:
                skipped.append({"path": str(candidate), "reason": "max_files reached"})
                break
            files[candidate] = scope
    ingested = []
    unchanged = 0
    errors = []
    for path, scope in files.items():
        try:
            row = ingest_file(store, path, chunk_size=chunk_size, max_bytes=max_bytes,
                              force=not incremental, library_root=scope)
            if row.get("skipped"):
                unchanged += 1
            ingested.append(row)
        except AtlasError as exc:
            errors.append({"path": str(path), "error": str(exc)})
        except Exception as exc:  # keep the sweep going
            errors.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
    purged = purge_missing_files(store, map(str, files), roots=scanned)
    changed = [r for r in ingested if not r.get("skipped")]
    linked = 0
    if changed or purged or not store.get_cache("notes_connected"):
        with store.batch():
            notes.reconnect(store.conn)
            store.set_cache("notes_connected", True)
    if finalize and (changed or purged):
        if purged or any(row.get("replaced") for row in changed):
            cleanup_entities(store, finalize=False)
        linked = link_shared_tokens(store)
        layout(store)
    return {"files_seen": len(files), "ingested": len(changed), "unchanged": unchanged,
            "purged": purged, "token_edges": linked,
            "needs_ocr": [r["path"] for r in ingested if r.get("status") == "needs_ocr"],
            "unsupported": [r["path"] for r in ingested if r.get("status") == "unsupported"],
            "skipped": skipped, "errors": errors}


def _echo_rows(db_path: Path, entries: bool, facts: bool):
    """Capture entries, keywords and version history from one read-only Echo snapshot."""
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        notes = conn.execute("SELECT rowid AS note,title,body,tags FROM entries ORDER BY rowid").fetchall() if entries else []
        versions = None
        if facts and "facts" in tables:
            versions = conn.execute(
                "SELECT slot,version,note,title,body,tags,trust,origin,valid_from,valid_to "
                "FROM facts ORDER BY slot,version").fetchall()
        keywords: dict[str, list[str]] = {}
        if "keywords" in tables:
            for note, word in conn.execute("SELECT DISTINCT note,keyword FROM keywords ORDER BY note,keyword"):
                keywords.setdefault(str(note).casefold(), []).append(word)
        return notes, versions, keywords


def _echo_node(store: AtlasStore, row, keywords, *, versioned: bool) -> tuple[str, bool]:
    title = str(row["title"] or "")
    tags = re.split(r"[,;\s]+", (row["tags"] or "").strip())
    fields: dict[str, Any] = {}
    if versioned:
        slot = row["slot"]
        sid = f"archive-fact:{slot}:{row['version']}"
        label = f"{title or slot} (v{row['version']})"
        tags.append(f"slot:{slot}")
        fields = dict(valid_from=float(row["valid_from"] or 0), valid_to=float(row["valid_to"] or 0),
                      historical=row["valid_to"] is not None, origin=str(row["origin"] or ""),
                      trust=0.5 if row["trust"] is None else float(row["trust"]))
    else:
        sid = f"archive:{row['note']}"
        label = title
    if not fields.get("historical"):
        # Echo stores integer note ids. Older text-keyed archives used titles instead.
        tags.extend(keywords.get(str(row["note"]), keywords.get(title.casefold(), [])))
    body = str(row["body"] or "")
    fingerprint = _sha(json.dumps([label, body, tags, fields], sort_keys=True))
    existing = store.conn.execute(
        "SELECT id FROM nodes WHERE kind='note' AND source_id=? AND file_sha=?", (sid, fingerprint)).fetchone()
    if existing:
        return existing[0], False
    node = ingest_text(store, title=label, text=body, source_id=sid, kind="note", tags=tags,
                       file_sha=fingerprint, **fields)
    return node["node_id"], True


def _material_change(before: str, after: str) -> bool:
    # A changed number or negation can reverse an otherwise identical decision.
    signals = r"[+-]?\d+(?:[.:/-]\d+)*|\b(?:no|not|never|without)\b|n['’]t\b"
    if re.findall(signals, before.lower()) != re.findall(signals, after.lower()):
        return True
    left, right = tokens(before), tokens(after)
    return bool(left and right and jaccard(left, right) < 0.6)


def sync_archive(store: AtlasStore, db_path: Path, *, entries: bool = True,
                 facts: bool = True, finalize: bool = True) -> dict[str, Any]:
    """Mirror only Echo-owned rows. Keep closed facts for graph and history inspection."""
    result: dict[str, Any] = {"archive": {"notes": 0}, "facts": {"facts": 0}, "changed": False}
    if not db_path.is_file():
        result["archive"]["reason"] = result["facts"]["reason"] = "archive.db not found"
        return result
    try:
        notes, versions, keywords = _echo_rows(db_path, entries, facts)
    except sqlite3.Error as exc:
        raise AtlasError(f"Cannot read Echo archive: {exc}") from exc
    if versions is None:
        result["facts"]["reason"] = "no facts table"
    active = {v["note"] for v in versions or [] if v["valid_to"] is None}
    prefixes = tuple(key for key, enabled in (("archive:", entries), ("archive-fact:", versions is not None)) if enabled)
    keep: set[str] = set()
    previous = {}
    conflicts = []
    with store.batch():
        for row in notes:
            if row["note"] in active:
                continue
            nid, changed = _echo_node(store, row, keywords, versioned=False)
            result["changed"] |= changed
            keep.add(nid)
            result["archive"]["notes"] += 1
        for row in versions or []:
            nid, changed = _echo_node(store, row, keywords, versioned=True)
            result["changed"] |= changed
            keep.add(nid)
            slot = row["slot"]
            if slot in previous:
                older, old_id, old_changed = previous[slot]
                conflict = _material_change(older["body"] or "", row["body"] or "")
                if old_changed or changed:
                    store.add_edge(old_id, nid, "supersedes", 0.9)
                    if conflict:
                        store.add_edge(old_id, nid, "conflict", 0.8)
                if conflict:
                    conflicts.append({"slot": slot, "from_version": older["version"],
                                      "to_version": row["version"], "detail": "content changed materially between versions"})
            previous[slot] = row, nid, changed
        if versions is not None:
            result["facts"] = {"facts": len(versions), "conflicts": len(conflicts), "conflict_list": conflicts}
        # Earlier releases identified notes by content hash. Remove superseded copies and orphan chunks.
        stale = {nid for nid, sid, kind in store.conn.execute(
            "SELECT id,source_id,kind FROM nodes WHERE source_path='' AND kind IN ('note','chunk')")
            if sid.startswith(prefixes) and nid not in keep and kind == "note"}
        children = [src for src, dst in store.conn.execute("SELECT src,dst FROM edges WHERE kind='part_of'")
                    if dst in stale] if stale else []
        result["changed"] |= bool(store.remove_nodes([*stale, *children]))
        if result["changed"] and finalize:
            cleanup_entities(store, finalize=False)
            link_shared_tokens(store)
            layout(store)
    return result


def ingest_archive_db(store: AtlasStore, db_path: Path) -> dict[str, Any]:
    return sync_archive(store, db_path)["archive"]


def ingest_archive_facts(store: AtlasStore, db_path: Path) -> dict[str, Any]:
    return sync_archive(store, db_path, entries=False)["facts"]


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
    raw = re.findall(r"[^\W_][\w'/-]+", text.lower())
    terms = [t for t in raw if len(t.strip("-'")) >= 2 and t not in _QUERY_STOP]
    return " OR ".join(f'"{t.strip(chr(34))}"' for t in terms[:12]) if terms else ""


def search(store: AtlasStore, query: str, *, limit: int = 10) -> dict[str, Any]:
    limit = max(1, min(50, limit))
    fts = _fts_query(query)
    cache_key = f"q:v4:{limit}:{_sha(query)}"
    cached = store.get_cache(cache_key)
    if isinstance(cached, dict) and isinstance(cached.get("results"), list):
        return cached
    generation = store.conn.execute("PRAGMA data_version").fetchone()[0]
    exact = notes.candidates(store.conn, query)
    if not fts and not exact:
        return {"query": query, "results": [], "channels": {}}
    rows = store.conn.execute(
        "SELECT n.id, bm25(nodes_fts, 10.0, 1.0) AS score, "
        "snippet(nodes_fts,1,'','','…',32) AS excerpt FROM nodes_fts "
        "JOIN current_nodes n ON n.rid=nodes_fts.rowid WHERE nodes_fts MATCH ? "
        "ORDER BY score,n.id LIMIT 50", (fts,)).fetchall() if fts else []
    excerpts = {row["id"]: row["excerpt"] for row in rows}
    hits = list(excerpts)
    rankings: list[list[str]] = [hits]
    channel_hits: dict[str, list[str]] = {"fts": hits}

    entity_hits = exact[:50]
    try:
        ensure_vectors(store)
        vector_hits = vector_rank(store, query, limit=50)
    except sqlite3.Error:
        vector_hits = []
    channel_hits["vector"] = vector_hits
    rankings.append(vector_hits)

    for phrase in [query.strip()] + extract_entities(query):
        row = store.conn.execute(
            "SELECT a.node_id FROM aliases a JOIN current_nodes n ON n.id=a.node_id WHERE a.alias=?",
            (phrase.strip().lower(),)).fetchone()
        if row and row["node_id"] not in entity_hits:
            entity_hits.append(row["node_id"])
    for node_id in list(entity_hits):
        for edge in store.neighbours(node_id, limit=20, current=True):
            if edge["id"] not in entity_hits:
                entity_hits.append(edge["id"])
    channel_hits["entity"] = entity_hits[:50]
    rankings.append(channel_hits["entity"])

    # FTS, vector, entity, graph, recency in channel order.
    fused = _rrf(rankings, weights=[3.0, 0.5, 0.6, 0.3, 0.25][:len(rankings)]) if rankings else {}
    graph_hits: list[str] = []
    seeds = [node_id for node_id, _ in sorted(fused.items(), key=lambda kv: -kv[1])[:5]]
    seen = set(seeds)
    frontier = list(seeds)
    for _depth in range(2):
        nxt: list[str] = []
        for node_id in frontier:
            for edge in store.neighbours(node_id, limit=15, current=True):
                if edge["id"] not in seen:
                    seen.add(edge["id"])
                    graph_hits.append(edge["id"])
                    nxt.append(edge["id"])
        frontier = nxt
    channel_hits["graph"] = graph_hits[:50]
    rankings.append(graph_hits)

    # Recency and title matching must ignore the same question words as FTS.
    # A document containing only "what" is not evidence for the subject.
    qtokens = tokens(query) - _QUERY_STOP
    recent_rows = store.conn.execute(
        "SELECT id,title,substr(body,1,500) AS body,created_at FROM nodes WHERE historical=0 AND kind IN ('file','note','chunk')"
        " ORDER BY created_at DESC LIMIT 200").fetchall()
    recent_hits = [
        r["id"] for r in recent_rows
        if (tokens(r["title"]) & qtokens) or (tokens((r["body"] or "")[:500]) & qtokens)
    ]
    channel_hits["recent"] = recent_hits[:50]
    rankings.append(recent_hits)

    fused = _rrf(rankings, weights=[3.0, 0.5, 0.6, 0.3, 0.25][:len(rankings)])
    # fold chunk scores into their parent note/file so the note wins when both match
    chunks = [nid for nid in fused if nid.startswith("chunk:")]
    placeholders = ",".join("?" for _ in chunks)
    parents = dict(store.conn.execute(
        f"SELECT src,dst FROM edges WHERE kind='part_of' AND src IN ({placeholders})", chunks)) if chunks else {}
    boosted: dict[str, float] = dict(fused)
    parent_best: dict[str, float] = {}
    for node_id, score in fused.items():
        parent = parents.get(node_id)
        if parent and score > parent_best.get(parent, 0.0):
            parent_best[parent] = score
    for parent, best in parent_best.items():
        boosted[parent] = boosted.get(parent, 0.0) + 0.45 * best
    kind_weight = {"note": 1.0, "file": 1.0, "chunk": 0.8, "entity": 0.55}
    qnorm = qtokens
    ranked_pairs = []
    for node_id, score in boosted.items():
        node = store.node(node_id)
        if not node:
            continue
        title_tokens = tokens(node["title"] or "")
        overlap = len(qnorm & title_tokens) / len(qnorm) if qnorm and title_tokens else 0.0
        weight = kind_weight.get(node["kind"], 0.7) * (1.0 + 2.0 * overlap)
        ranked_pairs.append((score * weight, node_id))
    direct = set(exact)
    ranked_pairs.sort(key=lambda pair: (pair[1] not in direct, -pair[0]))
    results = []
    for score, node_id in ranked_pairs[:limit]:
        node = store.node(node_id)
        if not node:
            continue
        results.append({
            "id": node_id, "kind": node["kind"], "title": node["title"],
            "score": round(score, 6), "cluster": node["cluster"],
            "channels": [name for name, hits in channel_hits.items() if node_id in hits],
            "snippet": " ".join((excerpts.get(node_id) or node["body"] or "")[:300].split()),
            "source_path": node["source_path"], "page_start": node["page_start"], "page_end": node["page_end"],
            "trust": node["trust"], "origin": node["origin"],
            "span": [node["span_start"], node["span_end"]] if node["kind"] == "chunk" or node["span_end"] else None,
        })
    payload = {"query": query, "results": results,
               "channels": {name: len(hits) for name, hits in channel_hits.items()}}
    # Do not put a pre-ingest result back into a concurrently refreshed index.
    with store.batch():
        store.conn.execute("DELETE FROM cache WHERE key=?", (cache_key,))
        if store.conn.execute("PRAGMA data_version").fetchone()[0] == generation:
            store.set_cache(cache_key, payload)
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
    if limit == 5000:
        store.set_cache("pack_summary", {"packed": packed})
    store.commit()
    return {"packed": packed}


# ── entity hygiene ──────────────────────────────────────────────────────────


def cleanup_entities(store: AtlasStore, *, finalize: bool = True) -> dict[str, Any]:
    """Remove junk and orphan entity nodes (stopword phrases, zero-edge leftovers)."""
    rows = store.conn.execute("SELECT id,title FROM nodes WHERE kind='entity'").fetchall()
    removed = 0
    for row in rows:
        title = (row["title"] or "").strip()
        words = title.lower().split()
        junk = (not words) or len(title) < 2 or all(w in _ENTITY_STOP for w in words)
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
    store.commit()
    if removed and finalize:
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
        "SELECT title, substr(body,1,4000) AS body FROM nodes WHERE historical=0 AND kind IN ('file','chunk','note')").fetchall()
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
    if isinstance(cached, dict):
        return cached
    return compute_idf(store)


def ensure_vectors(store: AtlasStore, *, limit: int | None = None, rebuild: bool = False) -> int:
    """Build missing (or all) node vectors with the current model and corpus IDF."""
    if rebuild or store.get_cache("vector_model") != VECTOR_MODEL:
        store.conn.execute("DELETE FROM vectors")
        store.set_cache("vector_model", VECTOR_MODEL)
        store.commit()
        idf = compute_idf(store)
    else:
        idf = _vector_idf(store)
    rows = store.conn.execute(
        "SELECT n.id, n.title, n.body FROM nodes n"
        " LEFT JOIN vectors v ON v.node_id = n.id"
        " WHERE n.historical=0 AND v.node_id IS NULL AND n.kind IN ('file','chunk','note')"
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
    fts = _fts_query(query)
    qvec = embed_text(query, _vector_idf(store))
    if not fts or not qvec:
        return []
    # Feature hashing can give unrelated words the same bucket. Score the entire
    # lexical match set (beyond the BM25 top 50) without scanning unrelated vectors.
    scored: list[tuple[float, str]] = []
    for row in store.conn.execute(
            "SELECT v.node_id,v.vec FROM nodes_fts f JOIN nodes n ON n.rowid=f.rowid "
            "JOIN vectors v ON v.node_id=n.id WHERE nodes_fts MATCH ? AND n.historical=0", (fts,)):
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


def _output_name(directory: Path, title: str, marker: str, reserved: set[str]) -> str:
    # The vault can contain a user's own notes, earlier exports or case-insensitive names.
    stem = re.sub(r"[^\w \-.()]", "_", title).strip(" .")[:60] or "untitled"
    for n in range(1, 10001):
        name = stem if n == 1 else f"{stem} ({n})"
        path = directory / f"{name}.md"
        if name.casefold() in reserved or path.is_symlink():
            continue
        if path.exists():
            if not path.is_file():
                continue
            with path.open("rb") as stream:
                if not stream.read(256).startswith(marker.encode()):
                    continue
        reserved.add(name.casefold())
        return name
    raise AtlasError(f"No available export filename for {title!r}")


def _export_body(store: AtlasStore, row: sqlite3.Row) -> str:
    """Include the tail of long documents past the indexed parent preview."""
    body = row["body"] or ""
    if row["span_end"] <= len(body):
        return body
    parts = [body]
    offset = len(body)
    for start, text in store.conn.execute(
            "SELECT n.span_start,n.body FROM edges e JOIN nodes n ON n.id=e.src "
            "WHERE e.dst=? AND e.kind='part_of' ORDER BY n.span_start", (row["id"],)):
        if start + len(text) <= offset:
            continue
        if start > offset:
            parts.append("\n")
        parts.append(text[max(0, offset - start):])
        offset = start + len(text)
    return "".join(parts)


def export_obsidian(store: AtlasStore, out_dir: Path, *, limit: int = 5000) -> dict[str, Any]:
    """Write one Markdown file per document and a complete index of the exported titles."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = store.conn.execute(
        "SELECT * FROM nodes WHERE kind IN ('file','note') ORDER BY cluster,title,id LIMIT ?",
        (limit,)).fetchall()
    reserved = {Path(row["source_path"]).stem.casefold() for row in rows
                if row["source_path"] and Path(row["source_path"]).parent.resolve() == out_dir.resolve()}
    index_marker = "<!-- memory-atlas-index -->\n"
    index_path = out_dir / (_output_name(out_dir, "index", index_marker, reserved) + ".md")
    names = {row["id"]: _output_name(out_dir, row["title"], f"---\natlas_id: {row['id']}\n", reserved)
             for row in rows}
    index = [index_marker.rstrip(), "# Memory Atlas", "", f"{len(rows)} notes exported.", ""]
    last_cluster = None
    for row in rows:
        name = names[row["id"]]
        front = [f"atlas_id: {row['id']}", "title: " + json.dumps(row["title"]), f"kind: {row['kind']}",
                 f"cluster: {row['cluster']}", "source_path: " + json.dumps(row["source_path"]),
                 "tags: " + json.dumps(row["tags"].split()),
                 "historical: " + ("true" if row["historical"] else "false")]
        explicit = notes.details(store.conn, row["id"])
        if explicit["aliases"]:
            front.append("aliases: " + json.dumps(explicit["aliases"], ensure_ascii=False))
        body = ["---", *front, "---", "", "# " + row["title"], "", _export_body(store, row)]
        outgoing = [f"- [[{names[link['id']]}]]" for link in explicit["outgoing"]
                    if link["id"] in names and link["id"] != row["id"]]
        if outgoing:
            body.extend(["", "## Outgoing", *outgoing])
        # Obsidian derives backlinks. Writing them as wikilinks would invent reverse citations.
        direct = {link["id"] for group in ("outgoing", "backlinks") for link in explicit[group]}
        links = [f"- [[{names[edge['id']]}]] ({edge['weight']:.2f})"
                 for edge in store.neighbours(row["id"], limit=30) if edge["id"] in names and edge["id"] not in direct]
        if links:
            body.extend(["", "## Linked", *links])
        (out_dir / f"{name}.md").write_text("\n".join(body) + "\n", encoding="utf-8")
        if row["cluster"] != last_cluster:
            last_cluster = row["cluster"]
            index.extend(["", f"## Cluster {last_cluster}"])
        index.append(f"- [[{name}]]")
    index_path.write_text("\n".join(index) + "\n", encoding="utf-8")
    return {"exported": len(rows), "dir": str(out_dir), "index": str(index_path)}


# ── Echo versioned facts (temporal history) ─────────────────────────────────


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
    html = _VIZ_TEMPLATE.replace("__TITLE__", "Memory Atlas").replace("__DATA__", data.replace("<", "\\u003c"))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.is_symlink() or out_path.exists():
        if not out_path.is_file() or out_path.is_symlink():
            raise AtlasError(f"Choose a new map output file: {out_path}")
        with out_path.open("rb") as stream:
            if not stream.read(256).startswith(_VIZ_TEMPLATE.split("<style>", 1)[0].replace("__TITLE__", "Memory Atlas").encode()):
                raise AtlasError(f"Map output already exists: {out_path}")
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
    words = re.sub(r"[\W_]+", " ", (title or "").lower()).split()
    out = []
    for word in words:
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return " ".join(out)


def merge_entities(store: AtlasStore, *, finalize: bool = True) -> dict[str, Any]:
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
    if merged and finalize:
        layout(store)
        store.invalidate_cache()
    return {"merged": merged, "groups": merges}
