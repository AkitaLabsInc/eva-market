"""Service-layer tests: auto-detection, caching, batch lookup and carrier readiness."""

from __future__ import annotations

import json

import pytest

from conftest import (
    ALL_CARRIER_SECRETS,
    CLOCK,
    CLOCK_ISO,
    DIRECT_SECRETS,
    fixture_json,
    json_response,
    submodule,
    token_json,
)

UPS_NUMBER = "1Z999AA10123456784"
USPS_NUMBER = "9400111899223397910390"
FEDEX_NUMBER = "794644790132"
DRAGONFLY_NUMBER = "INTLCMJ012345678"


def _ups_routes():
    return [
        (
            "POST",
            "onlinetools.ups.com/security/v1/oauth/token",
            json_response(token_json("ups-token", 14399)),
        ),
        (
            "GET",
            f"/api/track/v1/details/{UPS_NUMBER}",
            json_response(fixture_json("ups_details.json")),
        ),
    ]


def test_auto_detect_uses_aggregator_when_configured(service_factory):
    routes = [
        (
            "POST",
            "api.shipmenttrackingapi.com/v1/track",
            json_response(fixture_json("aggregator_track.json")),
        )
    ]
    service, fake, _, _ = service_factory(
        routes, secrets={"TRACKING_API_KEY": "sta_test_key"}
    )

    result = service.track(UPS_NUMBER)

    assert result["carrier"] == "ups"
    assert result["detected_by"] == "format:UPS 1Z..."
    assert result["provider"] == "shipmenttrackingapi"
    assert fake.requests[0]["json"]["trackingNumbers"] == [UPS_NUMBER]


def test_auto_detects_usps_without_carrier_argument(service_factory):
    routes = [
        (
            "POST",
            "apis.usps.com/oauth2/v3/token",
            json_response(token_json("usps-token")),
        ),
        (
            "GET",
            f"/tracking/v3/tracking/{USPS_NUMBER}",
            json_response(fixture_json("usps_detail.json")),
        ),
    ]
    service, _, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(USPS_NUMBER)

    assert result["carrier"] == "usps"
    assert result["detected_by"] == "format:USPS service-prefixed digits"
    assert result["status"] == "in_transit"


def test_result_cache_hits_refresh_and_ttl(service_factory):
    service, fake, clock, _ = service_factory(_ups_routes(), secrets=DIRECT_SECRETS)

    first = service.track(UPS_NUMBER)
    assert first["carrier"] == "ups"
    assert first["detected_by"] == "format:UPS 1Z..."
    assert first["cached"] is False
    assert first["cache_age_seconds"] == 0
    assert first["fetched_at"] == CLOCK_ISO
    assert len(fake.calls("details")) == 1

    second = service.track(UPS_NUMBER)
    assert second["cached"] is True
    assert second["cache_age_seconds"] == 0
    assert second["fetched_at"] == CLOCK_ISO
    assert len(fake.calls("details")) == 1

    clock.advance(10)
    third = service.track(UPS_NUMBER)
    assert third["cached"] is True
    assert third["cache_age_seconds"] == 10
    assert len(fake.calls("details")) == 1

    refreshed = service.track(UPS_NUMBER, refresh=True)
    assert refreshed["cached"] is False
    assert refreshed["fetched_at"] == "2027-01-01T22:30:10Z"
    assert len(fake.calls("details")) == 2

    clock.advance(301)
    expired = service.track(UPS_NUMBER)
    assert expired["cached"] is False
    assert len(fake.calls("details")) == 3


def test_cache_can_be_disabled(service_factory):
    service, fake, _, _ = service_factory(
        _ups_routes(), secrets=DIRECT_SECRETS, settings={"cache_ttl_seconds": 0}
    )

    assert service.track(UPS_NUMBER)["cached"] is False
    assert service.track(UPS_NUMBER)["cached"] is False
    assert len(fake.calls("details")) == 2


