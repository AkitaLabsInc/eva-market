"""The write side: the ``/secret`` slash command.

``/secret <name> <value>`` stores a new entry in the local password
store. Eva runs plugin slash commands before any agent turn begins, so
the value the user typed is consumed here, written to ``pass insert``
on stdin, and never becomes part of the conversation or reaches the
model. Replies name the entry only; failure diagnostics are scrubbed of
the value (and run through Eva's redactor) before they are returned.

Entry names must look like ``<directory>/<NAME>`` -- ``shared/<KEY>``
for something every profile reads, ``<agent>/<KEY>`` for one profile's
own folder. Requiring the directory segment means a mistyped command
can never silently store an entry whose leaf collides with a verb.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from . import passcli

DEFAULT_WRITE_STORE = "~/.password-store"

# One or more path segments; each segment starts alphanumeric, then may
# contain letters, digits, dot, underscore or hyphen.
_ENTRY_SHAPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*")

USAGE_TEXT = """**/secret** — store a value in the pass store

`/secret <name> <value>`

How to fill it in:
`/secret shared/MY_API_KEY example-value-123`   ← readable by every agent
`/secret agentname/MY_API_KEY example-value-123`   ← only that agent's folder

`shared/` reaches all agents, `agentname/` stays scoped to one agent, `MY_API_KEY` is the name you pick, and everything after the first space is the secret itself.

The secret is handed to `pass insert` on stdin and is never printed back at you."""


def _with_usage(reason: str) -> str:
    """An explanation followed by the full syntax, for every user error."""
    return f"{reason}\n\n{USAGE_TEXT}"


def entry_name_ok(name: str) -> bool:
    """Whether *name* is an acceptable ``<dir>/<leaf>`` store path."""
    if not name or "/" not in name or ".." in name:
        return False
    if name.startswith(("breakglass", ".")):
        return False
    return _ENTRY_SHAPE.fullmatch(name) is not None


def write_store_location(services: Any) -> str:
    """Which store ``/secret`` writes to.

    Order: the plugin setting ``store_path`` (also remembered in plugin
    state, so it survives a remove/reinstall), then the remembered state
    value, then ``PASSWORD_STORE_DIR``, then the conventional default.
    The read side takes its store from ``secrets.pass.store_path`` in the
    profile config, which an SDK plugin cannot read back -- keep the two
    pointed at the same directory if you customise the location.
    """
    try:
        configured = services.settings.get("store_path")
    except Exception:
        configured = None
    if isinstance(configured, str) and configured.strip():
        chosen = configured.strip()
        try:
            services.state.set("store_path", chosen)
        except Exception:
            pass
        return os.path.expanduser(chosen)

    try:
        remembered = services.state.get("store_path")
    except Exception:
        remembered = None
    if isinstance(remembered, str) and remembered.strip():
        return os.path.expanduser(remembered.strip())

    from_environment = os.environ.get("PASSWORD_STORE_DIR", "").strip()
    if from_environment:
        return os.path.expanduser(from_environment)
    return os.path.expanduser(DEFAULT_WRITE_STORE)


def clean_reply(text: str, hidden_value: str, services: Any = None) -> str:
    """Strip *hidden_value* out of *text*, then apply Eva's redactor if present."""
    cleaned = str(text or "")
    if hidden_value:
        cleaned = cleaned.replace(hidden_value, "[REDACTED]")
        trimmed = hidden_value.strip()
        if trimmed and trimmed != hidden_value:
            cleaned = cleaned.replace(trimmed, "[REDACTED]")
    if services is not None:
        try:
            redactor = getattr(services, "redaction", None)
            if redactor is not None:
                cleaned = redactor.redact(cleaned)
        except Exception:
            pass
    return cleaned


def store_new_entry(
    name: str, value: str, store_location: str, services: Any = None
) -> tuple[bool, str]:
    """Write one entry, reporting missing tools or a failed insert plainly."""
    binary, missing = passcli.find_pass()
    if missing == "pass":
        return False, (
            "`pass` binary not found on PATH. "
            f"Install with: {passcli.package_hint()}"
        )
    if missing == "bash":
        return False, (
            "`pass` is a bash script and `bash` is not on PATH. "
            f"Install with: {passcli.package_hint()}"
        )
    assert binary is not None
    child_env = passcli.environment_for(Path(store_location))
    return passcli.insert_value(binary, name, value, child_env)


def run_secret_command(raw_args: str, services: Any) -> str:
    """Handle one ``/secret`` invocation and return the reply text."""
    typed = (raw_args or "").strip()
    if not typed:
        return USAGE_TEXT

    fields = typed.split(None, 1)
    if len(fields) < 2:
        return _with_usage("missing value")
    entry_name, entry_value = fields

    if not entry_name_ok(entry_name):
        return _with_usage(
            f"bad name `{entry_name}` — use shared/<KEY> or <agent>/<KEY>, no '..'"
        )
    if not entry_value.strip():
        return _with_usage("empty value")
    if "\x00" in entry_value:
        return _with_usage("value must not contain a NUL byte")

    stored_ok, detail = store_new_entry(
        entry_name, entry_value, write_store_location(services), services=services
    )
    if not stored_ok:
        detail = clean_reply(detail, entry_value, services)
        reply = f"failed to store {entry_name}"
        if detail:
            reply += f" — {detail}"
        return clean_reply(reply, entry_value, services)

    leaf = entry_name.rsplit("/", 1)[-1]
    note = ""
    if not leaf.isupper():
        note = (
            f" — note: `{leaf}` is not UPPER_SNAKE, "
            "so it will not be injected as an env var"
        )
    return clean_reply(f"stored `{entry_name}`{note}", entry_value, services)
