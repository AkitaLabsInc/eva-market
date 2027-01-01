"""Core service for the Printers plugin: configuration, transport and the two dialects.

Printers are configured as a JSON list of objects::

    [{"name": "voron", "kind": "moonraker", "url": "http://voron.local:7125",
      "api_key": "", "verify_tls": true}]

The list lives in ``printers.json`` under the plugin data directory, or in the plugin's
``printers`` setting (which overrides the file when non-empty).

Two dialects are supported:

* ``octoprint`` — OctoPrint's REST API (also through an OctoEverywhere shared-connection
  URL used as the base URL).  Every request carries ``X-Api-Key``.
* ``moonraker`` — Moonraker's HTTP API in front of Klipper.  Every request carries
  ``X-Api-Key`` when an API key is configured.

Requests normally go through ``services.http.request`` so Eva's network policy applies.
The one exception is an https printer configured with ``verify_tls: false``: the SDK
HTTP service cannot skip certificate verification, so that case uses a direct standard
library request after the same fetch-policy check (see ``direct_http``).

Every result is JSON-serialisable and never contains an API key.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from hermes_sdk import HttpError, Services

from . import direct_http

PRINTERS_FILENAME = "printers.json"
KINDS = ("octoprint", "moonraker")
DEFAULT_TIMEOUT_SECONDS = 15.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 120.0
MAX_GCODE_LINES = 100
MAX_GCODE_CHARS = 8192
MAX_HOTEND_TEMP = 350
MAX_BED_TEMP = 150
USER_AGENT = "EvaPrinters/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

_LOCATION_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_PRIVATE_HINT = (
    "For a printer on your LAN, allow private addresses with "
    "`eva config set security.allow_private_urls true`, or use an "
    "OctoEverywhere shared-connection URL."
)

OCTOPRINT_STATE_MAP = {
    "printing": "printing",
    "paused": "paused",
    "pausing": "paused",
    "resuming": "printing",
    "operational": "idle",
    "ready": "idle",
    "cancelling": "cancelling",
    "canceling": "cancelling",
    "complete": "complete",
    "completed": "complete",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "error": "error",
    "offline": "offline",
    "closed": "offline",
    "starting": "starting",
}

MOONRAKER_PRINT_STATE_MAP = {
    "printing": "printing",
    "paused": "paused",
    "complete": "complete",
    "completed": "complete",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "error": "error",
    "standby": "idle",
}


class PrinterError(RuntimeError):
    """A printer operation failed with a message safe to show the user."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# ── configuration ─────────────────────────────────────────────────────────────


def _validate_url(url: Any, printer_name: str) -> str:
    if not isinstance(url, str) or not url.strip():
        raise PrinterError(f"Printer '{printer_name}': url must be a non-empty http(s) URL.", reason="config")
    value = url.strip()
    if any(ch.isspace() for ch in value):
        raise PrinterError(f"Printer '{printer_name}': url must not contain whitespace.", reason="config")
    try:
        parsed = urllib.parse.urlsplit(value)
        parsed.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError as exc:
        raise PrinterError(f"Printer '{printer_name}': url is not valid ({exc}).", reason="config") from None
    if parsed.scheme.lower() not in ("http", "https"):
        raise PrinterError(f"Printer '{printer_name}': url must start with http:// or https://.", reason="config")
    if not parsed.netloc or not parsed.hostname:
        raise PrinterError(f"Printer '{printer_name}': url needs a host.", reason="config")
    if parsed.username or parsed.password:
        raise PrinterError(f"Printer '{printer_name}': url must not contain credentials; put the API key in api_key.", reason="config")
    if parsed.fragment:
        raise PrinterError(f"Printer '{printer_name}': url must not contain a #fragment.", reason="config")
    return value


