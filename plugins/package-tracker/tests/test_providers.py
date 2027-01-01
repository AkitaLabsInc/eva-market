"""Provider tests: direct carrier clients, OAuth handling, aggregator fallback, errors."""

from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs

import pytest
from hermes_sdk import HttpResponse

from conftest import (
    DIRECT_SECRETS,
    fixture_json,
    header,
    json_response,
    submodule,
    token_json,
)

CANADAPOST_NUMBER = "7023210215628702"
USPS_NUMBER = "9400111899223397910390"
UPS_NUMBER = "1Z999AA10123456784"
FEDEX_NUMBER = "794644790132"
DHL_NUMBER = "7777777770"
DRAGONFLY_NUMBER = "INTLCMJ012345678"


def _form(record):
    return parse_qs((record.get("content") or b"").decode("utf-8"))


# ── direct providers ──────────────────────────────────────────────────────────


def test_canadapost_direct_lookup(service_factory):
    routes = [
        (
            "POST",
            "cpc-api-native-oauth-provider/oauth2/token",
            json_response(token_json("cp-token", 3600)),
        ),
        (
            "GET",
            f"/pins/{CANADAPOST_NUMBER}/details",
            json_response(fixture_json("canadapost_details.json")),
        ),
    ]
    service, fake, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(CANADAPOST_NUMBER, carrier="canadapost")

    assert result["carrier"] == "canadapost"
    assert result["status"] == "delivered"
    assert result["status_label"] == "Delivered"
    assert result["status_code"] == "1496"
    assert result["service"] == "Expedited Parcels"
    assert result["estimated_delivery"] == "2023-12-11T00:00:00.000Z"
    assert result["destination"] == {
        "city": None,
        "state": None,
        "postal_code": "E2V1C0",
        "country": None,
    }
    assert result["events"][0]["timestamp"] == "2023-12-11T11:59:59-04:00"
    assert result["events"][0]["status"] == "delivered"
    assert result["event_count"] == 2
    assert result["provider"] == "canadapost"
    assert result["source"] == "direct"
    assert result["detected_by"] == "explicit"

    token_call, track_call = fake.requests
    assert header(token_call, "authorization") == ""  # credentials travel in the body
    form = _form(token_call)
    assert form["grant_type"] == ["client_credentials"]
    assert form["scope"] == ["merchant"]
    assert form["client_id"] == ["cp-client-id"]
    assert form["client_secret"] == ["cp-client-secret"]
    assert "api.canadapost-postescanada.ca/prod/devportal-portaildesdeveloppeurs/tracking/v1" in track_call["url"]
    assert header(track_call, "authorization") == "Bearer cp-token"
    assert header(track_call, "accept") == "application/json"


def test_canadapost_token_is_cached_between_lookups(service_factory):
    routes = [
        (
            "POST",
            "cpc-api-native-oauth-provider/oauth2/token",
            json_response(token_json("cp-token", 3600)),
        ),
        (
            "GET",
            f"/pins/{CANADAPOST_NUMBER}/details",
            json_response(fixture_json("canadapost_details.json")),
        ),
    ]
    service, fake, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)
    service.track(CANADAPOST_NUMBER, carrier="canadapost")
    service.track(CANADAPOST_NUMBER, carrier="canadapost", refresh=True)
    assert len(fake.calls("oauth2/token")) == 1
    assert len(fake.calls(CANADAPOST_NUMBER)) == 2


