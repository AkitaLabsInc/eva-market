"""Blackboard: deduplicated notes with tags, an optional key and an optional task link.

Notes are deduplicated per swarm by the SHA-256 of their normalised text (lower-cased,
whitespace collapsed). Search uses the FTS5 index when SQLite provides one and falls back
to LIKE otherwise; both paths apply the tag/task/key filters and return notes best first.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from . import db
from .util import SwarmError, dumps, iso, loads, normalize_text, parse_now, sha256_text

MAX_TEXT = 4000
MAX_TAGS = 12
MAX_TAG_LEN = 32
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}")
TAG_SPLIT_RE = re.compile(r"[\s,]+")


def clean_tags(tags: Any) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, str):
        tags = TAG_SPLIT_RE.split(tags)
    out: list[str] = []
    for tag in tags:
        text = re.sub(r"\s+", "-", str(tag or "").strip().lower()).strip("-")[:MAX_TAG_LEN]
        if text and text not in out:
            out.append(text)
    if len(out) > MAX_TAGS:
        raise SwarmError(f"at most {MAX_TAGS} tags per note", "validation_error")
    return out


def note_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "swarm_id": row["swarm_id"],
        "task_id": row["task_id"],
        "key": row["key"],
        "text": row["text"],
        "tags": loads(row["tags"], []) or [],
        "created_at": row["created_at"],
    }


def _require_swarm(conn: sqlite3.Connection, swarm_id: str) -> None:
    row = conn.execute("SELECT 1 FROM swarms WHERE id = ?", (swarm_id,)).fetchone()
    if row is None:
        raise SwarmError(f"swarm {swarm_id!r} not found; swarm_blueprints lists blueprints and "
                         f"swarm_create starts one", "not_found", swarm_id=swarm_id)


def add_note(data_dir: str, *, swarm_id: str, text: str, key: str | None = None,
             tags: Any = None, task_id: str | None = None, now: str | None = None) -> dict[str, Any]:
    """Add a note (or return the existing one when the normalised text repeats)."""
    now_iso = iso(parse_now(now))
    body = str(text or "").strip()
    if not body:
        raise SwarmError("text is required: one self-contained blackboard note", "validation_error")
    if len(body) > MAX_TEXT:
        raise SwarmError(f"note text is too long ({len(body)} chars, max {MAX_TEXT})", "validation_error")
    clean = clean_tags(tags)
    key_text = str(key or "").strip()[:80] or None
    tid = str(task_id or "").strip() or None
    norm_hash = sha256_text(normalize_text(body))
    with db.session(data_dir) as conn:
        _require_swarm(conn, swarm_id)
        if tid is not None:
            exists = conn.execute("SELECT 1 FROM tasks WHERE swarm_id = ? AND id = ?",
                                  (swarm_id, tid)).fetchone()
            if exists is None:
                raise SwarmError(f"task {tid!r} not found in swarm {swarm_id}", "not_found",
                                 swarm_id=swarm_id, task_id=tid)
        existing = conn.execute("SELECT * FROM notes WHERE swarm_id = ? AND norm_hash = ?",
                                (swarm_id, norm_hash)).fetchone()
        if existing is not None:
            note = note_row(existing)
            note.update({"duplicate": True, "created": False, "swarm_id": swarm_id})
            return note
        note_id = f"note-{db.next_seq(conn, 'note'):04d}"
        conn.execute(
            "INSERT INTO notes (id, swarm_id, task_id, key, text, norm_hash, tags, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (note_id, swarm_id, tid, key_text, body, norm_hash, dumps(clean), now_iso),
        )
        if db.fts_enabled(conn):
            try:
                conn.execute(
                    "INSERT INTO notes_fts (note_id, swarm_id, text, tags) VALUES (?, ?, ?, ?)",
                    (note_id, swarm_id, body, " ".join(clean)),
                )
            except sqlite3.Error:
                db.set_fts(conn, False)
        db.record_event(conn, swarm_id, now_iso, "note_added", actor="orchestrator", task_id=tid,
                        detail={"note_id": note_id, "key": key_text, "tags": clean})
        return {"id": note_id, "swarm_id": swarm_id, "task_id": tid, "key": key_text, "text": body,
                "tags": clean, "created_at": now_iso, "duplicate": False, "created": True}


def _filter_rows(conn: sqlite3.Connection, swarm_id: str, limit: int, tags: list[str],
                 task_id: str | None, key: str | None) -> list[sqlite3.Row]:
    clauses = ["swarm_id = ?"]
    params: list[Any] = [swarm_id]
    if task_id:
        clauses.append("task_id = ?")
        params.append(task_id)
    if key:
        clauses.append("key = ?")
        params.append(key)
    rows = conn.execute(
        f"SELECT * FROM notes WHERE {' AND '.join(clauses)} ORDER BY id DESC", params
    ).fetchall()
    wanted = set(tags)
    out: list[sqlite3.Row] = []
    for row in rows:
        if wanted and not wanted <= set(loads(row["tags"], []) or []):
            continue
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _fts_search(conn: sqlite3.Connection, swarm_id: str, tokens: list[str], limit: int,
                tags: list[str], task_id: str | None, key: str | None) -> list[tuple[dict[str, Any], float]]:
    expr = " AND ".join('"' + token.replace('"', '""') + '"*' for token in tokens)
    sql = ("SELECT n.*, bm25(notes_fts) AS rank FROM notes_fts "
           "JOIN notes n ON n.id = notes_fts.note_id "
           "WHERE notes_fts MATCH ? AND notes_fts.swarm_id = ?")
    params: list[Any] = [expr, swarm_id]
    if task_id:
        sql += " AND n.task_id = ?"
        params.append(task_id)
    if key:
        sql += " AND n.key = ?"
        params.append(key)
    sql += " ORDER BY rank ASC, n.id DESC LIMIT ?"
    params.append(limit * 5 + 25)
    rows = conn.execute(sql, params).fetchall()
    wanted = set(tags)
    out: list[tuple[dict[str, Any], float]] = []
    for row in rows:
        note = note_row(row)
        if wanted and not wanted <= set(note["tags"]):
            continue
        out.append((note, round(-float(row["rank"]), 4)))
        if len(out) >= limit:
            break
    return out


def _like_search(conn: sqlite3.Connection, swarm_id: str, tokens: list[str], limit: int,
                 tags: list[str], task_id: str | None, key: str | None) -> list[tuple[dict[str, Any], float]]:
    rows = _filter_rows(conn, swarm_id, 2000, tags, task_id, key)
    scored: list[tuple[dict[str, Any], float]] = []
    for row in rows:
        note = note_row(row)
        haystack = normalize_text(note["text"])
        key_text = (note["key"] or "").lower()
        tag_text = " ".join(note["tags"])
        if not all(tok in haystack or tok in key_text or tok in tag_text for tok in tokens):
            continue
        score = 0.0
        for token in tokens:
            score += haystack.count(token)
            if token in key_text:
                score += 2.0
            if token in tag_text:
                score += 1.0
        scored.append((note, score))
    scored.sort(key=lambda pair: pair[1], reverse=True)  # stable: newest first on ties
    return scored[:limit]


def search_notes(data_dir: str, *, swarm_id: str, query: str | None = None,
                 tags: Any = None, task_id: str | None = None, key: str | None = None,
                 limit: int = 20, now: str | None = None) -> dict[str, Any]:
    """Search the blackboard: query tokens (FTS5 or LIKE), tag/task/key filters, ranked."""
    del now  # accepted for symmetry with the other read paths; search does not depend on time
    limit = int(limit or 20)
    if limit < 1 or limit > 100:
        raise SwarmError("limit must be between 1 and 100", "validation_error")
    tags_filter = clean_tags(tags)
    tid = str(task_id or "").strip() or None
    key_filter = str(key or "").strip() or None
    text = str(query or "").strip()
    tokens = [tok.lower() for tok in _TOKEN_RE.findall(text)][:8]
    with db.session(data_dir) as conn:
        _require_swarm(conn, swarm_id)
        mode = "filter"
        ranked: list[tuple[dict[str, Any], float | None]] = []
        if tokens:
            use_fts = db.fts_enabled(conn)
            if use_fts:
                try:
                    ranked = _fts_search(conn, swarm_id, tokens, limit, tags_filter, tid, key_filter)
                    mode = "fts5"
                except sqlite3.OperationalError:
                    db.set_fts(conn, False)
                    use_fts = False
            if not use_fts:
                ranked = _like_search(conn, swarm_id, tokens, limit, tags_filter, tid, key_filter)
                mode = "like"
        else:
            ranked = [(note_row(row), None) for row in
                      _filter_rows(conn, swarm_id, limit, tags_filter, tid, key_filter)]
        notes: list[dict[str, Any]] = []
        for note, score in ranked[:limit]:
            notes.append({**note, "score": score} if score is not None else note)
        total = conn.execute("SELECT COUNT(*) AS n FROM notes WHERE swarm_id = ?",
                             (swarm_id,)).fetchone()
        return {"swarm_id": swarm_id, "query": text or None, "mode": mode, "count": len(notes),
                "total_notes": int(total["n"]) if total else 0, "notes": notes}


def notes_for_task(conn: sqlite3.Connection, swarm_id: str, task_id: str, limit: int = 10) -> list[dict[str, Any]]:
    """Notes linked to a task (``task_id`` set) or tagged with the task id, oldest first."""
    rows = conn.execute(
        "SELECT * FROM notes WHERE swarm_id = ? AND (task_id = ? OR tags LIKE ?) ORDER BY id ASC",
        (swarm_id, task_id, f'%"{task_id}"%'),
    ).fetchall()
    out = [note_row(row) for row in rows
           if row["task_id"] == task_id or task_id in (loads(row["tags"], []) or [])]
    return out[-limit:]
