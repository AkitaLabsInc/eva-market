"""Vault-local Markdown references. Source notes always remain authoritative."""

# Memory Atlas · Project direction by Shaun Ollivierre, CEO of Akita Labs Inc.
# Preserve the original note and line when resolving aliases and backlinks.
from __future__ import annotations

import json
import os
import posixpath
import re
import sqlite3
import unicodedata
from collections import defaultdict
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

MARKDOWN = {".md", ".markdown"}
IGNORED = {".obsidian", ".trash", ".git"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS note_documents (
  id TEXT PRIMARY KEY, root TEXT NOT NULL, path TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS note_names (
  id TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, key TEXT NOT NULL,
  PRIMARY KEY(id,kind,key)
);
CREATE INDEX IF NOT EXISTS note_name_lookup ON note_names(key);
CREATE TABLE IF NOT EXISTS note_refs (
  src TEXT NOT NULL, line INTEGER NOT NULL, target TEXT NOT NULL, heading TEXT NOT NULL,
  display TEXT NOT NULL, format TEXT NOT NULL, dst TEXT, reason TEXT NOT NULL DEFAULT 'missing'
);
CREATE INDEX IF NOT EXISTS note_refs_src ON note_refs(src);
CREATE INDEX IF NOT EXISTS note_refs_dst ON note_refs(dst);
"""

_PROPERTY = re.compile(r"^(alias(?:es)?|tags?)\s*:\s*(.*)$", re.IGNORECASE)
_LIST = re.compile(r"^\s*-\s+(.+)$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INLINE = re.compile(r"(`+)(.*?)\1")
_LINK = re.compile(
    r"(?<!\\)\[\[([^\[\]\n]+)\]\]|(?<!\\)\[([^\[\]\n]*)\]\(\s*(<[^>\n]+>|[^)\s]+)(?:\s+[\x22'][^)\n]*[\x22'])?\s*\)"
)
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def _values(value: str) -> list[str]:
    """Read flat, comma-separated strings, including quoted commas and JSON exports."""
    result = []
    while value:
        if value.startswith('"'):
            try:
                name, end = json.JSONDecoder().raw_decode(value)
            except ValueError:
                return []
            value = value[end:].lstrip()
        elif value.startswith("'"):
            match = re.match(r"'((?:[^']|'')*)'", value)
            if not match:
                return []
            name = match[1].replace("''", "'")
            value = value[match.end():].lstrip()
        else:
            name, _, rest = value.partition(",")
            value = "," + rest if rest else ""
        result.append(name.strip())
        if value and not value.startswith(","):
            return []
        value = value[1:].lstrip()
    return result


def properties(text: str) -> tuple[list[str], list[str]]:
    """Accept the common inline and block lists without executing arbitrary YAML tags."""
    tags: list[str] = []
    aliases: list[str] = []
    if not text.lstrip("\ufeff").startswith("---"):
        return tags, aliases
    lines = text[:65536].lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return tags, aliases
    active = None
    for line in lines[1:]:
        if line.strip() in ("---", "..."):
            return list(dict.fromkeys(tags)), list(dict.fromkeys(aliases))
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        field = _PROPERTY.match(line)
        item = _LIST.match(line)
        if field:
            active = tags if field[1].lower().startswith("tag") else aliases
            value = field[2].strip()
            if not value:
                continue
            if value.startswith("[") and value.endswith("]"):
                value = value[1:-1].strip()
            elif active is aliases and not value.startswith(("'", '"')):
                if not value.startswith(("[", "{", "|", ">")):
                    active.append(value)
                active = None
                continue
            values = _values(value)
        elif item and active is not None:
            value = item[1].strip()
            values = _values(value) if value.startswith(("'", '"')) else [value]
        else:
            active = None
            continue
        for raw in values:
            name = raw.strip()
            if name:
                active.append(name)
    return [], []


def references(text: str):
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            continue
        if line.startswith(("    ", "\t")):
            continue
        for match in _LINK.finditer(_INLINE.sub("", line)):
            if match[1] is not None:
                path, _, display = match[1].partition("|")
                fmt = "wiki"
            else:
                path, display = match[3].strip("<>"), match[2]
                fmt = "markdown"
            path, _, heading = path.partition("#")
            path = unquote(path).strip()
            if not path or path.startswith(("/", "\\")) or _SCHEME.match(path):
                continue
            if fmt == "markdown" and PurePosixPath(path).suffix.lower() not in MARKDOWN | {""}:
                continue
            yield number, path, unquote(heading).strip(), display.strip(), fmt


def key(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip()).casefold()


def without_suffix(path: str) -> str:
    suffix = PurePosixPath(path).suffix
    return path[:-len(suffix)] if suffix.lower() in MARKDOWN else path


def library_files(root: Path, suffixes: set[str]):
    if root.is_file():
        yield root, root.parent
        return
    vaults = {root: root}
    for parent, folders, files in os.walk(root):
        directory = Path(parent)
        scope = directory if ".obsidian" in folders else vaults.pop(directory, root)
        folders[:] = sorted(d for d in folders if d not in IGNORED)
        for folder in folders:
            vaults[directory / folder] = scope
        for name in sorted(files):
            path = directory / name
            if path.suffix.lower() in suffixes and path.is_file():
                yield path, scope


def forget(conn: sqlite3.Connection, targets: list[tuple[str]]) -> None:
    conn.executemany("DELETE FROM note_documents WHERE id=?", targets)
    conn.executemany("DELETE FROM note_names WHERE id=?", targets)
    conn.executemany("DELETE FROM note_refs WHERE src=?", targets)
    conn.executemany("UPDATE note_refs SET dst=NULL,reason='missing' WHERE dst=?", targets)


def record(conn: sqlite3.Connection, node_id: str, source: Path, root: Path, text: str,
           aliases: list[str]) -> None:
    """Keep small declarations so an unchanged referring note can gain or lose a target."""
    rel = source.relative_to(root).as_posix()
    conn.execute("INSERT INTO note_documents VALUES (?,?,?)", (node_id, str(root), rel))
    names = [("title", source.stem), ("path", rel), ("path", without_suffix(rel))]
    names.extend(("alias", alias) for alias in aliases)
    conn.executemany("INSERT OR IGNORE INTO note_names VALUES (?,?,?,?)",
                     [(node_id, kind, name, key(name)) for kind, name in names if name])
    conn.executemany("INSERT INTO note_refs(src,line,target,heading,display,format) VALUES (?,?,?,?,?,?)",
                     ((node_id, *ref) for ref in references(text)))


def _destinations(ref, paths, titles, aliases) -> set[str]:
    root, source = ref["root"], ref["path"]
    target = without_suffix(ref["target"])
    relative = posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
    absolute = posixpath.normpath(target)
    if ref["format"] == "markdown" or target.startswith(("./", "../")):
        found = paths.get((root, key(relative)))
        if found or target.startswith(("./", "../")):
            return found or set()
        if ref["format"] == "markdown" and target != ref["target"]:
            return paths.get((root, key(absolute)), set())
    if "/" in target:
        return paths.get((root, key(absolute)), set())
    # Without an explicit folder, ambiguity is useful information for the user.
    return titles.get((root, key(target))) or aliases.get((root, key(target)), set())


def reconnect(conn: sqlite3.Connection) -> None:
    """Resolve references once per changed library, including new, moved and removed targets."""
    paths, titles, aliases = defaultdict(set), defaultdict(set), defaultdict(set)
    catalogs = {"path": paths, "title": titles, "alias": aliases}
    for nid, root, kind, name in conn.execute(
            "SELECT d.id,d.root,n.kind,n.key FROM note_documents d JOIN note_names n ON d.id=n.id"):
        catalogs[kind][root, name].add(nid)
    conn.execute("DELETE FROM edges WHERE kind='links_to'")
    updates, pairs = [], set()
    for ref in conn.execute("SELECT r.rowid,r.*,d.root,d.path FROM note_refs r JOIN note_documents d ON r.src=d.id"):
        ids = _destinations(ref, paths, titles, aliases)
        target = next(iter(ids)) if len(ids) == 1 else None
        reason = "" if target else ("ambiguous" if ids else "missing")
        if target and ref["src"] != target:
            pairs.add((ref["src"], target))
        if target != ref["dst"] or ref["reason"] != reason:
            updates.append((target, reason, ref["rowid"]))
    conn.executemany("UPDATE note_refs SET dst=?,reason=? WHERE rowid=?", updates)
    conn.executemany("INSERT INTO edges VALUES (?,?,'links_to',1.0)", sorted(pairs))


def candidates(conn: sqlite3.Connection, ref: str) -> list[str]:
    full = conn.execute("SELECT id FROM note_documents WHERE id IN "
                        "(SELECT id FROM nodes WHERE source_path=? AND kind='file')", (ref,)).fetchall()
    if full:
        return [r[0] for r in full]
    rows = conn.execute("SELECT DISTINCT id,kind FROM note_names WHERE key=? ORDER BY id", (key(ref),)).fetchall()
    for kind in ("title", "path", "alias"):
        matches = [r[0] for r in rows if r[1] == kind]
        if matches:
            return matches
    return []


def details(conn: sqlite3.Connection, node_id: str) -> dict:
    aliases = [r[0] for r in conn.execute("SELECT name FROM note_names WHERE id=? AND kind='alias' ORDER BY rowid",
                                        (node_id,))]
    grouped = {"backlinks": {}, "outgoing": {}}
    unresolved = []
    for ref in conn.execute(
            "SELECT r.*,n.title,n.source_path FROM note_refs r LEFT JOIN nodes n "
            "ON n.id=CASE WHEN r.src=? THEN r.dst ELSE r.src END "
            "WHERE r.src=? OR r.dst=? ORDER BY n.source_path,r.line,r.rowid",
            (node_id, node_id, node_id)):
        info = {k: ref[k] for k in ("target", "heading", "display", "line", "format")}
        if not ref["dst"]:
            unresolved.append({**info, "reason": ref["reason"]})
            continue
        outgoing = ref["src"] == node_id
        nid = ref["dst"] if outgoing else ref["src"]
        direction = grouped["outgoing" if outgoing else "backlinks"]
        link = direction.setdefault(nid, {"id": nid, "title": ref["title"],
                                         "source_path": ref["source_path"], "references": []})
        link["references"].append(info)
    return {"aliases": aliases, "unresolved": unresolved,
            "outgoing": list(grouped["outgoing"].values()), "backlinks": list(grouped["backlinks"].values())}
