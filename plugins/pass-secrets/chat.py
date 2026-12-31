"""Write half of pass-secrets: the ``/secret`` slash command.

``/secret <name> <value>`` writes a new entry with ``pass insert -m -f`` and
keeps the value on stdin. The command handler consumes the raw arguments before
any agent turn, returns a short confirmation naming only the entry, and never
echoes the value. Values are never logged; error text is scrubbed of the value
and passed through Eva's redactor before it is returned.

Name rules (kept from the upstream plugin): a pass path with at least one
directory segment (``shared/<KEY>`` or ``<agent>/<KEY>``), valid segment
characters, no ``..``, and never under ``breakglass`` or a leading dot. Bare
words are rejected so a mistyped command cannot store an entry named ``get``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .source import install_hint, pass_child_env

INSERT_TIMEOUT = 20.0
DEFAULT_STORE_PATH = "~/.password-store"

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*$")

USAGE = (
    "**/secret** — store a secret in the pass store\n"
    "\n"
    "`/secret <name> <value>`\n"
    "\n"
    "Examples:\n"
    "`/secret shared/MY_API_KEY sk-abc123`   ← every agent\n"
    "`/secret agentname/MY_API_KEY sk-abc123`   ← this agent only\n"
    "\n"
    "`shared/` = every agent · `agentname/` = this agent only\n"
    "`MY_API_KEY` = the key name — you choose it\n"
    "`sk-abc123` = the secret, everything after the first space\n"
    "\n"
    "The value is written to `pass insert` on stdin and is never echoed back."
)


def _err(msg: str) -> str:
    """Every syntax mistake answers with the reason AND the syntax."""
    return f"{msg}\n\n{USAGE}"


def valid_name(name: str) -> bool:
    """A pass path, not a bare word; no traversal, no reserved prefixes."""
    return (
        bool(name)
        and "/" in name
        and ".." not in name
        and not name.startswith(("breakglass", "."))
        and bool(NAME_RE.fullmatch(name))
    )


def resolve_store_path(services: Any) -> str:
    """The store /secret writes to.

    ``plugins.entries.pass-secrets.settings.store_path`` first (remembered in
    plugin state so it survives remove/reinstall), then the remembered value,
    then ``PASSWORD_STORE_DIR``, then ``~/.password-store``. The read half uses
    ``secrets.pass.store_path`` from config.yaml; an SDK plugin cannot read
    that section, so keep the two equal when you customize the store.
    """
    try:
        setting = services.settings.get("store_path")
    except Exception:
        setting = None
    if isinstance(setting, str) and setting.strip():
        value = setting.strip()
        try:
            services.state.set("store_path", value)
        except Exception:
            pass
        return os.path.expanduser(value)

    try:
        stored = services.state.get("store_path")
    except Exception:
        stored = None
    if isinstance(stored, str) and stored.strip():
        return os.path.expanduser(stored.strip())

    env_value = os.environ.get("PASSWORD_STORE_DIR", "").strip()
    if env_value:
        return os.path.expanduser(env_value)
    return os.path.expanduser(DEFAULT_STORE_PATH)


def _safe_text(text: str, value: str, services: Any) -> str:
    """Remove the secret value from *text*, then apply Eva's redactor."""
    text = str(text or "")
    if value:
        text = text.replace(value, "[REDACTED]")
        stripped = value.strip()
        if stripped and stripped != value:
            text = text.replace(stripped, "[REDACTED]")
    if services is not None:
        try:
            redaction = getattr(services, "redaction", None)
            if redaction is not None:
                text = redaction.redact(text)
        except Exception:
            pass
    return text


def insert_secret(name: str, value: str, store_path: str,
                  services: Any = None) -> tuple[bool, str]:
    """Run `pass insert -m -f <name>` with *value* on stdin.

    Returns ``(ok, detail)``; *detail* is empty on success and a value-free
    diagnostic on failure.
    """
    pass_bin = shutil.which("pass")
    if not pass_bin:
        return False, f"`pass` binary not found on PATH. Install with: {install_hint()}"
    if not shutil.which("bash"):
        return (
            False,
            f"`pass` is a bash script and `bash` is not on PATH. Install with: {install_hint()}",
        )
    env = pass_child_env(Path(store_path) if store_path else None)
    try:
        proc = subprocess.run(
            [pass_bin, "insert", "-m", "-f", name],
            input=value + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=INSERT_TIMEOUT,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"`pass insert` timed out after {INSERT_TIMEOUT:g}s"
    except OSError as exc:
        return False, f"could not run `pass`: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:200]
        detail = _safe_text(detail, value, services)
        return False, (f"`pass insert` failed: {detail}" if detail else "`pass insert` failed")
    return True, ""


def handle_secret(raw_args: str, services: Any) -> str:
    """Handle one ``/secret`` invocation; returns the reply text."""
    text = (raw_args or "").strip()
    if not text:
        return USAGE
    parts = text.split(None, 1)
    if len(parts) < 2:
        return _err("missing value")
    name, value = parts[0], parts[1]
    if not valid_name(name):
        return _err(f"bad name `{name}` — use shared/<KEY> or <agent>/<KEY>, no '..'")
    if not value.strip():
        return _err("empty value")
    if "\x00" in value:
        return _err("value must not contain a NUL byte")

    store_path = resolve_store_path(services)
    ok, detail = insert_secret(name, value, store_path, services=services)
    if not ok:
        reply = f"failed to store {name}"
        if detail:
            reply += f" — {detail}"
        return _safe_text(reply, value, services)

    leaf = name.rsplit("/", 1)[-1]
    hint = (
        ""
        if leaf.isupper()
        else f" — note: `{leaf}` is not UPPER_SNAKE, so it will not be injected as an env var"
    )
    return _safe_text(f"stored `{name}`{hint}", value, services)
