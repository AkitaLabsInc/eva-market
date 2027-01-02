"""Low-level talks with the local ``pass`` command.

Everything that spawns a child process lives here, behind two narrow
entry points: read one entry (``show``) and write one entry (``insert``).
Both build argv lists directly -- no shell is ever involved -- and the
write path hands the secret to the child on stdin, so the value never
appears in an argument list, a process listing, or an error message we
construct ourselves.

The child gets a trimmed-down environment: just enough for ``pass``,
its embedded bash interpreter and ``gpg``/``gpg-agent`` to work (PATH,
home, locale, proxy/TLS settings, agent variables). Nothing from the
profile's own credentials is forwarded. ``PASSWORD_STORE_DIR`` is always
pinned to the store the caller asked for, so a custom store location in
Eva's config is the store ``pass`` actually opens.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

# Per-entry ceilings. A gpg-agent prompt that never completes, or a stuck
# helper, fails that one entry instead of hanging startup or the command.
SHOW_SECONDS = 10.0
INSERT_SECONDS = 20.0

# Variables a ``pass``/``gpg`` child legitimately needs. Anything not named
# here stays behind -- in particular, Eva profile secrets are not forwarded.
_CHILD_VARS = (
    # locating and running things
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "SystemRoot",
    "TMPDIR", "TMP", "TEMP", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "XDG_RUNTIME_DIR",
    # locale, so diagnostics come back in a predictable encoding
    "LANG", "LC_ALL", "LC_CTYPE",
    # outbound proxy / TLS trust, for stores backed by a git remote
    "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
    "https_proxy", "http_proxy", "all_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    # the agent ``pass`` talks to
    "GNUPGHOME", "GPG_AGENT_INFO", "GPG_TTY", "DBUS_SESSION_BUS_ADDRESS",
)


def package_hint() -> str:
    """How to install ``pass`` together with bash and gnupg on this host."""
    plat = sys.platform
    if plat.startswith("netbsd"):
        return "pkgin install pass gnupg bash"
    if plat.startswith("freebsd"):
        return "pkg install password-store gnupg bash"
    if plat == "darwin":
        return "brew install pass gnupg bash"
    if plat.startswith("linux"):
        for manager, command in (
            ("pacman", "sudo pacman -S pass gnupg bash"),
            ("dnf", "sudo dnf install pass gnupg bash"),
            ("apt", "sudo apt install pass gnupg bash"),
        ):
            if shutil.which(manager):
                return command
        return "install pass, gnupg and bash with your package manager"
    return "install pass, gnupg and bash from https://www.passwordstore.org/"


def find_pass() -> tuple[str | None, str | None]:
    """Locate the ``pass`` executable and its bash interpreter.

    Returns ``(path, None)`` when both are available, otherwise
    ``(None, "pass")`` or ``(None, "bash")`` naming what is missing.
    ``pass`` is a bash script, so having the script without bash is just
    as unusable -- callers report the two cases differently.
    """
    located = shutil.which("pass")
    if not located:
        return None, "pass"
    if not shutil.which("bash"):
        return None, "bash"
    return located, None


def environment_for(store: Path | None) -> dict[str, str]:
    """Build the allowlisted child environment, pinned to *store*."""
    child: dict[str, str] = {}
    for var in _CHILD_VARS:
        if var in os.environ:
            child[var] = os.environ[var]
    child["NO_COLOR"] = "1"
    if store is not None:
        child["PASSWORD_STORE_DIR"] = str(store)
    return child


def show_value(binary: str, entry: str, child_env: dict[str, str]) -> tuple[str | None, str | None]:
    """Decrypt one entry with ``pass show``.

    Returns ``(value, None)`` on success or ``(None, warning)`` with a
    ready-to-surface warning string. stdin is closed off so a helper that
    tries to prompt fails fast rather than blocking startup.
    """
    try:
        proc = subprocess.run(
            [binary, "show", "--", entry],
            env=child_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SHOW_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"pass show '{entry}' timed out after {SHOW_SECONDS:g}s"
    except OSError as exc:
        return None, f"Failed to retrieve '{entry}': {exc}"

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:200]
        return None, f"pass show '{entry}' failed: {detail}"
    value = (proc.stdout or "").strip()
    if not value:
        return None, f"pass show '{entry}' returned empty value"
    return value, None


def insert_value(
    binary: str, entry: str, secret: str, child_env: dict[str, str]
) -> tuple[bool, str]:
    """Store *secret* under *entry* via ``pass insert -m -f``.

    The value travels on stdin (plus a trailing newline), never in argv.
    Returns ``(True, "")`` or ``(False, diagnostic)``; the diagnostic is
    the child's own trimmed output and may still mention the value if the
    failure text echoes it -- callers scrub before showing anything.
    """
    try:
        proc = subprocess.run(
            [binary, "insert", "-m", "-f", entry],
            input=secret + "\n",
            env=child_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=INSERT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"`pass insert` timed out after {INSERT_SECONDS:g}s"
    except OSError as exc:
        return False, f"could not run `pass`: {exc}"

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:200]
        if detail:
            return False, f"`pass insert` failed: {detail}"
        return False, "`pass insert` failed"
    return True, ""
