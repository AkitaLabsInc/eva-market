"""Incidents, evidence chain of custody and Markdown reports."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any

from . import db
from .util import OfficeError, hash_file, iso, parse_now, plural

INCIDENT_SEVERITIES = ("low", "medium", "high", "critical")
ACTIVE_INCIDENT_STATUSES = ("open", "investigating", "contained")
EVIDENCE_KINDS = ("photo", "document", "log", "physical", "video", "other")


# ── incidents ────────────────────────────────────────────────────────────────


def _row(conn: Any, incident_id: str) -> Any:
    row = conn.execute("SELECT * FROM incidents WHERE id = ?", (str(incident_id).strip(),)).fetchone()
    if row is None:
        raise OfficeError(f"Unknown incident '{incident_id}'.", "unknown_incident")
    return row


def _add_timeline(conn: Any, incident_id: str, *, ts: str, actor: str | None, kind: str, text: str) -> None:
    conn.execute(
        "INSERT INTO incident_timeline (incident_id, ts, actor, kind, text) VALUES (?, ?, ?, ?, ?)",
        (incident_id, ts, actor, kind, text),
    )


def _timeline(conn: Any, incident_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT ts, actor, kind, text FROM incident_timeline WHERE incident_id = ? ORDER BY id ASC", (incident_id,)
    ).fetchall()
    return [{"ts": row["ts"], "actor": row["actor"], "kind": row["kind"], "text": row["text"]} for row in rows]


def _evidence_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"], "incident_id": row["incident_id"], "description": row["description"],
        "kind": row["kind"], "path": row["path"], "sha256": row["sha256"],
        "size_bytes": row["size_bytes"], "collected_by": row["collected_by"],
        "collected_at": row["collected_at"], "location": row["location"],
        "custody": db.loads(row["custody"], []) or [],
    }


def _evidence_rows(conn: Any, incident_id: str) -> list[Any]:
    return conn.execute("SELECT * FROM evidence WHERE incident_id = ? ORDER BY id ASC", (incident_id,)).fetchall()


def _incident_dict(conn: Any, row: Any, *, full: bool = True) -> dict[str, Any]:
    item = {
        "id": row["id"], "kind": row["kind"], "title": row["title"], "severity": row["severity"],
        "status": row["status"], "location": row["location"], "description": row["description"],
        "reported_by": row["reported_by"], "opened_at": row["opened_at"],
        "updated_at": row["updated_at"], "closed_at": row["closed_at"],
        "resolution": row["resolution"], "closed_by": row["closed_by"],
    }
    if full:
        item["timeline"] = _timeline(conn, row["id"])
        item["evidence"] = [_evidence_dict(ev) for ev in _evidence_rows(conn, row["id"])]
    return item


def incident_open(
    conn: Any, *, kind: str, title: str | None = None, severity: str = "medium",
    location: str | None = None, description: str | None = None,
    reported_by: str | None = None, now: Any,
) -> dict[str, Any]:
    incident_kind = str(kind or "").strip().lower()
    if not incident_kind:
        raise OfficeError("kind is required (e.g. intrusion, theft, injury, fire, suspicious, door_forced, other).", "invalid_input")
    sev = str(severity or "medium").strip().lower()
    if sev not in INCIDENT_SEVERITIES:
        raise OfficeError(f"severity must be one of {', '.join(INCIDENT_SEVERITIES)}.", "invalid_input")
    at = iso(now)
    incident_id = f"INC-{db.next_seq(conn, 'incident'):04d}"
    headline = str(title or "").strip() or f"{incident_kind.replace('_', ' ').title()} incident"
    conn.execute(
        "INSERT INTO incidents (id, kind, title, severity, status, location, description, reported_by, opened_at, updated_at) "
        "VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)",
        (incident_id, incident_kind, headline, sev, (location or "").strip() or None,
         (description or "").strip() or None, (reported_by or "").strip() or None, at, at),
    )
    _add_timeline(conn, incident_id, ts=at, actor=reported_by, kind="opened",
                  text=str(description or "").strip() or headline)
    db.add_event(conn, at, "incident_opened", actor=reported_by or "operator",
                 detail={"incident_id": incident_id, "kind": incident_kind, "severity": sev, "title": headline})
    return _incident_dict(conn, _row(conn, incident_id))


def incident_get(conn: Any, incident_id: str) -> dict[str, Any]:
    return _incident_dict(conn, _row(conn, incident_id))


def incident_timeline(conn: Any, incident_id: str) -> dict[str, Any]:
    row = _row(conn, incident_id)
    entries = _timeline(conn, row["id"])
    return {"incident_id": row["id"], "count": len(entries), "timeline": entries}


def incident_update(
    conn: Any, *, incident_id: str, status: str | None = None, severity: str | None = None,
    note: str | None = None, actor: str | None = None, now: Any,
) -> dict[str, Any]:
    row = _row(conn, incident_id)
    if row["status"] == "closed":
        raise OfficeError(f"Incident {row['id']} is closed; reopen is not supported — open a new incident.", "incident_closed")
    at = iso(now)
    changes: dict[str, Any] = {}
    if status is not None:
        wanted = str(status).strip().lower()
        if wanted not in ACTIVE_INCIDENT_STATUSES:
            raise OfficeError(f"status must be one of {', '.join(ACTIVE_INCIDENT_STATUSES)} (use action 'close' to close).", "invalid_input")
        if wanted != row["status"]:
            conn.execute("UPDATE incidents SET status = ? WHERE id = ?", (wanted, row["id"]))
            _add_timeline(conn, row["id"], ts=at, actor=actor, kind="status", text=f"Status: {row['status']} -> {wanted}")
            changes["status"] = wanted
    if severity is not None:
        wanted_sev = str(severity).strip().lower()
        if wanted_sev not in INCIDENT_SEVERITIES:
            raise OfficeError(f"severity must be one of {', '.join(INCIDENT_SEVERITIES)}.", "invalid_input")
        if wanted_sev != row["severity"]:
            conn.execute("UPDATE incidents SET severity = ? WHERE id = ?", (wanted_sev, row["id"]))
            _add_timeline(conn, row["id"], ts=at, actor=actor, kind="severity", text=f"Severity: {row['severity']} -> {wanted_sev}")
            changes["severity"] = wanted_sev
    if note is not None and str(note).strip():
        _add_timeline(conn, row["id"], ts=at, actor=actor, kind="note", text=str(note).strip())
        changes["note"] = str(note).strip()
    if not changes:
        raise OfficeError("update needs at least one of status, severity or note.", "invalid_input")
    conn.execute("UPDATE incidents SET updated_at = ? WHERE id = ?", (at, row["id"]))
    db.add_event(conn, at, "incident_updated", actor=actor or "operator",
                 detail={"incident_id": row["id"], "status": changes.get("status"), "severity": changes.get("severity"),
                         "note": bool(changes.get("note"))})
    return _incident_dict(conn, _row(conn, row["id"]))


def incident_close(
    conn: Any, *, incident_id: str, resolution: str | None = None,
    closed_by: str | None = None, now: Any,
) -> dict[str, Any]:
    row = _row(conn, incident_id)
    if row["status"] == "closed":
        raise OfficeError(f"Incident {row['id']} is already closed.", "incident_closed")
    at = iso(now)
    text = str(resolution or "").strip() or "Incident closed."
    conn.execute(
        "UPDATE incidents SET status = 'closed', closed_at = ?, updated_at = ?, resolution = ?, closed_by = ? WHERE id = ?",
        (at, at, text, (closed_by or "").strip() or None, row["id"]),
    )
    _add_timeline(conn, row["id"], ts=at, actor=closed_by, kind="closed", text=text)
    db.add_event(conn, at, "incident_closed", actor=closed_by or "operator",
                 detail={"incident_id": row["id"], "resolution": text})
    return _incident_dict(conn, _row(conn, row["id"]))


def incident_list(conn: Any, *, status: str | None = None, limit: int = 50) -> dict[str, Any]:
    limit = max(1, min(int(limit or 50), 500))
    if status:
        rows = conn.execute(
            "SELECT * FROM incidents WHERE status = ? ORDER BY opened_at DESC, id DESC LIMIT ?", (str(status).strip().lower(), limit)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM incidents ORDER BY opened_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
    items = [_incident_dict(conn, row, full=False) for row in rows]
    return {"count": len(items), "incidents": items}


# ── evidence & chain of custody ──────────────────────────────────────────────


def _evidence_row(conn: Any, evidence_id: str) -> Any:
    row = conn.execute("SELECT * FROM evidence WHERE id = ?", (str(evidence_id).strip(),)).fetchone()
    if row is None:
        raise OfficeError(f"Unknown evidence '{evidence_id}'.", "unknown_evidence")
    return row


def evidence_add(
    services: Any, conn: Any, *, incident_id: str, description: str, kind: str = "other",
    path: str | None = None, collected_by: str | None = None, location: str | None = None,
    note: str | None = None, now: Any,
) -> dict[str, Any]:
    incident = _row(conn, incident_id)
    text = str(description or "").strip()
    if not text:
        raise OfficeError("description is required for an evidence item.", "invalid_input")
    evidence_kind = str(kind or "other").strip().lower()
    if evidence_kind not in EVIDENCE_KINDS:
        raise OfficeError(f"evidence kind must be one of {', '.join(EVIDENCE_KINDS)}.", "invalid_input")
    at = iso(now)
    digest: str | None = None
    size: int | None = None
    stored_path: str | None = None
    if path is not None and str(path).strip():
        target = str(path).strip()
        refusal = services.policy.check_read(target)
        if refusal:
            raise OfficeError(f"Evidence file read refused: {refusal}", "read_denied")
        file = Path(target)
        if not file.is_file():
            raise OfficeError(f"Evidence file not found: {target}", "evidence_missing")
        try:
            digest, size = hash_file(file)
        except OSError as exc:
            raise OfficeError(f"Could not read evidence file: {exc}", "evidence_unreadable") from exc
        stored_path = target
    evidence_id = f"EV-{db.next_seq(conn, 'evidence'):04d}"
    custody = [{"at": at, "by": str(collected_by or "").strip() or "unknown", "action": "collected",
                "note": str(note or "").strip() or None}]
    conn.execute(
        "INSERT INTO evidence (id, incident_id, description, kind, path, sha256, size_bytes, collected_by, "
        "collected_at, location, custody) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (evidence_id, incident["id"], text, evidence_kind, stored_path, digest, size,
         str(collected_by or "").strip() or None, at, str(location or "").strip() or None, db.dumps(custody)),
    )
    _add_timeline(conn, incident["id"], ts=at, actor=collected_by, kind="evidence",
                  text=f"Evidence {evidence_id} collected: {text}")
    db.add_event(conn, at, "evidence_added", actor=collected_by or "operator",
                 detail={"incident_id": incident["id"], "evidence_id": evidence_id, "kind": evidence_kind,
                         "description": text, "sha256": digest or "", "has_file": bool(stored_path)})
    return _evidence_dict(_evidence_row(conn, evidence_id))


def evidence_custody(
    conn: Any, *, evidence_id: str, custodian: str, by: str | None = None,
    note: str | None = None, now: Any,
) -> dict[str, Any]:
    row = _evidence_row(conn, evidence_id)
    target = str(custodian or "").strip()
    if not target:
        raise OfficeError("custodian is required for a custody transfer.", "invalid_input")
    at = iso(now)
    chain = db.loads(row["custody"], []) or []
    chain.append({"at": at, "by": str(by or "").strip() or str(row["collected_by"] or "unknown"),
                  "action": "transferred", "to": target, "note": str(note or "").strip() or None})
    conn.execute("UPDATE evidence SET custody = ? WHERE id = ?", (db.dumps(chain), row["id"]))
    _add_timeline(conn, row["incident_id"], ts=at, actor=by, kind="custody",
                  text=f"Evidence {row['id']} transferred to {target}")
    db.add_event(conn, at, "evidence_custody", actor=by or "operator",
                 detail={"incident_id": row["incident_id"], "evidence_id": row["id"], "to": target})
    return _evidence_dict(_evidence_row(conn, row["id"]))


# ── reports ──────────────────────────────────────────────────────────────────


def _md(value: Any) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _incident_report(conn: Any, incident_id: str, now: Any) -> dict[str, Any]:
    config = db.require_config(conn)
    incident = incident_get(conn, incident_id)
    site = config["site"]
    lines: list[str] = []
    lines.append(f"# Security incident report — {incident['id']}")
    lines.append("")
    lines.append(f"- **Site:** {_md(site.get('name'))}" + (f" — {_md(site.get('address'))}" if site.get("address") else ""))
    lines.append(f"- **Incident:** {_md(incident['title'])}")
    lines.append(f"- **Type:** {_md(incident['kind'])}")
    lines.append(f"- **Severity:** {incident['severity']}")
    lines.append(f"- **Status:** {incident['status']}")
    lines.append(f"- **Location:** {_md(incident['location']) or 'not recorded'}")
    lines.append(f"- **Reported by:** {_md(incident['reported_by']) or 'not recorded'}")
    lines.append(f"- **Opened:** {incident['opened_at']}")
    if incident.get("closed_at"):
        lines.append(f"- **Closed:** {incident['closed_at']} by {_md(incident['closed_by']) or 'not recorded'}")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(_md(incident.get("description")) or "No description was recorded when the incident was opened.")
    lines.append("")
    lines.append("## Timeline (UTC)")
    lines.append("")
    lines.append("| Time | Actor | Kind | Entry |")
    lines.append("| --- | --- | --- | --- |")
    for entry in incident.get("timeline") or []:
        lines.append(f"| {entry['ts']} | {_md(entry['actor']) or '—'} | {entry['kind']} | {_md(entry['text'])} |")
    lines.append("")
    if incident.get("resolution"):
        lines.append("## Resolution")
        lines.append("")
        lines.append(_md(incident["resolution"]))
        lines.append("")
    lines.append("## Evidence and chain of custody")
    lines.append("")
    evidence = incident.get("evidence") or []
    if not evidence:
        lines.append("No evidence items were logged for this incident.")
    for item in evidence:
        lines.append(f"### {item['id']} — {_md(item['description'])}")
        lines.append("")
        lines.append(f"- **Kind:** {item['kind']}")
        lines.append(f"- **Collected:** {item['collected_at']} by {_md(item['collected_by']) or 'unknown'}"
                     + (f" at {_md(item['location'])}" if item.get("location") else ""))
        if item.get("sha256"):
            lines.append(f"- **SHA-256:** `{item['sha256']}`")
        if item.get("size_bytes") is not None:
            lines.append(f"- **Size:** {item['size_bytes']} bytes")
        if item.get("path"):
            lines.append(f"- **File:** `{_md(item['path'])}`")
        lines.append("")
        lines.append("| Time | By | Action | To | Note |")
        lines.append("| --- | --- | --- | --- | --- |")
        for step in item.get("custody") or []:
            lines.append(
                f"| {step.get('at', '')} | {_md(step.get('by')) or '—'} | {_md(step.get('action')) or '—'} "
                f"| {_md(step.get('to')) or '—'} | {_md(step.get('note')) or '—'} |"
            )
        lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"Generated {iso(now)} by Eva's office-security plugin from the append-only event log. "
                 "SHA-256 digests are of the files at collection time; re-hash the originals and compare "
                 "before relying on them as evidence. This report is a record of logged activity, not legal advice.")
    return {
        "kind": "incident", "incident_id": incident["id"], "markdown": "\n".join(lines) + "\n",
        "generated_at": iso(now), "site": site.get("name"), "incident": incident,
    }


def _audit_report(conn: Any, *, since: Any, until: Any, now: Any) -> dict[str, Any]:
    config = db.require_config(conn)
    site = config["site"]
    since_iso, until_iso = iso(since), iso(until)
    events = db.events_between(conn, since_iso, until_iso)
    kinds = Counter(event["kind"] for event in events)
    denied_reasons: Counter[str] = Counter()
    door_events: Counter[str] = Counter()
    for event in events:
        detail = event.get("detail") or {}
        if event["kind"] == "access_denied":
            denied_reasons[str(detail.get("reason") or "unknown")] += 1
        elif event["kind"] == "door_event":
            door_events[str(detail.get("event") or "unknown")] += 1
    active_alarm_count = len(
        conn.execute("SELECT id FROM alarms WHERE status = 'active'").fetchall()
    )
    evidence_rows = conn.execute(
        "SELECT * FROM evidence WHERE collected_at >= ? AND collected_at <= ? ORDER BY id", (since_iso, until_iso)
    ).fetchall()
    closing_events = [event for event in events if event["kind"] == "closing_check"]
    last_closing = closing_events[-1]["detail"] if closing_events else None

    counts = {
        "events_total": len(events),
        "access_allowed": kinds.get("access_allowed", 0),
        "access_denied": kinds.get("access_denied", 0),
        "denied_by_reason": dict(denied_reasons),
        "door_events": dict(door_events),
        "alarms_raised": kinds.get("alarm_raised", 0),
        "active_alarms": active_alarm_count,
        "mode_changes": kinds.get("mode_changed", 0),
        "visitors_added": kinds.get("visitor_added", 0),
        "visitors_checked_in": kinds.get("visitor_checked_in", 0),
        "visitors_checked_out": kinds.get("visitor_checked_out", 0),
        "incidents_opened": kinds.get("incident_opened", 0),
        "incidents_closed": kinds.get("incident_closed", 0),
        "evidence_added": kinds.get("evidence_added", 0),
        "panics": kinds.get("panic", 0),
        "authority_calls_confirmed": kinds.get("authority_call_confirmed", 0),
        "closing_checks": len(closing_events),
    }

    lines: list[str] = []
    lines.append(f"# Security audit report — {_md(site.get('name'))}")
    lines.append("")
    lines.append(f"- **Period:** {since_iso} → {until_iso} (UTC)")
    lines.append(f"- **Generated:** {iso(now)}")
    lines.append(f"- **Mode at generation:** {db.get_mode(conn)['name']}")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(f"- Events logged: {counts['events_total']}")
    lines.append(f"- Access decisions: {counts['access_allowed']} allowed, {counts['access_denied']} denied")
    lines.append(f"- Door events: {sum(door_events.values())}; alarms raised: {counts['alarms_raised']}; "
                 f"active alarms now: {counts['active_alarms']}")
    lines.append(f"- Mode changes: {counts['mode_changes']}")
    lines.append(f"- Visitor activity: {counts['visitors_added']} added, {counts['visitors_checked_in']} checked in, "
                 f"{counts['visitors_checked_out']} checked out")
    lines.append(f"- Incidents: {counts['incidents_opened']} opened, {counts['incidents_closed']} closed")
    lines.append(f"- Panics: {counts['panics']}; human-confirmed authority calls: {counts['authority_calls_confirmed']}")
    lines.append(f"- Closing checks: {counts['closing_checks']}"
                 + (f" (last: {'passed' if last_closing.get('passed') else 'failed'})" if last_closing else ""))
    lines.append("")
    lines.append("## Access denials by reason")
    lines.append("")
    if denied_reasons:
        lines.append("| Reason | Count |")
        lines.append("| --- | --- |")
        for reason, number in sorted(denied_reasons.items(), key=lambda pair: (-pair[1], pair[0])):
            lines.append(f"| {reason} | {number} |")
    else:
        lines.append("No access denials in this period.")
    lines.append("")
    lines.append("## Door events")
    lines.append("")
    if door_events:
        lines.append("| Event | Count |")
        lines.append("| --- | --- |")
        for name, number in sorted(door_events.items(), key=lambda pair: (-pair[1], pair[0])):
            lines.append(f"| {name} | {number} |")
    else:
        lines.append("No door events in this period.")
    lines.append("")
    opens = [event for event in events if event["kind"] == "incident_opened"]
    if opens:
        lines.append("## Incidents opened in this period")
        lines.append("")
        lines.append("| Incident | Time | Type | Severity | Title |")
        lines.append("| --- | --- | --- | --- | --- |")
        for event in opens:
            detail = event.get("detail") or {}
            lines.append(
                f"| {detail.get('incident_id', '')} | {event['ts']} | {_md(detail.get('kind'))} "
                f"| {_md(detail.get('severity'))} | {_md(detail.get('title'))} |"
            )
        lines.append("")
    lines.append("## Evidence chain of custody (collected in this period)")
    lines.append("")
    if not evidence_rows:
        lines.append("No evidence was logged in this period.")
    for row in evidence_rows:
        item = _evidence_dict(row)
        lines.append(f"### {item['id']} — {_md(item['description'])} (incident {item['incident_id']})")
        lines.append("")
        lines.append(f"- **Collected:** {item['collected_at']} by {_md(item['collected_by']) or 'unknown'}")
        if item.get("sha256"):
            lines.append(f"- **SHA-256:** `{item['sha256']}`")
        chain = item.get("custody") or []
        lines.append(f"- **Custody steps:** {len(chain)}")
        for step in chain:
            lines.append(
                f"  - {step.get('at', '')} — {step.get('action', '')} by {_md(step.get('by')) or '—'}"
                + (f" → {_md(step.get('to'))}" if step.get("to") else "")
                + (f" ({_md(step.get('note'))})" if step.get("note") else "")
            )
        lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"Generated {iso(now)} by Eva's office-security plugin from the append-only event log. "
                 "Not legal advice; keep this report with the incident file according to your retention policy.")
    return {
        "kind": "audit", "markdown": "\n".join(lines) + "\n", "generated_at": iso(now),
        "site": site.get("name"), "since": since_iso, "until": until_iso, "counts": counts,
        "evidence_in_period": [item["id"] for item in (_evidence_dict(row) for row in evidence_rows)],
    }


def build_report(
    conn: Any, *, incident_id: str | None = None, since: str | None = None,
    until: str | None = None, now: Any,
) -> dict[str, Any]:
    if incident_id:
        return _incident_report(conn, incident_id, now)
    since_dt = parse_now(since, field="since") if since else now - timedelta(hours=24)
    until_dt = parse_now(until, field="until") if until else now
    if since_dt > until_dt:
        raise OfficeError("since must not be after until.", "invalid_input")
    return _audit_report(conn, since=since_dt, until=until_dt, now=now)