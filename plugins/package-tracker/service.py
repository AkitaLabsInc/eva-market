"""Parcel lookup orchestration: detection, aggregator-first fallback and result caching."""

from __future__ import annotations

import copy
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from .carriers import (
    CARRIERS,
    CARRIER_BY_ID,
    carrier_ids_text,
    clean_tracking_number,
    detect_carrier,
    resolve_carrier,
    tracking_number_problem,
)
from .credentials import (
    AGGREGATOR_ENV,
    aggregator_key,
    carrier_configured,
    missing_env,
)
from .errors import ParcelError
from .providers import AggregatorClient, DirectClient

DEFAULT_CACHE_TTL = 300
DEFAULT_REQUEST_TIMEOUT = 20
DEFAULT_AGGREGATOR_TIMEOUT = 65
MAX_LIST_NUMBERS = 10

DISCLOSURE = (
    "Tracking data is fetched live from the selected carrier API, or from the optional "
    "Shipment Tracking API aggregator (shipmenttrackingapi.com) when TRACKING_API_KEY is "
    "configured for USPS, UPS, FedEx or DHL. Carriers may lag, omit or misreport scans, "
    "and Dragonfly Shipping Canada's endpoint is an undocumented public JSON endpoint "
    "that can change. Results are informational; do not rely on them for safety, legal "
    "or time-critical decisions."
)


def _raw_setting(services: Any, key: str, default: object) -> object:
    try:
        value = services.settings.get(key, default)
    except Exception:  # noqa: BLE001 - settings must never break a lookup
        return default
    return default if value is None else value


def _int_setting(services: Any, key: str, default: int, low: int, high: int) -> int:
    value = _raw_setting(services, key, default)
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


