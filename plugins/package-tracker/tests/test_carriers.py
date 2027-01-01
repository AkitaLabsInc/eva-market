"""Carrier registry, alias resolution, tracking-number detection and validation."""

from __future__ import annotations

import pytest

from conftest import submodule


@pytest.mark.parametrize(
    ("raw", "carrier", "rule"),
    [
        ("1Z999AA10123456784", "ups", "UPS 1Z..."),
        ("1z999-aa10-1234-5678-4", "ups", "UPS 1Z..."),
        ("9400111899223397910390", "usps", "USPS service-prefixed digits"),
        ("EC123456789US", "usps", "...US international"),
        ("AB123456789CA", "canadapost", "...CA international"),
        ("7023210215628702", "canadapost", "16 digits"),
        ("794644790132", "fedex", "12 digits"),
        ("123456789012345", "fedex", "15 digits"),
        ("7777777770", "dhl", "10 digits"),
        ("00340434292135100162", "dhl", "20-digit DHL Parcel DE"),
        ("INTLCMJ012345678", "dragonfly", "INTLCM..."),
        ("intlcmj-012345678", "dragonfly", "INTLCM..."),
        ("DELCF123456", "dragonfly", "DELCF..."),
        ("DLVABC12345678", "dragonfly", "DLV..."),
        ("DRNFLY1234567", "dragonfly", "DRNFLY..."),
    ],
)
def test_detect_carrier_formats(raw, carrier, rule):
    carriers = submodule("carriers")
    assert carriers.detect_carrier(raw) == (carrier, rule)


@pytest.mark.parametrize(
    "raw",
    [
        "12345678901234567890",  # ambiguous 20 digits: could be USPS or FedEx
        "1234567890123456789012",  # ambiguous 22 digits
        "ABC123456",
        "",
    ],
)
def test_detect_carrier_declines_ambiguous_or_unknown(raw):
    carriers = submodule("carriers")
    assert carriers.detect_carrier(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Canada Post", "canadapost"),
        ("canada-post", "canadapost"),
        ("postescanada", "canadapost"),
        ("USPS", "usps"),
        ("us-postal", "usps"),
        ("ups", "ups"),
        ("FedEx", "fedex"),
        ("dhl-express", "dhl"),
        ("INTELCOM", "dragonfly"),
        ("dragonfly-ca", "dragonfly"),
        ("Dragonfly Shipping Canada", "dragonfly"),
    ],
)
def test_resolve_carrier_aliases(raw, expected):
    carriers = submodule("carriers")
    assert carriers.resolve_carrier(raw) == expected


@pytest.mark.parametrize("raw", ["", "auto", "purolator", "canada post express", 42])
def test_resolve_carrier_unknown(raw):
    carriers = submodule("carriers")
    assert carriers.resolve_carrier(raw) is None


def test_clean_tracking_number_strips_space_and_hyphens():
    carriers = submodule("carriers")
    assert carriers.clean_tracking_number(" 1z999-aa10 1234-5678-4 ") == "1Z999AA10123456784"


@pytest.mark.parametrize(
    ("raw", "ok"),
    [
        ("1Z999AA10123456784", True),
        (" 1z999-aa10-1234-5678-4 ", True),
        ("", False),
        ("12345", False),
        ("1Z999AA10123456784!", False),
        ("A" * 43, False),
    ],
)
def test_tracking_number_validation(raw, ok):
    carriers = submodule("carriers")
    assert (carriers.tracking_number_problem(raw) is None) is ok


def test_tracking_url_for_each_carrier():
    carriers = submodule("carriers")
    assert "1Z999AA10123456784" in carriers.tracking_url("ups", "1Z999AA10123456784")
    assert "tools.usps.com" in carriers.tracking_url("usps", "9400111899223397910390")
    assert "canadapost-postescanada.ca" in carriers.tracking_url(
        "canadapost", "7023210215628702"
    )
    assert "fedex.com" in carriers.tracking_url("fedex", "794644790132")
    assert "dhl.com" in carriers.tracking_url("dhl", "7777777770")
    assert "dragonflyshipping.ca" in carriers.tracking_url(
        "dragonfly", "INTLCMJ012345678"
    )
    assert carriers.tracking_url("nope", "123456") is None


def test_carrier_registry_metadata():
    carriers = submodule("carriers")
    ids = [spec.id for spec in carriers.CARRIERS]
    assert ids == ["canadapost", "usps", "ups", "fedex", "dhl", "dragonfly"]
    assert carriers.CARRIER_BY_ID["dragonfly"].credentials_required is False
    assert carriers.CARRIER_BY_ID["dhl"].env == ("DHL_API_KEY",)
    for spec in carriers.CARRIERS:
        assert spec.env or not spec.credentials_required