def test_not_found_results_are_not_cached(service_factory):
    routes = [
        (
            "GET",
            "dragonflyshipping.ca/cfworker/v3/tracking/",
            json_response(fixture_json("dragonfly_not_found.json")),
        )
    ]
    service, fake, _, _ = service_factory(routes, secrets={})

    first = service.track(DRAGONFLY_NUMBER, carrier="dragonfly")
    second = service.track(DRAGONFLY_NUMBER, carrier="dragonfly")
    assert first["status"] == second["status"] == "not_found"
    assert first["cached"] is second["cached"] is False
    assert len(fake.requests) == 2


def test_explicit_carrier_overrides_format_detection(service_factory):
    routes = [
        (
            "POST",
            "onlinetools.ups.com/security/v1/oauth/token",
            json_response(token_json("ups-token", 14399)),
        ),
        (
            "GET",
            f"/api/track/v1/details/{FEDEX_NUMBER}",
            json_response(fixture_json("ups_details.json")),
        ),
    ]
    service, _, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    # A 12-digit FedEx-looking number forced to UPS uses the UPS API.
    result = service.track(FEDEX_NUMBER, carrier="ups")

    assert result["carrier"] == "ups"
    assert result["tracking_number"] == FEDEX_NUMBER
    assert result["detected_by"] == "explicit"
    assert result["status"] == "delivered"


def test_unknown_or_invalid_inputs(service_factory):
    service, fake, _, _ = service_factory([], secrets={})
    errors = submodule("errors")

    with pytest.raises(errors.ParcelError) as caught:
        service.track("12345678901234567890")
    assert caught.value.reason == "carrier_unknown"
    assert "canadapost" in str(caught.value) and "dragonfly" in str(caught.value)

    with pytest.raises(errors.ParcelError) as caught:
        service.track(UPS_NUMBER, carrier="purolator")
    assert caught.value.reason == "invalid_carrier"

    with pytest.raises(errors.ParcelError) as caught:
        service.track("not a tracking number!")
    assert caught.value.reason == "invalid_number"
    assert fake.requests == []


def test_track_list_returns_per_number_results(service_factory):
    routes = [
        (
            "GET",
            "dragonflyshipping.ca/cfworker/v3/tracking/",
            json_response(fixture_json("dragonfly_found.json")),
        ),
        *_ups_routes(),
    ]
    service, _, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track_list([DRAGONFLY_NUMBER, "ABC123", UPS_NUMBER])

    assert result["ok"] is False
    assert result["count"] == 3
    assert result["succeeded"] == 2
    assert result["failed"] == 1
    assert result["fetched_at"] == CLOCK_ISO
    first, second, third = result["results"]
    assert first["ok"] is True and first["carrier"] == "dragonfly"
    assert first["status"] == "delivered"
    assert second["ok"] is False
    assert second["tracking_number"] == "ABC123"
    assert second["error"]["reason"] == "carrier_unknown"
    assert third["ok"] is True and third["carrier"] == "ups"
    assert third["status"] == "delivered"


def test_track_list_all_success_is_ok(service_factory):
    service, _, _, _ = service_factory(_ups_routes(), secrets=DIRECT_SECRETS)
    result = service.track_list([UPS_NUMBER, UPS_NUMBER.lower()])
    assert result["ok"] is True
    assert result["succeeded"] == 2
    # The duplicate lookup is served from cache.
    assert result["results"][0]["cached"] is False
    assert result["results"][1]["cached"] is True


def test_track_list_bounds(service_factory):
    service, _, _, _ = service_factory([], secrets={})
    errors = submodule("errors")

    with pytest.raises(errors.ParcelError) as caught:
        service.track_list([])
    assert caught.value.reason == "invalid_number"

    with pytest.raises(errors.ParcelError) as caught:
        service.track_list([UPS_NUMBER] * 11)
    assert caught.value.reason == "invalid_number"