def _normalize_printer(item: Any, index: int, seen: set[str]) -> dict[str, Any]:
    where = f"printers[{index}]"
    if not isinstance(item, Mapping):
        raise PrinterError(f"{where} must be an object with name, kind, url, api_key and verify_tls.", reason="config")
    raw_name = item.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise PrinterError(f"{where}: name must be a non-empty string.", reason="config")
    name = raw_name.strip()
    folded = name.casefold()
    if folded in seen:
        raise PrinterError(f"Duplicate printer name '{name}' (names are case-insensitive).", reason="config")
    seen.add(folded)

    raw_kind = item.get("kind")
    if not isinstance(raw_kind, str) or raw_kind.strip().lower() not in KINDS:
        raise PrinterError(f"Printer '{name}': kind must be 'octoprint' or 'moonraker'.", reason="config")
    kind = raw_kind.strip().lower()

    url = _validate_url(item.get("url"), name)

    raw_key = item.get("api_key", "")
    if raw_key is None:
        raw_key = ""
    if not isinstance(raw_key, str):
        raise PrinterError(f"Printer '{name}': api_key must be a string.", reason="config")

    verify_tls = item.get("verify_tls", True)
    if not isinstance(verify_tls, bool):
        raise PrinterError(f"Printer '{name}': verify_tls must be true or false.", reason="config")

    return {
        "name": name,
        "kind": kind,
        "url": url,
        "api_key": raw_key.strip(),
        "verify_tls": verify_tls,
    }


def _parse_printers(raw: Any, source: str) -> list[dict[str, Any]]:
    if isinstance(raw, Mapping) and "printers" in raw:
        raw = raw["printers"]
    if not isinstance(raw, list):
        raise PrinterError(f"{source} must be a JSON list of printer objects.", reason="config")
    seen: set[str] = set()
    return [_normalize_printer(item, index, seen) for index, item in enumerate(raw)]


def _printer_setting(services: Services) -> Any:
    try:
        return services.settings.get("printers", "")
    except Exception:
        return ""


def _setting_configured(raw: Any) -> bool:
    if isinstance(raw, str):
        return bool(raw.strip())
    return bool(raw)


