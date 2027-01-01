"""Carrier registry, aliases, tracking-number auto-detection and public URLs.

Everything in this module is pure (no network, no Eva services). Credential environment
names are declared here so the manifest, service and tests share one source of truth.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CarrierSpec:
    id: str
    label: str
    aliases: tuple[str, ...]
    auth_type: str
    env: tuple[str, ...]
    credentials_required: bool
    aggregator_id: str | None
    tracking_url_template: str
    detect_description: str
    notes: str


CARRIERS: tuple[CarrierSpec, ...] = (
    CarrierSpec(
        id="canadapost",
        label="Canada Post",
        aliases=("canada-post", "canada_post", "canada post", "cp", "postescanada"),
        auth_type="oauth2_client_credentials",
        env=("CANADAPOST_CLIENT_ID", "CANADAPOST_CLIENT_SECRET"),
        credentials_required=True,
        aggregator_id=None,
        tracking_url_template=(
            "https://www.canadapost-postescanada.ca/track-reperage/en#/details/{number}"
        ),
        detect_description="16 digits, or 13 characters ending in CA (international items)",
        notes=(
            "Uses the Canada Post Developer Portal REST Tracking v1 API over OAuth 2.0 "
            "client credentials. A Test app returns stubbed data, not live parcels."
        ),
    ),
    CarrierSpec(
        id="usps",
        label="USPS",
        aliases=(
            "us-postal",
            "us_postal",
            "united states postal service",
            "unitedstatespostalservice",
            "usps-api",
        ),
        auth_type="oauth2_client_credentials",
        env=("USPS_CLIENT_ID", "USPS_CLIENT_SECRET"),
        credentials_required=True,
        aggregator_id="usps",
        tracking_url_template=(
            "https://tools.usps.com/go/TrackConfirmAction?tLabels={number}"
        ),
        detect_description=(
            "20-22 digits starting with a USPS service prefix (91-95 or 70), or "
            "13 characters ending in US"
        ),
        notes=(
            "Uses the USPS APIs v3 OAuth 2.0 client-credentials token and Tracking v3 "
            "JSON API. The retired Web Tools XML API is not used."
        ),
    ),
    CarrierSpec(
        id="ups",
        label="UPS",
        aliases=("ups-api", "united-parcel-service"),
        auth_type="oauth2_client_credentials",
        env=("UPS_CLIENT_ID", "UPS_CLIENT_SECRET"),
        credentials_required=True,
        aggregator_id="ups",
        tracking_url_template="https://www.ups.com/track?loc=en_US&tracknum={number}",
        detect_description="18 characters starting with 1Z",
        notes=(
            "Uses UPS OAuth client credentials against the production Track v1 API. "
            "UPS keeps tracking data for roughly 120 days."
        ),
    ),
    CarrierSpec(
        id="fedex",
        label="FedEx",
        aliases=("fed-ex", "fedex-express", "fedex-ground"),
        auth_type="oauth2_client_credentials",
        env=("FEDEX_CLIENT_ID", "FEDEX_CLIENT_SECRET"),
        credentials_required=True,
        aggregator_id="fedex",
        tracking_url_template=(
            "https://www.fedex.com/fedex/tracking?tracknumbers={number}"
        ),
        detect_description="12 or 15 digits (also explicit only: 20 or 22 digits)",
        notes=(
            "Uses FedEx OAuth client credentials against Track v1 "
            "(POST /track/v1/trackingnumbers)."
        ),
    ),
    CarrierSpec(
        id="dhl",
        label="DHL",
        aliases=("dhl-express", "dhl-ecommerce", "dhl-unified", "dhl-api"),
        auth_type="api_key",
        env=("DHL_API_KEY",),
        credentials_required=True,
        aggregator_id="dhl",
        tracking_url_template=(
            "https://www.dhl.com/en/express/tracking.html?AWB={number}"
        ),
        detect_description=(
            "10 digits (DHL Express), or 20 digits starting with 0034/0037 (DHL Parcel DE)"
        ),
        notes=(
            "Uses the DHL Shipment Tracking - Unified API with an API key in the "
            "DHL-API-Key header; one tracking number per request."
        ),
    ),
    CarrierSpec(
        id="dragonfly",
        label="Dragonfly Shipping Canada (Intelcom)",
        aliases=(
            "intelcom",
            "intelcom-ca",
            "intelcom express",
            "dragonfly-ca",
            "dragonflycanada",
            "dragonfly shipping",
            "dragonflyshipping",
            "dragonflyshippingcanada",
        ),
        auth_type="none",
        env=(),
        credentials_required=False,
        aggregator_id=None,
        tracking_url_template=(
            "https://dragonflyshipping.ca/en/track-your-package/?tracking-id={number}"
        ),
        detect_description=(
            "INTLCM…, DELCF…, DLV… and DRNFLY… barcodes"
        ),
        notes=(
            "Uses the keyless public JSON endpoint that powers Dragonfly's own tracking "
            "page (dragonflyshipping.ca, with intelcom.ca as fallback). The endpoint is "
            "undocumented and may change."
        ),
    ),
)

CARRIER_BY_ID: dict[str, CarrierSpec] = {spec.id: spec for spec in CARRIERS}

_ALIAS_INDEX: dict[str, str] = {}
for _spec in CARRIERS:
    _ALIAS_INDEX[_spec.id] = _spec.id
    for _alias in _spec.aliases:
        _ALIAS_INDEX[_alias] = _spec.id


def _alias_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


_ALIAS_INDEX = {_alias_key(key): value for key, value in _ALIAS_INDEX.items()}


def resolve_carrier(value: object) -> str | None:
    """Resolve a carrier id or alias to its canonical id, or None when unknown."""
    if value is None:
        return None
    key = _alias_key(str(value))
    if not key:
        return None
    return _ALIAS_INDEX.get(key)


def carrier_ids_text() -> str:
    return ", ".join(spec.id for spec in CARRIERS)


# ── tracking-number normalization and auto-detection ──────────────────────────

MIN_TRACKING_LENGTH = 6
MAX_TRACKING_LENGTH = 42

_DETECT_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("dragonfly", re.compile(r"^INTLCM[A-Z0-9]{6,}$"), "INTLCM..."),
    ("dragonfly", re.compile(r"^DELCF[0-9]{6,}$"), "DELCF..."),
    ("dragonfly", re.compile(r"^DLV[A-Z0-9]{8,}$"), "DLV..."),
    ("dragonfly", re.compile(r"^DRNFLY[0-9]{7}$"), "DRNFLY..."),
    ("ups", re.compile(r"^1Z[0-9A-Z]{16}$"), "UPS 1Z..."),
    ("usps", re.compile(r"^[A-Z]{2}[0-9]{9}US$"), "...US international"),
    ("canadapost", re.compile(r"^[A-Z]{2}[0-9]{9}CA$"), "...CA international"),
    ("canadapost", re.compile(r"^[0-9]{16}$"), "16 digits"),
    ("dhl", re.compile(r"^003[47][0-9]{16}$"), "20-digit DHL Parcel DE"),
    ("dhl", re.compile(r"^[0-9]{10}$"), "10 digits"),
    ("fedex", re.compile(r"^[0-9]{12}$"), "12 digits"),
    ("fedex", re.compile(r"^[0-9]{15}$"), "15 digits"),
    ("usps", re.compile(r"^(?:9[1-5]|70)[0-9]{18,20}$"), "USPS service-prefixed digits"),
)


def clean_tracking_number(value: object) -> str:
    """Strip spaces/hyphens and uppercase a tracking number for API calls."""
    return re.sub(r"[\s\-]+", "", str(value or "")).strip().upper()


def tracking_number_problem(value: object) -> str | None:
    """Return a human-readable validation problem, or None when the number looks usable."""
    number = clean_tracking_number(value)
    if not number:
        return "A tracking number is required."
    if not number.isascii() or not number.isalnum():
        return (
            "Tracking numbers may contain only letters and digits (after removing spaces "
            "and hyphens)."
        )
    if len(number) < MIN_TRACKING_LENGTH:
        return f"Tracking numbers must be at least {MIN_TRACKING_LENGTH} characters."
    if len(number) > MAX_TRACKING_LENGTH:
        return f"Tracking numbers must be at most {MAX_TRACKING_LENGTH} characters."
    return None


def detect_carrier(tracking_number: object) -> tuple[str, str] | None:
    """Detect a carrier from the tracking number's format.

    Returns ``(carrier_id, rule_description)`` or ``None`` when no rule is confident.
    Explicit ``carrier`` input always wins over this best-effort detection.
    """
    number = clean_tracking_number(tracking_number)
    for carrier_id, pattern, label in _DETECT_RULES:
        if pattern.fullmatch(number):
            return carrier_id, label
    return None


def tracking_url(carrier_id: str, tracking_number: object) -> str | None:
    spec = CARRIER_BY_ID.get(carrier_id)
    if spec is None:
        return None
    number = urllib.parse.quote(clean_tracking_number(tracking_number), safe="")
    return spec.tracking_url_template.replace("{number}", number)
