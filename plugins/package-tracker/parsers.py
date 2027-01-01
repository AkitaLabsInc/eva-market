"""Carrier and aggregator response parsers.

Every parser returns the plugin's single normalized parcel shape. Responses are interpreted
defensively (missing optional fields become null), and timestamps are kept as the carrier
publishes them: UTC is normalised only where the source actually supplies a zone or epoch.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any

from .carriers import CARRIER_BY_ID, tracking_url as carrier_tracking_url
from .errors import ParcelError

STATUSES = frozenset(
    {
        "pending",
        "in_transit",
        "out_for_delivery",
        "delivered",
        "available_for_pickup",
        "exception",
        "failed",
        "returned",
        "cancelled",
        "lost",
        "not_found",
        "unknown",
    }
)


# ── small value helpers ───────────────────────────────────────────────────────


def clean_text(value: Any) -> str | None:
    """Trim and return a string, or None when the value is empty/absent."""
    if value is None or isinstance(value, (dict, list, tuple, set, bool)):
        return None
    text = " ".join(str(value).split())
    return text or None


def strip_html(value: Any) -> str | None:
    text = clean_text(value)
    if text is None:
        return None
    return clean_text(html.unescape(re.sub(r"<[^>]+>", "", text)))


def join_nonempty(*values: Any) -> str | None:
    parts = [text for text in (clean_text(value) for value in values) if text]
    return ", ".join(parts) if parts else None


def address(
    city: Any = None,
    state: Any = None,
    postal_code: Any = None,
    country: Any = None,
) -> dict[str, str | None] | None:
    fields = {
        "city": clean_text(city),
        "state": clean_text(state),
        "postal_code": clean_text(postal_code),
        "country": clean_text(country),
    }
    if not any(fields.values()):
        return None
    return fields


def _parse_epoch(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = clean_text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.fromisoformat(text[:10])
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def make_event(
    timestamp: Any,
    status: str,
    description: Any = None,
    location: Any = None,
    code: Any = None,
) -> dict[str, Any]:
    event = {
        "timestamp": clean_text(timestamp),
        "status": status if status in STATUSES else "unknown",
        "description": clean_text(description),
        "location": clean_text(location),
        "code": clean_text(code),
    }
    return event


def newest_first(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order events newest first; events without a parseable time keep their relative order
    at the end of the list."""
    dated: list[tuple[float, int, dict[str, Any]]] = []
    undated: list[dict[str, Any]] = []
    for index, event in enumerate(events):
        epoch = _parse_epoch(event.get("timestamp"))
        if epoch is None:
            undated.append(event)
        else:
            dated.append((epoch, index, event))
    dated.sort(key=lambda item: item[0], reverse=True)
    return [event for _, _, event in dated] + undated


def human_status(status: str) -> str:
    text = status.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else "Unknown"


_TEXT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "returned",
        (
            "returned to sender",
            "return to sender",
            "returned to shipper",
            "returning to sender",
            "return to shipper",
            "returned to the sender",
            "returned to origin",
        ),
    ),
    ("cancelled", ("cancelled", "canceled", "shipment voided", "voided")),
    (
        "available_for_pickup",
        (
            "available for pickup",
            "ready for pickup",
            "ready for collection",
            "pickup ready",
            "held for pickup",
            "waiting at pickup",
            "available at pickup",
            "ready at pickup",
            "pickup point",
            "collection point",
            "drop-off point",
            "drop off point",
        ),
    ),
    (
        "out_for_delivery",
        (
            "out for delivery",
            "on vehicle for delivery",
            "with delivery courier",
            "loaded on delivery vehicle",
            "loaded onto delivery vehicle",
            "loaded on the delivery vehicle",
            "on the way to you",
        ),
    ),
    (
        "failed",
        (
            "failed delivery",
            "delivery failed",
            "delivery unsuccessful",
            "unsuccessful delivery",
            "failed attempt",
        ),
    ),
    (
        "exception",
        (
            "delivery attempted",
            "attempted delivery",
            "delivery exception",
            "exception",
            "missed delivery",
            "no one available",
            "recipient not available",
            "recipient unavailable",
            "customs delay",
            "delayed",
            "delay",
            "on hold",
            "held at",
            "address issue",
            "incorrect address",
            "weather delay",
            "damaged",
            "unable to deliver",
        ),
    ),
    ("lost", ("package is lost", "shipment lost", "marked as lost", "lost in transit")),
    (
        "delivered",
        (
            "delivered",
            "signed for",
            "left at front door",
            "left at",
            "handed to resident",
        ),
    ),
    (
        "pending",
        (
            "label created",
            "electronic information",
            "information received",
            "shipment information",
            "order data received",
            "billing information received",
            "pre-transit",
            "pretransit",
            "pre shipment",
            "pre-shipment",
            "data received",
            "awaiting item",
            "shipper created a label",
            "order processed",
        ),
    ),
    (
        "in_transit",
        (
            "in transit",
            "in-transit",
            "picked up",
            "pickup scan",
            "origin scan",
            "arrived",
            "arrival",
            "departed",
            "departure",
            "processed",
            "accepted",
            "in possession",
            "possession of your item",
            "received at",
            "in customs",
            "customs inspection",
            "transferred",
            "facility",
            "hub",
            "on the way",
        ),
    ),
)


