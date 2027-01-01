"""Direct carrier API clients and the optional Shipment Tracking API aggregator.

Each direct provider performs its own OAuth/API-key exchange, validates the HTTP status and
hands the JSON body to the pure parsers in ``parsers.py``. The aggregator is only used for
USPS, UPS, FedEx and DHL; Canada Post and Dragonfly always use their direct endpoints.
"""

from __future__ import annotations

import time
import urllib.parse
import uuid
from typing import Any, Callable

from .carriers import CARRIER_BY_ID
from .credentials import (
    AGGREGATOR_ENV,
    aggregator_key,
    require_carrier_credentials,
)
from .errors import ParcelError
from .parsers import (
    not_found_result,
    parse_aggregator,
    parse_canadapost,
    parse_dhl,
    parse_dragonfly,
    parse_fedex,
    parse_ups,
    parse_usps,
)
from .transport import (
    HttpClient,
    as_form,
    basic_auth,
    check_response,
    clear_token_cache,
    fetch_token,
    parse_json,
)

CANADAPOST_TOKEN_URL = (
    "https://api.canadapost-postescanada.ca/prod/devportal-portaildesdeveloppeurs/"
    "cpc-api-native-oauth-provider/oauth2/token"
)
CANADAPOST_TRACKING_BASE = (
    "https://api.canadapost-postescanada.ca/prod/devportal-portaildesdeveloppeurs/"
    "tracking/v1"
)

USPS_TOKEN_URL = "https://apis.usps.com/oauth2/v3/token"
USPS_TRACKING_URL = "https://apis.usps.com/tracking/v3/tracking/{number}"

UPS_TOKEN_URL = "https://onlinetools.ups.com/security/v1/oauth/token"
UPS_TRACKING_URL = "https://onlinetools.ups.com/api/track/v1/details/{number}"

FEDEX_TOKEN_URL = "https://apis.fedex.com/oauth/token"
FEDEX_TRACKING_URL = "https://apis.fedex.com/track/v1/trackingnumbers"

DHL_TRACKING_URL = "https://api-eu.dhl.com/track/shipments"

DRAGONFLY_TRACKING_URLS = (
    "https://dragonflyshipping.ca/cfworker/v3/tracking/{number}/",
    "https://intelcom.ca/cfworker/v3/tracking/{number}/",
)

AGGREGATOR_TRACK_URL = "https://api.shipmenttrackingapi.com/v1/track"

_AGGREGATOR_REASONS = {
    "AUTH_MISSING_API_KEY": "not_configured",
    "AUTH_INVALID_API_KEY": "auth_failed",
    "KEY_INACTIVE": "auth_failed",
    "RATE_LIMIT_EXCEEDED": "rate_limited",
    "MONTHLY_QUOTA_EXCEEDED": "quota_exceeded",
    "IP_QUOTA_EXCEEDED": "quota_exceeded",
    "INVALID_TRACKING_NUMBER": "invalid_number",
    "INVALID_CARRIER": "invalid_carrier",
    "TOO_MANY_TRACKING_NUMBERS": "invalid_number",
    "NOT_FOUND": "http_error",
    "SERVICE_UNAVAILABLE": "upstream_unavailable",
    "INTERNAL_ERROR": "upstream_unavailable",
}


def _quote(number: str) -> str:
    return urllib.parse.quote(number, safe="")


