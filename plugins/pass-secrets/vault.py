"""The read side: expose the password store as an Eva secret source.

Eva's secret-source orchestrator owns the interesting decisions --
precedence between sources, protection of sensitive variables, writing
the process environment. This module has one job: walk the configured
subdirectories of a ``pass`` store, decrypt each entry it finds through
the ``pass`` CLI, and hand back an ``{ENV_VAR: value}`` mapping. The
leaf name of each store entry becomes the env-var name.

Three side effects live alongside the fetch, all deliberately small:

* an audit line per fetch attempt (names only, never values) in the
  plugin data directory;
* a process-local memory of fetched values, used only to scrub them out
  of model replies;
* a record of which profile homes fetched successfully-or-not in this
  process, which gates a system-prompt note explaining where secrets
  come from.

``fetch`` never raises and never prompts: a broken store, a missing
binary or a single unreadable entry degrades to warnings or a typed
error on the result, and the remaining entries still load.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

from hermes_sdk.providers import ErrorKind, FetchResult, SecretSource

from . import passcli

FALLBACK_STORE = "~/.password-store"
FALLBACK_SUBDIRS: tuple[str, ...] = ("shared",)
OVERALL_BUDGET_SECONDS = 30.0
# Shorter values are not remembered for reply scrubbing: replacing very
# short strings everywhere produces more false positives than protection.
REDACTION_MIN_CHARS = 8

_ENV_VAR_SHAPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Resolved profile-home paths for which the source ran in this process.
# Keyed by home so a multi-profile gateway never shows one profile's
# prompt note inside another profile's session.
_profiles_that_fetched: set[str] = set()

# Env-var name -> fetched plaintext, memory only. Never logged, never
# written to disk, never sent anywhere; used solely to scrub replies.
_fetched_values: dict[str, str] = {}

PROMPT_NOTE = """## Secrets: pass store, not raw env probes

This profile's secrets (API keys, tokens) come from the GPG-encrypted pass store via Eva's secret sources; they are not read out of `.env` files on demand. Names listed in this profile's `terminal.env_passthrough` setting are handed to terminal and execute_code child processes automatically -- reference them as ordinary environment variables (`os.environ.get("NAME")`, `$NAME`) instead of shelling out to `pass show` yourself.

- To see which names this profile passes through, inspect the `env_passthrough` list in its config.yaml.
- A declared name that is absent from a child environment means it is missing from that passthrough list; add it there rather than probing for the secret value.
- Provider credentials (for example OLLAMA, OPENROUTER or TAVILY keys) are intentionally kept out of child processes and exist only inside the Eva runtime, so an empty probe for those names is expected behaviour."""

UNATTENDED_NOTE = """### Unattended run: fail closed on missing secrets

Nobody is present to answer questions in this session. When a required secret is not available, stop at once and report exactly which one is missing. Do not invent a stand-in value, route around the gap, retry with variations, or emit partial results that quietly depend on it."""


def valid_env_name(name: object) -> bool:
    """True if *name* is usable as an environment-variable name."""
    return isinstance(name, str) and bool(name) and _ENV_VAR_SHAPE.fullmatch(name) is not None


def remember_fetched(values: dict[str, str]) -> None:
    """Retain fetched values of at least REDACTION_MIN_CHARS for scrubbing."""
    for var_name, plaintext in (values or {}).items():
        if isinstance(plaintext, str) and len(plaintext) >= REDACTION_MIN_CHARS:
            _fetched_values[var_name] = plaintext


def scrub_known_values(text: str) -> str:
    """Replace every remembered fetched value in *text* with a marker."""
    if not text:
        return text
    for var_name, plaintext in sorted(
        _fetched_values.items(), key=lambda pair: len(pair[1]), reverse=True
    ):
        if plaintext in text:
            text = text.replace(plaintext, f"[REDACTED:{var_name}]")
    return text


def scrub_model_reply(text: str, services: Any = None) -> str | None:
    """Scrub one model reply; ``None`` means it passed through untouched."""
    if not text:
        return None
    cleaned = scrub_known_values(text)
    if services is not None:
        try:
            redactor = getattr(services, "redaction", None)
            if redactor is not None:
                cleaned = redactor.redact(cleaned)
        except Exception:
            pass
    return cleaned if cleaned != text else None


def _unattended() -> bool:
    markers = ("HERMES_CRON_SESSION", "HERMES_SINGLE_QUERY_SESSION")
    return any(
        os.environ.get(marker, "").strip().lower() in {"1", "true", "yes", "on"}
        for marker in markers
    )


def render_prompt_note(session: Any = None, services: Any = None) -> str:
    """Prompt section content, only for profiles whose source actually ran."""
    if services is None:
        return ""
    try:
        home_key = str(Path(services.profile_home).resolve())
    except Exception:
        return ""
    if home_key not in _profiles_that_fetched:
        return ""
    note = PROMPT_NOTE
    if _unattended():
        note = f"{note}\n\n{UNATTENDED_NOTE}"
    return note


def _profile_label(home: Path) -> str:
    """Short name for the audit line: the profile folder, else the env, else default."""
    if home.parent.name == "profiles" and home.name:
        return home.name
    for var in ("HERMES_PROFILE_NAME", "HERMES_PROFILE"):
        candidate = os.environ.get(var, "").strip()
        if candidate and candidate != "default":
            return candidate
    return "default"


def write_audit_line(
    directory: Path,
    home: Path,
    event: str,
    *,
    names: list[str] | None = None,
    warning_count: int = 0,
    elapsed_ms: int | None = None,
    error_text: str | None = None,
) -> None:
    """Append one names-only line to ``audit.log`` under *directory*.

    Best-effort by design: audit trouble must never turn a usable fetch
    into a failed one.
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fields = [
            time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            f"profile={_profile_label(home)}",
            f"event={event}",
            f"entries={len(names or [])}",
            f"warnings={warning_count}",
        ]
        if elapsed_ms is not None:
            fields.append(f"ms={elapsed_ms}")
        if error_text:
            fields.append(f"error={error_text[:120]}")
        if names:
            fields.append("names=" + ",".join(sorted(names)))
        with open(directory / "audit.log", "a", encoding="utf-8") as handle:
            handle.write(" ".join(fields) + "\n")
    except Exception:
        pass


