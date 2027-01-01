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
    """Best-effort PDF text: decompress FlateDecode streams, pull Tj/TJ strings."""
    import zlib

    out: list[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.DOTALL):
        raw = match.group(1)
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass  # uncompressed stream — parse as-is
        text = raw.decode("latin-1", "replace")
        for literal in re.findall(r"\((?:\\.|[^\\()])*\)\s*(?:Tj|')", text):
            out.append(_pdf_unescape(literal[1:literal.rfind(")")]))
        for array in re.findall(r"\[((?:[^\[\]]|\][^\]])*)\]\s*TJ", text):
            for literal in re.findall(r"\((?:\\.|[^\\()])*\)", array):
                out.append(_pdf_unescape(literal[1:-1]))
    return " ".join(out)


def _pdf_unescape(text: str) -> str:
    text = text.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
    return re.sub(r"\\([0-7]{1,3})", lambda m: chr(int(m.group(1), 8)), text)


def _pdf_to_text(data: bytes) -> str:
    for module_name in ("pypdf", "PyPDF2", "pdfminer.high_level"):
        try:
            module = __import__(module_name, fromlist=["x"])
        except Exception:
            continue
        try:
            if module_name == "pdfminer.high_level":
                return module.extract_text(io.BytesIO(data)) or ""
            reader = module.PdfReader(io.BytesIO(data))
            return "\n\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception:
            continue
    return _pdf_streams_text(data)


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
        tesseract = shutil.which("tesseract")
        if tesseract:
            proc = subprocess.run([tesseract, str(path), "stdout"], capture_output=True, text=True, timeout=120)
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout, "ok"
        return "", "needs_ocr"
    return "", "unsupported"


def chunk_text(text: str, *, size: int = 1200, overlap: int = 200) -> list[str]:
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            break_at = max(text.rfind("\n\n", start, end), text.rfind(". ", start, end))
            if break_at > start + size // 3:
                end = break_at + 1
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return [c for c in chunks if c]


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
        words = name.split()
        if len(words) < 1 or len(name) < 3:
            continue
        if words[0] in ("The", "A", "An", "This", "That", "It", "In", "On", "For") and len(words) == 1:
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
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # -- writes ---------------------------------------------------------------

    def upsert_node(self, *, kind: str, title: str, body: str = "", source_path: str = "",
                    source_id: str = "", tags: Iterable[str] = (), trust: float = 0.5) -> str:
        digest = _sha((source_path or source_id or title) + "\0" + title)
        node_id = _node_id(kind, digest)
        now = _now()
        content_sha = _sha(body) if body else ""
        existing = self.conn.execute("SELECT id FROM nodes WHERE id = ?", (node_id,)).fetchone()
        tag_text = " ".join(sorted({str(t).lower() for t in tags if str(t).strip()}))
        if existing:
            self.conn.execute(
                "UPDATE nodes SET title=?, body=?, sha=?, tags=?, trust=?, updated_at=? WHERE id=?",
                (title, body, content_sha, tag_text, trust, now, node_id))
        else:
            self.conn.execute(
                "INSERT INTO nodes(id,kind,title,body,source_path,source_id,sha,tags,trust,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (node_id, kind, title, body, source_path, source_id, content_sha, tag_text, trust, now, now))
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


def ingest_text(store: AtlasStore, *, title: str, text: str, source_path: str = "",
                source_id: str = "", kind: str = "file", tags: Iterable[str] = (),
                chunk_size: int = 1200) -> dict[str, Any]:
    """Insert one text as a node (chunked when long), link entities, flag near-duplicates."""
    text = text.strip()
    tag_list = list(tags) + frontmatter_tags(text)
    node_id = store.upsert_node(kind=kind, title=title, body=text[:20000],
                                source_path=source_path, source_id=source_id, tags=tag_list)
    store.commit()
    chunks = chunk_text(text, size=chunk_size)
    chunk_ids: list[str] = []
    if len(chunks) > 1:
        for index, chunk in enumerate(chunks):
            cid = store.upsert_node(kind="chunk", title=f"{title} · part {index + 1}",
                                    body=chunk, source_path=source_path,
                                    source_id=f"{source_id}#chunk{index}")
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
                max_bytes: int = 20 * 1024 * 1024) -> dict[str, Any]:
    text, status = extract_text(path, max_bytes=max_bytes)
    result = ingest_text(store, title=path.stem or path.name, text=text,
                         source_path=str(path), source_id=str(path), kind="file",
                         chunk_size=chunk_size)
    result.update({"path": str(path), "status": status})
    return result


def ingest_tree(store: AtlasStore, roots: Iterable[Path], *, chunk_size: int = 1200,
                max_bytes: int = 20 * 1024 * 1024, max_files: int = 2000) -> dict[str, Any]:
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
    errors = []
    for path in files:
        try:
            ingested.append(ingest_file(store, path, chunk_size=chunk_size, max_bytes=max_bytes))
        except AtlasError as exc:
            errors.append({"path": str(path), "error": str(exc)})
        except Exception as exc:  # keep the sweep going
            errors.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
    linked = link_shared_tokens(store) if ingested else 0
    layout(store)
    store.invalidate_cache()
    return {"files_seen": len(files), "ingested": len(ingested), "token_edges": linked,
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


def _rrf(rankings: list[list[str]], *, k: int = 60) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, node_id in enumerate(ranking):
            scores[node_id] = scores.get(node_id, 0.0) + 1.0 / (k + rank + 1)
    return scores


def _fts_query(text: str) -> str:
    terms = [t for t in _TOKEN_RE.findall(text.lower()) if len(t.strip("-'")) >= 2]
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
                "SELECT rowid, bm25(nodes_fts) AS score FROM nodes_fts WHERE nodes_fts MATCH ?"
                " ORDER BY score LIMIT 50", (fts,)).fetchall()
            id_by_rowid = {r["rowid"]: r["id"] for r in store.conn.execute("SELECT rowid,id FROM nodes")}
            hits = [id_by_rowid[r["rowid"]] for r in rows if r["rowid"] in id_by_rowid]
        except sqlite3.Error:
            hits = []
        channel_hits["fts"] = hits
        rankings.append(hits)

    entity_hits: list[str] = []
    for match in _WIKILINK_RE.finditer(query) or []:
        pass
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

    fused = _rrf(rankings) if rankings else {}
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

    fused = _rrf(rankings)
    results = []
    for node_id, score in sorted(fused.items(), key=lambda kv: -kv[1])[:limit]:
        node = store.node(node_id)
        if not node:
            continue
        results.append({
            "id": node_id, "kind": node["kind"], "title": node["title"],
            "score": round(score, 6), "cluster": node["cluster"],
            "channels": [name for name, hits in channel_hits.items() if node_id in hits],
            "snippet": " ".join((node["body"] or "")[:300].split()),
            "source_path": node["source_path"],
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
