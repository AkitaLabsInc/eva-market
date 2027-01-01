"""Keyless TTC GTFS-Realtime textproto feeds.

The Toronto Transit Commission publishes GTFS-RT snapshots as textproto (no key):

- ``https://gtfsrt.ttc.ca/vehicles/position?format=text``   all surface vehicle positions
- ``https://gtfsrt.ttc.ca/trips/subway?format=text``        subway trip updates
- ``https://gtfsrt.ttc.ca/alerts/all?format=text``          all service alerts
- ``https://bustime.ttc.ca/gtfsrt/trips?debug=true``        surface trip updates (large)
- ``https://bustime.ttc.ca/gtfsrt/alerts?debug=true``       surface alerts

``bustime.ttc.ca/gtfsrt/vehicles?debug=true`` serves the same document as
``gtfsrt.ttc.ca/vehicles/position?format=text`` byte for byte, so it is not a separate kind.
"""

from __future__ import annotations

from typing import Any

from . import gtfsrt
from .textproto import ParseError, parse_textproto
from .transport import FetchError, HttpTransport

HOSTS = frozenset({"gtfsrt.ttc.ca", "bustime.ttc.ca"})
ATTRIBUTION = (
    "Toronto Transit Commission (TTC) GTFS-Realtime (https://gtfsrt.ttc.ca) — "
    "data as published by the TTC"
)

VEHICLE_KINDS = ("vehicles",)
TRIP_KINDS = ("subway_trips", "bus_trips")
ALERT_KINDS = ("alerts", "bus_alerts")
TTC_KINDS = ("vehicles", "subway_trips", "bus_trips", "alerts", "bus_alerts")

# kind -> (url, payload key in normalize_feed output, label)
KINDS: dict[str, dict[str, str]] = {
    "vehicles": {
        "url": "https://gtfsrt.ttc.ca/vehicles/position?format=text",
        "payload": "vehicles",
        "label": "TTC vehicle positions",
    },
    "subway_trips": {
        "url": "https://gtfsrt.ttc.ca/trips/subway?format=text",
        "payload": "trip_updates",
        "label": "TTC subway trip updates",
    },
    "bus_trips": {
        "url": "https://bustime.ttc.ca/gtfsrt/trips?debug=true",
        "payload": "trip_updates",
        "label": "TTC surface trip updates",
    },
    "alerts": {
        "url": "https://gtfsrt.ttc.ca/alerts/all?format=text",
        "payload": "alerts",
        "label": "TTC service alerts",
    },
    "bus_alerts": {
        "url": "https://bustime.ttc.ca/gtfsrt/alerts?debug=true",
        "payload": "alerts",
        "label": "TTC surface service alerts",
    },
}


def fetch_ttc(
    transport: HttpTransport,
    kind: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Fetch and parse one TTC textproto feed; returns header + that kind's list."""
    meta = KINDS.get(kind)
    if meta is None:
        raise ValueError(f"unknown TTC feed kind {kind!r}")
    _, _, body = transport.get_bytes(
        meta["label"],
        meta["url"],
        headers={"Accept": "text/plain, */*;q=0.5"},
        allowed_hosts=HOSTS,
    )
    try:
        text = body.decode("utf-8", "replace")
    except Exception as exc:  # pragma: no cover - decode with replace cannot fail
        raise FetchError(
            f"{meta['label']}: response could not be decoded as text",
            provider=meta["label"],
            kind="parse",
        ) from exc
    try:
        parsed = parse_textproto(text)
    except ParseError as exc:
        raise FetchError(
            f"{meta['label']}: response was not valid textproto ({exc})",
            provider=meta["label"],
            kind="parse",
        ) from exc
    normalized = gtfsrt.normalize_feed(parsed, now)
    return {
        "kind": kind,
        "payload": meta["payload"],
        "endpoint": meta["url"],
        "header": normalized["header"],
        meta["payload"]: normalized[meta["payload"]],
    }


__all__ = [
    "ALERT_KINDS",
    "ATTRIBUTION",
    "HOSTS",
    "KINDS",
    "TRIP_KINDS",
    "TTC_KINDS",
    "VEHICLE_KINDS",
    "fetch_ttc",
]
