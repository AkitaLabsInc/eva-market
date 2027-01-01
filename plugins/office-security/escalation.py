"""Escalation: keyholder call tree, dial plan, script, confirm token and voice-gateway request.

Two-step design: ``build_plan`` prepares the call plan and a single-use confirmation token;
``confirm_call`` records an explicitly human-confirmed dial and — only when a voice gateway
webhook is configured — POSTs the call request. The plugin itself never dials a phone.
"""

from __future__ import annotations

import secrets as _secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db, drivers, incidents
from .util import OfficeError, iso

POLICE_KINDS = {
    "intrusion", "duress", "panic", "theft", "burglary", "forced", "door_forced",
    "suspicious", "robbery", "assault", "weapon", "trespass",
}
FIRE_KINDS = {"fire", "smoke", "gas", "hazmat", "explosion"}
MEDICAL_KINDS = {"medical", "injury", "illness", "cardiac", "first_aid", "accident"}


def service_for_kind(kind: str) -> str:
    value = (kind or "").strip().lower()
    if value in FIRE_KINDS:
        return "fire"
    if value in MEDICAL_KINDS:
        return "medical"
    if value in POLICE_KINDS:
        return "police"
    return "emergency"


def _new_token(conn: Any, now: Any|None = None) -> str:
    for _ in range(20):
        token = _secrets.token_hex(4).upper()
        if conn.execute("SELECT 1 FROM pending_calls WHERE token = ?", (token,)).fetchone() is None:
            return token
    raise OfficeError("Could not allocate a unique confirmation token.", "token_error")


def build_plan(
    services: Any, conn: Any, *, kind: str | None = None, incident_id: str | None = None,
    location: str | None = None, note: str | None = None, panic: bool = False, now: Any,
) -> dict[str, Any]:
    config = db.require_config(conn)
    incident: dict[str, Any] | None = None
    if incident_id:
        incident = incidents.incident_get(conn, incident_id)
    resolved_kind = str(kind or (incident or {}).get("kind") or "").strip().lower()
    if not resolved_kind:
        raise OfficeError("kind or incident_id is required to build an escalation plan.", "invalid_input")
    resolved_location = (location if location is not None else (incident or {}).get("location")) or ""
    resolved_note = (note if note is not None else (incident or {}).get("description")) or ""
    site = config["site"]
    dial_plan = site.get("dial_plan") or {}
    service = service_for_kind(resolved_kind)
    number = dial_plan.get(service) or dial_plan.get("emergency") or "112"
    timers = config.get("escalation") or {}
    ack = int(timers.get("keyholder_ack_seconds", 60) or 0)
    spacing = int(timers.get("next_keyholder_seconds", 60) or 0)
    authority_delay = int(timers.get("authority_call_seconds", 120) or 0)
    keyholders = config.get("keyholders") or []

    steps: list[dict[str, Any]] = []
    for index, kh in enumerate(keyholders):
        at_seconds = 0 if index == 0 else ack + (index - 1) * spacing
        steps.append({
            "at_seconds": at_seconds,
            "action": "call_keyholder",
            "target": kh["name"],
            "role": kh.get("role") or None,
            "number": kh["phone"],
            "alt_number": kh.get("alt_phone"),
            "note": "Read the script; ask for acknowledgement and record it with an incident update."
                    if index == 0 else "Call only if the previous keyholder has not acknowledged.",
        })
    after_keyholders = 0 if not keyholders else ack + max(0, len(keyholders) - 1) * spacing
    authority_at = after_keyholders + authority_delay
    steps.append({
        "at_seconds": authority_at,
        "action": "call_emergency",
        "target": service,
        "number": number,
        "note": "Only after a human confirms the dial with office_confirm_authority_call; "
                "this plugin never dials.",
    })

    address = site.get("address") or ""
    prefix = f"{site.get('name')}{', ' + address if address else ''}"
    parts = [
        f"This is [your name], calling from {prefix}.",
        f"We have a {resolved_kind.replace('_', ' ')} at {resolved_location or 'the premises'}.",
    ]
    if resolved_note:
        parts.append(f"Details: {resolved_note}")
    if incident:
        parts.append(f"Incident reference {incident['id']}.")
    parts.append("Please send assistance. I will stay on the line until the dispatcher ends the call.")
    script = " ".join(parts)

    ttl = drivers.int_setting(services, "confirm_token_ttl_seconds", 600, minimum=30, maximum=3600)
    token = _new_token(conn)
    at = iso(now)
    expires_iso = iso(now + timedelta(seconds=ttl))
    conn.execute(
        "INSERT INTO pending_calls (token, created_at, expires_at, incident_id, number, service, purpose, script) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (token, at, now.timestamp() + ttl, (incident or {}).get("id"), number, service, resolved_kind, script),
    )
    db.add_event(conn, at, "escalation_plan", actor="operator" if not panic else "panic",
                 detail={"kind": resolved_kind, "service": service, "number": number,
                         "incident_id": (incident or {}).get("id"), "panic": bool(panic),
                         "keyholders": len(keyholders)})
    return {
        "kind": resolved_kind,
        "service": service,
        "number": number,
        "at": at,
        "panic": bool(panic),
        "incident_id": (incident or {}).get("id"),
        "site": {"name": site.get("name"), "address": address or None},
        "location": resolved_location or None,
        "keyholders": [
            {"order": kh["order"], "name": kh["name"], "role": kh.get("role") or None,
             "phone": kh["phone"], "alt_phone": kh.get("alt_phone")}
            for kh in keyholders
        ],
        "timers": {"keyholder_ack_seconds": ack, "next_keyholder_seconds": spacing,
                   "authority_call_seconds": authority_delay},
        "steps": steps,
        "script": script,
        "confirm_token": token,
        "confirm_token_expires_at": expires_iso,
        "token_ttl_seconds": ttl,
        "human_confirmation_required": True,
        "plugin_dials": False,
        "instructions": (
            "A human places the call. After the call (or when handing it to the voice gateway), call "
            "office_confirm_authority_call with this token and confirmed_by; that logs the human-confirmed "
            "dial and, only if a voice gateway webhook is configured, requests the call. The plugin never dials."
        ),
    }