class ParcelService:
    """One entry point for track_parcel, track_list and carrier_list."""

    def __init__(
        self,
        services: Any,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.services = services
        self.clock = clock
        self.cache_ttl = _int_setting(
            services, "cache_ttl_seconds", DEFAULT_CACHE_TTL, 0, 86400
        )
        self.request_timeout = _int_setting(
            services, "request_timeout_seconds", DEFAULT_REQUEST_TIMEOUT, 5, 120
        )
        self.aggregator_timeout = _int_setting(
            services, "aggregator_timeout_seconds", DEFAULT_AGGREGATOR_TIMEOUT, 10, 120
        )
        self.direct = DirectClient(
            services, timeout=float(self.request_timeout), clock=clock
        )
        self.aggregator = AggregatorClient(
            services, timeout=float(self.aggregator_timeout), clock=clock
        )

    # ── time & cache helpers ──────────────────────────────────────────────────

    def _now_iso(self) -> str:
        return (
            datetime.fromtimestamp(float(self.clock()), tz=timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )

    @staticmethod
    def _cache_key(carrier: str, number: str) -> str:
        return f"parcel:v1:{carrier}:{number}"

    def _load_cache(self, carrier: str, number: str) -> dict[str, Any] | None:
        if self.cache_ttl <= 0:
            return None
        state = getattr(self.services, "state", None)
        if state is None:
            return None
        try:
            entry = state.get(self._cache_key(carrier, number))
        except Exception:  # noqa: BLE001 - cache is best effort
            return None
        if not isinstance(entry, dict):
            return None
        stored_at = entry.get("stored_at")
        result = entry.get("result")
        if not isinstance(result, dict) or not isinstance(stored_at, (int, float)):
            return None
        age = float(self.clock()) - float(stored_at)
        if age < 0 or age >= self.cache_ttl:
            return None
        cached = copy.deepcopy(result)
        cached["cached"] = True
        cached["cache_age_seconds"] = int(max(0, age))
        return cached

    def _save_cache(self, carrier: str, number: str, result: dict[str, Any]) -> None:
        if self.cache_ttl <= 0:
            return
        state = getattr(self.services, "state", None)
        if state is None:
            return
        snapshot = copy.deepcopy(result)
        snapshot["cached"] = False
        snapshot["cache_age_seconds"] = 0
        try:
            state.set(
                self._cache_key(carrier, number),
                {"stored_at": float(self.clock()), "result": snapshot},
            )
        except Exception:  # noqa: BLE001 - cache failure must not fail a lookup
            return

    # ── lookup ────────────────────────────────────────────────────────────────

    def _lookup(self, carrier: str, number: str, fetched_at: str) -> dict[str, Any]:
        spec = CARRIER_BY_ID[carrier]
        agg_key = aggregator_key(self.services)
        if agg_key and spec.aggregator_id:
            try:
                return self.aggregator.track(carrier, number, fetched_at)
            except ParcelError as agg_exc:
                direct_ready = carrier_configured(self.services, spec)
                if not direct_ready:
                    env_names = " and ".join(spec.env)
                    raise ParcelError(
                        f"{agg_exc} Direct {spec.label} credentials are not configured "
                        f"either (set {env_names}), so no fallback lookup is available.",
                        reason=agg_exc.reason,
                        carrier=carrier,
                        provider=agg_exc.provider,
                    ) from agg_exc
                if agg_exc.reason == "invalid_number":
                    raise
                try:
                    result = self.direct.track(carrier, number, fetched_at)
                except ParcelError as direct_exc:
                    raise ParcelError(
                        f"Shipment Tracking API lookup failed ({agg_exc}); direct "
                        f"{spec.label} lookup also failed ({direct_exc}).",
                        reason=direct_exc.reason,
                        carrier=carrier,
                        provider=direct_exc.provider,
                    ) from direct_exc
                result.setdefault("notes", []).append(
                    f"Shipment Tracking API lookup failed ({agg_exc}); used the direct "
                    f"{spec.label} API instead."
                )
                return result
        return self.direct.track(carrier, number, fetched_at)

    def track(
        self,
        number: object,
        *,
        carrier: object = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Track one parcel; raises ParcelError with a stable reason on failure."""
        problem = tracking_number_problem(number)
        if problem:
            raise ParcelError(problem, reason="invalid_number")
        number = clean_tracking_number(number)

        detected_by = "explicit"
        if carrier is None or str(carrier).strip().lower() in {"", "auto"}:
            detected = detect_carrier(number)
            if detected is None:
                raise ParcelError(
                    f"Could not determine the carrier from tracking number '{number}'. "
                    f"Pass carrier= one of: {carrier_ids_text()}.",
                    reason="carrier_unknown",
                )
            carrier_id, rule = detected
            detected_by = f"format:{rule}"
        else:
            resolved = resolve_carrier(carrier)
            if resolved is None:
                raise ParcelError(
                    f"Unknown carrier '{carrier}'. Supported carriers: "
                    f"{carrier_ids_text()}.",
                    reason="invalid_carrier",
                )
            carrier_id = resolved

        if not refresh:
            cached = self._load_cache(carrier_id, number)
            if cached is not None:
                cached["detected_by"] = detected_by
                return cached

        fetched_at = self._now_iso()
        result = self._lookup(carrier_id, number, fetched_at)
        result["detected_by"] = detected_by
        if result.get("status") != "not_found":
            self._save_cache(carrier_id, number, result)
        return result

    def track_list(
        self,
        numbers: Iterable[object],
        *,
        carrier: object = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Track up to MAX_LIST_NUMBERS numbers; one failure does not hide the others."""
        items = list(numbers) if numbers is not None else []
        if not items:
            raise ParcelError(
                "Provide at least one tracking number.", reason="invalid_number"
            )
        if len(items) > MAX_LIST_NUMBERS:
            raise ParcelError(
                f"At most {MAX_LIST_NUMBERS} tracking numbers are allowed per request.",
                reason="invalid_number",
            )
        results: list[dict[str, Any]] = []
        succeeded = 0
        failed = 0
        item_carrier = None
        if carrier is not None and str(carrier).strip().lower() not in {"", "auto"}:
            item_carrier = resolve_carrier(carrier)
        for raw in items:
            try:
                result = self.track(raw, carrier=carrier, refresh=refresh)
                result["ok"] = True
                results.append(result)
                succeeded += 1
            except ParcelError as exc:
                failed += 1
                results.append(
                    {
                        "ok": False,
                        "tracking_number": clean_tracking_number(raw),
                        "carrier": exc.carrier or item_carrier,
                        "found": False,
                        "status": "error",
                        "error": {"reason": exc.reason, "message": str(exc)},
                    }
                )
        return {
            "ok": failed == 0,
            "count": len(results),
            "succeeded": succeeded,
            "failed": failed,
            "results": results,
            "fetched_at": self._now_iso(),
        }

    def carrier_list(self) -> dict[str, Any]:
        """List supported carriers, credential readiness and the aggregator state."""
        agg_set = bool(aggregator_key(self.services))
        carriers: list[dict[str, Any]] = []
        for spec in CARRIERS:
            missing = missing_env(self.services, spec)
            direct = carrier_configured(self.services, spec)
            via_aggregator = bool(agg_set and spec.aggregator_id)
            available = bool(direct or via_aggregator)
            carriers.append(
                {
                    "id": spec.id,
                    "label": spec.label,
                    "aliases": list(spec.aliases),
                    "auth_type": spec.auth_type,
                    "env": list(spec.env),
                    "credentials_required": spec.credentials_required,
                    "direct_configured": direct,
                    "missing_env": missing,
                    "via_aggregator": via_aggregator,
                    "available": available,
                    "aggregator_carrier": spec.aggregator_id,
                    "auto_detect": spec.detect_description,
                    "tracking_url_template": spec.tracking_url_template,
                    "notes": spec.notes,
                }
            )
        return {
            "count": len(carriers),
            "carriers": carriers,
            "aggregator": {
                "name": "Shipment Tracking API",
                "provider": "shipmenttrackingapi.com",
                "env": AGGREGATOR_ENV,
                "configured": agg_set,
                "covers": ["usps", "ups", "fedex", "dhl"],
                "free_tier": (
                    "Free tier: 1,000 lookups/month, 30 requests/minute; USPS accepts up "
                    "to 35 numbers per request, UPS/FedEx/DHL take 1."
                ),
                "note": (
                    "Tried first for USPS, UPS, FedEx and DHL when configured; direct "
                    "carrier credentials are used as fallback. Not used for Canada Post "
                    "or Dragonfly."
                ),
            },
            "disclosure": DISCLOSURE,
        }
