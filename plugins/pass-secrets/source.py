"""Read half of pass-secrets: the ``pass`` SecretSource for Eva.

Resolves secrets from a local GPG-encrypted password store (``pass``) into a
``{ENV_VAR: value}`` map at process startup. The secret-source orchestrator
owns precedence, conflict detection and the environment write: this module
only fetches. It never raises, never prompts, and never writes a value to disk
or into an audit line.

Config in the profile's ``config.yaml``::

    secrets:
      sources: [pass]
      pass:
        enabled: true
        store_path: ~/.password-store
        subdirs: [shared, work]
        override_existing: true
        timeout_seconds: 30
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

from hermes_sdk.providers import ErrorKind, FetchResult, SecretSource

# Seconds allowed for one `pass show` call. A slow gpg-agent prompt fails that
# entry with a warning; the remaining entries still load.
PASS_SHOW_TIMEOUT = 10.0
DEFAULT_FETCH_TIMEOUT = 30.0
DEFAULT_STORE_PATH = "~/.password-store"
DEFAULT_SUBDIRS = ["shared"]
MIN_REDACT_LEN = 8

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Minimal environment for the pass/gpg child: location, locale, proxies and
# TLS trust (the same base the host gives secret-manager CLIs) plus the GPG
# agent variables `pass` needs. Never the profile's provider credentials.
_BASE_ENV = (
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "SystemRoot",
    "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL", "LC_CTYPE",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
    "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
    "https_proxy", "http_proxy", "all_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
)
_PASS_ENV_ALLOW = (
    "GNUPGHOME", "GPG_AGENT_INFO", "GPG_TTY", "DBUS_SESSION_BUS_ADDRESS",
)

# Profile homes where fetch() ran in this process, i.e. secrets.pass.enabled
# was true. Keyed by resolved profile home so a multiplex gateway never shows
# one profile's prompt note in another's session.
_ENABLED_HOMES: set[str] = set()

# Resolved values (env-var name -> plaintext) for reply redaction. Memory only:
# never logged, never persisted, never sent anywhere.
_REDACT_VALUES: dict[str, str] = {}

SECRETS_PROMPT_NOTE = """## Secrets: pass store, not raw env probes

Secrets (API keys, tokens) resolve from the GPG-encrypted pass store through Eva's secret sources — they are not read from `.env` files directly. Names declared in this profile's `terminal.env_passthrough` (config.yaml) are injected into terminal/execute_code child processes automatically: use them as plain env vars (`os.environ.get("NAME")`, `$NAME`). Do NOT run `pass show` in the terminal — the declared names are already there.

- Which names: `grep -A30 env_passthrough <profile>/config.yaml` (per-profile list)
- A name missing from env = not in this profile's passthrough list (add it to terminal.env_passthrough), not a missing secret
- Provider credentials (OLLAMA/OPENROUTER/TAVILY/etc.) are blocked from passthrough by upstream design (GHSA-rhgp-j443-p4rf): they resolve inside the Eva runtime only — an empty probe for those is expected"""

UNATTENDED_NOTE = """### Unattended: fail closed on missing secrets