def test_usps_direct_lookup(service_factory):
    routes = [
        (
            "POST",
            "apis.usps.com/oauth2/v3/token",
            json_response(token_json("usps-token", "3600")),
        ),
        (
            "GET",
            f"/tracking/v3/tracking/{USPS_NUMBER}",
            json_response(fixture_json("usps_detail.json")),
        ),
    ]
    service, fake, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(USPS_NUMBER, carrier="usps")

    assert result["carrier"] == "usps"
    assert result["status"] == "in_transit"
    assert result["status_label"] == "USPS in possession of item"
    assert result["service"] == "Priority Mail®"
    assert result["origin"] == {
        "city": "RICHMOND",
        "state": "VA",
        "postal_code": "23227",
        "country": None,
    }
    assert result["destination"] == {
        "city": "CEDAR RAPIDS",
        "state": "IA",
        "postal_code": "52404",
        "country": None,
    }
    assert result["events"][0]["timestamp"] == "2023-08-02T07:31:00Z"
    assert result["events"][0]["location"] == "RICHMOND, VA, 23227, US"

    token_call = fake.calls("oauth2/v3/token")[0]
    assert token_call["json"] == {
        "client_id": "usps-client-id",
        "client_secret": "usps-client-secret",
        "grant_type": "client_credentials",
    }
    track_call = fake.calls("tracking/v3/tracking")[0]
    assert header(track_call, "authorization") == "Bearer usps-token"
    assert track_call["query"]["expand"] == ["DETAIL"]