def test_carrier_list_without_credentials(service_factory):
    service, fake, _, _ = service_factory([], secrets={})

    result = service.carrier_list()

    assert result["count"] == 6
    assert result["aggregator"]["configured"] is False
    rows = {row["id"]: row for row in result["carriers"]}
    for carrier in ("canadapost", "usps", "ups", "fedex", "dhl"):
        assert rows[carrier]["direct_configured"] is False
        assert rows[carrier]["available"] is False
        assert rows[carrier]["missing_env"] == rows[carrier]["env"]
    assert rows["canadapost"]["missing_env"] == [
        "CANADAPOST_CLIENT_ID",
        "CANADAPOST_CLIENT_SECRET",
    ]
    assert rows["dhl"]["missing_env"] == ["DHL_API_KEY"]
    dragonfly = rows["dragonfly"]
    assert dragonfly["credentials_required"] is False
    assert dragonfly["direct_configured"] is True
    assert dragonfly["available"] is True
    assert dragonfly["missing_env"] == []
    assert fake.requests == []
    assert "disclosure" in result


def test_carrier_list_with_aggregator_key_only(service_factory):
    service, _, _, _ = service_factory(
        [], secrets={"TRACKING_API_KEY": "sta_test_key"}
    )
    result = service.carrier_list()
    rows = {row["id"]: row for row in result["carriers"]}

    assert result["aggregator"]["configured"] is True
    for carrier in ("usps", "ups", "fedex", "dhl"):
        assert rows[carrier]["direct_configured"] is False
        assert rows[carrier]["via_aggregator"] is True
        assert rows[carrier]["available"] is True
        assert rows[carrier]["missing_env"]
    assert rows["canadapost"]["direct_configured"] is False
    assert rows["canadapost"]["via_aggregator"] is False
    assert rows["canadapost"]["available"] is False
    assert rows["dragonfly"]["available"] is True


def test_carrier_list_with_all_credentials_never_echoes_secrets(service_factory):
    service, _, _, _ = service_factory([], secrets=ALL_CARRIER_SECRETS)
    result = service.carrier_list()
    rows = {row["id"]: row for row in result["carriers"]}

    assert result["aggregator"]["configured"] is True
    for carrier in ("canadapost", "usps", "ups", "fedex", "dhl"):
        assert rows[carrier]["direct_configured"] is True
        assert rows[carrier]["available"] is True
        assert rows[carrier]["missing_env"] == []
    for carrier in ("usps", "ups", "fedex", "dhl"):
        assert rows[carrier]["via_aggregator"] is True
    assert rows["canadapost"]["via_aggregator"] is False
    assert rows["dragonfly"]["via_aggregator"] is False

    rendered = json.dumps(result)
    for value in ALL_CARRIER_SECRETS.values():
        assert value not in rendered


def test_configured_timeouts_are_passed_to_http(service_factory):
    service, fake, _, _ = service_factory(
        _ups_routes(),
        secrets=DIRECT_SECRETS,
        settings={"request_timeout_seconds": 12, "aggregator_timeout_seconds": 33},
    )
    service.track(UPS_NUMBER)
    assert fake.calls("oauth/token")[0]["timeout"] == 12
    assert fake.calls("details")[0]["timeout"] == 12

    agg_routes = [
        (
            "POST",
            "api.shipmenttrackingapi.com/v1/track",
            json_response(fixture_json("aggregator_track.json")),
        )
    ]
    agg_service, agg_fake, _, _ = service_factory(
        agg_routes,
        secrets={"TRACKING_API_KEY": "sta_test_key"},
        settings={"aggregator_timeout_seconds": 33},
    )
    agg_service.track(UPS_NUMBER, carrier="ups")
    assert agg_fake.requests[0]["timeout"] == 33


def test_aggregator_failure_without_direct_creds_names_both_options(service_factory):
    routes = [
        (
            "POST",
            "api.shipmenttrackingapi.com/v1/track",
            json_response(fixture_json("aggregator_quota_error.json"), status=429),
        )
    ]
    service, _, _, _ = service_factory(
        routes, secrets={"TRACKING_API_KEY": "sta_test_key"}
    )
    errors = submodule("errors")

    with pytest.raises(errors.ParcelError) as caught:
        service.track(UPS_NUMBER, carrier="ups")
    message = str(caught.value)
    assert caught.value.reason == "quota_exceeded"
    assert "MONTHLY_QUOTA_EXCEEDED" in message
    assert "UPS_CLIENT_ID" in message and "UPS_CLIENT_SECRET" in message
