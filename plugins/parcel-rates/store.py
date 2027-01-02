"""EasyPost rate quotes and address verification for the parcel-rates plugin.

Read-only HTTPS requests to ``https://api.easypost.com/v2`` (HTTP Basic auth with the API key
as username and a blank password) using only the Python standard library. The plugin creates
shipments for rate quotes (POST /v2/shipments) and verifies addresses (POST /v2/addresses
with ``verify=true``); it never buys labels, postage or insurance and stores nothing.

API keys come from the ``easypost_api_key`` plugin setting or ``EASYPOST_API_KEY`` in the
profile ``.env`` and are never logged, returned or included in error messages.
"""
from __future__ import annotations

import base64
import json
import math
import os
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping

PLUGIN_NAME = "parcel-rates"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "parcel-rates"
USER_AGENT = "EvaParcelRates/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"

API_BASE = "https://api.easypost.com/v2"
SHIPMENTS_URL = f"{API_BASE}/shipments"
ADDRESSES_URL = f"{API_BASE}/addresses"

MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT = 20
MIN_TIMEOUT = 5
MAX_TIMEOUT = 120
DEFAULT_RATE_LIMIT = 25
MAX_RATE_LIMIT = 50
MAX_CARRIERS = 10

MAX_WEIGHT_OZ = 8000.0  # 500 lb
MAX_WEIGHT_LB = 500.0
MAX_DIMENSION_IN = 108.0
MAX_PREDEFINED_PACKAGE_CHARS = 40
DEFAULT_COUNTRY = "US"
ALLOWED_COUNTRIES = ("US", "CA")

FIELD_MAX = {
    "name": 100,
    "company": 100,
    "street1": 120,
    "street2": 120,
    "city": 60,
    "state": 40,
    "zip": 20,
    "phone": 30,
}
ADDRESS_FIELDS = (
    "name",
    "company",
    "street1",
    "street2",
    "city",
    "state",
    "zip",
    "country",
    "phone",
)
REQUIRED_ADDRESS_FIELDS = ("street1", "city", "state", "zip")
# Phone formatting normalization by EasyPost is not a correction worth flagging.
COMPARE_ADDRESS_FIELDS = (
    "name",
    "company",
    "street1",
    "street2",
    "city",
    "state",
    "zip",
    "country",
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "easypost_api_key": "",
    "request_timeout_seconds": DEFAULT_TIMEOUT,
    "default_rate_limit": DEFAULT_RATE_LIMIT,
}

# A fetcher takes (method, url, headers, body, timeout) and returns (status_code, body_bytes).
Fetcher = Callable[[str, str, dict[str, str], bytes, float], tuple[int, bytes]]


class ParcelError(RuntimeError):
    """An expected failure reported to the model as a ToolError (or a CLI ✗ line)."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
        upstream_code: str | None = None,
        field: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.upstream_code = upstream_code
        self.field = field


# ── small helpers ─────────────────────────────────────────────────────────────


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _money(value: Any) -> float | None:
    number = _as_float(value)
    if number is None or number < 0:
        return None
    return round(number, 2)


def _scrub(text: str | None, secret: str) -> str | None:
    """Never let the API key survive in a message, even if upstream echoes it."""
    if text and secret:
        return text.replace(secret, "[REDACTED]")
    return text


def _upstream_error(data: Any) -> tuple[str | None, str | None, str | None]:
    """Extract ``(code, message, field)`` from an EasyPost error body."""
    if not isinstance(data, Mapping):
        return None, None, None
    err = data.get("error")
    if not isinstance(err, Mapping):
        return None, _text(data.get("message")), None
    code = _text(err.get("code"))
    message = _text(err.get("message"))
    field = None
    extras: list[str] = []
    items = err.get("errors")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, Mapping):
                msg = _text(item.get("message")) or _text(item.get("code"))
                fld = _text(item.get("field"))
                if fld and field is None:
                    field = fld
                if msg:
                    extras.append(msg)
            elif isinstance(item, str) and item.strip():
                extras.append(item.strip())
    if extras:
        joined = "; ".join(extras)
        message = f"{message} {joined}" if message else joined
    return code, message, field


def _messages(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Normalize EasyPost's top-level ``messages`` array."""
    out: list[dict[str, Any]] = []
    raw = data.get("messages")
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, Mapping):
            entry = {
                "carrier": _text(item.get("carrier")),
                "type": _text(item.get("type")),
                "message": _text(item.get("message")),
            }
            if any(value is not None for value in entry.values()):
                out.append(entry)
        elif isinstance(item, str) and item.strip():
            out.append({"carrier": None, "type": None, "message": item.strip()})
    return out