def test_ups_direct_lookup(service_factory):
    routes = [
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
    service, fake, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(UPS_NUMBER, carrier="ups")

    assert result["status"] == "delivered"
    assert result["status_label"] == "Delivered"
    assert result["service"] == "UPS Ground"
    assert result["origin"] == {
        "city": "ATLANTA",
        "state": "GA",
        "postal_code": "30301",
        "country": "US",
    }
    assert result["destination"] == {
        "city": "PARAMUS",
        "state": "NJ",
        "postal_code": "07652",
        "country": "US",
    }
    assert result["events"][0]["timestamp"] == "2022-01-26T21:30:00-05:00"
    assert result["events"][1]["status"] == "pending"
    assert result["event_count"] == 2
    assert result["delivered_at"] == "2022-01-26T21:30:00-05:00"

    token_call = fake.calls("security/v1/oauth/token")[0]
    expected_basic = base64.b64encode(b"ups-client-id:ups-client-secret").decode()
    assert header(token_call, "authorization") == f"Basic {expected_basic}"
    assert _form(token_call)["grant_type"] == ["client_credentials"]
    track_call = fake.calls("api/track/v1/details")[0]
    assert header(track_call, "authorization") == "Bearer ups-token"
    assert header(track_call, "transid")
    assert header(track_call, "transactionsrc") == "EvaPackageTracker"
    assert track_call["query"]["locale"] == ["en_US"]
    assert track_call["query"]["returnSignature"] == ["false"]


def test_fedex_direct_lookup(service_factory):
    routes = [
        (
            "POST",
            "apis.fedex.com/oauth/token",
            json_response(token_json("fedex-token", 3600)),
        ),
        (
            "POST",
            "apis.fedex.com/track/v1/trackingnumbers",
            json_response(fixture_json("fedex_track.json")),
        ),
    ]
    service, fake, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(FEDEX_NUMBER, carrier="fedex")

    assert result["status"] == "delivered"
    assert result["status_label"] == "Delivered"
    assert result["status_code"] == "DL"
    assert result["service"] == "FedEx 2Day"
    assert result["signed_by"] == "A SIGNER"
    assert result["estimated_delivery"] == "2026-11-04T20:00:00-05:00"
    assert result["estimated_delivery_window"] == {
        "from": "2026-11-04T09:00:00-05:00",
        "to": "2026-11-04T20:00:00-05:00",
    }
    assert result["delivered_at"] == "2026-11-04T10:12:00-05:00"
    assert result["origin"] == {
        "city": "MEMPHIS",
        "state": "TN",
        "postal_code": "38118",
        "country": "US",
    }
    assert result["destination"] == {
        "city": "TORONTO",
        "state": "ON",
        "postal_code": "M5V 2T6",
        "country": "CA",
    }
    assert result["event_count"] == 2
    assert result["events"][0]["status"] == "delivered"
    assert result["events"][1]["status"] == "in_transit"

    token_call = fake.calls("apis.fedex.com/oauth/token")[0]
    assert _form(token_call)["client_id"] == ["fedex-client-id"]
    assert _form(token_call)["client_secret"] == ["fedex-client-secret"]
    track_call = fake.calls("track/v1/trackingnumbers")[0]
    assert header(track_call, "authorization") == "Bearer fedex-token"
    assert header(track_call, "x-locale") == "en_US"
    assert track_call["json"] == {
        "includeDetailedScans": True,
        "trackingInfo": [{"trackingNumberInfo": {"trackingNumber": FEDEX_NUMBER}}],
    }


def test_dhl_direct_lookup(service_factory):
    routes = [
        (
            "GET",
            "api-eu.dhl.com/track/shipments",
            json_response(fixture_json("dhl_shipments.json")),
        )
    ]
    service, fake, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(DHL_NUMBER, carrier="dhl")

    assert result["status"] == "in_transit"
    assert result["status_label"] == "The shipment is pending completion of customs inspection."
    assert result["service"] == "EXPRESS WORLDWIDE"
    assert result["estimated_delivery"] == "2023-03-03T18:00:00Z"
    assert result["origin"] == {
        "city": "AMSTERDAM",
        "state": None,
        "postal_code": "1043 AG",
        "country": "NL",
    }
    assert result["destination"] == {
        "city": "BERLIN",
        "state": None,
        "postal_code": "10115",
        "country": "DE",
    }
    assert result["event_count"] == 2
    assert result["events"][0]["timestamp"] == "2023-03-02T07:53:47Z"
    assert result["events"][1]["status"] == "pending"

    track_call = fake.requests[0]
    assert header(track_call, "dhl-api-key") == "dhl-api-key"
    assert track_call["query"]["trackingNumber"] == [DHL_NUMBER]
    assert track_call["query"]["language"] == ["en"]


def test_dragonfly_direct_lookup(service_factory):
    routes = [
        (
            "GET",
            f"dragonflyshipping.ca/cfworker/v3/tracking/{DRAGONFLY_NUMBER}/",
            json_response(fixture_json("dragonfly_found.json")),
        )
    ]
    service, fake, _, _ = service_factory(routes, secrets={})

    result = service.track(DRAGONFLY_NUMBER, carrier="dragonfly")

    assert result["status"] == "delivered"
    assert result["status_label"] == "Delivered - No Signature"
    assert result["status_code"] == "601"
    assert result["service"] == "SMDYEXP"
    assert result["estimated_delivery"] == "2026-10-05T23:25:00.000Z"
    assert result["estimated_delivery_window"] == {
        "from": "2026-10-05T23:25:00.000Z",
        "to": "2026-10-06T03:25:00.000Z",
    }
    assert result["delivered_at"] == "2026-10-05T23:11:48Z"
    assert result["event_count"] == 3  # the hidden scan is dropped
    assert [event["code"] for event in result["events"]] == ["601", "300", "0"]
    assert result["provider"] == "dragonfly"
    assert result["source"] == "direct"
    assert len(fake.requests) == 1


def test_dragonfly_falls_back_to_intelcom(service_factory):
    routes = [
        (
            "GET",
            "dragonflyshipping.ca/cfworker/v3/tracking/",
            json_response({"error": "unavailable"}, status=503),
        ),
        (
            "GET",
            f"intelcom.ca/cfworker/v3/tracking/{DRAGONFLY_NUMBER}/",
            json_response(fixture_json("dragonfly_found.json")),
        ),
    ]
    service, fake, _, _ = service_factory(routes, secrets={})

    result = service.track(DRAGONFLY_NUMBER, carrier="dragonfly")

    assert result["status"] == "delivered"
    assert any("intelcom.ca fallback" in note for note in result["notes"])
    assert len(fake.requests) == 2
    assert "dragonflyshipping.ca" in fake.requests[0]["url"]
    assert "intelcom.ca" in fake.requests[1]["url"]


def test_dragonfly_not_found_is_a_result(service_factory):
    routes = [
        (
            "GET",
            "dragonflyshipping.ca/cfworker/v3/tracking/",
            json_response(fixture_json("dragonfly_not_found.json")),
        )
    ]
    service, _, _, _ = service_factory(routes, secrets={})

    result = service.track(DRAGONFLY_NUMBER, carrier="dragonfly")

    assert result["status"] == "not_found"
    assert result["found"] is False
    assert result["events"] == []
    assert result["event_count"] == 0


@pytest.mark.parametrize(
    ("carrier", "env_names"),
    [
        ("canadapost", ("CANADAPOST_CLIENT_ID", "CANADAPOST_CLIENT_SECRET")),
        ("usps", ("USPS_CLIENT_ID", "USPS_CLIENT_SECRET")),
        ("ups", ("UPS_CLIENT_ID", "UPS_CLIENT_SECRET")),
        ("fedex", ("FEDEX_CLIENT_ID", "FEDEX_CLIENT_SECRET")),
        ("dhl", ("DHL_API_KEY",)),
    ],
)
def test_missing_credentials_are_honest_and_actionable(
    service_factory, carrier, env_names
):
    service, fake, _, _ = service_factory([], secrets={})
    number = {
        "canadapost": CANADAPOST_NUMBER,
        "usps": USPS_NUMBER,
        "ups": UPS_NUMBER,
        "fedex": FEDEX_NUMBER,
        "dhl": DHL_NUMBER,
    }[carrier]
    errors = submodule("errors")

    with pytest.raises(errors.ParcelError) as caught:
        service.track(number, carrier=carrier)
    assert caught.value.reason == "not_configured"
    message = str(caught.value)
    assert "is not configured" in message
    for name in env_names:
        assert name in message
    assert fake.requests == []


def test_token_rejection_maps_to_auth_failed_without_leaking_secret(service_factory):
    routes = [
        (
            "POST",
            "cpc-api-native-oauth-provider/oauth2/token",
            json_response(
                {"error": "invalid_client", "error_description": "bad credentials"},
                status=401,
            ),
        )
    ]
    service, _, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)
    errors = submodule("errors")

    with pytest.raises(errors.ParcelError) as caught:
        service.track(CANADAPOST_NUMBER, carrier="canadapost")
    assert caught.value.reason == "auth_failed"
    assert "CANADAPOST_CLIENT_ID" in str(caught.value)
    assert "cp-client-secret" not in str(caught.value)