class DirectClient:
    """Carrier-direct tracking clients (OAuth 2.0 client credentials or API key)."""

    def __init__(
        self,
        services: Any,
        *,
        timeout: float = 20.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.services = services
        self.timeout = float(timeout)
        self.clock = clock
        self.http = HttpClient(services, timeout=self.timeout, clock=clock)

    # ── Canada Post ───────────────────────────────────────────────────────────

    def _canadapost_token(self) -> str:
        creds = require_carrier_credentials(self.services, "canadapost")
        return fetch_token(
            self.http,
            provider="canadapost",
            label="Canada Post",
            token_url=CANADAPOST_TOKEN_URL,
            client_id=creds["CANADAPOST_CLIENT_ID"],
            client_secret=creds["CANADAPOST_CLIENT_SECRET"],
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            content=as_form(
                {
                    "scope": "merchant",
                    "grant_type": "client_credentials",
                    "client_id": creds["CANADAPOST_CLIENT_ID"],
                    "client_secret": creds["CANADAPOST_CLIENT_SECRET"],
                }
            ),
            auth_hint=(
                "Check that CANADAPOST_CLIENT_ID and CANADAPOST_CLIENT_SECRET are "
                "correct and the app is subscribed to the Tracking API."
            ),
        )

    def _track_canadapost(self, number: str, fetched_at: str) -> dict[str, Any]:
        token = self._canadapost_token()
        url = f"{CANADAPOST_TRACKING_BASE}/pins/{_quote(number)}/details"
        response = self.http.request(
            "GET",
            url,
            provider="canadapost",
            carrier="canadapost",
            label="Canada Post",
            action="tracking request",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Accept-Language": "en-CA",
            },
        )
        if not check_response(
            response,
            provider="canadapost",
            carrier="canadapost",
            label="Canada Post",
            action="tracking request",
            auth_hint=(
                "Check that CANADAPOST_CLIENT_ID and CANADAPOST_CLIENT_SECRET are "
                "correct and the app is subscribed to the Tracking API."
            ),
            not_found_ok=True,
            invalid_on_400=True,
        ):
            return not_found_result(
                number, "canadapost", "canadapost", "direct", fetched_at
            )
        payload = parse_json(response, provider="canadapost", carrier="canadapost")
        return parse_canadapost(payload, number, fetched_at)

    # ── USPS ──────────────────────────────────────────────────────────────────

    def _usps_token(self) -> str:
        creds = require_carrier_credentials(self.services, "usps")
        return fetch_token(
            self.http,
            provider="usps",
            label="USPS",
            token_url=USPS_TOKEN_URL,
            client_id=creds["USPS_CLIENT_ID"],
            client_secret=creds["USPS_CLIENT_SECRET"],
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json_body={
                "client_id": creds["USPS_CLIENT_ID"],
                "client_secret": creds["USPS_CLIENT_SECRET"],
                "grant_type": "client_credentials",
            },
            auth_hint=(
                "Check that USPS_CLIENT_ID and USPS_CLIENT_SECRET are correct and the "
                "app is subscribed to the USPS Tracking API."
            ),
        )

    def _track_usps(self, number: str, fetched_at: str) -> dict[str, Any]:
        token = self._usps_token()
        url = USPS_TRACKING_URL.format(number=_quote(number)) + "?expand=DETAIL"
        response = self.http.request(
            "GET",
            url,
            provider="usps",
            carrier="usps",
            label="USPS",
            action="tracking request",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
        )
        if not check_response(
            response,
            provider="usps",
            carrier="usps",
            label="USPS",
            action="tracking request",
            auth_hint=(
                "Check that USPS_CLIENT_ID and USPS_CLIENT_SECRET are correct and the "
                "app is subscribed to the USPS Tracking API."
            ),
            not_found_ok=True,
            invalid_on_400=True,
        ):
            return not_found_result(number, "usps", "usps", "direct", fetched_at)
        payload = parse_json(response, provider="usps", carrier="usps")
        return parse_usps(payload, number, fetched_at)

    # ── UPS ───────────────────────────────────────────────────────────────────

    def _ups_token(self) -> str:
        creds = require_carrier_credentials(self.services, "ups")
        return fetch_token(
            self.http,
            provider="ups",
            label="UPS",
            token_url=UPS_TOKEN_URL,
            client_id=creds["UPS_CLIENT_ID"],
            client_secret=creds["UPS_CLIENT_SECRET"],
            headers={
                "Authorization": basic_auth(
                    creds["UPS_CLIENT_ID"], creds["UPS_CLIENT_SECRET"]
                ),
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            content=as_form({"grant_type": "client_credentials"}),
            auth_hint=(
                "Check that UPS_CLIENT_ID and UPS_CLIENT_SECRET are correct for the "
                "UPS OAuth client-credentials app."
            ),
        )

    def _track_ups(self, number: str, fetched_at: str) -> dict[str, Any]:
        token = self._ups_token()
        url = (
            UPS_TRACKING_URL.format(number=_quote(number))
            + "?locale=en_US&returnSignature=false"
        )
        response = self.http.request(
            "GET",
            url,
            provider="ups",
            carrier="ups",
            label="UPS",
            action="tracking request",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "transId": uuid.uuid4().hex,
                "transactionSrc": "EvaPackageTracker",
            },
        )
        if not check_response(
            response,
            provider="ups",
            carrier="ups",
            label="UPS",
            action="tracking request",
            auth_hint=(
                "Check that UPS_CLIENT_ID and UPS_CLIENT_SECRET are correct for the "
                "UPS OAuth client-credentials app."
            ),
            not_found_ok=True,
            invalid_on_400=True,
        ):
            return not_found_result(number, "ups", "ups", "direct", fetched_at)
        payload = parse_json(response, provider="ups", carrier="ups")
        return parse_ups(payload, number, fetched_at)

    # ── FedEx ─────────────────────────────────────────────────────────────────

    def _fedex_token(self) -> str:
        creds = require_carrier_credentials(self.services, "fedex")
        return fetch_token(
            self.http,
            provider="fedex",
            label="FedEx",
            token_url=FEDEX_TOKEN_URL,
            client_id=creds["FEDEX_CLIENT_ID"],
            client_secret=creds["FEDEX_CLIENT_SECRET"],
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            content=as_form(
                {
                    "grant_type": "client_credentials",
                    "client_id": creds["FEDEX_CLIENT_ID"],
                    "client_secret": creds["FEDEX_CLIENT_SECRET"],
                }
            ),
            auth_hint=(
                "Check that FEDEX_CLIENT_ID and FEDEX_CLIENT_SECRET are correct for the "
                "FedEx developer app."
            ),
        )

    def _track_fedex(self, number: str, fetched_at: str) -> dict[str, Any]:
        token = self._fedex_token()
        response = self.http.request(
            "POST",
            FEDEX_TRACKING_URL,
            provider="fedex",
            carrier="fedex",
            label="FedEx",
            action="tracking request",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-locale": "en_US",
                "x-customer-transaction-id": uuid.uuid4().hex,
            },
            json_body={
                "includeDetailedScans": True,
                "trackingInfo": [
                    {"trackingNumberInfo": {"trackingNumber": number}}
                ],
            },
        )
        if not check_response(
            response,
            provider="fedex",
            carrier="fedex",
            label="FedEx",
            action="tracking request",
            auth_hint=(
                "Check that FEDEX_CLIENT_ID and FEDEX_CLIENT_SECRET are correct for the "
                "FedEx developer app."
            ),
            not_found_ok=True,
            invalid_on_400=True,
        ):
            return not_found_result(number, "fedex", "fedex", "direct", fetched_at)
        payload = parse_json(response, provider="fedex", carrier="fedex")
        return parse_fedex(payload, number, fetched_at)

    # ── DHL ───────────────────────────────────────────────────────────────────

    def _track_dhl(self, number: str, fetched_at: str) -> dict[str, Any]:
        creds = require_carrier_credentials(self.services, "dhl")
        query = urllib.parse.urlencode({"trackingNumber": number, "language": "en"})
        url = f"{DHL_TRACKING_URL}?{query}"
        response = self.http.request(
            "GET",
            url,
            provider="dhl",
            carrier="dhl",
            label="DHL",
            action="tracking request",
            headers={
                "DHL-API-Key": creds["DHL_API_KEY"],
                "Accept": "application/json",
            },
        )
        if not check_response(
            response,
            provider="dhl",
            carrier="dhl",
            label="DHL",
            action="tracking request",
            auth_hint=(
                "Check that DHL_API_KEY is a valid Consumer Key for the Shipment "
                "Tracking - Unified API."
            ),
            not_found_ok=True,
            invalid_on_400=True,
        ):
            return not_found_result(number, "dhl", "dhl", "direct", fetched_at)
        payload = parse_json(response, provider="dhl", carrier="dhl")
        return parse_dhl(payload, number, fetched_at)

    # ── Dragonfly Shipping Canada / Intelcom ─────────────────────────────────

    def _track_dragonfly(self, number: str, fetched_at: str) -> dict[str, Any]:
        first_error: ParcelError | None = None
        for index, template in enumerate(DRAGONFLY_TRACKING_URLS):
            url = template.format(number=_quote(number))
            label = "Dragonfly Shipping Canada"
            try:
                response = self.http.request(
                    "GET",
                    url,
                    provider="dragonfly",
                    carrier="dragonfly",
                    label=label,
                    action="tracking request",
                    headers={"Accept": "application/json"},
                )
            except ParcelError as exc:
                if index == 0 and exc.reason in {
                    "network_error",
                    "upstream_unavailable",
                    "refused",
                }:
                    first_error = exc
                    continue
                raise

            status = int(getattr(response, "status", 0) or 0)
            if status == 404:
                # The public endpoint answers 404 for an unknown barcode on both hosts; try
                # the fallback host once, then report not_found.
                if index == 0:
                    continue
                return not_found_result(
                    number, "dragonfly", "dragonfly", "direct", fetched_at
                )
            if status == 429:
                raise ParcelError(
                    "Dragonfly's public tracking endpoint is rate-limiting requests "
                    "(HTTP 429); try again later.",
                    reason="rate_limited",
                    carrier="dragonfly",
                    provider="dragonfly",
                )
            if status >= 500:
                if index == 0:
                    first_error = ParcelError(
                        "Dragonfly's public tracking endpoint is unavailable "
                        f"(HTTP {status}); trying intelcom.ca.",
                        reason="upstream_unavailable",
                        carrier="dragonfly",
                        provider="dragonfly",
                    )
                    continue
                raise ParcelError(
                    f"Dragonfly's public tracking endpoints are unavailable (HTTP {status}).",
                    reason="upstream_unavailable",
                    carrier="dragonfly",
                    provider="dragonfly",
                )

            check_response(
                response,
                provider="dragonfly",
                carrier="dragonfly",
                label=label,
                action="tracking request",
                invalid_on_400=True,
            )
            payload = parse_json(response, provider="dragonfly", carrier="dragonfly")
            if index == 1:
                result = parse_dragonfly(payload, number, fetched_at)
                result.setdefault("notes", []).append(
                    "dragonflyshipping.ca could not be reached; used intelcom.ca fallback."
                )
                return result
            return parse_dragonfly(payload, number, fetched_at)
        if first_error is not None:
            raise first_error
        return not_found_result(
            number, "dragonfly", "dragonfly", "direct", fetched_at
        )

    # ── dispatch ──────────────────────────────────────────────────────────────

    def track(self, carrier: str, number: str, fetched_at: str) -> dict[str, Any]:
        if carrier not in CARRIER_BY_ID:
            raise ParcelError(
                f"Unsupported carrier '{carrier}'.",
                reason="invalid_carrier",
                provider=carrier,
            )
        method = getattr(self, f"_track_{carrier}", None)
        if method is None:
            raise ParcelError(
                f"Unsupported carrier '{carrier}'.",
                reason="invalid_carrier",
                carrier=carrier,
                provider=carrier,
            )
        return method(number, fetched_at)