def _with_detail(message: str, detail: str | None) -> str:
    return f"{message} {detail}" if detail else message


# ── standard-library transport ────────────────────────────────────────────────


def _urlopen_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: float,
) -> tuple[int, bytes]:
    """Send one HTTPS request with stdlib urllib; non-2xx HTTP answers return (status, body)."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
            status = int(
                getattr(response, "status", None) or getattr(response, "code", None) or 200
            )
            return status, bytes(raw)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_BODY_BYTES + 1)
        except Exception:  # noqa: BLE001 - best effort error body
            raw = b""
        return int(exc.code), raw if isinstance(raw, (bytes, bytearray)) else b""
    except ParcelError:
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise ParcelError(
            f"EasyPost request failed: network error ({type(exc).__name__}).",
            reason="network_error",
        ) from exc


class ParcelStore:
    """EasyPost client and validation for rate quotes and address verification."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings and key resolution ------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULT_SETTINGS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULT_SETTINGS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001 - settings read must not break status
                continue
            if value is not None:
                out[key] = value
        return out

    def _timeout(self) -> float:
        raw = _as_float(self._settings.get("request_timeout_seconds"))
        value = int(raw) if raw is not None else DEFAULT_TIMEOUT
        return float(max(MIN_TIMEOUT, min(MAX_TIMEOUT, value)))

    def _default_limit(self) -> int:
        raw = _as_float(self._settings.get("default_rate_limit"))
        value = (
            int(raw)
            if raw is not None and float(raw).is_integer()
            else DEFAULT_RATE_LIMIT
        )
        return max(1, min(MAX_RATE_LIMIT, value))

    def _resolve_key(self) -> tuple[str, str | None]:
        """Return ``(key, source)`` from the plugin setting first, then the profile env."""
        setting = str(self._settings.get("easypost_api_key") or "").strip()
        if setting:
            return setting, "settings"
        secret = None
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            try:
                secret = secrets.get("EASYPOST_API_KEY")
            except Exception:  # noqa: BLE001 - undeclared/unavailable secret store
                secret = None
        if not secret:
            secret = os.environ.get("EASYPOST_API_KEY")
        text = str(secret or "").strip()
        if text:
            return text, "env"
        return "", None

    def _require_key(self) -> str:
        key, _source = self._resolve_key()
        if not key:
            raise ParcelError(
                "EasyPost API key not configured. Set EASYPOST_API_KEY in the profile .env "
                "(for example with `eva config set EASYPOST_API_KEY <key>`) or the "
                "easypost_api_key plugin setting.",
                reason="missing_api_key",
            )
        return key

    # -- HTTP ------------------------------------------------------------------

    def _send(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout: float,
    ) -> tuple[int, bytes]:
        if self._fetcher is not None:
            try:
                status, raw = self._fetcher(method, url, headers, body, timeout)
                return int(status), bytes(raw or b"")
            except ParcelError:
                raise
            except urllib.error.HTTPError as exc:
                try:
                    raw = exc.read(MAX_BODY_BYTES + 1)
                except Exception:  # noqa: BLE001 - best effort error body
                    raw = b""
                return int(exc.code), raw if isinstance(raw, (bytes, bytearray)) else b""
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise ParcelError(
                    f"EasyPost request failed: network error ({type(exc).__name__}).",
                    reason="network_error",
                ) from exc
        return _urlopen_request(method, url, headers, body, timeout)

    def _post(self, url: str, payload: dict[str, Any], key: str) -> dict[str, Any]:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        token = base64.b64encode(f"{key}:".encode("utf-8")).decode("ascii")
        headers = {
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        status, raw = self._send("POST", url, headers, body, self._timeout())
        if len(raw) > MAX_BODY_BYTES:
            raise ParcelError(
                "EasyPost response was too large.",
                reason="invalid_response",
                status=status,
            )
        data: Any = None
        try:
            if raw:
                data = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            data = None
        if 200 <= status < 300:
            if not isinstance(data, dict):
                raise ParcelError(
                    f"EasyPost returned an unexpected response (HTTP {status}).",
                    reason="invalid_response",
                    status=status,
                )
            return data
        code, message, field = _upstream_error(data if isinstance(data, dict) else None)
        code = _scrub(code, key)
        message = _scrub(message, key)
        field = _scrub(field, key)
        detail = message or None
        if status in (401, 403):
            text = f"EasyPost rejected the API key (HTTP {status})."
            if detail:
                text += f" {detail}"
            text += " Check easypost_api_key or EASYPOST_API_KEY."
            raise ParcelError(
                text,
                reason="auth_failed",
                status=status,
                upstream_code=code,
                field=field,
            )
        if status == 402:
            raise ParcelError(
                _with_detail("EasyPost payment required (HTTP 402).", detail),
                reason="payment_required",
                status=status,
                upstream_code=code,
                field=field,
            )
        if status == 404:
            raise ParcelError(
                _with_detail("EasyPost resource not found (HTTP 404).", detail),
                reason="not_found",
                status=status,
                upstream_code=code,
                field=field,
            )
        if status == 429:
            text = _with_detail("EasyPost rate limit reached (HTTP 429).", detail)
            raise ParcelError(
                _with_detail(text, "Try again later."),
                reason="rate_limited",
                status=status,
                upstream_code=code,
                field=field,
            )
        if status >= 500:
            text = _with_detail(f"EasyPost is unavailable (HTTP {status}).", detail)
            raise ParcelError(
                _with_detail(text, "Try again later."),
                reason="upstream_unavailable",
                status=status,
                upstream_code=code,
                field=field,
            )
        if status in (400, 422):
            summary = detail or code or "request was rejected"
            prefix = f"{code}: " if code and code not in summary else ""
            raise ParcelError(
                f"EasyPost rejected the request (HTTP {status}): {prefix}{summary}",
                reason="rejected",
                status=status,
                upstream_code=code,
                field=field,
            )
        raise ParcelError(
            _with_detail(f"EasyPost returned HTTP {status}.", detail),
            reason="http_error",
            status=status,
            upstream_code=code,
            field=field,
        )

    # -- validation ------------------------------------------------------------

    def prepare_address(self, label: str, raw: Any) -> dict[str, str]:
        if not isinstance(raw, Mapping):
            raise ParcelError(
                f"{label} address is required.",
                reason="invalid_address",
                field=label,
            )
        cleaned: dict[str, str] = {}
        for field in ADDRESS_FIELDS:
            value = raw.get(field)
            if value is None:
                continue
            text = " ".join(str(value).split())
            if not text:
                continue
            if field == "country":
                text = text.upper()
            cleaned[field] = text
        cleaned.setdefault("country", DEFAULT_COUNTRY)
        for field in REQUIRED_ADDRESS_FIELDS:
            if not cleaned.get(field):
                raise ParcelError(
                    f"{label}.{field} is required.",
                    reason="invalid_address",
                    field=f"{label}.{field}",
                )
        country = cleaned["country"]
        if country not in ALLOWED_COUNTRIES:
            raise ParcelError(
                f"{label}.country must be US or CA (got {country!r}).",
                reason="invalid_address",
                field=f"{label}.country",
            )
        for field, limit in FIELD_MAX.items():
            value = cleaned.get(field)
            if value and len(value) > limit:
                raise ParcelError(
                    f"{label}.{field} is {len(value)} characters; the limit is {limit}.",
                    reason="invalid_address",
                    field=f"{label}.{field}",
                )
        return cleaned

    def prepare_parcel(self, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise ParcelError("parcel is required.", reason="invalid_parcel", field="parcel")
        weight = _as_float(raw.get("weight_oz"))
        if weight is None or weight <= 0:
            raise ParcelError(
                "parcel.weight_oz must be a number greater than 0.",
                reason="invalid_weight",
                field="parcel.weight_oz",
            )
        if weight > MAX_WEIGHT_OZ:
            raise ParcelError(
                f"parcel.weight_oz must not exceed 8000 oz (500 lb); got {weight:g} oz.",
                reason="invalid_weight",
                field="parcel.weight_oz",
            )
        parcel: dict[str, Any] = {"weight": round(weight, 3)}
        dims = {
            "length": raw.get("length_in"),
            "width": raw.get("width_in"),
            "height": raw.get("height_in"),
        }
        provided = [name for name, value in dims.items() if value is not None]
        if provided and len(provided) != 3:
            missing = [name for name in ("length", "width", "height") if name not in provided]
            raise ParcelError(
                "Provide all three parcel dimensions (length_in, width_in, height_in) or none; "
                f"missing: {', '.join(missing)}.",
                reason="invalid_parcel",
                field="parcel",
            )
        if len(provided) == 3:
            for name in ("length", "width", "height"):
                number = _as_float(dims[name])
                if number is None or number <= 0:
                    raise ParcelError(
                        f"parcel.{name}_in must be a number greater than 0.",
                        reason="invalid_parcel",
                        field=f"parcel.{name}_in",
                    )
                if number > MAX_DIMENSION_IN:
                    raise ParcelError(
                        f"parcel.{name}_in must not exceed {MAX_DIMENSION_IN:g} inches; got {number:g}.",
                        reason="invalid_parcel",
                        field=f"parcel.{name}_in",
                    )
                parcel[name] = round(number, 2)
        package = raw.get("predefined_package")
        if package is not None:
            text = " ".join(str(package).split())
            if text:
                if len(text) > MAX_PREDEFINED_PACKAGE_CHARS:
                    raise ParcelError(
                        "parcel.predefined_package must be at most "
                        f"{MAX_PREDEFINED_PACKAGE_CHARS} characters.",
                        reason="invalid_parcel",
                        field="parcel.predefined_package",
                    )
                parcel["predefined_package"] = text
        return parcel

    @staticmethod
    def _carrier_filter(raw: Any) -> set[str]:
        items: list[str] = []
        if isinstance(raw, str):
            items = [part.strip() for part in raw.split(",")]
        elif isinstance(raw, (list, tuple)):
            for entry in raw:
                if isinstance(entry, str):
                    items.extend(part.strip() for part in entry.split(","))
        out: set[str] = set()
        for item in items:
            if not item:
                continue
            if len(item) > 40:
                raise ParcelError(
                    "Carrier names must be at most 40 characters.",
                    reason="invalid_carrier",
                    field="carriers",
                )
            out.add(item.casefold())
        if len(out) > MAX_CARRIERS:
            raise ParcelError(
                f"At most {MAX_CARRIERS} carriers can be filtered.",
                reason="invalid_carrier",
                field="carriers",
            )
        return out

    def _rate_limit(self, raw: Any) -> int:
        if raw is None:
            return self._default_limit()
        number = _as_float(raw)
        if number is None or not number.is_integer():
            return self._default_limit()
        return max(1, min(MAX_RATE_LIMIT, int(number)))

    # -- rate quote ------------------------------------------------------------

    def rate_quote(self, params: Mapping[str, Any]) -> dict[str, Any]:
        key = self._require_key()
        from_address = self.prepare_address("from", params.get("from"))
        to_address = self.prepare_address("to", params.get("to"))
        parcel = self.prepare_parcel(params.get("parcel"))
        carriers = self._carrier_filter(params.get("carriers"))
        limit = self._rate_limit(params.get("limit"))
        payload = {
            "shipment": {
                "to_address": to_address,
                "from_address": from_address,
                "parcel": parcel,
            }
        }
        data = self._post(SHIPMENTS_URL, payload, key)
        return self._normalize_shipment(data, parcel, carriers, limit)

    def _normalize_shipment(
        self,
        data: Mapping[str, Any],
        parcel: Mapping[str, Any],
        carriers: set[str],
        limit: int,
    ) -> dict[str, Any]:
        shipment_id = _text(data.get("id"))
        raw_rates = data.get("rates")
        raw_rates = raw_rates if isinstance(raw_rates, list) else []
        normalized: list[dict[str, Any]] = []
        skipped = 0
        valid = 0
        for item in raw_rates:
            if not isinstance(item, Mapping):
                skipped += 1
                continue
            carrier = _text(item.get("carrier"))
            service = _text(item.get("service"))
            amount = _money(item.get("rate"))
            if not carrier or not service or amount is None:
                skipped += 1
                continue
            valid += 1
            if carriers and carrier.casefold() not in carriers:
                continue
            currency = (_text(item.get("currency")) or "USD").upper()
            days = _as_int(item.get("est_delivery_days"))
            if days is None:
                days = _as_int(item.get("delivery_days"))
            normalized.append(
                {
                    "carrier": carrier,
                    "service": service,
                    "rate": amount,
                    "currency": currency,
                    "est_delivery_days": days,
                    "shipment_id": _text(item.get("shipment_id")) or shipment_id,
                }
            )
        normalized.sort(
            key=lambda row: (
                row["rate"],
                row["carrier"].casefold(),
                row["service"].casefold(),
            )
        )
        shown = normalized[:limit]
        parcel_summary: dict[str, Any] = {
            "weight_oz": parcel.get("weight"),
            "weight_lb": round(float(parcel.get("weight") or 0.0) / 16.0, 4),
        }
        for key in ("length", "width", "height", "predefined_package"):
            if key in parcel:
                parcel_summary[key] = parcel[key]
        result: dict[str, Any] = {
            "ok": True,
            "shipment_id": shipment_id,
            "mode": _text(data.get("mode")),
            "rates": shown,
            "rate_count": len(shown),
            "matched_rate_count": len(normalized),
            "total_rate_count": len(raw_rates),
            "skipped_rate_count": skipped,
            "limit": limit,
            "carrier_filter": sorted(carriers),
            "parcel": parcel_summary,
            "messages": _messages(data),
            "note": (
                "Rate quotes only — no label, postage or insurance was purchased and nothing "
                "was charged by this plugin."
            ),
        }
        if not normalized:
            if valid:
                result["hint"] = (
                    "Rates exist but the carrier filter matched none; remove or widen the "
                    "carriers filter."
                )
            else:
                result["hint"] = (
                    "EasyPost returned no matching rates. Check that the EasyPost account has "
                    "carrier accounts enabled for this route, that dimensions are supplied when "
                    "the carrier requires them, and review any messages."
                )
        return result

    # -- address verification --------------------------------------------------

    def verify_address(self, address: Any) -> dict[str, Any]:
        key = self._require_key()
        submitted = self.prepare_address("address", address)
        data = self._post(ADDRESSES_URL, {"address": submitted, "verify": True}, key)
        return self._normalize_verification(data, submitted)

    @staticmethod
    def _verification_check(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, Mapping):
            return None
        errors: list[dict[str, Any]] = []
        items = raw.get("errors")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, Mapping):
                    errors.append(
                        {
                            "code": _text(item.get("code")),
                            "field": _text(item.get("field")),
                            "message": _text(item.get("message")),
                            "suggestion": _text(item.get("suggestion")),
                        }
                    )
                elif isinstance(item, str) and item.strip():
                    errors.append(
                        {
                            "code": None,
                            "field": None,
                            "message": item.strip(),
                            "suggestion": None,
                        }
                    )
        details = raw.get("details")
        success = raw.get("success")
        return {
            "success": success if isinstance(success, bool) else None,
            "errors": errors,
            "details": dict(details) if isinstance(details, Mapping) else {},
        }

    def _normalize_verification(
        self, data: Mapping[str, Any], submitted: Mapping[str, str]
    ) -> dict[str, Any]:
        raw_checks = data.get("verifications")
        raw_checks = raw_checks if isinstance(raw_checks, Mapping) else {}
        delivery = self._verification_check(raw_checks.get("delivery"))
        zip4 = self._verification_check(raw_checks.get("zip4"))
        deliverable = delivery.get("success") if delivery else None
        if deliverable is True:
            deliverability = "deliverable"
        elif deliverable is False:
            deliverability = "undeliverable"
        else:
            deliverability = "unknown"
        returned: dict[str, Any] = {
            "id": _text(data.get("id")),
            "residential": data.get("residential")
            if isinstance(data.get("residential"), bool)
            else None,
        }
        for field in (
            "name",
            "company",
            "street1",
            "street2",
            "city",
            "state",
            "zip",
            "country",
        ):
            returned[field] = _text(data.get(field))
        corrected_fields: list[str] = []
        for field in COMPARE_ADDRESS_FIELDS:
            before = submitted.get(field) or ""
            after = _text(data.get(field)) or ""
            if before != after and before.casefold() != after.casefold():
                corrected_fields.append(field)
        errors: list[dict[str, Any]] = []
        for check_name, check in (("delivery", delivery), ("zip4", zip4)):
            if check:
                for err in check["errors"]:
                    errors.append({**err, "check": check_name})
        result: dict[str, Any] = {
            "ok": True,
            "deliverability": deliverability,
            "deliverable": deliverable,
            "mode": _text(data.get("mode")),
            "address": returned,
            "corrected": bool(corrected_fields),
            "corrected_fields": corrected_fields,
            "checks": {"delivery": delivery, "zip4": zip4},
            "errors": errors,
            "messages": _messages(data),
            "note": (
                "Verification is performed by EasyPost (USPS address data by default). It can "
                "standardize or correct fields and does not guarantee delivery; non-US "
                "addresses may have limited verification."
            ),
        }
        return result

    # -- status ----------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        key, source = self._resolve_key()
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": ["parcel_status", "parcel_rate_quote", "parcel_verify_address"],
            "configured": bool(key),
            "key_source": source,
            "api_base": API_BASE,
            "auth": "HTTP Basic (API key as username, blank password)",
            "endpoints": {
                "rate_quote": f"POST {SHIPMENTS_URL}",
                "verify_address": f"POST {ADDRESSES_URL}",
            },
            "limits": {
                "max_weight_oz": MAX_WEIGHT_OZ,
                "max_weight_lb": MAX_WEIGHT_LB,
                "max_dimension_in": MAX_DIMENSION_IN,
                "max_predefined_package_chars": MAX_PREDEFINED_PACKAGE_CHARS,
                "default_rate_limit": self._default_limit(),
                "max_rate_limit": MAX_RATE_LIMIT,
                "max_carriers_filter": MAX_CARRIERS,
                "request_timeout_seconds": self._timeout(),
                "address_field_max_chars": dict(FIELD_MAX),
                "countries": list(ALLOWED_COUNTRIES),
            },
            "key_setting": "easypost_api_key (or EASYPOST_API_KEY in the profile .env)",
            "test_mode_note": (
                "EasyPost test keys start with EZTK and return simulated rates; production "
                "keys start with EZAK. This plugin never buys labels, postage or insurance."
            ),
            "notes": [
                "Quotes only: no labels, postage or insurance are purchased and nothing is charged.",
                "Addresses and parcel details are sent to api.easypost.com for each request and are not stored by this plugin.",
                "The API key is sent only to EasyPost as the HTTP Basic username and is never logged or echoed.",
            ],
        }
