"""User-code hashing, verification and keypad lockout.

Codes are hashed with PBKDF2-HMAC-SHA256 using a random 16-byte salt and a constant-time
comparison. The plaintext code is accepted only in memory, never stored in SQLite, never
written to the event log and never returned by any tool.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets as pysecrets
from typing import Any

from . import store
from .constants import (
    CODE_MAX_LENGTH,
    CODE_MIN_LENGTH,
    LOCKOUT_MAX_ATTEMPTS,
    LOCKOUT_SECONDS,
    LOCKOUT_WINDOW_SECONDS,
    PBKDF2_ITERATIONS,
)
from .errors import HomeSecurityError
from .timeutil import iso

_CODE_RE = re.compile(r"^[A-Za-z0-9]+$")


def validate_code(code: object) -> str:
    """Validate a plaintext code without ever logging it."""
    if not isinstance(code, str):
        raise HomeSecurityError("A code must be a string.", "invalid_code")
    if len(code) < CODE_MIN_LENGTH or len(code) > CODE_MAX_LENGTH or not _CODE_RE.match(code):
        raise HomeSecurityError(
            f"A code must be {CODE_MIN_LENGTH}-{CODE_MAX_LENGTH} letters or digits with no spaces.",
            "invalid_code",
        )
    return code


def hash_code(code: object, *, salt_hex: str | None = None, iterations: int = PBKDF2_ITERATIONS) -> dict[str, Any]:
    """Hash a code and return the PBKDF2 material to store."""
    value = validate_code(code)
    salt = bytes.fromhex(salt_hex) if salt_hex else pysecrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", value.encode("utf-8"), salt, int(iterations))
    return {
        "hash": digest.hex(),
        "salt": salt.hex(),
        "iterations": int(iterations),
    }


def verify_code(code: str, credential: dict[str, Any]) -> bool:
    """Constant-time verification against a credential row."""
    if not isinstance(code, str) or not code:
        return False
    try:
        salt = bytes.fromhex(str(credential["salt"]))
        expected = bytes.fromhex(str(credential["hash"]))
        iterations = int(credential["iterations"])
    except (KeyError, TypeError, ValueError):
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected)


def _guard(conn, now: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM auth_guard WHERE id = 1").fetchone()
    guard = dict(row) if row else {"failed_attempts": 0, "first_failed_at": None, "last_failed_at": None, "locked_until": None}
    changed = False
    if guard.get("locked_until") is not None:
        if int(now) >= int(guard["locked_until"]):
            guard.update(failed_attempts=0, first_failed_at=None, last_failed_at=None, locked_until=None)
            changed = True
    elif guard.get("first_failed_at") is not None and int(now) - int(guard["first_failed_at"]) >= LOCKOUT_WINDOW_SECONDS:
        guard.update(failed_attempts=0, first_failed_at=None, last_failed_at=None, locked_until=None)
        changed = True
    if changed:
        _save_guard(conn, guard)
    return guard


def _save_guard(conn, guard: dict[str, Any]) -> None:
    conn.execute(
        """UPDATE auth_guard SET failed_attempts = ?, first_failed_at = ?, last_failed_at = ?,
               locked_until = ? WHERE id = 1""",
        (
            int(guard.get("failed_attempts") or 0), guard.get("first_failed_at"),
            guard.get("last_failed_at"), guard.get("locked_until"),
        ),
    )


def lockout_status(conn, now: int) -> dict[str, Any]:
    """Current keypad lockout state, without any code material."""
    guard = _guard(conn, now)
    locked_until = guard.get("locked_until")
    return {
        "locked": bool(locked_until is not None and int(now) < int(locked_until)),
        "locked_until": iso(locked_until) if locked_until else None,
        "retry_after": max(0, int(locked_until) - int(now)) if locked_until else 0,
        "failed_attempts": int(guard.get("failed_attempts") or 0),
        "attempts_remaining": max(0, LOCKOUT_MAX_ATTEMPTS - int(guard.get("failed_attempts") or 0)),
    }


def reset_lockout(conn) -> None:
    _save_guard(conn, {"failed_attempts": 0, "first_failed_at": None, "last_failed_at": None, "locked_until": None})


def _log_auth(conn, now: int, kind: str, summary: str, **data: Any) -> None:
    store.insert_event(
        conn, now, kind, summary, severity="warning",
        actor="keypad", data={"auth": True, **data},
    )


def authenticate(conn, code: object, now: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify a code and return ``(user, credential)`` or raise bad_code / locked_out.

    Failed attempts are counted globally for the keypad. Five failures inside five
    minutes lock every code for five minutes; a valid code clears the counters. No
    code (valid or invalid) is written to the event log.
    """
    if not isinstance(code, str) or not code:
        raise HomeSecurityError("A code is required.", "bad_code")
    guard = _guard(conn, now)
    locked_until = guard.get("locked_until")
    if locked_until is not None and int(now) < int(locked_until):
        retry = max(1, int(locked_until) - int(now))
        _log_auth(conn, now, "auth_locked", "Code entry attempted while the keypad is locked.", retry_after=retry)
        conn.commit()
        raise HomeSecurityError(
            f"The keypad is locked for {retry} more seconds after too many invalid codes.",
            "locked_out", retry_after=retry,
        )

    for credential in store.get_credential_material(conn):
        if verify_code(code, credential):
            reset_lockout(conn)
            user = {
                "user_id": credential["user_id"],
                "name": credential["name"],
                "role": credential["role"],
                "active": bool(credential["user_active"]),
            }
            cred = {
                "credential_id": credential["credential_id"],
                "user_id": credential["user_id"],
                "label": credential["label"],
                "duress": bool(credential["duress"]),
            }
            return user, cred

    failed = int(guard.get("failed_attempts") or 0) + 1
    if failed == 1 or guard.get("first_failed_at") is None:
        guard["first_failed_at"] = int(now)
    guard["failed_attempts"] = failed
    guard["last_failed_at"] = int(now)
    if failed >= LOCKOUT_MAX_ATTEMPTS:
        guard["locked_until"] = int(now) + LOCKOUT_SECONDS
        _save_guard(conn, guard)
        _log_auth(conn, now, "auth_locked", "Keypad locked after too many invalid codes.",
                  attempts=failed, lockout_seconds=LOCKOUT_SECONDS)
        conn.commit()
        raise HomeSecurityError(
            f"Invalid code. The keypad is locked for {LOCKOUT_SECONDS} seconds.",
            "locked_out", retry_after=LOCKOUT_SECONDS,
        )
    _save_guard(conn, guard)
    remaining = LOCKOUT_MAX_ATTEMPTS - failed
    _log_auth(conn, now, "auth_failed", "Invalid access code entered.",
              attempts=failed, attempts_remaining=remaining)
    conn.commit()
    raise HomeSecurityError(
        f"Invalid code. {remaining} attempt(s) remain before the keypad locks.",
        "bad_code", attempts_remaining=remaining,
    )