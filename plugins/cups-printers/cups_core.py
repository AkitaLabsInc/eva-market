"""CUPS service layer for the cups-printers plugin (paper printers, not 3D printers).

Every external command goes through the single ``run(argv, timeout=...)``
helper below, always as an argv list (never a shell).  Tests replace ``run``
on this module object with a fake runner that answers the real CUPS output
shapes, so the handling code can run end to end with no scheduler, printer
or spooler present.

Mutating operations (print, cancel, enable, disable, set-default) require
``confirm=True`` and are checked before any subprocess runs.  Printer names
are validated against ``lpstat -p`` output whenever CUPS answers it; when
the CUPS client tools are missing or the scheduler is unreachable the
validation is skipped and the underlying CUPS error is surfaced verbatim.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

BINARIES = ("lpstat", "lp", "cancel", "cupsenable", "cupsdisable", "lpq", "lpoptions")
_FALLBACK_BIN_DIRS = ("/usr/bin", "/usr/pkg/bin", "/usr/local/bin", "/bin", "/usr/sbin", "/sbin")
_PRINTER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*-\d+$")
_DIGITS_RE = re.compile(r"^\d+$")
_OPTION_VALUE_RE = re.compile(r"^[A-Za-z0-9._\-+,/@]+$")
MAX_COPIES = 99

# `lp -o key=value` allowlist.  Keys outside this set are rejected before
# anything reaches `lp`, so a model/user cannot smuggle arbitrary printer
# options (or shell bait) through the options dict.
ALLOWED_OPTION_KEYS = frozenset({
    "media", "sides", "fit-to-page", "scaling", "number-up", "orientation-requested",
    "print-quality", "quality", "print-color-mode", "ColorModel", "Duplex",
    "Paper", "media-type", "MediaType", "InputSlot", "output-bin", "job-hold-until",
    "job-priority", "page-ranges", "mirror", "printer-resolution", "Resolution",
})


class CupsError(Exception):
    """A CUPS/configuration problem (user-facing message plus a stable reason)."""

    def __init__(self, message: str, *, reason: str = "cups_error") -> None:
        super().__init__(message)
        self.reason = reason


# -- process plumbing -------------------------------------------------------


def _find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for directory in _FALLBACK_BIN_DIRS:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def run(argv, *, timeout: float = 15.0):
    """Run one CUPS command as an argv list; never a shell.

    A missing binary comes back as a 127 CompletedProcess (like a shell's
    "command not found") and a timeout as 124, so callers handle both the
    same way they handle a real CUPS failure.
    """
    argv = [str(part) for part in argv]
    resolved = _find_binary(argv[0])
    if resolved:
        argv = [resolved, *argv[1:]]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              errors="replace", check=False)
    except FileNotFoundError as exc:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: command not found")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return subprocess.CompletedProcess(argv, 124, out or "", (err or "") + f"\n[timed out after {timeout:g}s]")


def _timeout(services: Any) -> float:
    settings = getattr(services, "settings", None) if services is not None else None
    if settings is None:
        return 15.0
    try:
        value = int(settings.get("timeout_seconds", 15))
    except Exception:
        return 15.0
    return float(max(1, min(120, value)))


def _text(proc) -> str:
    return ((proc.stderr or "").strip() or (proc.stdout or "").strip()
            or f"exit status {proc.returncode}")


def _is_missing(proc) -> bool:
    return proc.returncode == 127 and "command not found" in (proc.stderr or "")


def _must(proc, what: str):
    if proc.returncode != 0:
        # CUPS stderr verbatim (permission errors, unknown queues, scheduler
        # unreachable…) is the useful part — keep it intact, just bounded.
        raise CupsError(f"{what} failed: {_text(proc)[:1000]}")
    return proc


# -- pure parsers (fixture-driven in tests) ---------------------------------


def parse_lpstat_r(text: str) -> dict[str, Any]:
    """`lpstat -r` -> scheduler running/not, plus a version if the line carries one."""
    raw = ""
    for line in (text or "").splitlines():
        if line.strip():
            raw = line.strip()
            break
    running: bool | None = None
    if raw:
        if "not running" in raw:
            running = False
        elif "is running" in raw or raw.lower().startswith("scheduler is running"):
            running = True
    version = None
    match = re.search(r"\bversion\s+([0-9][0-9A-Za-z._-]*)", raw) or \
        re.search(r"\bCUPS\s+v?([0-9][0-9A-Za-z._-]*)", raw)
    if match:
        version = match.group(1)
    return {"scheduler_running": running, "raw": raw, "server_version": version}


def parse_lpstat_d(text: str) -> str | None:
    """`lpstat -d` -> default destination name or None."""
    match = re.search(r"system default destination:\s*(\S+)", text or "")
    return match.group(1) if match else None


def parse_lpstat_p(text: str) -> list[dict[str, Any]]:
    """`lpstat -p` rows: name, enabled/disabled, idle/printing/other, job, since."""
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped == "Paused" and rows:
            rows[-1]["paused"] = True
            continue
        match = re.match(r"printer\s+(\S+)\s+(.*)$", line)
        if not match:
            continue
        name, rest = match.group(1), match.group(2).strip()
        enabled = bool(re.search(r"\benabled\b", rest)) and not re.search(r"\bdisabled\b", rest)
        if re.search(r"\bnow printing\b", rest):
            state = "printing"
        elif re.search(r"\bnot idle\b", rest):
            state = "not-idle"
        elif re.search(r"\bidle\b", rest):
            state = "idle"
        elif not enabled:
            state = "disabled"
        else:
            state = (rest.split(".")[0].strip().lower() or "unknown")
        job_match = re.search(r"\bnow printing\s+(\S+)", rest)
        current_job = job_match.group(1).rstrip(".") if job_match else None
        since_match = re.search(r"\bsince\s+(.+?)\s*$", rest)
        since = since_match.group(1).strip() if since_match else None
        if since and since.endswith(" -"):
            since = since[:-2].strip()
        rows.append({
            "name": name,
            "enabled": enabled,
            "state": state,
            "current_job": current_job,
            "since": since,
            "paused": False,
            "raw": stripped,
        })
    return rows


def parse_lpstat_l(text: str) -> dict[str, Any]:
    """`lpstat -l -p <printer>`: first line parsed like -p, indented Key: value detail lines."""
    rows = parse_lpstat_p(text or "")
    details: dict[str, str] = {}
    for line in (text or "").splitlines():
        if line[:1] not in (" ", "\t"):
            continue
        body = line.strip()
        if ":" not in body:
            continue
        key, _, value = body.partition(":")
        details[re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")] = value.strip()
    return {"printer": rows[0] if rows else None, "details": details}


def parse_lpoptions(text: str) -> dict[str, str]:
    """`lpoptions -p <printer>` defaults: space-separated key=value tokens (quoted values ok)."""
    options: dict[str, str] = {}
    try:
        tokens = shlex.split(text or "")
    except ValueError:
        tokens = (text or "").split()
    for token in tokens:
        if "=" not in token:
            continue
        key, _, value = token.partition("=")
        if key:
            options[key] = value
    return options


def parse_lpoptions_list(text: str) -> dict[str, dict[str, Any]]:
    """`lpoptions -l -p <printer>` choices: `key/key: *default choice choice…` lines."""
    out: dict[str, dict[str, Any]] = {}
    for line in (text or "").splitlines():
        body = line.strip()
        if ":" not in body:
            continue
        left, _, right = body.partition(":")
        key = left.strip().split("/")[0].strip()
        if not key or " " in key:
            continue
        try:
            tokens = shlex.split(right)
        except ValueError:
            tokens = right.split()
        choices = [t[1:] if t.startswith("*") else t for t in tokens]
        default = next((t[1:] for t in tokens if t.startswith("*")), None)
        if choices:
            out[key] = {"default": default, "choices": choices}
    return out


def _split_job_id(job_id: str) -> tuple[str | None, str | None]:
    match = re.match(r"^(.*)-(\d+)$", job_id or "")
    if match:
        return match.group(1), match.group(2)
    return None, job_id


def parse_lpstat_o(text: str) -> list[dict[str, Any]]:
    """`lpstat -o [printer]`: `<printer>-<id>  <owner>  <size>  <submitted…>` lines."""
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        body = line.strip()
        if not body:
            continue
        parts = body.split(None, 3)
        if len(parts) < 3:
            continue
        job_id, owner, size_text = parts[0], parts[1], parts[2]
        printer, numeric = _split_job_id(job_id)
        try:
            size = int(size_text)
        except ValueError:
            continue
        rows.append({
            "job_id": job_id, "job_number": numeric, "printer": printer,
            "owner": owner, "size_bytes": size,
            "submitted": parts[3].strip() if len(parts) > 3 else "",
            "status": None, "file": None, "rank": None, "raw": body,
        })
    return rows


def parse_lpq(text: str) -> list[dict[str, Any]]:
    """`lpq -a` table: rank, owner, job, file(s), total size ('N bytes' suffix)."""
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        body = line.strip()
        if not body or body.lower().startswith("rank") or body.lower().startswith("no entries"):
            continue
        size_match = re.search(r"\s+(\d+)\s+bytes\s*$", body)
        if not size_match:
            continue
        head = body[:size_match.start()].strip()
        parts = head.split(None, 3)
        if len(parts) < 4:
            continue
        rank, owner, job_text, filename = parts
        printer, numeric = _split_job_id(job_text)
        rows.append({
            "job_id": job_text, "job_number": numeric, "printer": printer,
            "owner": owner, "size_bytes": int(size_match.group(1)),
            "submitted": None, "status": rank, "file": filename.strip(),
            "rank": rank, "raw": body,
        })
    return rows


# -- validation helpers -----------------------------------------------------


def validate_printer_name(printer: Any) -> str:
    name = str(printer or "").strip()
    if not _PRINTER_RE.match(name):
        raise CupsError(
            f"invalid printer name {name!r}: CUPS queue names are letters, digits, '.', '_' and '-'",
            reason="bad_request")
    return name


def _known_printer_names(services: Any) -> list[str] | None:
    """Printer names from `lpstat -p`, or None when CUPS does not answer (skip validation)."""
    proc = run(["lpstat", "-p"], timeout=_timeout(services))
    if proc.returncode != 0:
        return None
    return [row["name"] for row in parse_lpstat_p(proc.stdout or "")]


def _check_known_printer(services: Any, printer: str) -> None:
    names = _known_printer_names(services)
    if names is not None and printer not in names:
        known = ", ".join(names) if names else "(none configured)"
        raise CupsError(f"unknown printer {printer!r} (CUPS queues: {known})",
                        reason="unknown_printer")


def _svc_path(services: Any, attr: str) -> Path | None:
    value = getattr(services, attr, None) if services is not None else None
    if callable(value):
        try:
            value = value()
        except Exception:
            return None
    return Path(value) if value else None


def _allowed_roots(services: Any) -> list[Path]:
    roots: list[Path] = []
    for candidate in (_svc_path(services, "data_dir"), _svc_path(services, "profile_home"),
                      Path.cwd()):
        if candidate is None:
            continue
        try:
            resolved = candidate.expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if resolved not in roots:
            roots.append(resolved)
    return roots


def _resolve_print_file(services: Any, file: Any) -> Path:
    raw = str(file or "").strip()
    if not raw:
        raise CupsError("file is required", reason="bad_request")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        path = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise CupsError(f"cannot resolve file path {raw!r}: {exc}", reason="bad_request") from exc
    roots = _allowed_roots(services)
    if not any(path.is_relative_to(root) for root in roots):
        raise CupsError(
            f"file {raw!r} is outside the allowed roots (plugin data dir, profile home, workspace)",
            reason="file_outside_allowed_roots")
    if not path.is_file():
        raise CupsError(f"file not found: {path}", reason="file_not_found")
    return path


def _validate_copies(copies: Any) -> int:
    if isinstance(copies, bool):
        raise CupsError("copies must be an integer between 1 and 99", reason="bad_request")
    if isinstance(copies, str) and copies.strip().isdigit():
        copies = int(copies.strip())
    if not isinstance(copies, int):
        raise CupsError("copies must be an integer between 1 and 99", reason="bad_request")
    if not 1 <= copies <= MAX_COPIES:
        raise CupsError(f"copies must be between 1 and {MAX_COPIES}", reason="bad_request")
    return copies


def _validate_options(options: Any) -> dict[str, str]:
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise CupsError("options must be a mapping of CUPS option names to values", reason="bad_request")
    out: dict[str, str] = {}
    for key, value in options.items():
        key = str(key).strip()
        value = str(value).strip()
        if key not in ALLOWED_OPTION_KEYS:
            raise CupsError(
                f"option {key!r} is not in the allowlist ({', '.join(sorted(ALLOWED_OPTION_KEYS))})",
                reason="bad_request")
        if not _OPTION_VALUE_RE.match(value):
            raise CupsError(f"invalid value for option {key}: {value!r}", reason="bad_request")
        out[key] = value
    return out


def _require_confirm(confirm: Any, verb: str) -> None:
    if confirm is not True:
        raise CupsError(f"{verb} requires confirm=true", reason="confirm_required")


# -- operations -------------------------------------------------------------


def status(services: Any = None) -> dict[str, Any]:
    """CUPS reachability: scheduler state via `lpstat -r`, default + queue count."""
    timeout = _timeout(services)
    binaries = {name: bool(_find_binary(name)) for name in BINARIES}
    errors: list[str] = []
    proc_r = run(["lpstat", "-r"], timeout=timeout)
    parsed_r = parse_lpstat_r(proc_r.stdout or "")
    client_present = not _is_missing(proc_r)
    reachable = proc_r.returncode == 0 and parsed_r["scheduler_running"] is True
    if not client_present:
        errors.append("lpstat not found: CUPS client tools are not installed")
    elif proc_r.returncode != 0:
        errors.append(_text(proc_r)[:300])
    default_printer = None
    proc_d = run(["lpstat", "-d"], timeout=timeout)
    if proc_d.returncode == 0:
        default_printer = parse_lpstat_d(proc_d.stdout or "")
    printer_count: int | None = None
    proc_p = run(["lpstat", "-p"], timeout=timeout)
    if proc_p.returncode == 0:
        printer_count = len(parse_lpstat_p(proc_p.stdout or ""))
    version = parsed_r["server_version"]
    detail = ""
    if not client_present:
        detail = ("CUPS client tools (lpstat) not found — install CUPS first "
                  "(NetBSD: pkgsrc cups-base, /usr/pkg/bin; see the plugin README)")
    elif not reachable:
        detail = "lpstat answered but the CUPS scheduler is not running/reachable"
    return {
        "cups_client_present": client_present,
        "server_reachable": reachable,
        "scheduler_running": parsed_r["scheduler_running"],
        "scheduler_raw": parsed_r["raw"],
        "server_version": version,
        "default_printer": default_printer,
        "printer_count": printer_count,
        "binaries": binaries,
        "errors": errors,
        "detail": detail,
    }


def list_printers(services: Any = None) -> dict[str, Any]:
    timeout = _timeout(services)
    proc_p = run(["lpstat", "-p"], timeout=timeout)
    if _is_missing(proc_p):
        raise CupsError("lpstat not found: CUPS client tools are not installed "
                        "(NetBSD: pkgsrc cups-base)", reason="cups_unavailable")
    _must(proc_p, "lpstat -p")
    rows = parse_lpstat_p(proc_p.stdout or "")
    default_printer = None
    proc_d = run(["lpstat", "-d"], timeout=timeout)
    if proc_d.returncode == 0:
        default_printer = parse_lpstat_d(proc_d.stdout or "")
    for row in rows:
        row["is_default"] = bool(default_printer and row["name"] == default_printer)
    return {"count": len(rows), "default_printer": default_printer, "printers": rows}


def info(services: Any, printer: Any) -> dict[str, Any]:
    name = validate_printer_name(printer)
    _check_known_printer(services, name)
    timeout = _timeout(services)
    proc_long = run(["lpstat", "-l", "-p", name], timeout=timeout)
    if _is_missing(proc_long):
        raise CupsError("lpstat not found: CUPS client tools are not installed",
                        reason="cups_unavailable")
    _must(proc_long, f"lpstat -l -p {name}")
    proc_opts = run(["lpoptions", "-p", name], timeout=timeout)
    if _is_missing(proc_opts):
        raise CupsError("lpoptions not found: CUPS client tools are not installed",
                        reason="cups_unavailable")
    _must(proc_opts, f"lpoptions -p {name}")
    options = parse_lpoptions(proc_opts.stdout or "")
    choices: dict[str, Any] = {}
    proc_list = run(["lpoptions", "-l", "-p", name], timeout=timeout)
    if proc_list.returncode == 0:
        choices = parse_lpoptions_list(proc_list.stdout or "")
    return {
        "printer": name,
        "lpstat_long": parse_lpstat_l(proc_long.stdout or ""),
        "options": options,
        "options_choices": choices,
        "model": options.get("printer-make-and-model"),
        "paper_default": options.get("media") or options.get("Paper"),
        "sides_default": options.get("sides") or options.get("Duplex"),
    }


def print_file(services: Any, *, file: Any, printer: Any = None, copies: Any = 1,
               options: Any = None, confirm: Any = False) -> dict[str, Any]:
    _require_confirm(confirm, "printing")
    copies_n = _validate_copies(copies)
    opts = _validate_options(options)
    chosen = validate_printer_name(printer) if printer else None
    if chosen:
        _check_known_printer(services, chosen)
    path = _resolve_print_file(services, file)
    argv = ["lp"]
    if chosen:
        argv += ["-d", chosen]
    if copies_n != 1:
        argv += ["-n", str(copies_n)]
    for key, value in opts.items():
        argv += ["-o", f"{key}={value}"]
    argv.append(str(path))
    proc = run(argv, timeout=_timeout(services))
    if _is_missing(proc):
        raise CupsError("lp not found: CUPS client tools are not installed "
                        "(on NetBSD /usr/bin/lp is the base-system LPD client, not CUPS)",
                        reason="cups_unavailable")
    _must(proc, "lp")
    stdout = (proc.stdout or "").strip()
    match = re.search(r"request id is\s+(\S+)", stdout)
    return {
        "printer": chosen or "default",
        "job_id": match.group(1) if match else None,
        "file": str(path),
        "copies": copies_n,
        "options": opts,
        "stdout": stdout,
    }


def jobs(services: Any = None, *, printer: Any = None) -> dict[str, Any]:
    chosen = validate_printer_name(printer) if printer else None
    if chosen:
        _check_known_printer(services, chosen)
    timeout = _timeout(services)
    argv = ["lpstat", "-o"] + ([chosen] if chosen else [])
    proc = run(argv, timeout=timeout)
    if _is_missing(proc):
        raise CupsError("lpstat not found: CUPS client tools are not installed",
                        reason="cups_unavailable")
    if proc.returncode == 0:
        rows = parse_lpstat_o(proc.stdout or "")
        return {"count": len(rows), "jobs": rows, "source": "lpstat -o", "printer": chosen}
    # Fall back to the human table.
    lpq_argv = ["lpq", "-a"] + (["-P", chosen] if chosen else [])
    fallback = run(lpq_argv, timeout=timeout)
    if _is_missing(fallback):
        raise CupsError(_text(proc)[:1000])
    if fallback.returncode == 0 or "no entries" in (fallback.stdout or ""):
        rows = parse_lpq(fallback.stdout or "")
        return {"count": len(rows), "jobs": rows, "source": "lpq -a", "printer": chosen}
    raise CupsError(_text(proc)[:1000] or _text(fallback)[:1000])


def cancel_job(services: Any = None, *, job_id: Any = None, printer: Any = None,
               all_jobs: bool = False, confirm: Any = False) -> dict[str, Any]:
    _require_confirm(confirm, "cancelling a job")
    timeout = _timeout(services)
    job = str(job_id or "").strip()
    printer_name = validate_printer_name(printer) if printer else None
    if all_jobs:
        if not printer_name:
            raise CupsError("printer is required to cancel all jobs (cancel -a <printer>)",
                            reason="bad_request")
        _check_known_printer(services, printer_name)
        argv = ["cancel", "-a", printer_name]
        cancelled = f"all:{printer_name}"
    elif job:
        if _DIGITS_RE.match(job):
            if not printer_name:
                raise CupsError("a bare numeric job id needs printer= to say which queue it is on",
                                reason="bad_request")
            _check_known_printer(services, printer_name)
            argv = ["cancel", printer_name, job]
        elif _JOB_ID_RE.match(job):
            argv = ["cancel", job]
        else:
            raise CupsError(f"invalid job id {job!r}: expected '<printer>-<number>' or a number with printer=",
                            reason="bad_request")
        cancelled = job
    else:
        raise CupsError("job_id is required (or printer= with all=true)", reason="bad_request")
    proc = run(argv, timeout=timeout)
    if _is_missing(proc):
        raise CupsError("cancel not found: CUPS client tools are not installed",
                        reason="cups_unavailable")
    # CUPS owns the permission story here (another user's job, etc.) — its
    # stderr is surfaced verbatim by _must.
    _must(proc, "cancel")
    return {"cancelled": cancelled, "job_id": job or None, "printer": printer_name,
            "all": bool(all_jobs), "stdout": (proc.stdout or "").strip()}


def set_enabled(services: Any = None, *, printer: Any, enabled: bool, confirm: Any = False) -> dict[str, Any]:
    verb = "enabling" if enabled else "disabling"
    _require_confirm(confirm, f"{verb} a printer")
    name = validate_printer_name(printer)
    _check_known_printer(services, name)
    binary = "cupsenable" if enabled else "cupsdisable"
    proc = run([binary, name], timeout=_timeout(services))
    if _is_missing(proc):
        raise CupsError(f"{binary} not found: CUPS client tools are not installed",
                        reason="cups_unavailable")
    _must(proc, binary)
    return {"printer": name, "enabled": enabled, "stdout": (proc.stdout or "").strip()}


def set_default(services: Any = None, *, printer: Any, confirm: Any = False) -> dict[str, Any]:
    _require_confirm(confirm, "changing the default printer")
    name = validate_printer_name(printer)
    _check_known_printer(services, name)
    proc = run(["lpoptions", "-d", name], timeout=_timeout(services))
    if _is_missing(proc):
        raise CupsError("lpoptions not found: CUPS client tools are not installed",
                        reason="cups_unavailable")
    _must(proc, "lpoptions -d")
    return {"printer": name, "default_printer": name, "stdout": (proc.stdout or "").strip()}
