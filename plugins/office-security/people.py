"""People: presence, badge roster management, visitor lifecycle and muster roll-call."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from . import db
from .util import OfficeError, iso, parse_expiry

BADGE_QUERY = (
    "SELECT b.*, o.status AS override_status, o.note AS override_note, o.updated_at AS override_at "
    "FROM badges b LEFT JOIN badge_overrides o ON o.badge_id = b.id "
)
CATEGORY_ORDER = ("employee", "contractor", "visitor", "other")


# ── presence ─────────────────────────────────────────────────────────────────


def category_for_role(role: str | None) -> str:
    value = (role or "").strip().lower()
    if value in ("employee", "staff", "team", "manager"):
        return "employee"
    if value in ("contractor", "vendor", "consultant", "supplier"):
        return "contractor"
    if value in ("visitor", "guest"):
        return "visitor"
    return "other"


def _presence_dict(row: Any) -> dict[str, Any]:
    return {
        "key": row["person_key"],
        "name": row["name"],
        "category": row["category"],
        "role": row["role"],
        "door_id": row["door_id"],
        "since": row["since"],
        "source": row["source"],
        "visitor_id": row["visitor_id"],
    }


def presence_rows(conn: Any) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM presence").fetchall()
    return [_presence_dict(row) for row in rows]


def record_swipe_presence(conn: Any, *, badge: dict[str, Any], direction: str, door_id: str, at: str) -> None:
    """Mirror an allowed badge swipe into the presence table (in adds, out removes)."""
    key = f"badge:{badge['id']}"
    if direction == "out":
        conn.execute("DELETE FROM presence WHERE person_key = ?", (key,))
        return
    role = badge.get("role") or "employee"
    category = category_for_role(role)
    visitor_id = badge["id"] if category == "visitor" else None
    source = "visitor_checkin" if visitor_id else "badge"
    conn.execute(
        "INSERT INTO presence (person_key, name, category, role, door_id, since, source, visitor_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(person_key) DO UPDATE SET name = excluded.name, category = excluded.category, "
        "role = excluded.role, door_id = excluded.door_id, since = excluded.since, "
        "source = excluded.source, visitor_id = excluded.visitor_id",
        (key, badge.get("holder") or badge["id"], category, role, door_id, at, source, visitor_id),
    )


def presence_summary(conn: Any) -> dict[str, Any]:
    rows = presence_rows(conn)
    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name in CATEGORY_ORDER}
    for row in rows:
        grouped.setdefault(row["category"], []).append(row)
    return {
        "total": len(rows),
        "counts": {name: len(grouped.get(name) or []) for name in grouped},
        "employees": grouped.get("employee") or [],
        "contractors": grouped.get("contractor") or [],
        "visitors": grouped.get("visitor") or [],
        "others": grouped.get("other") or [],
    }


# ── badge roster ─────────────────────────────────────────────────────────────


def _badge_from_row(row: Any) -> dict[str, Any]:
    status = row["override_status"] or row["status"]
    return {
        "id": row["id"],
        "holder": row["holder"],
        "role": row["role"],
        "groups": db.loads(row["groups"], []) or [],
        "clearance": int(row["clearance"]),
        "expires": row["expires"],
        "status": status,
        "base_status": row["status"],
        "escort": row["escort"],
        "source": row["source"],
        "status_note": row["override_note"],
        "status_updated_at": row["override_at"],
    }


def _is_expired(badge: dict[str, Any], now: Any) -> bool:
    expires = badge.get("expires")
    if not expires:
        return False
    moment, _ = parse_expiry(str(expires), field="expires")
    return bool(moment is not None and now > moment)


def find_badge(conn: Any, badge_id: str) -> dict[str, Any] | None:
    row = conn.execute(BADGE_QUERY + "WHERE b.id = ?", (str(badge_id).strip(),)).fetchone()
    return _badge_from_row(row) if row is not None else None


def _badge_item(badge: dict[str, Any], now: Any) -> dict[str, Any]:
    return {
        "id": badge["id"], "holder": badge["holder"], "role": badge["role"], "groups": badge["groups"],
        "clearance": badge["clearance"], "status": badge["status"], "base_status": badge["base_status"],
        "expires": badge["expires"], "expired": _is_expired(badge, now), "escort": badge["escort"],
        "source": badge["source"], "status_note": badge["status_note"],
    }


def _default_groups(role: str) -> list[str]:
    role = (role or "").strip() or "employee"
    plural = role + ("es" if role.endswith(("s", "x", "ch", "sh")) else "s")
    return [role] if plural == role else [role, plural]


def list_badges(
    conn: Any, *, status: str | None = None, group: str | None = None,
    q: str | None = None, now: Any = None,
) -> dict[str, Any]:
    rows = conn.execute(BADGE_QUERY + "ORDER BY b.id").fetchall()
    badges = [_badge_from_row(row) for row in rows]
    items = [_badge_item(badge, now) for badge in badges]
    if status:
        wanted = status.strip().lower()
        if wanted == "expired":
            items = [item for item in items if item["expired"]]
        else:
            items = [item for item in items if item["status"] == wanted]
    if group:
        items = [item for item in items if group in item["groups"]]
    if q:
        needle = q.strip().lower()
        items = [
            item for item in items
            if needle in item["id"].lower() or needle in item["holder"].lower() or needle in item["role"].lower()
        ]
    return {"count": len(items), "badges": items}


def badge_get(conn: Any, config: dict[str, Any], badge_id: str, now: Any) -> dict[str, Any]:
    badge = find_badge(conn, badge_id)
    if badge is None:
        raise OfficeError(f"Unknown badge '{badge_id}'.", "unknown_badge")
    item = _badge_item(badge, now)
    item["doors"] = []
    for door in config.get("doors") or []:
        rule = door["access"]
        groups_ok = not rule["groups"] or bool(set(rule["groups"]) & set(badge["groups"]))
        clearance_ok = int(badge["clearance"]) >= int(rule.get("clearance", 0) or 0)
        item["doors"].append({
            "door": door["id"], "name": door["name"], "groups_ok": groups_ok,
            "clearance_ok": clearance_ok, "eligible": groups_ok and clearance_ok,
            "escort_required": bool(rule.get("escort_required")),
            "anti_passback": bool(rule.get("anti_passback")),
            "schedules": list(rule.get("schedules") or []),
        })
    return item


def badge_set_status(
    conn: Any, *, badge_id: str, status: str, note: str | None = None, now: Any, actor: str | None = None
) -> dict[str, Any]:
    from . import access as _access

    wanted = str(status or "").strip().lower()
    if wanted not in ("active", "suspended", "lost", "revoked"):
        raise OfficeError("status must be one of: active, suspended, lost, revoked.", "invalid_input")
    badge = _access.find_badge(conn, badge_id)
    if badge is None:
        raise OfficeError(f"Unknown badge '{badge_id}'.", "unknown_badge")
    previous = badge["status"]
    at = iso(now)
    conn.execute(
        "INSERT INTO badge_overrides (badge_id, status, note, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(badge_id) DO UPDATE SET status = excluded.status, note = excluded.note, updated_at = excluded.updated_at",
        (badge["id"], wanted, note, at),
    )
    changed = previous != wanted
    if changed:
        db.add_event(conn, at, "badge_status_changed", badge_id=badge["id"], actor=actor or "operator",
                     detail={"from": previous, "to": wanted, "note": note})
    updated = _access.find_badge(conn, badge["id"])
    return {"badge": _badge_item(updated, now), "previous": previous, "status": wanted,
            "changed": changed, "note": note}


def badge_add(
    conn: Any, config: dict[str, Any], *, holder: str, role: str = "employee", groups: list[str] | None = None,
    clearance: int | None = None, expires: str | None = None, escort: str | None = None,
    badge_id: str | None = None, now: Any, actor: str | None = None,
) -> dict[str, Any]:
    name = str(holder or "").strip()
    if not name:
        raise OfficeError("holder is required.", "invalid_input")
    at = iso(now)
    expires_text: str | None = None
    if expires not in (None, ""):
        moment, date_only = parse_expiry(str(expires), field="expires")
        expires_text = str(expires).strip() if date_only else iso(moment)
    new_id = str(badge_id).strip() if badge_id else ""
    if not new_id:
        while True:
            new_id = f"R-{db.next_seq(conn, 'badge_runtime'):04d}"
            if find_badge(conn, new_id) is None:
                break
    elif find_badge(conn, new_id) is not None:
        raise OfficeError(f"Badge '{new_id}' already exists.", "badge_exists")
    chosen_role = str(role or "").strip() or "employee"
    chosen_groups = [str(g).strip() for g in (groups or _default_groups(chosen_role)) if str(g).strip()]
    chosen_clearance = max(0, int(clearance or 0))
    conn.execute(
        "INSERT INTO badges (id, holder, role, groups, clearance, expires, status, escort, source, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'active', ?, 'runtime', ?)",
        (new_id, name, chosen_role, db.dumps(chosen_groups), chosen_clearance, expires_text,
         str(escort).strip() if escort else None, at),
    )
    db.add_event(conn, at, "badge_added", badge_id=new_id, actor=actor or "operator",
                 detail={"holder": name, "role": chosen_role, "groups": chosen_groups,
                         "clearance": chosen_clearance, "expires": expires_text})
    return _badge_item(find_badge(conn, new_id), now)


# ── visitors ─────────────────────────────────────────────────────────────────


def _visitor_dict(row: Any, now: Any) -> dict[str, Any]:
    expires = row["expires_at"]
    overdue = False
    if row["status"] in ("expected", "on_site") and expires:
        try:
            moment, _ = parse_expiry(expires)
        except OfficeError:
            moment = None
        overdue = bool(moment is not None and now > moment)
    return {
        "id": row["id"], "name": row["name"], "company": row["company"], "host": row["host"],
        "escort": row["escort"], "purpose": row["purpose"], "nda_signed": bool(row["nda_signed"]),
        "nda_at": row["nda_at"], "expected_at": row["expected_at"], "expires_at": expires,
        "status": row["status"], "badge": row["badge"], "checked_in_at": row["checked_in_at"],
        "checked_out_at": row["checked_out_at"], "created_at": row["created_at"],
        "note": row["note"], "overdue": overdue,
    }


def _visitor_row(conn: Any, visitor_id: str) -> Any:
    row = conn.execute("SELECT * FROM visitors WHERE id = ?", (str(visitor_id).strip(),)).fetchone()
    if row is None:
        raise OfficeError(f"Unknown visitor '{visitor_id}'.", "unknown_visitor")
    return row


def visitor_get(conn: Any, visitor_id: str, now: Any) -> dict[str, Any]:
    return _visitor_dict(_visitor_row(conn, visitor_id), now)


def visitor_add(
    conn: Any, config: dict[str, Any], *, name: str, host: str | None = None, escort: str | None = None,
    company: str | None = None, purpose: str | None = None, nda: bool = False,
    expires_at: str | None = None, note: str | None = None, now: Any,
) -> dict[str, Any]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise OfficeError("name is required to add a visitor.", "invalid_input")
    at = iso(now)
    if expires_at not in (None, ""):
        moment, date_only = parse_expiry(str(expires_at), field="expires_at")
        expires_text = str(expires_at).strip() if date_only else iso(moment)
    else:
        expires_text = iso(now + timedelta(hours=int(config.get("visitor_default_hours", 8) or 8)))
    visitor_id = f"VIS-{db.next_seq(conn, 'visitor'):04d}"
    conn.execute(
        "INSERT INTO visitors (id, name, company, host, escort, purpose, nda_signed, nda_at, expected_at, "
        "expires_at, status, created_at, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'expected', ?, ?)",
        (visitor_id, clean_name, (company or "").strip() or None, (host or "").strip() or None,
         (escort or "").strip() or None, (purpose or "").strip() or None, 1 if nda else 0,
         at if nda else None, at, expires_text, at, (note or "").strip() or None),
    )
    db.add_event(conn, at, "visitor_added", detail={"visitor_id": visitor_id, "name": clean_name,
                                                    "host": host, "nda": bool(nda), "expires_at": expires_text})
    return _visitor_dict(_visitor_row(conn, visitor_id), now)


def visitor_nda(conn: Any, *, visitor_id: str, by: str | None = None, now: Any) -> dict[str, Any]:
    row = _visitor_row(conn, visitor_id)
    at = iso(now)
    conn.execute("UPDATE visitors SET nda_signed = 1, nda_at = ? WHERE id = ?", (at, row["id"]))
    db.add_event(conn, at, "visitor_nda_signed", detail={"visitor_id": row["id"], "by": by})
    return _visitor_dict(_visitor_row(conn, row["id"]), now)


def visitor_checkin(conn: Any, config: dict[str, Any], *, visitor_id: str, now: Any) -> dict[str, Any]:
    row = _visitor_row(conn, visitor_id)
    visitor = _visitor_dict(row, now)
    if row["status"] == "on_site":
        raise OfficeError(f"Visitor {row['id']} is already checked in.", "already_checked_in")
    if row["status"] == "checked_out":
        raise OfficeError(f"Visitor {row['id']} has already checked out.", "visitor_checked_out")
    expires = parse_expiry(row["expires_at"])[0] if row["expires_at"] else None
    if row["status"] == "expired" or (expires is not None and now > expires):
        conn.execute("UPDATE visitors SET status = 'expired' WHERE id = ?", (row["id"],))
        raise OfficeError(
            f"Visitor {row['id']} has expired (expired at {row['expires_at']}).", "visitor_expired", commit=True
        )
    if not row["nda_signed"]:
        raise OfficeError(
            f"Visitor {row['id']} has not signed an NDA (record it first with action 'nda').", "nda_missing"
        )
    at = iso(now)
    badge_id = row["id"]
    if find_badge(conn, badge_id) is not None:
        raise OfficeError(f"A badge with id '{badge_id}' already exists.", "badge_exists")
    conn.execute(
        "INSERT INTO badges (id, holder, role, groups, clearance, expires, status, escort, source, created_at) "
        "VALUES (?, ?, 'visitor', ?, ?, ?, 'active', ?, 'visitor', ?)",
        (badge_id, row["name"], db.dumps(["visitors"]), int(config.get("visitor_clearance", 0) or 0),
         row["expires_at"], row["escort"], at),
    )
    conn.execute(
        "UPDATE visitors SET status = 'on_site', badge = ?, checked_in_at = ? WHERE id = ?",
        (badge_id, at, row["id"]),
    )
    conn.execute(
        "INSERT INTO presence (person_key, name, category, role, door_id, since, source, visitor_id) "
        "VALUES (?, ?, 'visitor', 'visitor', NULL, ?, 'visitor_checkin', ?) "
        "ON CONFLICT(person_key) DO UPDATE SET name = excluded.name, since = excluded.since, source = excluded.source",
        (f"badge:{badge_id}", row["name"], at, row["id"]),
    )
    db.add_event(conn, at, "visitor_checked_in", badge_id=badge_id,
                 detail={"visitor_id": row["id"], "name": row["name"], "escort": row["escort"], "host": row["host"]})
    warnings: list[str] = []
    if not row["escort"]:
        warnings.append("no_escort_assigned")
    badge = find_badge(conn, badge_id)
    return {
        "visitor": _visitor_dict(_visitor_row(conn, row["id"]), now),
        "badge": _badge_item(badge, now) if badge else None,
        "warnings": warnings,
    }


def visitor_checkout(conn: Any, *, visitor_id: str, now: Any) -> dict[str, Any]:
    row = _visitor_row(conn, visitor_id)
    if row["status"] != "on_site":
        raise OfficeError(f"Visitor {row['id']} is not checked in (status: {row['status']}).", "not_checked_in")
    at = iso(now)
    conn.execute("UPDATE visitors SET status = 'checked_out', checked_out_at = ? WHERE id = ?", (at, row["id"]))
    if row["badge"] and find_badge(conn, row["badge"]) is not None:
        conn.execute(
            "INSERT INTO badge_overrides (badge_id, status, note, updated_at) VALUES (?, 'revoked', ?, ?) "
            "ON CONFLICT(badge_id) DO UPDATE SET status = excluded.status, note = excluded.note, updated_at = excluded.updated_at",
            (row["badge"], f"visitor {row['id']} checked out", at),
        )
    conn.execute("DELETE FROM presence WHERE person_key = ?", (f"badge:{row['badge'] or row['id']}",))
    db.add_event(conn, at, "visitor_checked_out", badge_id=row["badge"],
                 detail={"visitor_id": row["id"], "name": row["name"]})
    return {"visitor": _visitor_dict(_visitor_row(conn, row["id"]), now), "badge_status": "revoked"}


def visitor_list(conn: Any, *, status: str | None = None, now: Any) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM visitors ORDER BY id").fetchall()
    visitors = [_visitor_dict(row, now) for row in rows]
    overdue_total = sum(1 for item in visitors if item["overdue"])
    if status:
        wanted = str(status).strip().lower()
        if wanted == "overdue":
            visitors = [item for item in visitors if item["overdue"]]
        else:
            visitors = [item for item in visitors if item["status"] == wanted]
    return {"count": len(visitors), "visitors": visitors, "overdue": overdue_total}


def visitor_overdue(conn: Any, *, now: Any) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM visitors ORDER BY id").fetchall()
    overdue = [item for item in (_visitor_dict(row, now) for row in rows) if item["overdue"]]
    return {"count": len(overdue), "visitors": overdue}


# ── muster / roll-call ───────────────────────────────────────────────────────


def _muster_row(conn: Any, muster_id: str | None) -> Any:
    if muster_id:
        row = conn.execute("SELECT * FROM musters WHERE id = ?", (str(muster_id).strip(),)).fetchone()
        if row is None:
            raise OfficeError(f"Unknown muster '{muster_id}'.", "unknown_muster")
        return row
    row = conn.execute("SELECT * FROM musters WHERE status = 'active' ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
    if row is None:
        latest = conn.execute("SELECT * FROM musters ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
        if latest is not None:
            raise OfficeError(
                f"No muster is active (muster {latest['id']} was closed at {latest['closed_at']}). "
                "Start a new one with action 'start'.",
                "muster_closed",
            )
        raise OfficeError("No muster is active. Start one with action 'start'.", "no_active_muster")
    return row


def _resolve_muster_point(config: dict[str, Any], point: str | None) -> str | None:
    text = str(point or "").strip()
    if not text:
        return None
    points = config.get("muster_points") or []
    for item in points:
        if text.lower() in (item["id"].lower(), item["name"].lower()):
            return item["name"]
    if points:
        names = ", ".join(f"{item['id']} ({item['name']})" for item in points)
        raise OfficeError(f"Unknown muster point '{point}'. Configured: {names}.", "unknown_muster_point")
    return text


def _muster_summary(conn: Any, row: Any) -> dict[str, Any]:
    expected = db.loads(row["expected"], []) or []
    extras = db.loads(row["extras"], []) or []
    marks = conn.execute("SELECT * FROM muster_marks WHERE muster_id = ? ORDER BY at, person_key", (row["id"],)).fetchall()
    marked = {mark["person_key"]: mark for mark in marks}
    categories: dict[str, dict[str, Any]] = {}
    missing: list[dict[str, Any]] = []
    accounted: list[dict[str, Any]] = []
    for entry in expected:
        category = entry.get("category") or "other"
        bucket = categories.setdefault(category, {"expected": 0, "accounted": 0, "missing": []})
        bucket["expected"] += 1
        mark = marked.get(entry["key"])
        if mark is not None:
            bucket["accounted"] += 1
            accounted.append({
                "key": entry["key"], "name": entry["name"], "category": category,
                "at": mark["at"], "point": mark["point"], "by": mark["by"],
            })
        else:
            bucket["missing"].append(entry["name"])
            missing.append({"key": entry["key"], "name": entry["name"], "category": category})
    ordered = {name: categories[name] for name in CATEGORY_ORDER if name in categories}
    for name in sorted(categories):
        ordered.setdefault(name, categories[name])
    return {
        "id": row["id"],
        "status": row["status"],
        "started_at": row["started_at"],
        "closed_at": row["closed_at"],
        "point": row["point"],
        "started_by": row["started_by"],
        "expected_total": len(expected),
        "accounted_expected": len(accounted),
        "accounted_total": len(accounted) + len(extras),
        "missing_total": len(missing),
        "complete": not missing,
        "by_category": ordered,
        "missing": missing,
        "accounted": accounted,
        "extras": extras,
        "expected": expected,
    }


def muster_start(conn: Any, config: dict[str, Any], *, point: str | None = None, by: str | None = None, now: Any) -> dict[str, Any]:
    active = conn.execute("SELECT id FROM musters WHERE status = 'active' LIMIT 1").fetchone()
    if active is not None:
        raise OfficeError(
            f"Muster {active['id']} is already active; close it before starting another.", "muster_active"
        )
    at = iso(now)
    resolved_point = _resolve_muster_point(config, point)
    expected = [
        {"key": row["key"], "name": row["name"], "category": row["category"], "door_id": row["door_id"], "since": row["since"]}
        for row in presence_rows(conn)
    ]
    muster_id = f"MUS-{db.next_seq(conn, 'muster'):04d}"
    conn.execute(
        "INSERT INTO musters (id, started_at, point, started_by, status, expected, extras) VALUES (?, ?, ?, ?, 'active', ?, '[]')",
        (muster_id, at, resolved_point, by, db.dumps(expected)),
    )
    db.add_event(conn, at, "muster_started", actor=by or "operator",
                 detail={"muster_id": muster_id, "point": resolved_point, "expected": len(expected)})
    summary = _muster_summary(conn, _muster_row(conn, muster_id))
    summary["started"] = True
    return summary


def muster_mark(
    conn: Any, *, person: str, muster_id: str | None = None, point: str | None = None,
    by: str | None = None, now: Any,
) -> dict[str, Any]:
    raw = str(person or "").strip()
    if not raw:
        raise OfficeError("person is required (badge id, visitor id or name).", "invalid_input")
    row = _muster_row(conn, muster_id)
    if row["status"] != "active":
        raise OfficeError(f"Muster {row['id']} is closed.", "muster_closed")
    at = iso(now)
    expected = db.loads(row["expected"], []) or []
    candidates = {raw, f"badge:{raw}", f"visitor:{raw}"}
    match = next((entry for entry in expected if entry["key"] in candidates), None)
    if match is None:
        by_name = [entry for entry in expected if entry["name"].lower() == raw.lower()]
        if len(by_name) == 1:
            match = by_name[0]
        elif len(by_name) > 1:
            raise OfficeError(
                f"'{raw}' matches {len(by_name)} people on the roll; use a badge or visitor id.", "ambiguous_person"
            )
    if match is not None:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO muster_marks (muster_id, person_key, name, category, at, point, by) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (row["id"], match["key"], match["name"], match["category"], at, point, by),
        )
        already = cursor.rowcount == 0
        if not already:
            db.add_event(conn, at, "muster_mark", actor=by or "operator",
                         detail={"muster_id": row["id"], "person_key": match["key"], "name": match["name"], "extra": False})
        summary = _muster_summary(conn, row)
        return {"muster_id": row["id"], "marked": True, "extra": False, "already_marked": already,
                "person": {"key": match["key"], "name": match["name"], "category": match["category"]},
                "accounted_total": summary["accounted_total"], "missing_total": summary["missing_total"], "complete": summary["complete"]}
    extras = db.loads(row["extras"], []) or []
    found = next((item for item in extras if item["name"].lower() == raw.lower()), None)
    if found is not None:
        return {"muster_id": row["id"], "marked": True, "extra": True, "already_marked": True,
                "person": {"key": found["key"], "name": found["name"], "category": "extra"}}
    extra = {"key": f"extra:{raw}", "name": raw, "at": at, "by": by, "point": point}
    extras.append(extra)
    conn.execute("UPDATE musters SET extras = ? WHERE id = ?", (db.dumps(extras), row["id"]))
    db.add_event(conn, at, "muster_mark", actor=by or "operator",
                 detail={"muster_id": row["id"], "name": raw, "extra": True})
    summary = _muster_summary(conn, row)
    return {"muster_id": row["id"], "marked": True, "extra": True, "already_marked": False,
            "person": {"key": extra["key"], "name": raw, "category": "extra"},
            "accounted_total": summary["accounted_total"], "missing_total": summary["missing_total"], "complete": summary["complete"]}


def muster_status(conn: Any, *, muster_id: str | None = None, now: Any = None) -> dict[str, Any]:
    if muster_id:
        row = _muster_row(conn, muster_id)
    else:
        row = conn.execute("SELECT * FROM musters WHERE status = 'active' ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
        if row is None:
            row = conn.execute("SELECT * FROM musters ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
        if row is None:
            raise OfficeError("No muster has been started yet.", "no_muster")
    return _muster_summary(conn, row)


def muster_close(
    conn: Any, *, muster_id: str | None = None, by: str | None = None, now: Any,
    point: str | None = None,
) -> dict[str, Any]:
    row = _muster_row(conn, muster_id)
    if row["status"] != "active":
        raise OfficeError(f"Muster {row['id']} is already closed.", "muster_closed")
    at = iso(now)
    conn.execute("UPDATE musters SET status = 'closed', closed_at = ? WHERE id = ?", (at, row["id"]))
    summary = _muster_summary(conn, _muster_row(conn, row["id"]))
    db.add_event(conn, at, "muster_closed", actor=by or "operator",
                 detail={"muster_id": row["id"], "missing": summary["missing_total"], "accounted": summary["accounted_total"]})
    return summary