"""Direct HTTPS fallback for printers configured with ``verify_tls: false``.

Eva's SDK HTTP service (``services.http``) always verifies TLS certificates and has no
per-request opt-out.  When a printer's configuration explicitly disables verification,
this module performs the request with the standard library and an unverified SSL
context.  The caller checks Eva's fetch policy first (``policy.check_fetch``), so the
target still has to pass the profile's URL policy; only certificate verification is
skipped, and redirects are not followed.

The response is returned as ``(status, headers, body)``.  Error messages never include
the request URL because an OctoEverywhere shared-connection URL can carry a token.
"""

from __future__ import annotations

import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

MAX_BODY_BYTES = 4 * 1024 * 1024


class DirectRequestError(RuntimeError):
    """The direct request could not be completed (message carries no URL or secret)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: the API key header must never follow a redirect elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 15.0,
    verify_tls: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    """Send one HTTP(S) request without following redirects.

    With ``verify_tls=False`` and an https URL the certificate and hostname are not
    verified.  Raises :class:`DirectRequestError` when the connection itself fails.
    """
    context: ssl.SSLContext | None = None
    if urllib.parse.urlsplit(url).scheme.lower() == "https" and not verify_tls:
        context = ssl._create_unverified_context()

    handlers: list[Any] = [_NoRedirect()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    request_obj = urllib.request.Request(
        url, data=body, headers=dict(headers or {}), method=method.upper()
    )
    try:
        with opener.open(request_obj, timeout=timeout) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise DirectRequestError("printer response is too large")
            return int(response.status), dict(response.headers.items()), raw
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_BODY_BYTES + 1)
        except Exception:  # pragma: no cover - defensive
            raw = b""
        return int(exc.code), dict((exc.headers or {}).items()), raw[:MAX_BODY_BYTES]
    except DirectRequestError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        detail = type(exc).__name__
        reason = getattr(exc, "reason", None)
        if isinstance(reason, BaseException):
            detail = f"{detail} ({type(reason).__name__})"
        raise DirectRequestError(f"direct request failed: {detail}") from None