def test_rate_limit_and_server_errors_are_mapped(service_factory):
    usps_routes = [
        (
            "POST",
            "apis.usps.com/oauth2/v3/token",
            json_response(token_json("usps-token")),
        ),
        (
            "GET",
            f"/tracking/v3/tracking/{USPS_NUMBER}",
            json_response({"error": "slow down"}, status=429),
        ),
    ]
    service, _, _, _ = service_factory(usps_routes, secrets=DIRECT_SECRETS)
    errors = submodule("errors")
    with pytest.raises(errors.ParcelError) as caught:
        service.track(USPS_NUMBER, carrier="usps")
    assert caught.value.reason == "rate_limited"

    ups_routes = [
        (
            "POST",
            "onlinetools.ups.com/security/v1/oauth/token",
            json_response(token_json("ups-token")),
        ),
        (
            "GET",
            f"/api/track/v1/details/{UPS_NUMBER}",
            json_response({"error": "down"}, status=500),
        ),
    ]
    service, _, _, _ = service_factory(ups_routes, secrets=DIRECT_SECRETS)
    with pytest.raises(errors.ParcelError) as caught:
        service.track(UPS_NUMBER, carrier="ups")
    assert caught.value.reason == "upstream_unavailable"


def test_http_404_is_a_not_found_result(service_factory):
    routes = [
        (
            "GET",
            "api-eu.dhl.com/track/shipments",
            json_response({"title": "No shipment with this number"}, status=404),
        )
    ]
    service, _, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(DHL_NUMBER, carrier="dhl")

    assert result["status"] == "not_found"
    assert result["found"] is False
    assert result["provider"] == "dhl"