def classify_text(text: Any) -> str:
    """Best-effort status from carrier prose, ordered so negatives win over 'delivered'."""
    value = clean_text(text)
    if value is None:
        return "unknown"
    lowered = value.lower()
    for status, phrases in _TEXT_RULES:
        if any(phrase in lowered for phrase in phrases):
            return status
    return "unknown"


# ── result builders ───────────────────────────────────────────────────────────


def build_result(
    *,
    tracking_number: str,
    carrier: str,
    provider: str,
    source: str,
    status: str,
    status_label: Any,
    fetched_at: str,
    status_code: Any = None,
    service: Any = None,
    origin: Any = None,
    destination: Any = None,
    estimated_delivery: Any = None,
    estimated_delivery_window: Any = None,
    delivered_at: Any = None,
    signed_by: Any = None,
    last_update: Any = None,
    events: list[dict[str, Any]] | None = None,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    spec = CARRIER_BY_ID.get(carrier)
    event_list = list(events or [])
    normalized_status = status if status in STATUSES else "unknown"
    label = clean_text(status_label) or human_status(normalized_status)
    clean_notes = [clean_text(note) for note in (notes or []) if clean_text(note)]
    return {
        "ok": True,
        "tracking_number": tracking_number,
        "carrier": carrier,
        "carrier_label": spec.label if spec else carrier,
        "found": normalized_status != "not_found",
        "status": normalized_status,
        "status_label": label,
        "status_code": clean_text(status_code),
        "service": clean_text(service),
        "origin": origin,
        "destination": destination,
        "estimated_delivery": clean_text(estimated_delivery),
        "estimated_delivery_window": estimated_delivery_window or None,
        "delivered_at": clean_text(delivered_at),
        "signed_by": clean_text(signed_by),
        "last_update": clean_text(last_update),
        "events": event_list,
        "event_count": len(event_list),
        "provider": provider,
        "source": source,
        "tracking_url": carrier_tracking_url(carrier, tracking_number),
        "fetched_at": clean_text(fetched_at),
        "cached": False,
        "cache_age_seconds": 0,
        "notes": clean_notes,
    }


def not_found_result(
    tracking_number: str,
    carrier: str,
    provider: str,
    source: str,
    fetched_at: str,
    *,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    return build_result(
        tracking_number=tracking_number,
        carrier=carrier,
        provider=provider,
        source=source,
        status="not_found",
        status_label="Tracking number not found",
        fetched_at=fetched_at,
        notes=notes,
    )


# ── Canada Post ───────────────────────────────────────────────────────────────

_CA_ZONE_OFFSETS = {
    "NST": "-03:30",
    "NDT": "-02:30",
    "AST": "-04:00",
    "ADT": "-03:00",
    "EST": "-05:00",
    "EDT": "-04:00",
    "CST": "-06:00",
    "CDT": "-05:00",
    "MST": "-07:00",
    "MDT": "-06:00",
    "PST": "-08:00",
    "PDT": "-07:00",
    "UTC": "+00:00",
    "GMT": "+00:00",
}


def _canadapost_timestamp(event: dict[str, Any]) -> str | None:
    raw_date = clean_text(event.get("eventDate"))
    if raw_date is None:
        return None
    date_part = raw_date[:10]
    if "T" in raw_date:
        try:
            date_part = datetime.fromisoformat(
                raw_date.replace("Z", "+00:00")
            ).date().isoformat()
        except ValueError:
            date_part = raw_date[:10]
    raw_time = clean_text(event.get("eventTime"))
    if raw_time is None:
        return date_part
    time_part = raw_time.split(".")[0]
    if len(time_part) == 5:
        time_part += ":00"
    stamp = f"{date_part}T{time_part}"
    zone = clean_text(event.get("eventTimeZone"))
    offset = _CA_ZONE_OFFSETS.get(zone.upper()) if zone else None
    # Canada Post's timeZone abbreviations are Canadian zones, not legacy US abbreviations
    # in this API; map only the explicit abbreviations above and leave unknown zones local.
    return f"{stamp}{offset}" if offset else stamp


def parse_canadapost(
    payload: Any, tracking_number: str, fetched_at: str
) -> dict[str, Any]:
    if isinstance(payload, list):
        payload = payload[0] if len(payload) == 1 else None
    if not isinstance(payload, dict):
        raise ParcelError(
            "Canada Post returned an unexpected tracking response shape.",
            reason="invalid_response",
            carrier="canadapost",
            provider="canadapost",
        )
    if "pin" not in payload and "significantEvents" not in payload:
        raise ParcelError(
            "Canada Post returned no tracking details for this PIN.",
            reason="invalid_response",
            carrier="canadapost",
            provider="canadapost",
        )

    raw_events = payload.get("significantEvents") or []
    events: list[dict[str, Any]] = []
    if isinstance(raw_events, list):
        for item in raw_events:
            if not isinstance(item, dict):
                continue
            description = clean_text(item.get("eventDescription"))
            events.append(
                make_event(
                    _canadapost_timestamp(item),
                    classify_text(description),
                    description,
                    join_nonempty(item.get("eventSite"), item.get("eventProvince")),
                    item.get("eventIdentifier"),
                )
            )
    events = newest_first(events)

    if events:
        latest = events[0]
        status = latest["status"]
        status_label = latest["description"] or human_status(status)
        status_code = latest["code"]
        last_update = latest["timestamp"]
    else:
        status = "unknown"
        status_label = "No tracking events yet"
        status_code = None
        last_update = None

    delivered_at = last_update if status == "delivered" else None
    expected = clean_text(payload.get("changedExpectedDate")) or clean_text(
        payload.get("expectedDeliveryDate")
    )
    destination = address(postal_code=payload.get("destinationPostalId"))
    return build_result(
        tracking_number=tracking_number,
        carrier="canadapost",
        provider="canadapost",
        source="direct",
        status=status,
        status_label=status_label,
        fetched_at=fetched_at,
        status_code=status_code,
        service=payload.get("serviceName"),
        destination=destination,
        estimated_delivery=expected,
        delivered_at=delivered_at,
        last_update=last_update,
        events=events,
    )


# ── USPS ──────────────────────────────────────────────────────────────────────

_USPS_CATEGORIES = {
    "pre-shipment": "pending",
    "preshipment": "pending",
    "accepted": "in_transit",
    "in transit": "in_transit",
    "out for delivery": "out_for_delivery",
    "delivered": "delivered",
    "available for pickup": "available_for_pickup",
    "returned to sender": "returned",
    "delivery exception": "exception",
    "alert": "exception",
    "unknown": "unknown",
}


def parse_usps(payload: Any, tracking_number: str, fetched_at: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ParcelError(
            "USPS returned an unexpected tracking response shape.",
            reason="invalid_response",
            carrier="usps",
            provider="usps",
        )

    raw_events = payload.get("trackingEvents") or []
    events: list[dict[str, Any]] = []
    if isinstance(raw_events, list):
        for item in raw_events:
            if not isinstance(item, dict):
                continue
            description = (
                clean_text(item.get("eventType"))
                or clean_text(item.get("eventDescription"))
                or clean_text(item.get("description"))
            )
            events.append(
                make_event(
                    item.get("eventTimestamp") or item.get("timestamp"),
                    classify_text(description),
                    description,
                    join_nonempty(
                        item.get("eventCity"),
                        item.get("eventState"),
                        item.get("eventZIP"),
                        item.get("eventCountry") or item.get("eventCountryCode"),
                    ),
                    item.get("eventCode"),
                )
            )
    events = newest_first(events)

    category = clean_text(payload.get("statusCategory"))
    status = None
    if category:
        status = _USPS_CATEGORIES.get(category.lower())
    label = clean_text(payload.get("status")) or clean_text(payload.get("statusSummary"))
    if status is None:
        status = classify_text(label)
    if status == "unknown" and events:
        # A flat top-level response can omit statusCategory; trust the latest scan then.
        status = events[0]["status"]
    if not label and events:
        label = events[0]["description"]

    latest = events[0] if events else None
    delivered_at = latest["timestamp"] if status == "delivered" and latest else None
    return build_result(
        tracking_number=tracking_number,
        carrier="usps",
        provider="usps",
        source="direct",
        status=status,
        status_label=label or human_status(status),
        fetched_at=fetched_at,
        status_code=latest["code"] if latest else None,
        service=strip_html(payload.get("mailClass")) or strip_html(payload.get("services")),
        origin=address(
            payload.get("originCity"),
            payload.get("originState"),
            payload.get("originZIP"),
        ),
        destination=address(
            payload.get("destinationCity"),
            payload.get("destinationState"),
            payload.get("destinationZIP"),
        ),
        estimated_delivery=payload.get("estimatedDelivery")
        or payload.get("deliveryDate"),
        delivered_at=delivered_at,
        last_update=latest["timestamp"] if latest else None,
        events=events,
    )


# ── UPS ───────────────────────────────────────────────────────────────────────

_UPS_TYPES = {
    "D": "delivered",
    "M": "pending",
    "MV": "pending",
    "P": "in_transit",
    "I": "in_transit",
    "O": "out_for_delivery",
    "OT": "out_for_delivery",
    "X": "exception",
    "RS": "returned",
    "CA": "cancelled",
}


def _compact_date(value: Any) -> str | None:
    digits = re.sub(r"[^0-9]", "", str(value or ""))
    if len(digits) == 8:
        return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
    return clean_text(value)


def _compact_datetime(date_value: Any, time_value: Any) -> str | None:
    date_digits = re.sub(r"[^0-9]", "", str(date_value or ""))
    time_digits = re.sub(r"[^0-9]", "", str(time_value or ""))
    if len(date_digits) != 8:
        return clean_text(date_value)
    if not time_digits:
        return _compact_date(date_digits)
    time_digits = time_digits.zfill(6)[-6:]
    return (
        f"{date_digits[0:4]}-{date_digits[4:6]}-{date_digits[6:8]}"
        f"T{time_digits[0:2]}:{time_digits[2:4]}:{time_digits[4:6]}"
    )


def _normalise_offset(value: Any) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    upper = text.upper()
    if upper in {"Z", "UTC", "GMT"}:
        return "Z"
    match = re.fullmatch(r"([+-])(\d{1,2}):?(\d{2})", upper)
    if match:
        sign, hours, minutes = match.groups()
        return f"{sign}{int(hours):02d}:{minutes}"
    return None


def _ups_timestamp(activity: dict[str, Any]) -> str | None:
    gmt_date = clean_text(activity.get("gmtDate"))
    gmt_time = clean_text(activity.get("gmtTime"))
    if gmt_date and gmt_time:
        base = _compact_datetime(gmt_date, gmt_time)
        offset = _normalise_offset(activity.get("gmtOffset")) or "Z"
        return f"{base}{offset}" if base else None
    date = clean_text(activity.get("date"))
    time = clean_text(activity.get("time"))
    if date and time:
        return _compact_datetime(date, time)
    return _compact_date(date)


def _ups_location(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    addr = value.get("address")
    if not isinstance(addr, dict):
        return None
    return join_nonempty(
        addr.get("city"),
        addr.get("stateProvince") or addr.get("state"),
        addr.get("postalCode"),
        addr.get("countryCode") or addr.get("country"),
    )


def _ups_status(status: Any, label: Any = None) -> str:
    if isinstance(status, dict):
        kind = (clean_text(status.get("type")) or "").upper()
        if kind in _UPS_TYPES:
            return _UPS_TYPES[kind]
        # The type is the cleanest signal; fall back to prose when absent/unrecognised.
        description = (
            clean_text(status.get("simplifiedTextDescription"))
            or clean_text(status.get("description"))
            or label
        )
        return classify_text(description)
    return classify_text(label)


def _ups_address(value: Any) -> dict[str, str | None] | None:
    if not isinstance(value, dict):
        return None
    return address(
        value.get("city"),
        value.get("stateProvince") or value.get("state"),
        value.get("postalCode"),
        value.get("countryCode") or value.get("country"),
    )


def parse_ups(payload: Any, tracking_number: str, fetched_at: str) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("trackResponse"), dict):
        raise ParcelError(
            "UPS returned an unexpected tracking response shape.",
            reason="invalid_response",
            carrier="ups",
            provider="ups",
        )
    shipments = payload["trackResponse"].get("shipment") or []
    if not isinstance(shipments, list):
        shipments = []
    shipment = next(
        (
            item
            for item in shipments
            if isinstance(item, dict)
            and clean_text(item.get("inquiryNumber")) == tracking_number
        ),
        next((item for item in shipments if isinstance(item, dict)), None),
    )
    if shipment is None:
        return not_found_result(tracking_number, "ups", "ups", "direct", fetched_at)
    packages = [item for item in (shipment.get("package") or []) if isinstance(item, dict)]
    package = next(
        (
            item
            for item in packages
            if clean_text(item.get("trackingNumber")) == tracking_number
        ),
        packages[0] if packages else None,
    )
    if package is None:
        return not_found_result(tracking_number, "ups", "ups", "direct", fetched_at)

    activities = [item for item in (package.get("activity") or []) if isinstance(item, dict)]
    events: list[dict[str, Any]] = []
    for item in activities:
        status_obj = item.get("status")
        description = None
        if isinstance(status_obj, dict):
            description = (
                clean_text(status_obj.get("simplifiedTextDescription"))
                or clean_text(status_obj.get("description"))
            )
        events.append(
            make_event(
                _ups_timestamp(item),
                _ups_status(status_obj),
                description,
                _ups_location(item.get("location")),
                status_obj.get("code")
                if isinstance(status_obj, dict) and status_obj.get("code")
                else (status_obj.get("statusCode") if isinstance(status_obj, dict) else None),
            )
        )
    events = newest_first(events)

    current = package.get("currentStatus")
    current_label = None
    if isinstance(current, dict):
        current_label = (
            clean_text(current.get("simplifiedTextDescription"))
            or clean_text(current.get("description"))
        )
    if events:
        status = _ups_status(current) if isinstance(current, dict) else events[0]["status"]
        status_label = current_label or events[0]["description"] or human_status(status)
        status_code = (
            current.get("code") or current.get("statusCode")
            if isinstance(current, dict)
            else events[0]["code"]
        )
        last_update = events[0]["timestamp"]
    else:
        status = _ups_status(current) if isinstance(current, dict) else "unknown"
        status_label = current_label or human_status(status)
        status_code = (
            current.get("code") or current.get("statusCode")
            if isinstance(current, dict)
            else None
        )
        last_update = None

    delivered_field = None
    estimated = None
    raw_dates = package.get("deliveryDate") or []
    if isinstance(raw_dates, list):
        for item in raw_dates:
            if not isinstance(item, dict):
                continue
            date_value = _compact_date(item.get("date"))
            kind = (clean_text(item.get("type")) or "").upper()
            if kind in {"DEL", "ACTUAL_DELIVERY"}:
                delivered_field = date_value
            elif kind in {"EDD", "ESTIMATED_DELIVERY"}:
                estimated = date_value

    origin = None
    destination = None
    raw_addresses = package.get("packageAddress") or []
    if isinstance(raw_addresses, list):
        for item in raw_addresses:
            if not isinstance(item, dict):
                continue
            kind = (clean_text(item.get("type")) or "").upper()
            addr = _ups_address(item.get("address"))
            if kind in {"ORIGIN", "SHIPPER"}:
                origin = addr
            elif kind in {"DESTINATION", "DEST", "RECIPIENT"}:
                destination = addr

    service = None
    raw_service = package.get("service")
    if isinstance(raw_service, dict):
        service = raw_service.get("description") or raw_service.get("type")
    elif isinstance(raw_service, str):
        service = raw_service

    delivered_at = None
    if status == "delivered":
        delivered_at = last_update or delivered_field
    return build_result(
        tracking_number=tracking_number,
        carrier="ups",
        provider="ups",
        source="direct",
        status=status,
        status_label=status_label,
        fetched_at=fetched_at,
        status_code=status_code,
        service=service,
        origin=origin,
        destination=destination,
        estimated_delivery=estimated,
        delivered_at=delivered_at,
        last_update=last_update,
        events=events,
    )


# ── FedEx ─────────────────────────────────────────────────────────────────────

_FEDEX_CODES = {
    "DL": "delivered",
    "OD": "out_for_delivery",
    "IT": "in_transit",
    "AR": "in_transit",
    "AF": "in_transit",
    "DP": "in_transit",
    "IP": "in_transit",
    "PU": "in_transit",
    "TR": "in_transit",
    "CC": "in_transit",
    "CA": "cancelled",
    "RS": "returned",
    "DE": "exception",
    "HL": "exception",
    "EX": "exception",
    "FE": "exception",
}


def _fedex_status(code: Any = None, label: Any = None) -> str:
    key = (clean_text(code) or "").upper()
    mapped = _FEDEX_CODES.get(key)
    if mapped:
        return mapped
    return classify_text(label)


def _fedex_location(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    return join_nonempty(
        value.get("city"),
        value.get("stateOrProvinceCode"),
        value.get("postalCode"),
        value.get("countryCode"),
    )


def _fedex_address(value: Any) -> dict[str, str | None] | None:
    if not isinstance(value, dict):
        return None
    return address(
        value.get("city"),
        value.get("stateOrProvinceCode"),
        value.get("postalCode"),
        value.get("countryCode"),
    )


def parse_fedex(payload: Any, tracking_number: str, fetched_at: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ParcelError(
            "FedEx returned an unexpected tracking response shape.",
            reason="invalid_response",
            carrier="fedex",
            provider="fedex",
        )
    output = payload.get("output")
    if not isinstance(output, dict):
        raise ParcelError(
            "FedEx returned no tracking output for this number.",
            reason="invalid_response",
            carrier="fedex",
            provider="fedex",
        )
    entries = output.get("completeTrackResults") or []
    if not isinstance(entries, list):
        entries = []
    entry = next(
        (
            item
            for item in entries
            if isinstance(item, dict)
            and clean_text(item.get("trackingNumber")) == tracking_number
        ),
        next((item for item in entries if isinstance(item, dict)), None),
    )
    if entry is None:
        return not_found_result(tracking_number, "fedex", "fedex", "direct", fetched_at)
    track_results = entry.get("trackResults") or []
    if not isinstance(track_results, list):
        track_results = []
    track = next(
        (
            item
            for item in track_results
            if isinstance(item, dict)
            and clean_text((item.get("trackingNumberInfo") or {}).get("trackingNumber"))
            == tracking_number
        ),
        next((item for item in track_results if isinstance(item, dict)), None),
    )
    if track is None:
        return not_found_result(tracking_number, "fedex", "fedex", "direct", fetched_at)

    error = track.get("error")
    if isinstance(error, dict):
        code = clean_text(error.get("code")) or ""
        message = clean_text(error.get("message")) or "FedEx could not track this number."
        if "NOTFOUND" in code.upper() or "not found" in message.lower():
            return not_found_result(
                tracking_number, "fedex", "fedex", "direct", fetched_at
            )
        raise ParcelError(
            f"FedEx could not track this number ({code or 'error'}): {message}",
            reason="upstream_error",
            carrier="fedex",
            provider="fedex",
        )

    latest = track.get("latestStatusDetail")
    latest = latest if isinstance(latest, dict) else {}
    latest_code = clean_text(latest.get("derivedCode")) or clean_text(latest.get("code"))
    latest_label = clean_text(latest.get("statusByLocale")) or clean_text(
        latest.get("description")
    )

    events: list[dict[str, Any]] = []
    raw_events = track.get("scanEvents") or []
    if isinstance(raw_events, list):
        for item in raw_events:
            if not isinstance(item, dict):
                continue
            description = clean_text(item.get("eventDescription")) or clean_text(
                item.get("derivedStatus")
            )
            events.append(
                make_event(
                    item.get("date"),
                    _fedex_status(
                        item.get("derivedStatusCode") or item.get("eventType"),
                        description,
                    ),
                    description,
                    _fedex_location(item.get("scanLocation")),
                    item.get("eventType") or item.get("derivedStatusCode"),
                )
            )
    events = newest_first(events)

    status = _fedex_status(latest_code, latest_label)
    if status == "unknown" and events:
        status = events[0]["status"]
    if not latest_label and events:
        latest_label = events[0]["description"]

    actual_delivery = None
    estimated = None
    date_times = track.get("dateAndTimes") or []
    if isinstance(date_times, list):
        for item in date_times:
            if not isinstance(item, dict):
                continue
            kind = (clean_text(item.get("type")) or "").upper()
            value = clean_text(item.get("dateTime"))
            if kind == "ACTUAL_DELIVERY":
                actual_delivery = value
            elif kind == "ESTIMATED_DELIVERY":
                estimated = value

    window = None
    delivery_window = track.get("estimatedDeliveryTimeWindow")
    raw_window = (
        delivery_window.get("window") if isinstance(delivery_window, dict) else None
    )
    if isinstance(raw_window, dict):
        begins = clean_text(raw_window.get("begins"))
        ends = clean_text(raw_window.get("ends"))
        if begins or ends:
            window = {"from": begins, "to": ends}
            if not estimated:
                estimated = begins

    service_detail = track.get("serviceDetail")
    service = None
    if isinstance(service_detail, dict):
        service = service_detail.get("description") or service_detail.get("type")

    delivery_details = track.get("deliveryDetails")
    delivery_details = delivery_details if isinstance(delivery_details, dict) else {}
    signed_by = delivery_details.get("signedByName") or delivery_details.get(
        "receivedByName"
    )

    shipper_info = track.get("shipperInformation")
    recipient_info = track.get("recipientInformation")
    origin = (
        _fedex_address(shipper_info.get("address"))
        if isinstance(shipper_info, dict)
        else None
    )
    destination = (
        _fedex_address(recipient_info.get("address"))
        if isinstance(recipient_info, dict)
        else None
    )

    last_update = events[0]["timestamp"] if events else actual_delivery
    delivered_at = None
    if status == "delivered":
        delivered_at = actual_delivery or last_update
    return build_result(
        tracking_number=tracking_number,
        carrier="fedex",
        provider="fedex",
        source="direct",
        status=status,
        status_label=latest_label or human_status(status),
        fetched_at=fetched_at,
        status_code=latest_code,
        service=service,
        origin=origin,
        destination=destination,
        estimated_delivery=estimated,
        estimated_delivery_window=window,
        delivered_at=delivered_at,
        signed_by=signed_by,
        last_update=last_update,
        events=events,
    )


# ── DHL ───────────────────────────────────────────────────────────────────────

_DHL_CODES = {
    "delivered": "delivered",
    "transit": "in_transit",
    "in-transit": "in_transit",
    "in_transit": "in_transit",
    "pre-transit": "pending",
    "pretransit": "pending",
    "pre_transit": "pending",
    "failure": "exception",
    "failed": "failed",
    "unknown": "unknown",
}


def _dhl_status(code: Any = None, label: Any = None) -> str:
    key = (clean_text(code) or "").lower()
    prose = classify_text(label)
    # Carrier prose can be more specific than the coarse DHL statusCode (for example
    # "out for delivery" while statusCode is still "transit").
    if prose != "unknown":
        return prose
    if key in _DHL_CODES:
        return _DHL_CODES[key]
    return "unknown"


def _dhl_location(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    addr = value.get("address")
    if not isinstance(addr, dict):
        return None
    return join_nonempty(
        addr.get("addressLocality"),
        addr.get("postalCode"),
        addr.get("countryCode"),
    )


def _dhl_address(value: Any) -> dict[str, str | None] | None:
    if not isinstance(value, dict):
        return None
    addr = value.get("address")
    if not isinstance(addr, dict):
        return None
    return address(
        addr.get("addressLocality"),
        addr.get("addressRegion") or addr.get("state"),
        addr.get("postalCode"),
        addr.get("countryCode"),
    )


def parse_dhl(payload: Any, tracking_number: str, fetched_at: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ParcelError(
            "DHL returned an unexpected tracking response shape.",
            reason="invalid_response",
            carrier="dhl",
            provider="dhl",
        )
    shipments = payload.get("shipments")
    if not isinstance(shipments, list):
        raise ParcelError(
            "DHL returned no shipments list.",
            reason="invalid_response",
            carrier="dhl",
            provider="dhl",
        )
    shipment = next(
        (
            item
            for item in shipments
            if isinstance(item, dict)
            and clean_text(item.get("id")) == tracking_number
        ),
        next((item for item in shipments if isinstance(item, dict)), None),
    )
    if shipment is None:
        return not_found_result(tracking_number, "dhl", "dhl", "direct", fetched_at)

    status_obj = shipment.get("status")
    status_obj = status_obj if isinstance(status_obj, dict) else {}
    status_code = clean_text(status_obj.get("statusCode"))
    status_label = clean_text(status_obj.get("description")) or clean_text(
        status_obj.get("status")
    )

    events: list[dict[str, Any]] = []
    raw_events = shipment.get("events") or []
    if isinstance(raw_events, list):
        for item in raw_events:
            if not isinstance(item, dict):
                continue
            description = (
                clean_text(item.get("description"))
                or clean_text(item.get("status"))
                or clean_text(item.get("remark"))
            )
            events.append(
                make_event(
                    item.get("timestamp"),
                    _dhl_status(item.get("statusCode"), description),
                    description,
                    _dhl_location(item.get("location")),
                    item.get("statusCode"),
                )
            )
    events = newest_first(events)

    status = _dhl_status(status_code, status_label)
    if shipment.get("returnFlag") is True and status not in {
        "delivered",
        "returned",
    }:
        status = "returned"
    if status == "unknown" and events:
        status = events[0]["status"]
    if not status_label and events:
        status_label = events[0]["description"]
    last_update = clean_text(status_obj.get("timestamp")) or (
        events[0]["timestamp"] if events else None
    )
    delivered_at = last_update if status == "delivered" else None

    details = shipment.get("details")
    details = details if isinstance(details, dict) else {}
    product = details.get("product")
    product_name = None
    if isinstance(product, dict):
        product_name = product.get("productName") or product.get("name")
    service = product_name or shipment.get("service")

    estimated = clean_text(shipment.get("estimatedTimeOfDelivery")) or clean_text(
        shipment.get("estimatedDeliveryTime")
    )
    return build_result(
        tracking_number=tracking_number,
        carrier="dhl",
        provider="dhl",
        source="direct",
        status=status,
        status_label=status_label or human_status(status),
        fetched_at=fetched_at,
        status_code=status_code,
        service=service,
        origin=_dhl_address(shipment.get("origin")),
        destination=_dhl_address(shipment.get("destination")),
        estimated_delivery=estimated,
        delivered_at=delivered_at,
        last_update=last_update,
        events=events,
    )


# ── Dragonfly Shipping Canada / Intelcom ─────────────────────────────────────

_DRAGONFLY_STEPS = {
    1: "pending",
    2: "in_transit",
    3: "out_for_delivery",
    4: "delivered",
}


def _epoch_ms_iso(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        millis = float(value)
    else:
        text = clean_text(value)
        if not text:
            return None
        try:
            millis = float(text)
        except ValueError:
            return text
    try:
        stamp = datetime.fromtimestamp(millis / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return stamp.isoformat(timespec="seconds").replace("+00:00", "Z")


def _dragonfly_label(status: Any) -> str | None:
    if not isinstance(status, dict):
        return None
    labels = status.get("labels")
    short_label = None
    if isinstance(labels, dict):
        short = labels.get("shortLabel")
        if isinstance(short, dict):
            short_label = short.get("en")
    return clean_text(status.get("label")) or clean_text(short_label)


def _dragonfly_location(status: Any) -> str | None:
    if not isinstance(status, dict):
        return None
    location = status.get("package_location")
    if not isinstance(location, dict):
        return None
    addr = location.get("address")
    if not isinstance(addr, dict):
        return None
    return join_nonempty(
        addr.get("city"), addr.get("state"), addr.get("country")
    )


def _dragonfly_status(status: Any, label: Any = None) -> str:
    if not isinstance(status, dict):
        return classify_text(label)
    raw_code = clean_text(status.get("status"))
    if raw_code in {"650", "pickup_ready"}:
        return "available_for_pickup"
    step = status.get("step")
    if isinstance(step, (int, float)) and not isinstance(step, bool):
        number = int(step)
        if number in _DRAGONFLY_STEPS:
            return _DRAGONFLY_STEPS[number]
        if number < 0:
            return "exception"
    if status.get("isDelivered") is True:
        return "delivered"
    # The carrier's own text is next best; "return" wins over a delivered-looking phrase.
    return classify_text(label if label is not None else _dragonfly_label(status))


def parse_dragonfly(payload: Any, tracking_number: str, fetched_at: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ParcelError(
            "Dragonfly returned an unexpected tracking response shape.",
            reason="invalid_response",
            carrier="dragonfly",
            provider="dragonfly",
        )
    data = payload.get("data")
    data = data if isinstance(data, dict) else {}
    code = clean_text(data.get("code"))
    if code == "not_found":
        return not_found_result(
            tracking_number, "dragonfly", "dragonfly", "direct", fetched_at
        )
    if code == "invalid":
        raise ParcelError(
            "Dragonfly did not recognise this tracking number.",
            reason="invalid_number",
            carrier="dragonfly",
            provider="dragonfly",
        )
    if payload.get("success") is False:
        reason = (
            "rate_limited"
            if code in {"rate_limited", "too_many_requests"}
            else "upstream_error"
        )
        raise ParcelError(
            f"Dragonfly tracking lookup failed ({code or 'error'}).",
            reason=reason,
            carrier="dragonfly",
            provider="dragonfly",
        )
    result = data.get("result")
    if not isinstance(result, dict):
        raise ParcelError(
            "Dragonfly returned no tracking result for this number.",
            reason="invalid_response",
            carrier="dragonfly",
            provider="dragonfly",
        )

    raw_statuses = result.get("status_list") or []
    if not isinstance(raw_statuses, list):
        raw_statuses = []
    events: list[dict[str, Any]] = []
    for item in raw_statuses:
        if not isinstance(item, dict) or item.get("hidden") is True:
            continue
        description = _dragonfly_label(item)
        events.append(
            make_event(
                _epoch_ms_iso(item.get("timestamp")),
                _dragonfly_status(item, description),
                description,
                _dragonfly_location(item),
                item.get("status"),
            )
        )
    events = newest_first(events)

    last_status = result.get("last_status")
    if isinstance(last_status, dict):
        status_label = _dragonfly_label(last_status)
        status = _dragonfly_status(last_status, status_label)
        status_code = clean_text(last_status.get("status"))
        last_update = _epoch_ms_iso(last_status.get("timestamp")) or (
            events[0]["timestamp"] if events else None
        )
    elif events:
        # Fall back to the newest visible scan when last_status is absent.
        status = events[0]["status"]
        status_label = events[0]["description"]
        status_code = events[0]["code"]
        last_update = events[0]["timestamp"]
    else:
        raise ParcelError(
            "Dragonfly returned no status for this number.",
            reason="invalid_response",
            carrier="dragonfly",
            provider="dragonfly",
        )
    delivered_at = last_update if status == "delivered" else None

    return build_result(
        tracking_number=tracking_number,
        carrier="dragonfly",
        provider="dragonfly",
        source="direct",
        status=status,
        status_label=status_label or human_status(status),
        fetched_at=fetched_at,
        status_code=status_code,
        service=result.get("service_type"),
        estimated_delivery=_dragonfly_eta(result),
        estimated_delivery_window=_dragonfly_eta_window(result),
        delivered_at=delivered_at,
        last_update=last_update,
        events=events,
    )


def _dragonfly_eta_window(result: dict[str, Any]) -> dict[str, str | None] | None:
    public = result.get("public_eta")
    if isinstance(public, dict):
        starts = clean_text(public.get("from"))
        ends = clean_text(public.get("to"))
        if starts or ends:
            return {"from": starts, "to": ends}
    return None


def _dragonfly_eta(result: dict[str, Any]) -> str | None:
    window = _dragonfly_eta_window(result)
    if window and window.get("from"):
        return window["from"]
    return clean_text(result.get("eta"))


# ── Shipment Tracking API aggregator (shipmenttrackingapi.com) ───────────────


def parse_aggregator(
    payload: Any,
    tracking_number: str,
    carrier: str,
    fetched_at: str,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ParcelError(
            "Shipment Tracking API returned an unexpected response shape.",
            reason="invalid_response",
            carrier=carrier,
            provider="shipmenttrackingapi",
        )
    if not payload.get("success"):
        error = payload.get("error")
        code = message = None
        if isinstance(error, dict):
            code = clean_text(error.get("code"))
            message = clean_text(error.get("message"))
        raise ParcelError(
            f"Shipment Tracking API lookup failed ({code or 'error'})"
            + (f": {message}" if message else "."),
            reason="upstream_error",
            carrier=carrier,
            provider="shipmenttrackingapi",
        )
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ParcelError(
            "Shipment Tracking API returned no data.",
            reason="invalid_response",
            carrier=carrier,
            provider="shipmenttrackingapi",
        )
    results = data.get("results")
    if not isinstance(results, list):
        raise ParcelError(
            "Shipment Tracking API returned no results list.",
            reason="invalid_response",
            carrier=carrier,
            provider="shipmenttrackingapi",
        )
    entry = next(
        (
            item
            for item in results
            if isinstance(item, dict)
            and clean_text(item.get("trackingNumber")) == tracking_number
        ),
        next((item for item in results if isinstance(item, dict)), None),
    )
    if entry is None:
        raise ParcelError(
            "Shipment Tracking API returned no result for this number.",
            reason="invalid_response",
            carrier=carrier,
            provider="shipmenttrackingapi",
        )

    error = entry.get("error")
    if isinstance(error, dict):
        code = clean_text(error.get("code")) or "ERROR"
        message = clean_text(error.get("message")) or "lookup failed"
        if code == "TRACKING_NOT_FOUND":
            return not_found_result(
                tracking_number,
                carrier,
                "shipmenttrackingapi",
                "aggregator",
                fetched_at,
            )
        reason = "invalid_number" if code == "INVALID_TRACKING_NUMBER" else "upstream_error"
        if code == "CARRIER_ERROR":
            reason = "upstream_unavailable"
        raise ParcelError(
            f"Shipment Tracking API could not track this number ({code}): {message}",
            reason=reason,
            carrier=carrier,
            provider="shipmenttrackingapi",
        )

    raw_status = clean_text(entry.get("status")) or "unknown"
    status = raw_status if raw_status in STATUSES else "unknown"
    events: list[dict[str, Any]] = []
    raw_events = entry.get("events") or []
    if isinstance(raw_events, list):
        for item in raw_events:
            if not isinstance(item, dict):
                continue
            event_status = clean_text(item.get("status")) or "unknown"
            event = make_event(
                item.get("timestamp"),
                event_status if event_status in STATUSES else "unknown",
                item.get("description"),
                item.get("location"),
            )
            if item.get("timeUnknown") is True:
                event["time_unknown"] = True
            events.append(event)
    events = newest_first(events)

    last_update = events[0]["timestamp"] if events else None
    delivered_at = last_update if status == "delivered" else None
    return build_result(
        tracking_number=tracking_number,
        carrier=carrier,
        provider="shipmenttrackingapi",
        source="aggregator",
        status=status,
        status_label=human_status(status),
        fetched_at=fetched_at,
        estimated_delivery=entry.get("estimatedDelivery"),
        delivered_at=delivered_at,
        last_update=last_update,
        events=events,
    )