def _parse_setting(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise PrinterError(f"Plugin setting 'printers' is not valid JSON: {exc}", reason="config") from None
    return _parse_printers(raw, "Plugin setting 'printers'")


def _file_printers(services: Services) -> list[dict[str, Any]]:
    path = Path(services.data_dir) / PRINTERS_FILENAME
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PrinterError(f"Could not read {PRINTERS_FILENAME}: {type(exc).__name__}.", reason="config") from None
    if not text.strip():
        return []
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise PrinterError(f"{PRINTERS_FILENAME} is not valid JSON: {exc}", reason="config") from None
    return _parse_printers(raw, PRINTERS_FILENAME)


def _load_config(services: Services) -> tuple[list[dict[str, Any]], str]:
    raw_setting = _printer_setting(services)
    if _setting_configured(raw_setting):
        return _parse_setting(raw_setting), "setting"
    path = Path(services.data_dir) / PRINTERS_FILENAME
    printers = _file_printers(services)
    return printers, ("file" if path.is_file() else "none")


def load_printers(services: Services) -> list[dict[str, Any]]:
    """Return the configured printers (setting first, then printers.json)."""
    return _load_config(services)[0]


def public_url(url: str) -> str:
    """Display form of a printer URL: no userinfo and no query string."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parts.port:
            host = f"{host}:{parts.port}"
        path = parts.path.rstrip("/")
        return urllib.parse.urlunsplit((parts.scheme, host, path, "", ""))
    except ValueError:
        return ""


def _printer_view(printer: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": printer["name"],
        "kind": printer["kind"],
        "url": public_url(printer["url"]),
        "api_key_set": bool(printer.get("api_key")),
        "verify_tls": bool(printer.get("verify_tls", True)),
    }


def list_printers(services: Services) -> dict[str, Any]:
    """Describe the configured printers without contacting them."""
    printers, source = _load_config(services)
    rows = [_printer_view(p) for p in printers]
    return {"printers": rows, "count": len(rows), "source": source}


def _save_printers_file(services: Services, printers: list[dict[str, Any]]) -> Path:
    data_dir = Path(services.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / PRINTERS_FILENAME
    encoded = json.dumps(printers, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".printers-", suffix=".tmp", dir=str(data_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
        os.chmod(path, 0o600)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def _refuse_when_setting_overrides(services: Services) -> None:
    if _setting_configured(_printer_setting(services)):
        raise PrinterError(
            "The plugin setting 'printers' overrides printers.json; edit that setting "
            "(or clear it with `eva config set --force plugins.entries.printers.settings.printers ''`) "
            "before using add or remove.",
            reason="config",
        )


def add_printer(
    services: Services,
    *,
    name: str,
    kind: str,
    url: str,
    api_key: str = "",
    verify_tls: bool = True,
) -> dict[str, Any]:
    """Add or replace a printer in printers.json (mode 0600)."""
    _refuse_when_setting_overrides(services)
    normalized = _normalize_printer(
        {"name": name, "kind": kind, "url": url, "api_key": api_key, "verify_tls": verify_tls},
        0,
        set(),
    )
    printers = _file_printers(services)
    folded = normalized["name"].casefold()
    replaced = False
    for index, existing in enumerate(printers):
        if existing["name"].casefold() == folded:
            printers[index] = normalized
            replaced = True
            break
    if not replaced:
        printers.append(normalized)
    path = _save_printers_file(services, printers)
    return {
        "printer": _printer_view(normalized),
        "count": len(printers),
        "replaced": replaced,
        "path": str(path),
    }


def remove_printer(services: Services, name: str) -> dict[str, Any]:
    """Remove a printer from printers.json; returns the removed row."""
    _refuse_when_setting_overrides(services)
    if not isinstance(name, str) or not name.strip():
        raise PrinterError("name must be a non-empty printer name.", reason="invalid_arguments")
    folded = name.strip().casefold()
    printers = _file_printers(services)
    removed = None
    remaining = []
    for existing in printers:
        if existing["name"].casefold() == folded and removed is None:
            removed = existing
        else:
            remaining.append(existing)
    if removed is None:
        names = ", ".join(p["name"] for p in printers) or "(none)"
        raise PrinterError(f"No printer named '{name.strip()}' is configured in {PRINTERS_FILENAME} (configured: {names}).", reason="not_found")
    path = _save_printers_file(services, remaining)
    return {"removed": _printer_view(removed), "count": len(remaining), "path": str(path)}


def resolve_printer(services: Services, name: str | None = None) -> dict[str, Any]:
    """Select one configured printer by name, or the only one when name is omitted."""
    printers = load_printers(services)
    names = ", ".join(p["name"] for p in printers)
    if not printers:
        raise PrinterError(
            "No printers are configured. Add one with `eva printers add NAME --kind "
            "octoprint|moonraker --url URL --api-key-stdin` or write printers.json in the "
            "plugin data directory.",
            reason="config",
        )
    if name is not None and str(name).strip():
        wanted = str(name).strip().casefold()
        for printer in printers:
            if printer["name"].casefold() == wanted:
                return printer
        raise PrinterError(f"Unknown printer '{str(name).strip()}'. Configured printers: {names}.", reason="not_found")
    if len(printers) == 1:
        return printers[0]
    raise PrinterError(f"Multiple printers are configured; pass a printer name (one of: {names}).", reason="invalid_arguments")


# ── URL building and small value helpers ──────────────────────────────────────


def join_url(base: str, path: str, query: str | Mapping[str, Any] | None = None) -> str:
    """Append an API path to a printer base URL, keeping any existing path prefix and query.

    ``base`` may include a path prefix (``http://host/octoprint``) or a query token
    (some shared-connection URLs do).  ``query`` is either an already encoded string
    (Moonraker's bare object query) or a mapping encoded with ``urlencode``.
    """
    parts = urllib.parse.urlsplit(base)
    base_path = parts.path.rstrip("/")
    relative = path if path.startswith("/") else f"/{path}" if path else ""
    full_path = f"{base_path}{relative}" or "/"
    if isinstance(query, str):
        extra = query.lstrip("?&")
    elif query:
        extra = urllib.parse.urlencode(
            [(str(key), str(value)) for key, value in query.items() if value is not None]
        )
    else:
        extra = ""
    final_query = "&".join(part for part in (parts.query, extra) if part)
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc, full_path, final_query, ""))


def _num(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _iso(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError):
            return str(value)
    if isinstance(value, str) and value.strip():
        return value
    return None


def _decode_json(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None


def _error_detail(payload: Any, raw: bytes, api_key: str) -> str:
    detail = ""
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping):
            detail = str(error.get("message") or error.get("code") or "")
        elif isinstance(error, str):
            detail = error
        elif payload.get("message"):
            detail = str(payload.get("message"))
    if not detail and raw:
        text = raw.decode("utf-8", "replace").strip()
        if text and not text.startswith("<"):
            detail = text
    detail = " ".join(detail.split())
    if api_key:
        detail = detail.replace(api_key, "[redacted]")
    if len(detail) > 240:
        detail = detail[:239] + "…"
    return detail


def _timeout_seconds(services: Services) -> float:
    try:
        raw = services.settings.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    except Exception:
        return DEFAULT_TIMEOUT_SECONDS
    if isinstance(raw, bool):
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    if not MIN_TIMEOUT_SECONDS <= value <= MAX_TIMEOUT_SECONDS:
        return DEFAULT_TIMEOUT_SECONDS
    return value


# ── transport ──────────────────────────────────────────────────────────────────


class PrinterClient:
    """One configured printer.  Build a fresh client per call; it holds no state."""

    def __init__(self, services: Services, printer: Mapping[str, Any], *, timeout: float | None = None) -> None:
        self.services = services
        self.printer = dict(printer)
        self.name = str(printer["name"])
        self.kind = str(printer["kind"])
        self.base_url = str(printer["url"])
        self.api_key = str(printer.get("api_key") or "")
        self.verify_tls = bool(printer.get("verify_tls", True))
        self.timeout = _timeout_seconds(services) if timeout is None else float(timeout)

    def request(
        self,
        method: str,
        path: str,
        *,
        query: str | Mapping[str, Any] | None = None,
        body: Any = None,
        allow_status: tuple[int, ...] = (),
    ) -> Any:
        """Send one API request and return the decoded JSON payload."""
        url = join_url(self.base_url, path, query)
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        scheme = urllib.parse.urlsplit(url).scheme.lower()
        status, raw = self._send(method, url, headers, body, scheme)
        payload = _decode_json(raw)
        if status in (401, 403):
            raise PrinterError(
                f"Authentication failed for printer '{self.name}' (HTTP {status}); check its api_key.",
                reason="auth",
            )
        if not 200 <= status < 300 and status not in allow_status:
            detail = _error_detail(payload, raw, self.api_key)
            message = f"Printer '{self.name}' ({public_url(self.base_url)}) returned HTTP {status}"
            if detail:
                message = f"{message}: {detail}"
            raise PrinterError(message, reason="http")
        return payload

    def _send(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: Any,
        scheme: str,
    ) -> tuple[int, bytes]:
        if not self.verify_tls and scheme == "https":
            return self._send_direct(method, url, headers, body)
        http = getattr(self.services, "http", None)
        if http is None:
            raise PrinterError("Eva's HTTP service is unavailable; cannot contact the printer.", reason="error")
        try:
            response = http.request(method, url, headers=headers, json=body, timeout=self.timeout)
        except HttpError as exc:
            raise self._wrap_http_error(exc) from None
        raw = getattr(response, "body", b"")
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raw = b""
        return int(getattr(response, "status", 0)), bytes(raw)

    def _send_direct(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: Any,
    ) -> tuple[int, bytes]:
        policy = getattr(self.services, "policy", None)
        if policy is not None:
            try:
                refusal = policy.check_fetch(url)
            except Exception as exc:  # noqa: BLE001 - fail closed when policy cannot be evaluated
                raise PrinterError(
                    f"Eva's network policy could not be checked ({type(exc).__name__}); refusing the direct request.",
                    reason="refused",
                ) from None
            if refusal:
                lowered = str(refusal).lower()
                if "private" in lowered or "not public" in lowered:
                    raise PrinterError(
                        f"Eva's network policy refused {public_url(self.base_url)}: {refusal}. {_PRIVATE_HINT}",
                        reason="refused",
                    )
                raise PrinterError(
                    f"Eva's network policy refused {public_url(self.base_url)}: {refusal}",
                    reason="refused",
                )
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers = {**headers, "Content-Type": "application/json"}
        try:
            status, _headers, raw = direct_http.request(
                method,
                url,
                headers=headers,
                body=payload,
                timeout=self.timeout,
                verify_tls=self.verify_tls,
            )
        except direct_http.DirectRequestError as exc:
            raise PrinterError(
                f"Could not reach printer '{self.name}' at {public_url(self.base_url)} ({exc}).",
                reason="network",
            ) from None
        return int(status), bytes(raw)

    def _wrap_http_error(self, exc: HttpError) -> PrinterError:
        message = str(exc) or type(exc).__name__
        lowered = message.lower()
        host = public_url(self.base_url)
        if "private" in lowered or "not public" in lowered:
            return PrinterError(
                f"Eva's network policy refused {host} ({message}). {_PRIVATE_HINT}",
                reason="refused",
            )
        if getattr(exc, "reason", "") == "refused":
            return PrinterError(f"Request to printer '{self.name}' at {host} was refused: {message}", reason="refused")
        return PrinterError(f"Could not reach printer '{self.name}' at {host}: {message}", reason="network")


# ── OctoPrint dialect ──────────────────────────────────────────────────────────


def _normalize_octoprint_state(raw_state: Any) -> tuple[str, str | None]:
    text = raw_state.strip() if isinstance(raw_state, str) else ""
    if not text:
        return "unknown", None
    return OCTOPRINT_STATE_MAP.get(text.lower(), "unknown"), text


def _octoprint_temperatures(source: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"hotend": None, "bed": None, "chamber": None}
    if not isinstance(source, Mapping):
        return result
    temps = source.get("temperature")
    if not isinstance(temps, Mapping):
        return result

    def reading(key: str | None) -> dict[str, Any] | None:
        if not key:
            return None
        entry = temps.get(key)
        if not isinstance(entry, Mapping):
            return None
        return {"actual": _num(entry.get("actual")), "target": _num(entry.get("target"))}

    hotend_key: str | None = None
    if "tool0" in temps:
        hotend_key = "tool0"
    else:
        hotend_key = next((str(k) for k in temps if str(k).startswith("tool")), None)
    result["hotend"] = reading(hotend_key)
    result["bed"] = reading("bed")
    result["chamber"] = reading("chamber")
    return result


def _octoprint_status(client: PrinterClient) -> dict[str, Any]:
    job_payload = client.request("GET", "/api/job")
    job_data = job_payload if isinstance(job_payload, Mapping) else {}
    printer_payload = client.request("GET", "/api/printer", allow_status=(409,))
    notes: list[str] = []
    temp_source: Any = None
    if isinstance(printer_payload, Mapping) and isinstance(printer_payload.get("temperature"), Mapping):
        temp_source = printer_payload
    else:
        detail = ""
        if isinstance(printer_payload, Mapping):
            error = printer_payload.get("error")
            if isinstance(error, str) and error.strip():
                detail = error.strip()
            elif isinstance(printer_payload.get("message"), str):
                detail = str(printer_payload["message"]).strip()
        notes.append(detail or "Printer temperatures are unavailable (printer not operational).")

    state, raw_state = _normalize_octoprint_state(job_data.get("state"))
    job_info = job_data.get("job") if isinstance(job_data.get("job"), Mapping) else {}
    file_info = job_info.get("file") if isinstance(job_info.get("file"), Mapping) else {}
    progress = job_data.get("progress") if isinstance(job_data.get("progress"), Mapping) else {}

    raw_path = file_info.get("path") or file_info.get("name")
    raw_name = file_info.get("display") or file_info.get("name") or raw_path
    job = {
        "file": raw_path if isinstance(raw_path, str) and raw_path else None,
        "name": raw_name if isinstance(raw_name, str) and raw_name else None,
        "progress_pct": _num(progress.get("completion")),
        "elapsed_seconds": _num(progress.get("printTime")),
        "remaining_seconds": _num(progress.get("printTimeLeft")),
        "estimated_seconds": _num(job_info.get("estimatedPrintTime")),
    }
    error_text = job_data.get("error")
    state_detail = error_text.strip() if isinstance(error_text, str) and error_text.strip() else None
    return {
        "printer": client.name,
        "kind": "octoprint",
        "url": public_url(client.base_url),
        "state": state,
        "raw_state": raw_state,
        "state_detail": state_detail,
        "job": job,
        "temperatures": _octoprint_temperatures(temp_source),
        "notes": notes,
    }


def _validate_location(location: Any) -> str:
    loc = str(location or "").strip()
    if not loc or not _LOCATION_RE.fullmatch(loc):
        raise PrinterError(
            "location must be a simple storage name such as 'local' or 'sdcard'.",
            reason="invalid_arguments",
        )
    return loc


def _octoprint_files(client: PrinterClient, location: Any) -> dict[str, Any]:
    loc = _validate_location(location)
    payload = client.request(
        "GET", f"/api/files/{urllib.parse.quote(loc, safe='')}", query={"recursive": "true"}
    )
    if not isinstance(payload, Mapping) or not isinstance(payload.get("files"), list):
        raise PrinterError(f"Printer '{client.name}' returned an unexpected file list.", reason="http")
    rows = []
    for item in payload["files"]:
        if not isinstance(item, Mapping):
            continue
        path = item.get("path") or item.get("name")
        if not isinstance(path, str) or not path:
            continue
        name = item.get("name") or path.rsplit("/", 1)[-1]
        display = item.get("display")
        rows.append(
            {
                "name": str(name),
                "path": path,
                "display": display if isinstance(display, str) and display else str(name),
                "size": _num(item.get("size")),
                "modified": _iso(item.get("date")),
                "type": item.get("type") if isinstance(item.get("type"), str) else "file",
                "origin": item.get("origin") if isinstance(item.get("origin"), str) else loc,
            }
        )
    rows.sort(key=lambda row: row["path"].casefold())
    return {
        "printer": client.name,
        "kind": "octoprint",
        "location": loc,
        "files": rows,
        "count": len(rows),
        "free": _num(payload.get("free")),
        "total": _num(payload.get("total")),
    }


# ── Moonraker dialect ──────────────────────────────────────────────────────────


def _normalize_moonraker_state(
    klippy_state: str | None,
    connected: Any,
    webhooks_state: str | None,
    print_state: str | None,
) -> str:
    klippy = (klippy_state or "").strip().lower()
    webhooks = (webhooks_state or "").strip().lower()
    if klippy in ("error", "shutdown") or webhooks in ("error", "shutdown"):
        return "error"
    if klippy == "startup" or webhooks == "startup":
        return "starting"
    if klippy == "disconnected" or connected is False:
        return "offline"
    if klippy and klippy not in ("ready",):
        return "unknown"
    printed = (print_state or "").strip().lower()
    if printed in MOONRAKER_PRINT_STATE_MAP:
        return MOONRAKER_PRINT_STATE_MAP[printed]
    if not printed:
        return "idle"
    return "unknown"


def _moonraker_reading(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, Mapping):
        return None
    return {"actual": _num(entry.get("temperature")), "target": _num(entry.get("target"))}


def _moonraker_status(client: PrinterClient) -> dict[str, Any]:
    info_payload = client.request("GET", "/printer/info")
    info = info_payload.get("result") if isinstance(info_payload, Mapping) else None
    if not isinstance(info, Mapping):
        info = {}
    klippy_state = str(info.get("klippy_state") or "").strip().lower()
    connected = info.get("klippy_connected")
    state_message = info.get("state_message") if isinstance(info.get("state_message"), str) else None

    notes: list[str] = []
    status_data: Mapping[str, Any] = {}
    print_state_raw: str | None = None
    webhooks_state = ""
    klippy_not_ready = connected is False or klippy_state in {"error", "shutdown", "disconnected", "startup"}
    if not klippy_not_ready:
        query = "webhooks&print_stats&virtual_sdcard&display_status&extruder&heater_bed"
        objects_payload = client.request("GET", "/printer/objects/query", query=query)
        result = objects_payload.get("result") if isinstance(objects_payload, Mapping) else None
        raw_status = result.get("status") if isinstance(result, Mapping) else None
        if isinstance(raw_status, Mapping):
            status_data = raw_status
        webhooks = status_data.get("webhooks")
        if isinstance(webhooks, Mapping) and isinstance(webhooks.get("state"), str):
            webhooks_state = webhooks["state"]
        print_stats = status_data.get("print_stats")
        if isinstance(print_stats, Mapping) and isinstance(print_stats.get("state"), str):
            print_state_raw = print_stats["state"]

    state = _normalize_moonraker_state(klippy_state or None, connected, webhooks_state, print_state_raw)

    print_stats = status_data.get("print_stats") if isinstance(status_data.get("print_stats"), Mapping) else {}
    virtual_sd = status_data.get("virtual_sdcard") if isinstance(status_data.get("virtual_sdcard"), Mapping) else {}
    display = status_data.get("display_status") if isinstance(status_data.get("display_status"), Mapping) else {}

    raw_filename = print_stats.get("filename") or virtual_sd.get("file_path")
    filename = raw_filename if isinstance(raw_filename, str) and raw_filename else None
    progress = _num(virtual_sd.get("progress"))
    if progress is None:
        progress = _num(display.get("progress"))
    job = {
        "file": filename,
        "name": filename,
        "progress_pct": progress * 100 if progress is not None else None,
        "elapsed_seconds": _num(print_stats.get("print_duration")),
        "remaining_seconds": None,
        "estimated_seconds": None,
    }
    state_detail = None
    if state in ("error", "offline", "starting"):
        # `/printer/info` keeps state_message "Printer is ready" while Klipper itself is
        # shut down; prefer warnings or the Klipper state in that case.
        if state_message and "printer is ready" not in state_message.lower():
            state_detail = state_message.strip()
        warnings = info.get("warnings")
        if not state_detail and isinstance(warnings, list):
            joined = "; ".join(str(w).strip() for w in warnings if str(w).strip())
            if joined:
                state_detail = joined[:300]
        if not state_detail:
            state_detail = f"Klipper state: {klippy_state or 'unknown'}"
    elif isinstance(print_stats.get("message"), str) and print_stats["message"].strip():
        state_detail = print_stats["message"].strip()
    return {
        "printer": client.name,
        "kind": "moonraker",
        "url": public_url(client.base_url),
        "state": state,
        "raw_state": print_state_raw or (klippy_state or None),
        "state_detail": state_detail,
        "job": job,
        "temperatures": {
            "hotend": _moonraker_reading(status_data.get("extruder")),
            "bed": _moonraker_reading(status_data.get("heater_bed")),
            "chamber": None,
        },
        "notes": notes,
    }


def _moonraker_files(client: PrinterClient) -> dict[str, Any]:
    payload = client.request("GET", "/server/files/list", query={"root": "gcodes"})
    items = payload.get("result") if isinstance(payload, Mapping) else None
    if not isinstance(items, list):
        raise PrinterError(f"Printer '{client.name}' returned an unexpected file list.", reason="http")
    rows = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        path = item.get("path")
        if not isinstance(path, str) or not path:
            continue
        rows.append(
            {
                "name": path.rsplit("/", 1)[-1],
                "path": path,
                "size": _num(item.get("size")),
                "modified": _iso(item.get("modified")),
                "type": item.get("type") if isinstance(item.get("type"), str) else "file",
            }
        )
    rows.sort(key=lambda row: row["path"].casefold())
    return {
        "printer": client.name,
        "kind": "moonraker",
        "root": "gcodes",
        "files": rows,
        "count": len(rows),
    }


# ── public operations ──────────────────────────────────────────────────────────


def status(services: Services, *, printer: str | None = None) -> dict[str, Any]:
    """Return the normalised state, job and temperatures of one printer."""
    selected = resolve_printer(services, printer)
    client = PrinterClient(services, selected)
    if selected["kind"] == "octoprint":
        return _octoprint_status(client)
    return _moonraker_status(client)


def files(services: Services, *, printer: str | None = None, location: str = "local") -> dict[str, Any]:
    """List printable files on one printer."""
    selected = resolve_printer(services, printer)
    client = PrinterClient(services, selected)
    if selected["kind"] == "octoprint":
        return _octoprint_files(client, location)
    return _moonraker_files(client)


def _validate_file_path(value: Any) -> str:
    if not isinstance(value, str):
        raise PrinterError("file must be a string path.", reason="invalid_arguments")
    path = value.strip()
    if not path:
        raise PrinterError("file must be a non-empty path.", reason="invalid_arguments")
    if any(ch in path for ch in ("\x00", "\n", "\r")):
        raise PrinterError("file must not contain control characters.", reason="invalid_arguments")
    if path.startswith("/") or path.endswith("/") or "\\" in path:
        raise PrinterError("file must be a relative path using forward slashes, e.g. 'parts/bracket.gcode'.", reason="invalid_arguments")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise PrinterError("file must not contain empty, '.' or '..' path segments.", reason="invalid_arguments")
    return path


def start_print(
    services: Services,
    file: str,
    *,
    printer: str | None = None,
    location: str = "local",
) -> dict[str, Any]:
    """Start printing a file already present on the printer."""
    file_path = _validate_file_path(file)
    selected = resolve_printer(services, printer)
    client = PrinterClient(services, selected)
    if selected["kind"] == "octoprint":
        loc = _validate_location(location)
        quoted = urllib.parse.quote(file_path, safe="/")
        client.request(
            "POST",
            f"/api/files/{urllib.parse.quote(loc, safe='')}/{quoted}",
            body={"command": "select", "print": True},
        )
        return {
            "ok": True,
            "printer": client.name,
            "kind": "octoprint",
            "action": "start",
            "file": file_path,
            "location": loc,
        }
    client.request("POST", "/printer/print/start", query={"filename": file_path})
    return {
        "ok": True,
        "printer": client.name,
        "kind": "moonraker",
        "action": "start",
        "file": file_path,
        "root": "gcodes",
    }


_JOB_ACTIONS = ("pause", "resume", "cancel")


def job_action(services: Services, action: str, *, printer: str | None = None) -> dict[str, Any]:
    """Pause, resume or cancel the current print."""
    if action not in _JOB_ACTIONS:
        raise PrinterError(f"action must be one of: {', '.join(_JOB_ACTIONS)}.", reason="invalid_arguments")
    selected = resolve_printer(services, printer)
    client = PrinterClient(services, selected)
    if selected["kind"] == "octoprint":
        bodies = {
            "pause": {"command": "pause", "action": "pause"},
            "resume": {"command": "pause", "action": "resume"},
            "cancel": {"command": "cancel"},
        }
        client.request("POST", "/api/job", body=bodies[action])
    else:
        endpoints = {
            "pause": "/printer/print/pause",
            "resume": "/printer/print/resume",
            "cancel": "/printer/print/cancel",
        }
        client.request("POST", endpoints[action])
    return {"ok": True, "printer": client.name, "kind": client.kind, "action": action}


def pause(services: Services, *, printer: str | None = None) -> dict[str, Any]:
    return job_action(services, "pause", printer=printer)


def resume(services: Services, *, printer: str | None = None) -> dict[str, Any]:
    return job_action(services, "resume", printer=printer)


def cancel(services: Services, *, printer: str | None = None) -> dict[str, Any]:
    return job_action(services, "cancel", printer=printer)


def _validate_temperature(value: Any, label: str, maximum: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise PrinterError(f"{label} must be an integer temperature in Celsius.", reason="invalid_arguments")
    if not 0 <= value <= maximum:
        raise PrinterError(f"{label} must be between 0 and {maximum} °C.", reason="invalid_arguments")
    return value


def preheat(
    services: Services,
    *,
    hotend: int | None = None,
    bed: int | None = None,
    printer: str | None = None,
) -> dict[str, Any]:
    """Set hotend and/or bed target temperatures without waiting for them."""
    hot = _validate_temperature(hotend, "hotend", MAX_HOTEND_TEMP)
    bed_temp = _validate_temperature(bed, "bed", MAX_BED_TEMP)
    if hot is None and bed_temp is None:
        raise PrinterError("Give a hotend temperature, a bed temperature, or both.", reason="invalid_arguments")
    selected = resolve_printer(services, printer)
    client = PrinterClient(services, selected)
    targets: dict[str, int] = {}
    if selected["kind"] == "octoprint":
        if hot is not None:
            client.request(
                "POST",
                "/api/printer/tool",
                body={"command": "target", "targets": {"tool0": hot}},
            )
            targets["hotend"] = hot
        if bed_temp is not None:
            client.request(
                "POST",
                "/api/printer/bed",
                body={"command": "target", "target": bed_temp},
            )
            targets["bed"] = bed_temp
    else:
        lines = []
        if hot is not None:
            lines.append(f"M104 S{hot}")
            targets["hotend"] = hot
        if bed_temp is not None:
            lines.append(f"M140 S{bed_temp}")
            targets["bed"] = bed_temp
        client.request("POST", "/printer/gcode/script", body={"script": "\n".join(lines)})
    return {
        "ok": True,
        "printer": client.name,
        "kind": client.kind,
        "action": "preheat",
        "targets": targets,
    }


def send_gcode(services: Services, gcode: str, *, printer: str | None = None) -> dict[str, Any]:
    """Send raw G-code lines to the printer."""
    if not isinstance(gcode, str):
        raise PrinterError("gcode must be a string.", reason="invalid_arguments")
    if "\x00" in gcode:
        raise PrinterError("gcode must not contain NUL bytes.", reason="invalid_arguments")
    lines = [line.strip() for line in gcode.splitlines() if line.strip()]
    if not lines:
        raise PrinterError("gcode is empty.", reason="invalid_arguments")
    if len(lines) > MAX_GCODE_LINES:
        raise PrinterError(f"gcode has {len(lines)} lines; the limit is {MAX_GCODE_LINES}.", reason="invalid_arguments")
    total_chars = sum(len(line) for line in lines)
    if total_chars > MAX_GCODE_CHARS:
        raise PrinterError(
            f"gcode is {total_chars} characters; the limit is {MAX_GCODE_CHARS}.",
            reason="invalid_arguments",
        )
    selected = resolve_printer(services, printer)
    client = PrinterClient(services, selected)
    if selected["kind"] == "octoprint":
        client.request("POST", "/api/printer/command", body={"commands": lines})
    else:
        client.request("POST", "/printer/gcode/script", body={"script": "\n".join(lines)})
    return {
        "ok": True,
        "printer": client.name,
        "kind": client.kind,
        "action": "gcode",
        "lines": lines,
    }