def test_fedex_not_found_error_inside_200_is_a_result(service_factory):
    routes = [
        (
            "POST",
            "apis.fedex.com/oauth/token",
            json_response(token_json("fedex-token")),
        ),
        (
            "POST",
            "apis.fedex.com/track/v1/trackingnumbers",
            json_response(
                {
                    "output": {
                        "completeTrackResults": [
                            {
                                "trackingNumber": FEDEX_NUMBER,
                                "trackResults": [
                                    {
                                        "error": {
                                            "code": "TRACKING.TRACKINGNUMBER.NOTFOUND",
                                            "message": "No tracking information found",
                                        }
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
        ),
    ]
    service, _, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(FEDEX_NUMBER, carrier="fedex")
    assert result["status"] == "not_found"
    assert result["found"] is False


def test_canadapost_accepts_single_item_list_response(service_factory):
    routes = [
        (
            "POST",
            "cpc-api-native-oauth-provider/oauth2/token",
            json_response(token_json("cp-token")),
        ),
        (
            "GET",
            f"/pins/{CANADAPOST_NUMBER}/details",
            json_response([fixture_json("canadapost_details.json")]),
        ),
    ]
    service, _, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)

    result = service.track(CANADAPOST_NUMBER, carrier="canadapost")
    assert result["status"] == "delivered"
    assert result["status_code"] == "1496"


def test_malformed_json_is_reported_as_invalid_response(service_factory):

    routes = [
        (
            "POST",
            "apis.fedex.com/oauth/token",
            json_response(token_json("fedex-token")),
        ),
        (
            "POST",
            "apis.fedex.com/track/v1/trackingnumbers",
            HttpResponse(status=200, headers={"Content-Type": "text/plain"}, body=b"not json"),
        ),
    ]
    service, _, _, _ = service_factory(routes, secrets=DIRECT_SECRETS)
    errors = submodule("errors")

    with pytest.raises(errors.ParcelError) as caught:
        service.track(FEDEX_NUMBER, carrier="fedex")
    assert caught.value.reason == "invalid_response"


# ── aggregator ────────────────────────────────────────────────────────────────


def test_aggregator_first_for_supported_carriers(service_factory):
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

    result = service.track(UPS_NUMBER, carrier="ups")

    assert result["provider"] == "shipmenttrackingapi"
    assert result["source"] == "aggregator"
    assert result["status"] == "delivered"
    assert result["estimated_delivery"] == "2026-11-05T18:00:00-06:00"
    assert result["event_count"] == 3
    assert result["events"][0]["status"] == "delivered"
    assert result["events"][1]["status"] == "out_for_delivery"
    assert result["events"][2]["status"] == "in_transit"
    assert result["events"][0]["description"] == "DELIVERED"
    assert len(fake.requests) == 1
    request = fake.requests[0]
    assert header(request, "authorization") == "Bearer sta_test_key"
    assert request["json"] == {"carrier": "ups", "trackingNumbers": [UPS_NUMBER]}


def test_aggregator_not_found_is_a_result(service_factory):
    routes = [
        (
            "POST",
            "api.shipmenttrackingapi.com/v1/track",
            json_response(fixture_json("aggregator_not_found.json")),
        )
    ]
    service, _, _, _ = service_factory(
        routes, secrets={"TRACKING_API_KEY": "sta_test_key"}
    )

    result = service.track(UPS_NUMBER, carrier="ups")

    assert result["status"] == "not_found"
    assert result["found"] is False
    assert result["provider"] == "shipmenttrackingapi"
    assert result["source"] == "aggregator"


def test_aggregator_quota_error_falls_back_to_direct_carrier(service_factory):
    routes = [
        (
            "POST",
            "api.shipmenttrackingapi.com/v1/track",
            json_response(fixture_json("aggregator_quota_error.json"), status=429),
        ),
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
    service, fake, _, _ = service_factory(
        routes, secrets={"TRACKING_API_KEY": "sta_test_key", **DIRECT_SECRETS}
    )

    result = service.track(UPS_NUMBER, carrier="ups")

    assert result["provider"] == "ups"
    assert result["source"] == "direct"
    assert result["status"] == "delivered"
    assert any("Shipment Tracking API lookup failed" in note for note in result["notes"])
    urls = fake.urls()
    assert "shipmenttrackingapi.com" in urls[0]
    assert "onlinetools.ups.com" in urls[1]
    assert len(urls) == 3


def test_aggregator_quota_without_direct_credentials_is_quota_exceeded(service_factory):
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
    assert caught.value.reason == "quota_exceeded"
    assert "MONTHLY_QUOTA_EXCEEDED" in str(caught.value)
    assert "UPS_CLIENT_ID" in str(caught.value)
    assert "UPS_CLIENT_SECRET" in str(caught.value)


def test_aggregator_is_not_used_for_canadapost(service_factory):
    routes = [
        (
            "POST",
            "cpc-api-native-oauth-provider/oauth2/token",
            json_response(token_json("cp-token")),
        ),
        (
            "GET",
            f"/pins/{CANADAPOST_NUMBER}/details",
            json_response(fixture_json("canadapost_details.json")),
        ),
    ]
    service, fake, _, _ = service_factory(
        routes, secrets={"TRACKING_API_KEY": "sta_test_key", **DIRECT_SECRETS}
    )

    result = service.track(CANADAPOST_NUMBER, carrier="canadapost")

    assert result["provider"] == "canadapost"
    assert result["source"] == "direct"
    assert not fake.calls("api.shipmenttrackingapi.com")


def test_aggregator_per_number_carrier_error_falls_back_to_direct(service_factory):
    routes = [
        (
            "POST",
            "api.shipmenttrackingapi.com/v1/track",
            json_response(
                {
                    "success": True,
                    "data": {
                        "carrier": "ups",
                        "results": [
                            {
                                "trackingNumber": UPS_NUMBER,
                                "error": {
                                    "code": "CARRIER_ERROR",
                                    "message": "The carrier did not answer",
                                },
                            }
                        ],
                    },
                }
            ),
        ),
        *_ups_direct_routes(),
    ]
    service, fake, _, _ = service_factory(
        routes, secrets={"TRACKING_API_KEY": "sta_test_key", **DIRECT_SECRETS}
    )

    result = service.track(UPS_NUMBER, carrier="ups")

    assert result["provider"] == "ups"
    assert result["source"] == "direct"
    assert result["status"] == "delivered"
    assert any("Shipment Tracking API lookup failed" in note for note in result["notes"])
    assert [url.split("/")[2] for url in fake.urls()][:1] == ["api.shipmenttrackingapi.com"]


def test_aggregator_event_time_unknown_is_preserved(service_factory):
    routes = [
        (
            "POST",
            "api.shipmenttrackingapi.com/v1/track",
            json_response(
                {
                    "success": True,
                    "data": {
                        "carrier": "ups",
                        "results": [
                            {
                                "trackingNumber": UPS_NUMBER,
                                "status": "in_transit",
                                "events": [
                                    {
                                        "timestamp": "2026-11-03T00:00:00Z",
                                        "timeUnknown": True,
                                        "status": "in_transit",
                                        "description": "Departed facility",
                                    }
                                ],
                            }
                        ],
                    },
                }
            ),
        )
    ]
    service, _, _, _ = service_factory(
        routes, secrets={"TRACKING_API_KEY": "sta_test_key"}
    )

    result = service.track(UPS_NUMBER, carrier="ups")
    assert result["events"][0]["time_unknown"] is True


def _ups_direct_routes():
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