def _clean_subdir(raw_value: Any) -> str | None:
    """Normalise one configured subdirectory, or ``None`` if it escapes the store."""
    cleaned = str(raw_value).strip().strip("/")
    segments = [segment for segment in cleaned.split("/") if segment]
    if not segments:
        return None
    if any(segment in {".", ".."} for segment in segments):
        return None
    return "/".join(segments)


def _subdir_list(raw_value: Any) -> list[Any]:
    """Coerce the ``subdirs`` setting into a list, defaulting to shared only."""
    if isinstance(raw_value, str):
        return [raw_value] if raw_value.strip() else list(FALLBACK_SUBDIRS)
    if isinstance(raw_value, (list, tuple)) and raw_value:
        return list(raw_value)
    return list(FALLBACK_SUBDIRS)


class PasswordStoreSource(SecretSource):
    """Bulk secret source backed by a local ``pass`` password store.

    Everything under the configured subdirectories of the store becomes
    an environment variable named after the entry's leaf file.
    """

    name = "pass"
    label = "pass (password-store)"
    shape = "bulk"
    scheme = "pass"
    # A hand-maintained central store exists to be authoritative: fetched
    # values replace whatever a stale .env or shell export already holds,
    # unless the profile turns that off.
    override_existing_default = True

    def __init__(self, services: Any = None) -> None:
        # Injected by the plugin factory so audit lines land in the
        # plugin's own data directory, which survives plugin updates.
        self._services = services

    def config_schema(self) -> dict:
        return {
            "enabled": {"description": "Master switch", "default": False},
            "store_path": {
                "description": "Path to the password-store directory",
                "default": FALLBACK_STORE,
            },
            "subdirs": {
                "description": "Subdirectories to pull secrets from (e.g. [shared, work])",
                "default": list(FALLBACK_SUBDIRS),
            },
            "override_existing": {
                "description": "pass values overwrite .env/shell values",
                "default": True,
            },
            "timeout_seconds": {
                "description": "Wall-clock budget for fetch()",
                "default": OVERALL_BUDGET_SECONDS,
            },
        }

    def fetch_timeout_seconds(self, cfg: dict) -> float:
        try:
            budget = float((cfg or {}).get("timeout_seconds", OVERALL_BUDGET_SECONDS))
        except (TypeError, ValueError, AttributeError):
            return OVERALL_BUDGET_SECONDS
        return budget if budget > 0 else OVERALL_BUDGET_SECONDS

    def remediation(self, kind: ErrorKind | None, cfg: dict) -> str:
        if kind == ErrorKind.BINARY_MISSING:
            return (
                "Install pass, bash and gnupg "
                f"({passcli.package_hint()}) and make sure they are on PATH."
            )
        if kind == ErrorKind.NOT_CONFIGURED:
            return (
                "Initialise the store with `pass init <GPG_KEY_ID>` "
                "or correct `secrets.pass.store_path`."
            )
        return super().remediation(kind, cfg)

    # -- internals ---------------------------------------------------------

    def _audit_directory(self, home: Path) -> Path:
        try:
            if self._services is not None:
                return Path(self._services.data_dir)
        except Exception:
            pass
        return home / "plugin-data" / "pass-secrets"

    def _log(self, home: Path, event: str, **kwargs: Any) -> None:
        write_audit_line(self._audit_directory(home), home, event, **kwargs)

    def _collect(
        self, binary: str, store: Path, subdirs: list[Any]
    ) -> tuple[dict[str, str], list[str]]:
        """Decrypt every usable entry under *subdirs*; first claim on a name wins."""
        collected: dict[str, str] = {}
        problems: list[str] = []
        child_env = passcli.environment_for(store)

        for raw_subdir in subdirs:
            subdir = _clean_subdir(raw_subdir)
            if subdir is None:
                skipped = str(raw_subdir).strip().strip("/")
                if skipped:
                    problems.append(
                        f"Skipping subdirectory '{skipped}': must stay inside the pass store"
                    )
                continue
            folder = store / subdir
            if not folder.exists():
                problems.append(f"subdirectory '{subdir}' not found in pass store")
                continue

            for encrypted in sorted(folder.rglob("*.gpg")):
                if not encrypted.is_file():
                    continue
                entry_path = str(encrypted.relative_to(store).with_suffix(""))
                var_name = encrypted.stem

                if not valid_env_name(var_name):
                    problems.append(
                        f"Skipping secret '{entry_path}': '{var_name}' is not a "
                        "valid env-var name (use UPPER_SNAKE_CASE, no hyphens)"
                    )
                    continue

                plaintext, warning = passcli.show_value(binary, entry_path, child_env)
                if warning is not None or plaintext is None:
                    if warning:
                        problems.append(warning)
                    continue

                if var_name in collected:
                    problems.append(
                        f"Duplicate env var '{var_name}' from '{entry_path}' — "
                        "already set by another entry in the configured subdirs"
                    )
                else:
                    collected[var_name] = plaintext

        return collected, problems

    # -- the orchestrator's entry point ------------------------------------

    def fetch(self, cfg: dict, home_path: Path) -> FetchResult:
        """Resolve secrets from the store. Contract: never raise, never prompt."""
        started = time.monotonic()
        outcome = FetchResult()
        home = Path(home_path) if home_path else Path(".")

        try:
            try:
                _profiles_that_fetched.add(str(home.resolve()))
            except Exception:
                pass

            settings = cfg if isinstance(cfg, dict) else {}

            binary, missing = passcli.find_pass()
            if missing == "pass":
                message = (
                    "secrets.pass.enabled is true but `pass` is not on PATH. "
                    f"Install with: {passcli.package_hint()} && pass init <GPG_KEY_ID>"
                )
                outcome.fail(message, ErrorKind.BINARY_MISSING)
                self._log(home, "binary_missing", error_text=message)
                return outcome
            if missing == "bash":
                message = (
                    "`pass` is a bash script and `bash` is not on PATH. "
                    f"Install with: {passcli.package_hint()} && pass init <GPG_KEY_ID>"
                )
                outcome.fail(message, ErrorKind.BINARY_MISSING)
                self._log(home, "binary_missing", error_text=message)
                return outcome

            assert binary is not None
            outcome.binary_path = Path(binary)

            configured_store = settings.get("store_path")
            store_text = str(configured_store) if configured_store else FALLBACK_STORE
            store = Path(os.path.expanduser(store_text))
            if not store.exists():
                message = (
                    f"pass store not found at {store}. "
                    "Initialize with: pass init <GPG_KEY_ID>"
                )
                outcome.fail(message, ErrorKind.NOT_CONFIGURED)
                self._log(home, "store_missing", error_text=message)
                return outcome

            secrets, warnings = self._collect(
                binary, store, _subdir_list(settings.get("subdirs", list(FALLBACK_SUBDIRS)))
            )
            outcome.secrets = secrets
            outcome.warnings.extend(warnings)
            self._log(
                home,
                "resolved",
                names=list(secrets),
                warning_count=len(warnings),
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            try:
                remember_fetched(secrets)
            except Exception:
                pass
            return outcome

        except Exception as exc:  # last line of defence: fetch must not raise
            outcome.secrets = {}
            outcome.error = f"pass fetch failed: {type(exc).__name__}: {exc}"
            outcome.error_kind = ErrorKind.INTERNAL
            try:
                self._log(
                    home,
                    "internal_error",
                    error_text=outcome.error,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            except Exception:
                pass
            return outcome
