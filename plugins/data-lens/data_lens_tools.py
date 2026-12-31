"""Public facade: ``profile_file`` / ``query_file`` over a validated ``Settings``.

The SDK tool handlers in ``__init__.py`` translate a ``LensError`` into ``ToolError``; the
middleware in ``data_lens_middleware.py`` silently keeps the downstream read_file result.
"""

from __future__ import annotations

import time
from typing import Any

from .data_lens_core import LensError, Settings, bounded_result, dumps
from .data_lens_profile import profile_source
from .data_lens_query import run_query
from .data_lens_source import load_source

PROFILE_TOOL = "data_lens_profile"
QUERY_TOOL = "data_lens_query"
TOOLSET = "file"


def profile_file(path: str, settings: Settings, expect_fingerprint: str | None = None) -> dict:
    """Facade: profile one file under ``settings``. Returns the result dict or raises ``LensError``."""
    started = time.monotonic()
    src = load_source(path, settings, started + settings.limits.time_limit_s)
    _check_fp(src, expect_fingerprint)
    return bounded_result(dict(ok=True, **profile_source(src, settings.limits, started)),
                          settings.limits.max_output_chars, started + settings.limits.time_limit_s)


def query_file(args: dict, settings: Settings) -> dict:
    """Facade: run a structured query (see ``data_lens_query``). Returns a dict or raises ``LensError``."""
    started = time.monotonic()
    src = load_source(args.get("path") if isinstance(args, dict) else None, settings,
                      started + settings.limits.time_limit_s)
    _check_fp(src, args.get("expect_fingerprint"))
    return bounded_result(run_query(src, args, settings.limits, started),
                          settings.limits.max_output_chars, started + settings.limits.time_limit_s)


def _check_fp(src, expected: Any) -> None:
    if expected is None:
        return
    if not isinstance(expected, str) or len(expected) > 100:
        raise LensError("invalid_query", "expect_fingerprint must be a string")
    if expected != src.fingerprint:
        raise LensError("fingerprint_mismatch",
                        "the file changed since the fingerprint you hold was taken; re-profile it",
                        expected=expected, current=src.fingerprint)


def error_details(exc: LensError) -> dict[str, str | int | float | bool | None]:
    """The stable error code and extra fields as SDK ``ToolError`` detail scalars."""
    details: dict[str, str | int | float | bool | None] = {"code": exc.code}
    for key, value in exc.extra.items():
        if value is None or isinstance(value, (str, int, float, bool)):
            details[str(key)] = value if not isinstance(value, str) else value[:300]
        else:
            details[str(key)] = dumps(value)[:300]
    return details


def serialize_result(result: dict) -> str:
    """Serialize a facade result for the model (compact ASCII JSON, as before)."""
    return dumps(result)