You are running UNATTENDED (scheduled or single-query session) — nobody can answer questions. If a task needs a secret that is absent from the environment, STOP immediately and report exactly which secret is missing. Never substitute a placeholder, work around it, retry a variant, or send partial output that depends on it."""


def is_valid_env_name(name: str) -> bool:
    """True when *name* is a legal environment-variable name."""
    return bool(name) and bool(_ENV_NAME_RE.fullmatch(name))


def install_hint() -> str:
    """Platform-aware install command for pass + its runtime (bash, gpg)."""
    platform = sys.platform
    if platform.startswith("netbsd"):
        return "pkgin install pass gnupg bash"
    if platform.startswith("freebsd"):
        return "pkg install password-store gnupg bash"
    if platform == "darwin":
        return "brew install pass gnupg bash"
    if platform.startswith("linux"):
        if shutil.which("pacman"):
            return "sudo pacman -S pass gnupg bash"
        if shutil.which("dnf"):
            return "sudo dnf install pass gnupg bash"
        if shutil.which("apt"):
            return "sudo apt install pass gnupg bash"
        return "install pass, gnupg and bash with your package manager"
    return "install pass, gnupg and bash from https://www.passwordstore.org/"


def pass_child_env(store_path: Optional[Path] = None) -> dict[str, str]:
    """Allowlisted env for a pass/gpg child, pinned to *store_path* when given.

    ``PASSWORD_STORE_DIR`` makes `pass show` / `pass insert` use the same store
    the source walks, so a custom ``secrets.pass.store_path`` works end to end.
    """
    env = {
        key: os.environ[key]
        for key in (*_BASE_ENV, *_PASS_ENV_ALLOW)
        if key in os.environ
    }
    env["NO_COLOR"] = "1"
    if store_path is not None:
        env["PASSWORD_STORE_DIR"] = str(store_path)
    return env


def _audit_profile(home_path: Path) -> str:
    """Profile name for audit attribution."""
    resolved = Path(home_path)
    if resolved.parent.name == "profiles" and resolved.name:
        return resolved.name
    for name in ("HERMES_PROFILE_NAME", "HERMES_PROFILE"):
        value = os.environ.get(name, "").strip()
        if value and value != "default":
            return value
    return "default"


def _audit(home_path: Path, event: str, *, data_dir: Optional[Path] = None,
           names: Optional[list[str]] = None, warnings: int = 0,
           ms: Optional[int] = None, error: Optional[str] = None) -> None:
    """Append one line per fetch to ``<plugin data dir>/audit.log``.

    Values are NEVER logged — env-var names only. Best-effort: a logging
    failure never breaks the fetch contract.
    """
    try:
        directory = Path(data_dir) if data_dir is not None else (
            Path(home_path) / "plugin-data" / "pass-secrets"
        )
        directory.mkdir(parents=True, exist_ok=True)
        parts = [
            time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            f"profile={_audit_profile(home_path)}",
            f"event={event}",
            f"entries={len(names or [])}",
            f"warnings={warnings}",
        ]
        if ms is not None:
            parts.append(f"ms={ms}")
        if error:
            parts.append(f"error={error[:120]}")
        if names:
            parts.append("names=" + ",".join(sorted(names)))
        with open(directory / "audit.log", "a", encoding="utf-8") as handle:
            handle.write(" ".join(parts) + "\n")
    except Exception:
        pass


def record_secrets(secrets: dict[str, str]) -> None:
    """Remember fetched values (>= MIN_REDACT_LEN chars) for reply redaction."""
    for name, value in (secrets or {}).items():
        if isinstance(value, str) and len(value) >= MIN_REDACT_LEN:
            _REDACT_VALUES[name] = value


def redact_resolved(text: str) -> str:
    """Replace any recorded fetched value with ``[REDACTED:<NAME>]``."""
    if not text:
        return text
    for name, value in sorted(
        _REDACT_VALUES.items(), key=lambda item: len(item[1]), reverse=True
    ):
        if value in text:
            text = text.replace(value, "[REDACTED:" + name + "]")
    return text


def redact_model_output(text: str, services: Any = None) -> Optional[str]:
    """Redact a model reply: recorded pass values first, then Eva's redactor.

    Returns None when nothing changed, so the reply passes through untouched.
    """
    if not text:
        return None
    original = text
    text = redact_resolved(text)
    if services is not None:
        try:
            redaction = getattr(services, "redaction", None)
            if redaction is not None:
                text = redaction.redact(text)
        except Exception:
            pass
    return text if text != original else None


def _truthy(value: str) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _unattended_session() -> bool:
    """Best-effort: scheduled / single-query sessions set these in the process env."""
    return any(
        _truthy(os.environ.get(name, ""))
        for name in ("HERMES_CRON_SESSION", "HERMES_SINGLE_QUERY_SESSION")
    )


def _source_active(services: Any) -> bool:
    """Whether the pass source fetched for this profile in this process."""
    try:
        home = str(Path(services.profile_home).resolve())
    except Exception:
        return False
    return home in _ENABLED_HOMES


def prompt_section(session: Any = None, services: Any = None) -> str:
    """System-prompt note, rendered only for a profile where pass fetched."""
    if not _source_active(services):
        return ""
    note = SECRETS_PROMPT_NOTE
    if _unattended_session():
        note = note + "\n\n" + UNATTENDED_NOTE
    return note


class PassSource(SecretSource):
    """pass (password-store) as a registered Eva secret source.

    Bulk source: injects every secret in the configured subdirectories. The
    leaf name of each pass entry becomes the env-var name.
    """

    name = "pass"
    label = "pass (password-store)"
    shape = "bulk"
    scheme = "pass"
    # A central store exists to be the source of truth: by default a fetched
    # value replaces a stale .env/shell value. Configurable per profile.
    override_existing_default = True

    def __init__(self, services: Any = None) -> None:
        # Services is injected by the plugin provider factory, so the fetch
        # audit line lands in this plugin's data_dir (survives updates).
        self._services = services

    def config_schema(self) -> dict:
        return {
            "enabled": {"description": "Master switch", "default": False},
            "store_path": {
                "description": "Path to the password-store directory",
                "default": DEFAULT_STORE_PATH,
            },
            "subdirs": {
                "description": "Subdirectories to pull secrets from (e.g. [shared, work])",
                "default": ["shared"],
            },
            "override_existing": {
                "description": "pass values overwrite .env/shell values",
                "default": True,
            },
            "timeout_seconds": {
                "description": "Wall-clock budget for fetch()",
                "default": DEFAULT_FETCH_TIMEOUT,
            },
        }

    def fetch_timeout_seconds(self, cfg: dict) -> float:
        try:
            value = float((cfg or {}).get("timeout_seconds", DEFAULT_FETCH_TIMEOUT))
        except (TypeError, ValueError, AttributeError):
            return DEFAULT_FETCH_TIMEOUT
        return value if value > 0 else DEFAULT_FETCH_TIMEOUT

    def remediation(self, kind: Optional[ErrorKind], cfg: dict) -> str:
        if kind == ErrorKind.BINARY_MISSING:
            return (
                f"Install pass, gnupg and bash ({install_hint()}) and ensure they are on PATH."
            )
        if kind == ErrorKind.NOT_CONFIGURED:
            return "Initialize the pass store with `pass init <GPG_KEY_ID>` or fix secrets.pass.store_path."
        return super().remediation(kind, cfg)

    def _audit_dir(self, home_path: Path) -> Path:
        try:
            if self._services is not None:
                return Path(self._services.data_dir)
        except Exception:
            pass
        return Path(home_path) / "plugin-data" / "pass-secrets"

    def _audit(self, home_path: Path, event: str, **kwargs: Any) -> None:
        _audit(home_path, event, data_dir=self._audit_dir(home_path), **kwargs)

    def fetch(self, cfg: dict, home_path: Path) -> FetchResult:
        """Resolve secrets from pass. MUST NOT raise. MUST NOT prompt."""
        started = time.monotonic()
        result = FetchResult()
        home = Path(home_path) if home_path else Path(".")
        try:
            try:
                _ENABLED_HOMES.add(str(home.resolve()))
            except Exception:
                pass
            cfg = cfg if isinstance(cfg, dict) else {}

            pass_bin = shutil.which("pass")
            if not pass_bin:
                msg = (
                    "secrets.pass.enabled is true but `pass` is not on PATH. "
                    f"Install with: {install_hint()} && pass init <GPG_KEY_ID>"
                )
                result.fail(msg, ErrorKind.BINARY_MISSING)
                self._audit(home, "binary_missing", error=msg)
                return result

            # `pass` is a bash script: check the interpreter it needs too.
            if not shutil.which("bash"):
                msg = (
                    "`pass` is a bash script and `bash` is not on PATH. "
                    f"Install with: {install_hint()} && pass init <GPG_KEY_ID>"
                )
                result.fail(msg, ErrorKind.BINARY_MISSING)
                self._audit(home, "binary_missing", error=msg)
                return result

            result.binary_path = Path(pass_bin)

            store_raw = cfg.get("store_path", DEFAULT_STORE_PATH)
            store_path = Path(os.path.expanduser(str(store_raw or DEFAULT_STORE_PATH)))
            if not store_path.exists():
                msg = (
                    f"pass store not found at {store_path}. "
                    "Initialize with: pass init <GPG_KEY_ID>"
                )
                result.fail(msg, ErrorKind.NOT_CONFIGURED)
                self._audit(home, "store_missing", error=msg)
                return result

            raw_subdirs = cfg.get("subdirs", DEFAULT_SUBDIRS)
            if isinstance(raw_subdirs, str):
                subdirs = [raw_subdirs]
            elif isinstance(raw_subdirs, (list, tuple)) and raw_subdirs:
                subdirs = list(raw_subdirs)
            else:
                subdirs = list(DEFAULT_SUBDIRS)

            secrets: dict[str, str] = {}
            warnings: list[str] = []
            env = pass_child_env(store_path)

            for raw_subdir in subdirs:
                raw = str(raw_subdir).strip().strip("/")
                parts = [part for part in raw.split("/") if part]
                if not parts:
                    continue
                if any(part in (".", "..") for part in parts):
                    warnings.append(
                        f"Skipping subdirectory '{raw}': must stay inside the pass store"
                    )
                    continue
                subdir = "/".join(parts)
                subdir_path = store_path / subdir
                if not subdir_path.exists():
                    warnings.append(f"subdirectory '{subdir}' not found in pass store")
                    continue

                for gpg_file in sorted(subdir_path.rglob("*.gpg")):
                    if not gpg_file.is_file():
                        continue
                    rel = gpg_file.relative_to(store_path)
                    pass_path = str(rel.with_suffix(""))
                    env_name = gpg_file.stem

                    if not is_valid_env_name(env_name):
                        warnings.append(
                            f"Skipping secret '{pass_path}': '{env_name}' is not a "
                            "valid env-var name (use UPPER_SNAKE_CASE, no hyphens)"
                        )
                        continue

                    try:
                        proc = subprocess.run(
                            [pass_bin, "show", "--", pass_path],
                            env=env,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=PASS_SHOW_TIMEOUT,
                            stdin=subprocess.DEVNULL,
                            check=False,
                        )
                    except subprocess.TimeoutExpired:
                        warnings.append(
                            f"pass show '{pass_path}' timed out after {PASS_SHOW_TIMEOUT:g}s"
                        )
                        continue
                    except OSError as exc:
                        warnings.append(f"Failed to retrieve '{pass_path}': {exc}")
                        continue

                    if proc.returncode != 0:
                        err = (proc.stderr or proc.stdout or "").strip()[:200]
                        warnings.append(f"pass show '{pass_path}' failed: {err}")
                        continue

                    value = (proc.stdout or "").strip()
                    if not value:
                        warnings.append(f"pass show '{pass_path}' returned empty value")
                        continue

                    # First claim wins within the same source.
                    if env_name not in secrets:
                        secrets[env_name] = value
                    else:
                        warnings.append(
                            f"Duplicate env var '{env_name}' from '{pass_path}' — "
                            "already set by another entry in the configured subdirs"
                        )

            result.secrets = secrets
            result.warnings.extend(warnings)
            self._audit(
                home, "resolved", names=list(secrets), warnings=len(warnings),
                ms=int((time.monotonic() - started) * 1000),
            )
            # Reply redaction is best-effort; never let it break the fetch.
            try:
                record_secrets(secrets)
            except Exception:
                pass
            return result
        except Exception as exc:  # contract: fetch() never raises
            result.secrets = {}
            result.error = f"pass fetch failed: {type(exc).__name__}: {exc}"
            result.error_kind = ErrorKind.INTERNAL
            try:
                self._audit(
                    home, "internal_error", error=result.error,
                    ms=int((time.monotonic() - started) * 1000),
                )
            except Exception:
                pass
            return result
