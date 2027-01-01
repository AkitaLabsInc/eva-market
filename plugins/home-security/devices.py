"""Device drivers: simulated local state and outbound webhook control.

The simulated driver changes only rows in the local SQLite database. The webhook driver
POSTs a command document to the URL configured for that device through Eva's HTTP
service. Commands are never sent to unconfigured URLs and the plugin never talks to real
alarm panels, locks or cameras except through these configured endpoints.
"""

from __future__ import annotations

import json
import secrets as pysecrets
from typing import Any

from . import notify, store, timeutil
from .constants import DEVICE_COMMAND_KINDS
from .errors import HomeSecurityError


def _validate_command(device: dict[str, Any], command: str) -> None:
    if command not in DEVICE_COMMAND_KINDS:
        raise HomeSecurityError(
            f"Unknown device command {command!r}. Allowed: {', '.join(sorted(DEVICE_COMMAND_KINDS))}.",
            "unsupported_command", command=str(command)[:40],
        )
    if device["kind"] not in DEVICE_COMMAND_KINDS[command]:
        raise HomeSecurityError(
            f"Command {command!r} is not valid for a {device['kind']} device.",
            "unsupported_command", device_kind=str(device["kind"]), command=str(command)[:40],
        )


def _next_state(device: dict[str, Any], command: str, now: int, *, brightness: int | None,
                duration_seconds: int | None) -> tuple[str, dict[str, Any], int | None]:
    details = dict(device.get("details") or {})
    kind = device["kind"]
    state = str(device.get("state") or "")
    pulse_until = None
    if command == "siren_on":
        state = "on"
    elif command == "siren_off":
        state = "off"
    elif command == "siren_pulse":
        state = "pulsing"
        pulse_until = int(now) + int(duration_seconds or 30)
        details["pulse_started_at"] = timeutil.iso(now)
        details["pulse_duration_seconds"] = int(duration_seconds or 30)
    elif command == "light_on":
        state = "on"
        if brightness is not None:
            details["brightness"] = int(brightness)
    elif command == "light_off":
        state = "off"
    elif command == "lock_unlock":
        state = "unlocked"
    elif command == "lock_lock":
        state = "locked"
    elif command == "snapshot":
        snapshot_id = f"sim-{int(now)}-{pysecrets.token_hex(3)}"
        details["last_snapshot_at"] = timeutil.iso(now)
        details["last_snapshot_id"] = snapshot_id
        details["last_snapshot_simulated"] = True
        # A simulated camera has no image; state stays idle and no file is invented.
        if not state:
            state = "idle"
    elif command == "on":
        state = "on"
    elif command == "off":
        state = "off"
    if kind == "camera" and command != "snapshot" and not state:
        state = "idle"
    return state, details, pulse_until


def execute(
    conn,
    services: Any,
    device: dict[str, Any],
    command: str,
    now: int,
    *,
    brightness: int | None = None,
    duration_seconds: int | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Run a device command through its configured driver and return a result dict.

    Raises ``HomeSecurityError`` for an invalid command; a remote webhook failure comes
    back as ``{ok: False, ...}`` so callers can log the failure and decide whether to
    surface a ToolError.
    """
    _validate_command(device, command)
    if brightness is not None and not 0 <= int(brightness) <= 100:
        raise HomeSecurityError("brightness must be 0-100.", "invalid_input", field="brightness")
    if duration_seconds is not None and not 1 <= int(duration_seconds) <= 600:
        raise HomeSecurityError("duration_seconds must be 1-600.", "invalid_input", field="duration_seconds")
    previous_state = str(device.get("state") or "")
    new_state, details, pulse_until = _next_state(
        device, command, now, brightness=brightness, duration_seconds=duration_seconds
    )
    driver = str(device.get("driver") or "simulated")
    result: dict[str, Any] = {
        "ok": True,
        "device_id": device["device_id"],
        "device_kind": device["kind"],
        "command": command,
        "driver": driver,
        "previous_state": previous_state,
        "state": new_state,
        "simulated": driver == "simulated",
    }
    if driver == "webhook":
        url = device.get("webhook_url")
        if not url:
            raise HomeSecurityError(
                f"Device {device['device_id']} has driver webhook but no webhook_url.",
                "device_misconfigured", device=device["device_id"][:40],
            )
        payload = {
            "source": "eva-home-security",
            "version": 1,
            "device_id": device["device_id"],
            "device_kind": device["kind"],
            "device_name": device["name"],
            "command": command,
            "issued_at": int(now),
            "issued_at_iso": timeutil.iso(now),
            "params": {},
        }
        if brightness is not None:
            payload["params"]["brightness"] = int(brightness)
        if duration_seconds is not None:
            payload["params"]["duration_seconds"] = int(duration_seconds)
        response = notify.post_json(
            services, str(url), payload, token_env=device.get("token_env"), timeout=timeout
        )
        result.update({
            "ok": bool(response.get("ok")),
            "remote_status": response.get("status"),
            "error": response.get("error"),
            "token_used": bool(response.get("token_used")),
        })
        if not result["ok"]:
            result["state"] = previous_state
            return result
    conn.execute(
        """UPDATE devices SET state = ?, details_json = ?, pulse_until = ?, last_command = ?, updated_at = ?
           WHERE device_id = ?""",
        (
            new_state, json.dumps(details, sort_keys=True), pulse_until, command,
            int(now), device["device_id"],
        ),
    )
    result["details"] = details
    result["pulse_until"] = pulse_until
    result["pulse_until_iso"] = timeutil.iso(pulse_until) if pulse_until else None
    if command == "snapshot" and driver == "simulated":
        result["snapshot"] = {
            "snapshot_id": details["last_snapshot_id"],
            "simulated": True,
            "image_available": False,
            "note": "Simulated camera: metadata only, no image was captured or written.",
        }
    if command == "snapshot" and driver == "webhook":
        result["snapshot"] = {
            "simulated": False,
            "image_available": False,
            "note": "Snapshot command accepted by the device webhook; any image is delivered by the device, not this plugin.",
        }
    return result


def expire_pulses(conn, now: int) -> list[dict[str, Any]]:
    """Turn pulsing sirens off once their pulse window has elapsed."""
    expired: list[dict[str, Any]] = []
    for device in store.get_devices(conn):
        pulse_until = device.get("pulse_until")
        if pulse_until is None or int(pulse_until) > int(now):
            continue
        if device.get("state") != "pulsing":
            continue
        details = dict(device.get("details") or {})
        details["pulse_ended_at"] = timeutil.iso(now)
        conn.execute(
            "UPDATE devices SET state = 'off', pulse_until = NULL, details_json = ?, updated_at = ? WHERE device_id = ?",
            (json.dumps(details, sort_keys=True), int(now), device["device_id"]),
        )
        expired.append({"device_id": device["device_id"], "previous_state": "pulsing", "state": "off",
                        "simulated": device.get("driver") == "simulated"})
    return expired