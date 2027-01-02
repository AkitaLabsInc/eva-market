"""AWS Signature Version 4 signing, written from the algorithm specification.

The signer is deliberately small and self-contained: it canonicalises a
request (method, URI, query, headers and payload hash), builds the string
to sign from the timestamp and credential scope, and derives the signing
key through the four-step HMAC chain (date, region, service, ``aws4_request``).
Only ``hmac``/``hashlib`` from the standard library are used.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote


@dataclass(frozen=True)
class SignedCall:
    """The headers to send, plus the two intermediate strings (for tests)."""

    headers: dict[str, str]
    canonical_request: str
    string_to_sign: str


def _digest_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac_digest(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def _encode(value: str) -> str:
    """Percent-encode one URI component or query part (RFC 3986 unreserved kept)."""
    return quote(value, safe="-_.~")


def canonical_uri(raw_path: str) -> str:
    """Encode a path segment by segment, keeping the slashes that separate them."""
    return quote(raw_path, safe="/-_.~")


def _canonical_query(pairs: list[tuple[str, str]]) -> str:
    encoded = sorted((_encode(name), _encode(value)) for name, value in pairs)
    return "&".join(f"{name}={value}" for name, value in encoded)


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def compose_canonical_request(
    method: str,
    raw_path: str,
    query: list[tuple[str, str]],
    headers: dict[str, str],
    payload_hash: str,
) -> tuple[str, str]:
    """Return (canonical request, signed-headers list) for the given pieces."""
    lowered = {name.lower(): " ".join(value.strip().split()) for name, value in headers.items()}
    signed = ";".join(sorted(lowered))
    header_block = "".join(f"{name}:{lowered[name]}\n" for name in sorted(lowered))
    request = "\n".join(
        [
            method.upper(),
            canonical_uri(raw_path),
            _canonical_query(query),
            header_block,
            signed,
            payload_hash,
        ]
    )
    return request, signed


def sign_call(
    method: str,
    *,
    host: str,
    raw_path: str,
    query: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    extra_headers: dict[str, str] | None = None,
    access_key: str,
    secret_key: str,
    region: str,
    service: str = "s3",
    moment: datetime | None = None,
) -> SignedCall:
    """Sign one request and return the ``Authorization`` header set to send."""
    now = _utc(moment or datetime.now(timezone.utc))
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = _digest_hex(body)

    to_sign: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    for name, value in (extra_headers or {}).items():
        to_sign[name.lower()] = value

    canonical, signed_headers = compose_canonical_request(
        method, raw_path, query or [], to_sign, payload_hash
    )

    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            _digest_hex(canonical.encode("utf-8")),
        ]
    )

    key_date = _hmac_digest(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    key_region = hmac.new(key_date, region.encode("utf-8"), hashlib.sha256).digest()
    key_service = hmac.new(key_region, service.encode("utf-8"), hashlib.sha256).digest()
    key_signing = hmac.new(key_service, b"aws4_request", hashlib.sha256).digest()
    signature = hmac.new(
        key_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    headers = {
        "Authorization": authorization,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
    }
    for name, value in (extra_headers or {}).items():
        headers[name] = value
    return SignedCall(headers=headers, canonical_request=canonical, string_to_sign=string_to_sign)
