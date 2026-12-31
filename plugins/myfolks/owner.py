"""Who may use MyFolks.

Local Eva surfaces (CLI, TUI, Desktop chat) are the owner. Messaging is owner-only too, but
only in a private chat and only for an account explicitly linked as the owner:

* ``eva myfolks pair`` prints a one-time code; sending ``/myfolks pair CODE`` in a private
  chat with the bot links that platform + sender ID in the store (the same mechanism the
  original plugin used for bots with several allowed users).
* The optional ``owner_people`` setting lists owner accounts directly as
  ``platform:sender-id`` entries, separated by commas.

The original Hermes plugin also treated the sole allowed gateway user as owner. Eva's SDK
context exposes the sender, chat type and platform but not the gateway allowlist, so this
port cannot read that list; an unlinked sender is refused rather than trusted. Group chats
are refused for everyone, including the owner. People the owner shares with
(``shared_people``, ``platform:sender-id:read|add``) may look up by name (``read``) or also
save lines (``add``) in private chats, never browse, edit, delete, undo, sync or see history.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Mapping, Optional

from . import db

LOCAL_SURFACES = {
    "cli": "terminal",
    "tui": "terminal",
    "local": "terminal",
    "desktop": "Desktop",
    "gui": "Desktop",
}
PRIVATE_CHAT = "dm"
SHARED_ACCESS = ("read", "add")
SHARED_SETTING = "shared_people"
OWNER_SETTING = "owner_people"
FULL_ACCESS = "owner"
_CODE_SETTING = "pairing_code"
CODE_LIFETIME_SECONDS = 600
MAX_ATTEMPTS = 5
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 8


@dataclass(frozen=True)
class Sender:
    """The messaging sender / chat facts the SDK context exposes for one message."""

    user_id: str = ""
    chat_type: str = ""
    is_bot: bool = False


def local_surface(platform: Optional[str]) -> Optional[str]:
    return LOCAL_SURFACES.get((platform or "").strip().lower())


def messaging_label(platform: str) -> str:
    return platform.strip().capitalize()


def _field(source, name: str, default=None):
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def sender_from_origin(origin) -> Optional[Sender]:
    """Build a Sender from an Eva ``SessionOrigin`` (or any object with its fields)."""
    if origin is None:
        return None
    return Sender(
        user_id=str(_field(origin, "user_id", "") or ""),
        chat_type=str(_field(origin, "chat_type", "") or ""),
        is_bot=bool(_field(origin, "is_bot", False)),
    )


def sender_from_source(source) -> Optional[Sender]:
    """Build a Sender from a gateway ``SessionSource`` object or a mapping, if available."""
    if source is None or isinstance(source, str):
        return None
    if not isinstance(source, Mapping) and not hasattr(source, "user_id"):
        return None
    return Sender(
        user_id=str(_field(source, "user_id", "") or ""),
        chat_type=str(_field(source, "chat_type", "") or ""),
        is_bot=bool(_field(source, "is_bot", False)),
    )


def source_platform(source) -> str:
    """The platform name on a gateway SessionSource/mapping, or empty."""
    if source is None or isinstance(source, str):
        return ""
    value = _field(source, "platform", "") or ""
    return str(getattr(value, "value", value) or "").strip().lower()


def is_private_sender(source) -> bool:
    if source is None or bool(_field(source, "is_bot", False)):
        return False
    return bool(_field(source, "user_id", None)) and _field(source, "chat_type", None) == PRIVATE_CHAT


def _listed_entries(entries) -> list[str]:
    if isinstance(entries, str):
        return [part.strip() for part in entries.split(",") if part.strip()]
    return [str(entry).strip() for entry in (entries or []) if str(entry).strip()]


def owner_access(platform: str, source, entries) -> bool:
    """True when an explicit ``platform:sender-id`` owner entry names this private sender."""
    if not is_private_sender(source):
        return False
    target = str(_field(source, "user_id", ""))
    for entry in _listed_entries(entries):
        parts = [part.strip() for part in entry.split(":")]
        if len(parts) == 2 and parts[0].lower() == platform and parts[1] == target:
            return True
    return False


def shared_access(platform: str, source, entries) -> Optional[str]:
    """\"read\" or \"add\" for someone the owner shared with, else None. Private chats only."""
    if not is_private_sender(source):
        return None
    target = str(_field(source, "user_id", ""))
    for entry in _listed_entries(entries):
        parts = [part.strip() for part in entry.split(":")]
        if (
            len(parts) == 3
            and parts[0].lower() == platform
            and parts[1] == target
            and parts[2].lower() in SHARED_ACCESS
        ):
            return parts[2].lower()
    return None


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _clean_code(code: str) -> str:
    return "".join(character for character in code.upper() if character.isalnum())


def new_pairing_code(connection: sqlite3.Connection, *, clock=time.time) -> str:
    """Create a one-time code. Only its hash is stored."""
    code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
    db.set_setting(
        connection,
        _CODE_SETTING,
        json.dumps({"digest": _digest(code), "expires": clock() + CODE_LIFETIME_SECONDS, "attempts": 0}),
    )
    return code


def _clear_code(connection: sqlite3.Connection) -> None:
    connection.execute("DELETE FROM settings WHERE key=?", (_CODE_SETTING,))


def linked_owners(connection: sqlite3.Connection) -> list[tuple[str, str]]:
    """Messaging accounts already linked as the owner: (platform, sender ID)."""
    return [
        (row[0], row[1])
        for row in connection.execute("SELECT platform, user_id FROM owners ORDER BY platform, user_id")
    ]


def is_paired_owner(connection: sqlite3.Connection, platform: str, user_id: str) -> bool:
    return bool(
        connection.execute(
            "SELECT 1 FROM owners WHERE platform=? AND user_id=?", (platform, str(user_id))
        ).fetchone()
    )


def is_messaging_owner(vault, platform: str, source, owners=None) -> bool:
    """True only for the owner's private chat: an explicit owner entry or a paired account.

    Any doubt is a no. Group chats, bots and missing sender IDs are always refused.
    """
    from .vault import VaultError

    if not is_private_sender(source):
        return False
    name = (platform or "").strip().lower()
    if not name:
        return False
    if owner_access(name, source, owners):
        return True
    try:
        with vault.read() as connection:
            return is_paired_owner(connection, name, str(_field(source, "user_id", "")))
    except VaultError:
        return False


def try_pair(connection: sqlite3.Connection, platform: str, user_id: str, code: str, *, clock=time.time) -> bool:
    """Use a one-time code to make this sender the platform's owner."""
    stored = db.get_setting(connection, _CODE_SETTING)
    if not stored:
        return False
    record = json.loads(stored)
    if clock() > record["expires"]:
        _clear_code(connection)
        return False
    sender = f"{platform}:{user_id}"
    tries = record.get("tries") or {}
    if tries.get(sender, 0) >= MAX_ATTEMPTS:
        return False  # this sender is out of tries; the code still works for the owner
    if not hmac.compare_digest(record["digest"], _digest(_clean_code(code))):
        tries[sender] = tries.get(sender, 0) + 1
        record["tries"] = tries
        db.set_setting(connection, _CODE_SETTING, json.dumps(record))
        return False
    _clear_code(connection)
    connection.execute("DELETE FROM owners WHERE platform=?", (platform,))
    connection.execute(
        "INSERT INTO owners(platform,user_id,created_at) VALUES(?,?,?)", (platform, str(user_id), db.now())
    )
    return True