class AggregatorClient:
    """Optional Shipment Tracking API (shipmenttrackingapi.com) client."""

    def __init__(
        self,
        services: Any,
        *,
        timeout: float = 65.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.services = services
        self.timeout = float(timeout)
        self.clock = clock
        self.http = HttpClient(services, timeout=self.timeout, clock=clock)

    @property
    def configured(self) -> bool:
        return bool(aggregator_key(self.services))

    def _raise_aggregator_error(
        self, *, carrier: str, code: str, status: int
    ) -> ParcelError:
        key = (code or "").upper()
        reason = _AGGREGATOR_REASONS.get(key)
        if reason is None:
            if status in (401, 403):
                reason = "auth_failed"
            elif status == 429:
                reason = "rate_limited"
            elif status == 400:
                reason = "invalid_number"
            elif status >= 500:
                reason = "upstream_unavailable"
            else:
                reason = "http_error"
        if reason == "not_configured":
            message = (
                "Shipment Tracking API is not configured: set "
                f"{AGGREGATOR_ENV} in the profile .env."
            )
        else:
            message = f"Shipment Tracking API lookup failed ({key or f'HTTP {status}'})."
        return ParcelError(
            message,
            reason=reason,
            carrier=carrier,
            provider="shipmenttrackingapi",
        )

    def track(self, carrier: str, number: str, fetched_at: str) -> dict[str, Any]:
        spec = CARRIER_BY_ID.get(carrier)
        if spec is None or spec.aggregator_id is None:
            raise ParcelError(
                f"Shipment Tracking API does not cover carrier '{carrier}'.",
                reason="invalid_carrier",
                carrier=carrier,
                provider="shipmenttrackingapi",
            )
        key = aggregator_key(self.services)
        if not key:
            raise ParcelError(
                "Shipment Tracking API is not configured: set "
                f"{AGGREGATOR_ENV} in the profile .env.",
                reason="not_configured",
                carrier=carrier,
                provider="shipmenttrackingapi",
            )
        response = self.http.request(
            "POST",
            AGGREGATOR_TRACK_URL,
            provider="shipmenttrackingapi",
            carrier=carrier,
            label="Shipment Tracking API",
            action="lookup",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json_body={
                "carrier": spec.aggregator_id,
                "trackingNumbers": [number],
            },
        )
        status = int(getattr(response, "status", 0) or 0)
        if status == 429:
            # Parse the JSON error to distinguish the monthly / IP quotas from the
            # per-minute limit before falling back to a generic rate-limit error.
            try:
                payload = parse_json(
                    response, provider="shipmenttrackingapi", carrier=carrier
                )
            except ParcelError:
                payload = None
            code = ""
            if isinstance(payload, dict):
                error = payload.get("error")
                if isinstance(error, dict):
                    code = str(error.get("code") or "")
            raise self._raise_aggregator_error(carrier=carrier, code=code, status=status)

        if not 200 <= status < 300:
            try:
                payload = parse_json(
                    response, provider="shipmenttrackingapi", carrier=carrier
                )
            except ParcelError:
                payload = None
            code = ""
            message = ""
            if isinstance(payload, dict):
                error = payload.get("error")
                if isinstance(error, dict):
                    code = str(error.get("code") or "")
                    message = str(error.get("message") or "")
            if payload is None:
                check_response(
                    response,
                    provider="shipmenttrackingapi",
                    carrier=carrier,
                    label="Shipment Tracking API",
                    action="lookup",
                    auth_hint=f"Check that {AGGREGATOR_ENV} is a valid key.",
                    invalid_on_400=True,
                )
            error = self._raise_aggregator_error(
                carrier=carrier, code=code, status=status
            )
            if message:
                error = ParcelError(
                    f"{error} ({message})",
                    reason=error.reason,
                    carrier=carrier,
                    provider="shipmenttrackingapi",
                )
            raise error

        payload = parse_json(response, provider="shipmenttrackingapi", carrier=carrier)
        if not isinstance(payload, dict):
            raise ParcelError(
                "Shipment Tracking API returned an unexpected response shape.",
                reason="invalid_response",
                carrier=carrier,
                provider="shipmenttrackingapi",
            )
        if not payload.get("success"):
            error = payload.get("error")
            code = ""
            message = ""
            if isinstance(error, dict):
                code = str(error.get("code") or "")
                message = str(error.get("message") or "")
            exc = self._raise_aggregator_error(
                carrier=carrier, code=code, status=status
            )
            if message:
                exc = ParcelError(
                    f"{exc} ({message})",
                    reason=exc.reason,
                    carrier=carrier,
                    provider="shipmenttrackingapi",
                )
            raise exc
        return parse_aggregator(payload, number, carrier, fetched_at)


# Re-exported for callers/tests that want to reset the process-local OAuth token cache.
__all__ = [
    "AGGREGATOR_TRACK_URL",
    "CANADAPOST_TOKEN_URL",
    "CANADAPOST_TRACKING_BASE",
    "DHL_TRACKING_URL",
    "DRAGONFLY_TRACKING_URLS",
    "DirectClient",
    "AggregatorClient",
    "FEDEX_TOKEN_URL",
    "FEDEX_TRACKING_URL",
    "UPS_TOKEN_URL",
    "UPS_TRACKING_URL",
    "USPS_TOKEN_URL",
    "USPS_TRACKING_URL",
    "clear_token_cache",
]
