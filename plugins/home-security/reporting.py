"""Markdown reporting for incidents and site activity.

Reports are generated from the local SQLite audit trail only. They state plainly that the
plugin never dials emergency services and that a human must place any call.
"""

from __future__ import annotations

from typing import Any

from . import timeutil
from .constants import REPORT_VERSION, SEVERITY_RANK


def _cell(value: object) -> str:
    if value is None or value == "":
        return "—"
    return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _when(epoch: object) -> str:
    if epoch is None:
        return "—"
    return timeutil.iso(int(epoch)) or "—"


def _label(value: object) -> str:
    return str(value or "—").replace("_", " ")


def _sensor_rows(sensors: dict[str, dict[str, Any]], ids: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sensor_id in ids:
        if not sensor_id or sensor_id in seen:
            continue
        seen.add(sensor_id)
        sensor = sensors.get(sensor_id)
        if sensor:
            rows.append(sensor)
    return rows


def _sensor_table(sensors: list[dict[str, Any]]) -> list[str]:
    if not sensors:
        return ["_No sensor snapshot was recorded for this incident._"]
    lines = [
        "| Sensor | Zone | Type | State | Active | Online | Tamper | Battery | Last change |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for sensor in sensors:
        battery = sensor.get("battery")
        lines.append(
            "| " + " | ".join(
                _cell(value) for value in (
                    f"{sensor.get('name', sensor.get('sensor_id'))} (`{sensor.get('sensor_id')}`)",
                    sensor.get("zone_id"), sensor.get("type"), sensor.get("state"),
                    "yes" if sensor.get("active") else "no",
                    "yes" if sensor.get("online") else "no",
                    "yes" if sensor.get("tamper") else "no",
                    f"{battery}%" if battery is not None else "—",
                    _when(sensor.get("last_change")),
                )
            ) + " |"
        )
    return lines


def _call_tree_table(call_tree: list[dict[str, Any]]) -> list[str]:
    if not call_tree:
        return ["_No call tree is configured._"]
    lines = [
        "| Order | Contact | Role | Phone | Channels | Delay (s) | Call after (s) |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    cumulative = 0
    for entry in call_tree:
        delay = int(entry.get("delay_seconds") or 0)
        cumulative += delay
        lines.append(
            "| " + " | ".join(
                _cell(value) for value in (
                    entry.get("position"),
                    entry.get("name", entry.get("contact_id")),
                    entry.get("role"),
                    entry.get("phone"),
                    ", ".join(str(c) for c in entry.get("channels", [])) or "—",
                    delay, cumulative,
                )
            ) + " |"
        )
    return lines


def _events_table(events: list[dict[str, Any]], *, include_id: bool = True) -> list[str]:
    if not events:
        return ["_No events are recorded in this window._"]
    header = "| # | Time (UTC) | Event | Severity | Zone / Sensor | Actor | Summary |" if include_id else \
             "| Time (UTC) | Event | Severity | Zone / Sensor | Actor | Summary |"
    divider = "| --- | --- | --- | --- | --- | --- | --- |" if include_id else "| --- | --- | --- | --- | --- | --- |"
    lines = [header, divider]
    for event in events:
        where_parts = [str(part) for part in (event.get("zone_id"), event.get("sensor_id")) if part]
        cells = [
            _when(event.get("ts")), _label(event.get("kind")), event.get("severity"),
            " / ".join(where_parts) or "—", event.get("actor") or "system",
            event.get("summary"),
        ]
        if include_id:
            cells.insert(0, event.get("id"))
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return lines


def render_incident_report(
    site: dict[str, Any],
    incident: dict[str, Any],
    events: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    sensors: dict[str, dict[str, Any]],
    call_tree: list[dict[str, Any]],
    *,
    generated_at: int,
    authority: dict[str, Any] | None = None,
) -> str:
    """Render one incident as Markdown: summary, chronology, actions, evidence, audit."""
    name = site.get("name") or "Home"
    dial_number = (authority or {}).get("dial_number") or site.get("dial_number") or "the local emergency number"
    country = site.get("country") or "—"
    lines: list[str] = [
        f"# Home Security Incident Report — {name}",
        "",
        f"**Generated:** {_when(generated_at)}  ",
        f"**Site:** {name}  ",
        f"**Country / emergency number:** {country} / {dial_number}  ",
        f"**Report version:** {REPORT_VERSION}",
        "",
        "## Incident",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Incident ID | `{_cell(incident.get('incident_id'))}` |",
        f"| Type | {_cell(_label(incident.get('type')))} |",
        f"| Status | {_cell(_label(incident.get('status')))} |",
        f"| Severity | {_cell(incident.get('severity'))} |",
        f"| Opened | {_cell(incident.get('opened_iso') or _when(incident.get('opened_at')))} |",
        f"| Last updated | {_cell(incident.get('updated_iso') or _when(incident.get('updated_at')))} |",
        f"| Closed | {_cell(incident.get('closed_iso') or _when(incident.get('closed_at')))} |",
        f"| Trigger sensor | {_cell(incident.get('trigger_sensor'))} |",
        f"| Trigger zone | {_cell(incident.get('trigger_zone'))} |",
        f"| Resolution | {_cell(incident.get('resolution'))} |",
        "",
        f"**Summary:** {incident.get('summary') or '—'}",
        "",
        "## Chronology (UTC)",
        "",
    ]
    lines.extend(_events_table(events))
    lines.extend(["", "## Actions Taken", ""])
    action_kinds = {
        "arming_started", "armed", "arm_failed", "arm_blocked", "disarm", "duress_disarm",
        "entry_delay_started", "alarm", "panic", "escalating", "alarm_acknowledged",
        "alarm_resolved", "system_reset", "device_command", "rule_fired", "notify_sent",
        "notify_failed", "incident_opened", "incident_updated", "incident_acknowledged",
        "incident_closed", "authority_plan_generated", "authority_call_confirmed",
        "authority_call_ready_to_dial", "authority_call_requested", "authority_call_failed",
    }
    actions = [event for event in events if event.get("kind") in action_kinds]
    if actions:
        for event in actions:
            lines.append(
                f"- **{_when(event.get('ts'))} — {_label(event.get('kind'))}:** {event.get('summary')}"
            )
    else:
        lines.append("_No response actions were recorded for this incident._")

    lines.extend(["", "## Sensor Evidence", ""])
    sensor_ids: list[str] = []
    if incident.get("trigger_sensor"):
        sensor_ids.append(str(incident["trigger_sensor"]))
    for item in evidence:
        if item.get("sensor_id"):
            sensor_ids.append(str(item["sensor_id"]))
        payload = item.get("payload") or {}
        if isinstance(payload, dict) and payload.get("sensor_id"):
            sensor_ids.append(str(payload["sensor_id"]))
    for event in events:
        if event.get("sensor_id"):
            sensor_ids.append(str(event["sensor_id"]))
    lines.extend(_sensor_table(_sensor_rows(sensors, sensor_ids)))
    lines.append("")
    if evidence:
        for item in evidence:
            lines.append(
                f"- **{_when(item.get('ts'))} — {_label(item.get('kind'))}:** {item.get('summary')}"
            )
    else:
        lines.append("_No evidence notes were added._")

    lines.extend(["", "## Escalation & Authority", ""])
    authority = authority or {}
    status = incident.get("authority_status") or "not_confirmed"
    lines.extend([
        f"- **Emergency number:** {dial_number} ({country})",
        f"- **Recommended service:** {_label(authority.get('recommended_service') or incident.get('authority_service'))} / "
        f"{authority.get('service_number') or incident.get('authority_service_number') or '—'}",
        f"- **Confirm token issued:** {'yes — retrieve it with home_escalate_plan' if incident.get('has_confirm_token') else 'no'}",
        f"- **Authority call status:** {_label(status)}",
        f"- **Human confirmation logged:** {_when(incident.get('authority_confirmed_at'))}"
        + (f" by {incident.get('authority_confirmed_by')}" if incident.get("authority_confirmed_by") else ""),
        "- **Dialled by this plugin:** no — the plugin never places an emergency call; a human must confirm and dial.",
        "",
    ])
    lines.extend(_call_tree_table(call_tree))
    if authority.get("read_aloud_script"):
        lines.extend(["", "**Read-aloud script (only after a human confirms the call):**", "", f"> {authority['read_aloud_script']}"])

    lines.extend([
        "", "## Audit Trail", "",
        "The event log is append-only (SQLite triggers reject UPDATE and DELETE).",
        "",
    ])
    lines.extend(_events_table(events))
    lines.extend([
        "", "---", "",
        "Generated locally from the home-security SQLite store. Sensor states and times are as recorded; "
        "unverified external events are not represented as fact. This report is operational evidence, not legal advice.",
        "",
    ])
    return "\n".join(lines)


def render_site_report(
    site: dict[str, Any],
    events: list[dict[str, Any]],
    sensors: list[dict[str, Any]],
    *,
    generated_at: int,
    since: int | None,
    until: int | None,
    state: dict[str, Any] | None = None,
) -> str:
    """Render a site activity report when no incident is selected."""
    name = site.get("name") or "Home"
    lines = [
        f"# Home Security Site Report — {name}",
        "",
        f"**Generated:** {_when(generated_at)}  ",
        f"**Window:** {_when(since) if since is not None else 'beginning'} → {_when(until) if until is not None else _when(generated_at)}  ",
        f"**Site:** {name}  ",
        f"**Emergency number:** {site.get('dial_number')} ({site.get('country')})  ",
        f"**Report version:** {REPORT_VERSION}",
        "",
    ]
    if state:
        lines.extend([
            "## Current State", "",
            f"- **State:** {_label(state.get('state'))}",
            f"- **Mode:** {_label(state.get('mode'))}",
            f"- **Alarm type:** {_label(state.get('alarm_type'))}",
            f"- **Updated:** {_when(state.get('updated_at'))}",
            "",
        ])
    counts: dict[str, int] = {}
    for event in events:
        counts[event["severity"]] = counts.get(event["severity"], 0) + 1
    lines.extend([
        "## Summary", "",
        f"- **Events in window:** {len(events)}",
        f"- **Sensors configured:** {len(sensors)}",
        f"- **Sensors open/tripped:** {sum(1 for s in sensors if s.get('active'))}",
        f"- **Sensors offline:** {sum(1 for s in sensors if not s.get('online'))}",
        f"- **Sensors tampered:** {sum(1 for s in sensors if s.get('tamper'))}",
        f"- **Severity counts:** " + (", ".join(f"{key}={value}" for key, value in sorted(counts.items(), key=lambda kv: SEVERITY_RANK.get(kv[0], 9))) or "none"),
        "",
        "## Chronology (UTC)",
        "",
    ])
    lines.extend(_events_table(events))
    lines.extend(["", "## Sensor Snapshot", ""])
    lines.extend(_sensor_table(sorted(sensors, key=lambda s: s.get("sensor_id", ""))))
    lines.extend([
        "", "---", "",
        "Generated locally from the home-security SQLite store. This plugin never dials emergency services; "
        "a human must place any call. Not legal advice.",
        "",
    ])
    return "\n".join(lines)