def confirm_call(
    services: Any, conn: Any, *, token: str, confirmed_by: str, note: str | None = None, now: Any,
) -> dict[str, Any]:
    config = db.require_config(conn)
    token_text = str(token or "").strip().upper()
    if not token_text:
        raise OfficeError("token is required (take it from office_escalate_plan / office_panic).", "invalid_input")
    by = str(confirmed_by or "").strip()
    if not by:
        raise OfficeError("confirmed_by is required: name the human who confirmed the call.", "invalid_input")
    row = conn.execute("SELECT * FROM pending_calls WHERE token = ?", (token_text,)).fetchone()
    if row is None:
        raise OfficeError("Unknown confirmation token. Build a fresh plan first.", "invalid_token")
    if row["used_at"]:
        raise OfficeError(f"Confirmation token was already used at {row['used_at']}.", "token_used")
    if float(row["expires_at"]) < now.timestamp():
        expired_at = iso(datetime.fromtimestamp(float(row["expires_at"]), timezone.utc))
        raise OfficeError(f"Confirmation token expired at {expired_at}.", "token_expired")
    at = iso(now)
    conn.execute(
        "UPDATE pending_calls SET used_at = ?, confirmed_by = ? WHERE token = ?", (at, by, token_text)
    )
    db.add_event(
        conn, at, "authority_call_confirmed", actor=by,
        detail={"number": row["number"], "service": row["service"], "incident_id": row["incident_id"],
                "confirmed_by": by, "note": str(note or "").strip() or None, "dialed_by_human": True},
    )
    payload = {
        "event": "authority_call_requested",
        "site": config["site"].get("name"),
        "number": row["number"],
        "service": row["service"],
        "purpose": row["purpose"],
        "incident_id": row["incident_id"],
        "script": row["script"],
        "confirmed_by": by,
        "confirmed_at": at,
        "note": str(note or "").strip() or None,
    }
    voice = drivers.request_voice_call(services, payload)
    if voice.get("requested"):
        db.add_event(
            conn, at, "authority_call_requested", actor="voice_gateway",
            detail={"ok": bool(voice.get("ok")), "status": voice.get("status"),
                    "number": row["number"], "service": row["service"], "incident_id": row["incident_id"]},
        )
    return {
        "confirmed": True,
        "token": token_text,
        "confirmed_by": by,
        "at": at,
        "number": row["number"],
        "service": row["service"],
        "incident_id": row["incident_id"],
        "purpose": row["purpose"],
        "dialed_by_human": True,
        "plugin_dialed": False,
        "logged": True,
        "voice_gateway": voice,
        "note": "Human-confirmed dial logged. This plugin did not place any call itself; "
                + ("the configured voice gateway was asked to place it." if voice.get("requested")
                   else "no voice gateway is configured, so a human must place the call."),
    }