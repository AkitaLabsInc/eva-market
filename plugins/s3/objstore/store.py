"""The S3 REST surface this plugin uses, spoken over Eva's HTTP service.

Four operations only: ListObjectsV2 (with continuation-token paging), PUT,
GET and DELETE on single objects. Every request is SigV4-signed by
:mod:`objstore.signing` and sent through ``services.http`` so Eva's network
policy applies; this module never opens a socket itself.

Addressing: a configured endpoint is used path-style
(``<endpoint>/<bucket>/<key>``); without one, the virtual-hosted AWS form
(``https://<bucket>.s3.<region>.amazonaws.com/<key>``) is used.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree

from .errors import StoreFailure
from .settings import StoreSettings
from .signing import canonical_uri, sign_call

REQUEST_TIMEOUT = 120.0


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(element: Any, wanted: str) -> str | None:
    for child in element:
        if _local(child.tag) == wanted:
            return (child.text or "").strip()
    return None


def _normalise_stamp(text: str) -> str:
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        return datetime.fromisoformat(candidate).isoformat()
    except ValueError:
        return text


def _error_from(body: bytes, status: int) -> StoreFailure:
    code = ""
    message = ""
    try:
        root = ElementTree.fromstring(body)
    except Exception:  # noqa: BLE001 - a non-XML error body is reported as text
        root = None
    if root is not None:
        code = _child_text(root, "Code") or ""
        message = _child_text(root, "Message") or ""
    if not message:
        message = body.decode("utf-8", "replace").strip()[:300]
    summary = f"S3 request failed (HTTP {status}"
    if code:
        summary += f" {code}"
    summary += f"): {message or 'no details returned'}"
    return StoreFailure(summary, status=status, code=code)


class ObjectStore:
    """Signed access to one bucket through Eva's HTTP service."""

    def __init__(self, settings: StoreSettings, http: Any) -> None:
        self._settings = settings
        self._http = http

    # -- addressing ---------------------------------------------------------

    def _base(self) -> str:
        if self._settings.endpoint:
            return self._settings.endpoint.rstrip("/")
        region = self._settings.signing_region
        return f"https://{self._settings.bucket}.s3.{region}.amazonaws.com"

    def _raw_path(self, key: str | None) -> str:
        if self._settings.endpoint:
            bucket_path = f"/{self._settings.bucket}"
            return bucket_path if key is None else f"{bucket_path}/{key}"
        return "/" if key is None else f"/{key}"

    def _url(self, raw_path: str, query: list[tuple[str, str]]) -> str:
        url = self._base() + canonical_uri(raw_path)
        if query:
            encoded = "&".join(
                f"{quote(name, safe='-_.~')}={quote(value, safe='-_.~')}"
                for name, value in query
            )
            url = f"{url}?{encoded}"
        return url

    # -- one signed round trip ----------------------------------------------

    def _send(
        self,
        method: str,
        *,
        key: str | None = None,
        query: list[tuple[str, str]] | None = None,
        body: bytes = b"",
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        settings = self._settings
        settings.demand()
        raw_path = self._raw_path(key)
        url = self._url(raw_path, query or [])
        host = urlsplit(url).netloc
        signed = sign_call(
            method,
            host=host,
            raw_path=raw_path,
            query=query or [],
            body=body,
            extra_headers=extra_headers,
            access_key=settings.access_key or "",
            secret_key=settings.secret_key or "",
            region=settings.signing_region,
        )
        response = self._http.request(
            method,
            url,
            headers=signed.headers,
            content=body if method in {"PUT", "POST", "PATCH"} else None,
            timeout=REQUEST_TIMEOUT,
        )
        if response.status >= 400:
            raise _error_from(response.body or b"", response.status)
        return response

    # -- operations ----------------------------------------------------------

    def list_entries(self, prefix: str) -> list[dict[str, Any]]:
        """Every object under *prefix*, following continuation tokens."""
        found: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            query: list[tuple[str, str]] = [("list-type", "2"), ("prefix", prefix)]
            if token:
                query.append(("continuation-token", token))
            response = self._send("GET", query=query)
            try:
                root = ElementTree.fromstring(response.body or b"")
            except Exception as exc:  # noqa: BLE001 - surfaced as a store failure
                raise StoreFailure(f"S3 returned an unreadable listing: {exc}") from exc
            truncated = False
            next_token: str | None = None
            for child in root:
                name = _local(child.tag)
                if name == "Contents":
                    key = _child_text(child, "Key")
                    if key is None:
                        continue
                    entry: dict[str, Any] = {"Key": key}
                    size = _child_text(child, "Size")
                    if size is not None:
                        try:
                            entry["Size"] = int(size)
                        except ValueError:
                            entry["Size"] = size
                    stamp = _child_text(child, "LastModified")
                    if stamp is not None:
                        entry["LastModified"] = _normalise_stamp(stamp)
                    found.append(entry)
                elif name == "IsTruncated":
                    truncated = (child.text or "").strip().lower() == "true"
                elif name == "NextContinuationToken":
                    next_token = (child.text or "").strip() or None
            if not truncated:
                return found
            if not next_token or next_token == token:
                raise RuntimeError("S3 listing was truncated without a continuation token")
            token = next_token

    def exists(self, key: str) -> bool:
        return any(entry.get("Key") == key for entry in self.list_entries(key))

    def upload(self, key: str, data: bytes, *, only_if_absent: bool = False) -> None:
        extra = {"If-None-Match": "*"} if only_if_absent else None
        self._send("PUT", key=key, body=data, extra_headers=extra)

    def download(self, key: str) -> bytes:
        response = self._send("GET", key=key)
        body = response.body or b""
        return body if isinstance(body, bytes) else str(body).encode("utf-8")

    def delete(self, key: str) -> None:
        self._send("DELETE", key=key)
