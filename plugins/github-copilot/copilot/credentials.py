"""GitHub Copilot credentials: token resolution, the GitHub → Copilot token exchange, and the
``copilot`` profile's credential hooks.

Credentials reach this plugin only through Eva's declared profile secrets (``COPILOT_GITHUB_TOKEN``,
``GH_TOKEN``, ``GITHUB_TOKEN``), read with ``services.secrets.get``. The plugin never runs
``gh auth token`` and never reads the gh CLI's or the Copilot CLI's token files: another tool's
login is not Eva's to reuse.

The exchanged Copilot API token (~30 min lifetime) is cached in-process and persisted under the
plugin's data directory (``.copilot_jwt.json``, mode 0600) so a restart during a network blip can
reuse it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import helpers
from .activation import github_calls_allowed

logger = logging.getLogger(__name__)

# Token families the Copilot API exchanges. Anything else (a random string in GITHUB_TOKEN) used
# to pass validation and then fail downstream with an opaque auth error.
_SUPPORTED_PREFIXES = ("gho_", "github_pat_", "ghu_")
_CLASSIC_PAT_PREFIX = "ghp_"  # rejected by the Copilot API
# A fine-grained PAT is a usable bearer token for the API, but only under the Copilot CLI's own
# attribution: the VS Code ids answer "Personal Access Tokens are not supported for this endpoint"
# (400). The exchange endpoint 404s for it, so it is never exchanged. Exchanged (gho_/ghu_) tokens
# keep the VS Code identity, which the exchange itself requires.
_PAT_PREFIX = "github_pat_"
_PAT_EDITOR_VERSION = "copilot/1.0.99"
_PAT_INTEGRATION_ID = "copilot-developer-cli"
COPILOT_ENV_VARS = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")

# Editor headers (matching VS Code's Copilot Chat). Corporate Copilot proxies that enforce a
# minimum client version reject a request without them.
_EDITOR_VERSION = "vscode/1.104.1"
_EDITOR_PLUGIN_VERSION = "copilot-chat/0.26.7"
_GITHUB_API_VERSION = "2026-08-01"
_EXCHANGE_USER_AGENT = "GitHubCopilotChat/0.26.7"

# Exchange endpoint and headers (matching VS Code / Copilot CLI).
_TOKEN_EXCHANGE_URL = "https://api.github.com/copilot_internal/v2/token"
_AUTH_MAX_RESPONSE_BYTES = 64 * 1024  # 64 KiB cap on Copilot/GitHub auth JSON replies


def validate_copilot_token(token: str) -> tuple[bool, str]:
    """Validate that a token is usable with the Copilot API."""
    token = (token or "").strip()
    if not token:
        return False, "Empty token"
    if token.startswith(_CLASSIC_PAT_PREFIX):
        return False, (
            "Classic Personal Access Tokens (ghp_*) are not supported by the "
            "Copilot API. Use one of:\n"
            "  → Set COPILOT_GITHUB_TOKEN to a Copilot token or a fine-grained PAT "
            "(github_pat_*) with the Copilot Requests permission\n"
            "  → `eva auth add copilot --api-key <token>`")
    if not token.startswith(_SUPPORTED_PREFIXES):
        return False, (
            "Unsupported GitHub token format for the Copilot API. "
            f"Supported token prefixes: {', '.join(_SUPPORTED_PREFIXES)}.")
    return True, "OK"


def _is_fine_grained_pat(token: str) -> bool:
    return str(token or "").strip().startswith(_PAT_PREFIX)


def _secret(secrets: Any, name: str) -> str:
    """One declared secret, stripped; "" when unset or the reader refuses the name."""
    if secrets is None:
        return ""
    try:
        return (secrets.get(name) or "").strip()
    except Exception:  # undeclared or unreadable secret: treat as unset
        return ""


def _env_attribution_token(secrets: Any) -> str:
    """First non-empty Copilot env token, for callers that have no token at hand."""
    for env_var in COPILOT_ENV_VARS:
        val = _secret(secrets, env_var)
        if val:
            return val
    return ""


def resolve_copilot_token(secrets: Any) -> tuple[str, str]:
    """GitHub token for Copilot API use from the first env var holding a supported one.

    Returns ``(token, source env var name)``; ``("", "")`` when none does.
    """
    for env_var in COPILOT_ENV_VARS:
        val = _secret(secrets, env_var)
        if not val:
            continue
        valid, msg = validate_copilot_token(val)
        if valid:
            return val, env_var
        logger.warning("Token from %s is not supported: %s", env_var, msg)
    return "", ""


# ─── token exchange ───

# In-process cache: raw_token_fingerprint -> (api_token, expires_at_epoch, base_url).
_jwt_cache: dict[str, tuple[str, float, Optional[str]]] = {}
_JWT_REFRESH_MARGIN_SECONDS = 120  # refresh 2 min before expiry

# Transient-failure hardening: a single-shot exchange failing silently degrades to the RAW GitHub
# token, whose integrator allowlist omits enterprise-only models. Retry, and persist the last good
# JWT so a restart during a blip reuses the still-valid token.
_EXCHANGE_MAX_ATTEMPTS = 3
_EXCHANGE_BACKOFF_BASE_SECONDS = 1.5  # sleeps ~1.5s, ~3.0s between attempts
_JWT_DISK_FILENAME = ".copilot_jwt.json"
_JWT_DISK_MAX_BYTES = 1_048_576  # 1 MiB cap on the persisted JWT store read
# Negative cache: fingerprint -> epoch until which attempts raise immediately (success clears it).
# Without it a permanently-rejected token burned ~4.5s of retry backoff on EVERY discovery pass.
_exchange_failure_cache: dict[str, float] = {}

_EXCHANGE_FAILURE_TTL_TRANSIENT_SECONDS = 60.0     # network blips: retry soon
_EXCHANGE_FAILURE_TTL_PERMANENT_SECONDS = 1800.0   # 401/403/404: won't heal
# The token itself is rejected — retrying with backoff just blocks the caller.
_EXCHANGE_PERMANENT_HTTP_STATUSES = frozenset({401, 403, 404})


class _ExchangeLease:
    """A per-fingerprint exchange lock plus a count of outstanding handouts.

    Pruning keeps an entry while ``refs`` or the underlying lock says it is in use: evicting a
    lease that a waiter has been handed (but not yet acquired) would let the next lookup mint a
    second lock for the same token and break single-flight.
    """

    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.refs = 0


_exchange_locks: dict[str, _ExchangeLease] = {}
_exchange_locks_guard = threading.Lock()

# Bound the three per-token tables. A rotated-away token's fingerprint is never presented again,
# so its entries would otherwise live for the process lifetime. Prune on write.
_EXCHANGE_CACHE_MAX_ENTRIES = 64


def _prune_exchange_caches() -> None:
    now = time.time()
    for fp, entry in list(_jwt_cache.items()):
        if not isinstance(entry, tuple) or len(entry) < 2 or now >= float(entry[1] or 0):
            _jwt_cache.pop(fp, None)
    for fp, deadline in list(_exchange_failure_cache.items()):
        if now >= float(deadline or 0):
            _exchange_failure_cache.pop(fp, None)
    with _exchange_locks_guard:
        if len(_exchange_locks) <= _EXCHANGE_CACHE_MAX_ENTRIES:
            return
        keep = set(_jwt_cache) | set(_exchange_failure_cache)
        for fp, lease in list(_exchange_locks.items()):
            if len(_exchange_locks) <= _EXCHANGE_CACHE_MAX_ENTRIES:
                break
            if fp not in keep and not lease.lock.locked() and lease.refs <= 0:
                _exchange_locks.pop(fp, None)


def _exchange_lock_for(fp: str) -> _ExchangeLease:
    _prune_exchange_caches()
    with _exchange_locks_guard:
        lease = _exchange_locks.get(fp)
        if lease is None:
            lease = _exchange_locks[fp] = _ExchangeLease()
        lease.refs += 1
        return lease


def _release_exchange_lock(lease: _ExchangeLease) -> None:
    with _exchange_locks_guard:
        lease.refs -= 1


@contextlib.contextmanager
def _exchange_lock_lease(fp: str):
    """Acquire the fingerprint's exchange lock, keeping its table entry alive throughout."""
    lease = _exchange_lock_for(fp)
    try:
        with lease.lock:
            yield lease
    finally:
        _release_exchange_lock(lease)


def _token_fingerprint(raw_token: str) -> str:
    """Short fingerprint of a raw token for cache keying (avoids storing full token)."""
    return hashlib.sha256(raw_token.encode()).hexdigest()[:16]


# ─── persisted JWT store (plugin data directory) ───


def _jwt_disk_path(data_dir: Optional[Path]) -> Optional[Path]:
    """Path to the on-disk exchanged-JWT cache (under the plugin's profile data dir), or None."""
    if not data_dir:
        return None
    try:
        return Path(data_dir) / _JWT_DISK_FILENAME
    except Exception:
        return None


def _read_jwt_store(path: Path) -> Optional[dict]:
    """Bounded read of the on-disk JWT store → dict, or None if missing/unusable."""
    if not path.exists():
        return None
    try:
        if path.stat().st_size > _JWT_DISK_MAX_BYTES:
            logger.debug("Persisted Copilot JWT store exceeds %d bytes; ignoring", _JWT_DISK_MAX_BYTES)
            return None
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        return loaded if isinstance(loaded, dict) else None
    except Exception as exc:
        logger.debug("Failed to read persisted Copilot JWT store: %s", exc)
        return None


def _write_jwt_store(path: Path, store: dict) -> None:
    """Atomically write the JWT store, readable only by its owner (0600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(store, handle)
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _with_jwt_store(data_dir: Optional[Path], verb: str, op):
    """Run ``op(path, store_or_None)`` against the disk store; failures are logged, never raised."""
    path = _jwt_disk_path(data_dir)
    if not path:
        return None
    try:
        return op(path, _read_jwt_store(path))
    except Exception as exc:
        logger.debug("Failed to %s Copilot JWT: %s", verb, exc)
        return None


def _evict_persisted_jwt(data_dir: Optional[Path], fp: str, *, only_token: Optional[str] = None) -> None:
    """Drop ``fp``'s on-disk JWT; with ``only_token``, only while the disk still holds that token."""
    def _evict(path: Path, store: Optional[dict]) -> None:
        entry = (store or {}).get(fp)
        if entry is None or (only_token is not None and (
                not isinstance(entry, dict) or entry.get("api_token") != only_token)):
            return
        del store[fp]
        _write_jwt_store(path, store)

    _with_jwt_store(data_dir, "evict cached", _evict)


def _load_jwt_from_disk(data_dir: Optional[Path], fp: str) -> Optional[tuple[str, float, Optional[str]]]:
    """Persisted exchanged JWT for ``fp`` → (api_token, expires_at, base_url), or None."""
    def _load(path: Path, store: Optional[dict]) -> Optional[tuple[str, float, Optional[str]]]:
        entry = (store or {}).get(fp)
        if not isinstance(entry, dict):
            return None
        api_token = entry.get("api_token", "")
        expires_at = float(entry.get("expires_at", 0) or 0)
        return (api_token, expires_at, entry.get("base_url")) if api_token and expires_at else None

    return _with_jwt_store(data_dir, "load persisted", _load)


def _save_jwt_to_disk(
    data_dir: Optional[Path], fp: str, api_token: str, expires_at: float, base_url: Optional[str],
) -> None:
    """Persist an exchanged JWT (0600), pruning expired entries."""
    def _save(path: Path, store: Optional[dict]) -> None:
        now = time.time()
        kept = {
            k: v for k, v in (store or {}).items()
            if isinstance(v, dict) and float(v.get("expires_at", 0) or 0) > now}
        kept[fp] = {"api_token": api_token, "expires_at": expires_at, "base_url": base_url}
        _write_jwt_store(path, kept)

    _with_jwt_store(data_dir, "persist", _save)


def _cache_entry_fresh(cached) -> bool:
    return bool(cached) and time.time() < cached[1] - _JWT_REFRESH_MARGIN_SECONDS


def _token_exchange_url(secrets: Any) -> str:
    """GHEC tokens are exchanged on their own host: api.github.com answers 401.

    ``COPILOT_GH_HOST`` names the enterprise host (``<enterprise>.ghe.com``). Try its API
    endpoint first; callers fall back to the raw token if the exchange fails, so a host without
    that route degrades rather than breaking the turn.
    """
    host = _secret(secrets, "COPILOT_GH_HOST").rstrip("/")
    if not host or host.lower() == "github.com":
        return _TOKEN_EXCHANGE_URL
    if host.startswith(("https://", "http://")):
        host = host.split("://", 1)[1]
    return f"https://api.{host}/copilot_internal/v2/token"


def _ghe_hostname(secrets: Any) -> Optional[str]:
    """``COPILOT_GH_HOST`` when it names a GitHub Enterprise host, else ``None``."""
    hostname = _secret(secrets, "COPILOT_GH_HOST").rstrip("/")
    if hostname.startswith(("https://", "http://")):
        hostname = hostname.split("://", 1)[1]
    if hostname and hostname.lower() != "github.com":
        return hostname
    return None


def _fetch_exchange_with_retry(url: str, raw_token: str, timeout: float, fp: str) -> dict:
    """GET the exchange with backoff for startup network races; raises ValueError on failure.

    Permanent rejections (401/403/404) skip the retry loop. Failures populate the negative cache
    (long TTL for permanent, short for transient); success clears it.
    """
    headers = {
        "Authorization": f"token {raw_token}",
        "User-Agent": _EXCHANGE_USER_AGENT,
        "Accept": "application/json",
        "Editor-Version": _EDITOR_VERSION,
    }
    last_exc: Optional[Exception] = None
    permanent_failure = False
    for attempt in range(1, _EXCHANGE_MAX_ATTEMPTS + 1):
        try:
            data = helpers.get_json(url, timeout=timeout, headers=headers, max_bytes=_AUTH_MAX_RESPONSE_BYTES)
            if not isinstance(data, dict):
                raise ValueError("Copilot token exchange returned a non-object body")
            _exchange_failure_cache.pop(fp, None)
            return data
        except Exception as exc:
            last_exc = exc
            status = getattr(exc, "code", None) or getattr(exc, "status", None)
            permanent_failure = status in _EXCHANGE_PERMANENT_HTTP_STATUSES
            if permanent_failure:
                logger.debug("Copilot token exchange rejected (HTTP %s); not retrying", status)
                break
            if attempt < _EXCHANGE_MAX_ATTEMPTS:
                sleep_s = _EXCHANGE_BACKOFF_BASE_SECONDS * attempt
                logger.debug("Copilot token exchange attempt %d/%d failed (%s); retrying in %.1fs",
                             attempt, _EXCHANGE_MAX_ATTEMPTS, exc, sleep_s)
                time.sleep(sleep_s)
    _exchange_failure_cache[fp] = time.time() + (
        _EXCHANGE_FAILURE_TTL_PERMANENT_SECONDS if permanent_failure
        else _EXCHANGE_FAILURE_TTL_TRANSIENT_SECONDS)
    raise ValueError(f"Copilot token exchange failed after {_EXCHANGE_MAX_ATTEMPTS} attempts: "
                     f"{last_exc}") from last_exc


def exchange_copilot_token(
    raw_token: str, *, timeout: float = 10.0, secrets: Any = None, data_dir: Optional[Path] = None,
) -> tuple[str, float, Optional[str]]:
    """Exchange a raw GitHub token for a Copilot API token → (token, expires_at, base_url).

    The token is a semicolon-separated string (not a JWT) used as a Bearer token. ``base_url``
    is the account-specific host: the exchange's ``endpoints.api`` (enterprise/proxied
    accounts), else derived from the token's ``proxy-ep``; individual accounts have neither,
    so it is None. Cached in-process until close to expiry. Raises ``ValueError`` on failure.
    """
    fp = _token_fingerprint(raw_token)
    # Fast paths outside the lock: a valid in-process JWT needs no exchange, and a recent failure
    # means queueing behind the in-flight holder would only park a thread to learn the same answer.
    cached = _jwt_cache.get(fp)
    if _cache_entry_fresh(cached):
        return cached
    fail_until = _exchange_failure_cache.get(fp, 0.0)
    if time.time() < fail_until:
        raise ValueError("Copilot token exchange recently failed; skipping re-attempt "
                         f"for another {int(fail_until - time.time())}s")
    with _exchange_lock_lease(fp):
        return _exchange_copilot_token_locked(raw_token, fp, timeout=timeout, secrets=secrets, data_dir=data_dir)


def _exchange_copilot_token_locked(
    raw_token: str, fp: str, *, timeout: float, secrets: Any, data_dir: Optional[Path],
) -> tuple[str, float, Optional[str]]:
    # Re-check in-process under the lock, then on disk: a fresh process may hold a still-valid
    # persisted JWT, avoiding a network round-trip precisely when the network is flakiest.
    for lookup in (lambda key: _jwt_cache.get(key), lambda key: _load_jwt_from_disk(data_dir, key)):
        cached = lookup(fp)
        if _cache_entry_fresh(cached):
            _jwt_cache[fp] = cached
            return cached
    fail_until = _exchange_failure_cache.get(fp, 0.0)
    if time.time() < fail_until:
        raise ValueError("Copilot token exchange recently failed; skipping re-attempt "
                         f"for another {int(fail_until - time.time())}s")
    data = _fetch_exchange_with_retry(_token_exchange_url(secrets), raw_token, timeout, fp)
    api_token = data.get("token", "")
    if not api_token:
        raise ValueError("Copilot token exchange returned empty token")
    expires_at = float(data.get("expires_at") or 0) or time.time() + 1800
    # ``endpoints.api`` is authoritative (Copilot Enterprise / proxied accounts); else derive from
    # the token's ``proxy-ep``. Individual accounts have neither → None (registry default).
    endpoints = data.get("endpoints")
    base_url: Optional[str] = (
        str(endpoints.get("api") or "").strip().rstrip("/") if isinstance(endpoints, dict) else ""
    ) or _derive_base_url_from_proxy_ep(api_token)
    _jwt_cache[fp] = (api_token, expires_at, base_url)
    _save_jwt_to_disk(data_dir, fp, api_token, expires_at, base_url)
    logger.debug("Copilot token exchanged, expires_at=%s, base_url=%s", expires_at, base_url)
    return api_token, expires_at, base_url


def _derive_base_url_from_proxy_ep(token: str) -> Optional[str]:
    """Copilot API base URL from the token's ``proxy-ep=proxy.<host>`` field (→ ``api.``)."""
    m = re.search(r'(?:^|;)\s*proxy-ep=([^;\s]+)', token)
    if not m:
        return None
    proxy_ep = re.sub(r"^https?://", "", m.group(1), count=1).rstrip("/")
    proxy_ep = re.sub(r"^proxy\.", "api.", proxy_ep, count=1)
    return f"https://{proxy_ep}"


def get_copilot_api_token(
    raw_token: str, *, secrets: Any = None, data_dir: Optional[Path] = None,
) -> tuple[str, Optional[str]]:
    """``(api_token, base_url)`` from the exchange, or ``(raw_token, None)`` when it fails
    (accounts that don't need exchange keep working). A fine-grained PAT is returned as-is: the
    exchange endpoint 404s for it while the API takes it directly as the bearer token.

    When the exchange fails for a GitHub Enterprise host (``COPILOT_GH_HOST`` set to something
    other than ``github.com``), the raw token is sent directly to ``copilot-api.<hostname>``
    instead of silently defaulting to the public ``api.githubcopilot.com``, matching the Copilot
    CLI's own GHE handling.
    """
    if not raw_token:
        return raw_token, None
    if _is_fine_grained_pat(raw_token):
        return raw_token, None
    try:
        api_token, _, base_url = exchange_copilot_token(raw_token, secrets=secrets, data_dir=data_dir)
        return api_token, base_url
    except Exception as exc:
        logger.debug("Copilot token exchange failed, using raw token: %s", exc)
        ghe_host = _ghe_hostname(secrets)
        if ghe_host:
            base_url = f"https://copilot-api.{ghe_host}"
            logger.debug("GHE Copilot host %s: exchange failed, routing raw token to %s", ghe_host, base_url)
            return raw_token, base_url
        return raw_token, None


def evict_cached_exchanged_token(raw_token: str, *, data_dir: Optional[Path] = None) -> None:
    """Drop any cached exchanged JWT for ``raw_token`` (in-process + on-disk) — the runtime
    stale-credential recovery path for ``model_not_available_for_integrator`` 400s."""
    if not raw_token:
        return
    fp = _token_fingerprint(raw_token)
    _jwt_cache.pop(fp, None)
    _exchange_failure_cache.pop(fp, None)
    _evict_persisted_jwt(data_dir, fp)


def copilot_request_headers(
    *, is_agent_turn: bool = True, is_vision: bool = False, token: str = "", secrets: Any = None,
) -> dict[str, str]:
    """Build the standard headers for Copilot API requests.

    ``token`` selects the caller attribution: a fine-grained PAT must present the Copilot CLI
    identity, every other token keeps the VS Code one. Falls back to the Copilot env vars when
    the caller has no token at hand.
    """
    is_pat = _is_fine_grained_pat(token or _env_attribution_token(secrets))
    headers: dict[str, str] = {
        "Editor-Version": _PAT_EDITOR_VERSION if is_pat else _EDITOR_VERSION,
        "User-Agent": "EvaAgent/1.0",
        "Copilot-Integration-Id": _PAT_INTEGRATION_ID if is_pat else "vscode-chat",
        "Openai-Intent": "conversation-edits",
        "x-initiator": "agent" if is_agent_turn else "user",
        # Without a dated API version /models caps Claude/GPT-6 at 200-272K max_prompt_tokens;
        # with it the real window (~936K-1M) is reported.
        "X-GitHub-Api-Version": _GITHUB_API_VERSION}
    if not is_pat:
        headers["Editor-Plugin-Version"] = _EDITOR_PLUGIN_VERSION
    if is_vision:
        headers["Copilot-Vision-Request"] = "true"
    return headers


def copilot_default_headers(*, is_agent_turn: bool = True, api_key: str = "", secrets: Any = None) -> dict[str, str]:
    """Standard headers for Copilot API requests (``api_key`` selects the caller attribution)."""
    return copilot_request_headers(is_agent_turn=is_agent_turn, token=api_key, secrets=secrets)


# ─── runtime credential refreshers ───

# Warn once per token per process when the exchange degrades to the raw token.
_RAW_DEGRADATION_WARNED: set[str] = set()


def _warn_raw_degradation_once(token: str) -> None:
    """WARN once per token per process when Copilot exchange degrades to the raw token."""
    fingerprint = _token_fingerprint(token) if token else "unknown"
    if fingerprint in _RAW_DEGRADATION_WARNED:
        return
    _RAW_DEGRADATION_WARNED.add(fingerprint)
    logger.warning(
        "Copilot token exchange degraded to RAW token (exchange unavailable); enterprise-only "
        "models may 400 with model_not_available_for_integrator until exchange recovers."
    )


def _reset_raw_degradation_warned() -> None:
    """Clear the degradation warning cache (for test isolation)."""
    _RAW_DEGRADATION_WARNED.clear()


# Every pool source the same token can be seeded under (one per env var).
_POOL_SOURCES = tuple(f"env:{v}" for v in COPILOT_ENV_VARS)

_STALE_CREDENTIAL_MARKERS = (
    "model_not_available_for_integrator",
    "not available for integrator",
    "model_not_supported",
    "the requested model is not supported",
)

_GITHUB_MODELS_FREE_TIER_HOST = "models.inference.ai.azure.com"
_GITHUB_MODELS_HINT = (
    "   💡 GitHub Models free tier (models.inference.ai.azure.com) caps every",
    "      request at ~8K tokens. Eva's system prompt + tool schemas baseline",
    "      exceeds that floor, so this endpoint cannot run an agentic loop.",
    "      Use the `copilot` provider with a Copilot subscription token, or pick",
    "      any other provider.",
)


def refresh_exchanged_token(secrets: Any, data_dir: Optional[Path] = None) -> Optional[tuple[str, Optional[str]]]:
    """401 on the main client: the raw GitHub token is stable, the short-TTL *exchanged* IDE token
    is what expires mid-turn (``401 IDE token expired``), so force a fresh exchange; fall back to
    the raw token only if the exchange itself is unavailable."""
    try:
        new_token, token_source = resolve_copilot_token(secrets)
    except Exception as exc:  # health: allow BLE001 -- plugin hook boundary
        logger.debug("Copilot credential refresh failed: %s", exc)
        return None
    new_token, enterprise_base_url = (new_token.strip() if isinstance(new_token, str) else ""), None
    if not new_token:
        return None
    try:
        evict_cached_exchanged_token(new_token, data_dir=data_dir)
        api_token, exchanged_base_url = get_copilot_api_token(new_token, secrets=secrets, data_dir=data_dir)
        if isinstance(api_token, str) and api_token.strip():
            new_token, enterprise_base_url = api_token.strip(), exchanged_base_url
    except Exception as exc:  # health: allow BLE001 -- plugin hook boundary
        logger.debug("Copilot 401 re-exchange failed, using resolved token: %s", exc)
    logger.info("Copilot credentials refreshed from %s", token_source)
    return new_token, enterprise_base_url


def reexchange_stale_token(secrets: Any, data_dir: Optional[Path] = None) -> Optional[tuple[str, Optional[str]]]:
    """Stale-credential 400 (``model_not_available_for_integrator``): typically a raw ``ghu_`` token
    cached when the startup exchange degraded. Evict + re-exchange; None when still degraded (a
    rebuild would not help, so the caller's single-shot retry is not burned)."""
    try:
        raw_token, token_source = resolve_copilot_token(secrets)
        if not isinstance(raw_token, str) or not raw_token.strip():
            return None
        raw_token = raw_token.strip()
        evict_cached_exchanged_token(raw_token, data_dir=data_dir)
        api_token, enterprise_base_url = get_copilot_api_token(raw_token, secrets=secrets, data_dir=data_dir)
    except Exception as exc:  # health: allow BLE001 -- plugin hook boundary
        logger.debug("Copilot stale-credential recovery failed: %s", exc)
        return None
    if not isinstance(api_token, str) or not api_token.strip():
        return None
    if api_token == raw_token and not enterprise_base_url:
        if _is_fine_grained_pat(raw_token):
            return None  # never exchanged by design: nothing to redo
        logger.warning(
            "Copilot stale-credential recovery: exchange still degraded to raw token; skipping retry "
            "(network/exchange endpoint unavailable)."
        )
        return None
    logger.info("Copilot credentials re-exchanged after stale-credential 400 (source=%s)", token_source)
    return api_token.strip(), enterprise_base_url


def revalidate_in_memory_token(secrets: Any, data_dir: Optional[Path] = None) -> Optional[tuple[str, Optional[str]]]:
    """Auxiliary-client 401: drop the in-process JWT and exchange again; raises when the exchange
    fails. The negative cache and a persisted JWT a peer process wrote since are honoured, but the
    JWT that just failed is dropped from disk too: GitHub can revoke it before its stored
    ``expires_at``, and reloading it would replay the refusal for the process lifetime."""
    raw_token, _source = resolve_copilot_token(secrets)
    if not str(raw_token or "").strip():
        return None
    if _is_fine_grained_pat(raw_token):
        return raw_token, None  # never exchanged; the PAT itself is the long-lived bearer
    fp = _token_fingerprint(raw_token)
    failed = _jwt_cache.pop(fp, None) or _load_jwt_from_disk(data_dir, fp)
    if failed:
        _evict_persisted_jwt(data_dir, fp, only_token=failed[0])
    api_token, _expires_at, base_url = exchange_copilot_token(raw_token, secrets=secrets, data_dir=data_dir)
    return api_token, base_url


_RUNTIME_REFRESHERS = {
    "unauthorized": refresh_exchanged_token,
    "stale": reexchange_stale_token,
    "auxiliary_unauthorized": revalidate_in_memory_token,
}


def refresh_credentials(reason: str, secrets: Any, data_dir: Optional[Path] = None) -> Optional[tuple[str, Optional[str]]]:
    refresher = _RUNTIME_REFRESHERS.get(reason)
    return refresher(secrets, data_dir) if refresher else None


def seed_pool_credentials(
    secrets: Any, *, suppressed_sources: frozenset, explicitly_configured: bool,
    data_dir: Optional[Path] = None,
) -> list[dict]:
    """Pool rows this profile seeds itself from the declared env tokens.

    All-sources gate BEFORE any work: the exchange retries 3x with backoff (~35s worst case), and
    a user who suppressed every copilot source must not pay that on every pool load.
    """
    try:
        if all(s in suppressed_sources for s in _POOL_SOURCES):
            return []
        token, source = resolve_copilot_token(secrets)
        if not token:
            return []
        source_name = f"env:{source}"
        if source_name in suppressed_sources:  # per-source gate BEFORE the network exchange
            return []
        # ``explicitly_configured`` counts any profile env var, so a GH_TOKEN kept for other tools
        # would pass it; the plugin's own check does not (``activation``).
        del explicitly_configured
        if not github_calls_allowed(secrets):
            # Only discovered here (an ambient env token), not selected for Copilot: no model is
            # routed to it, so the exchange buys nothing. Seed the raw token; choosing Copilot
            # re-seeds (resolve_api_key_secret / prepare_pool_entry) and exchanges.
            api_token, enterprise_base_url = token, None
        else:
            api_token, enterprise_base_url = get_copilot_api_token(token, secrets=secrets, data_dir=data_dir)
            # A failed exchange falls back to the RAW token, which the Copilot API routes to the
            # "copilot-language-server" integrator whose allowlist omits enterprise-only models →
            # HTTP 400 on every turn. Surface it once. A fine-grained PAT is raw by design.
            if api_token == token and not enterprise_base_url and not _is_fine_grained_pat(token):
                _warn_raw_degradation_once(token)
        return [{"source": source_name, "access_token": api_token, "base_url": enterprise_base_url,
                 "label": source}]
    except Exception as exc:  # health: allow BLE001 -- plugin hook boundary
        logger.debug("Copilot token seed failed: %s", exc)
        return []


def exchange_for_pool_entry(
    entry: Any, api_key: str, secrets: Any, data_dir: Optional[Path] = None,
) -> str:
    """Turn a pool row's secret into the runtime key (may update ``entry``); default as-is.

    A pool row may still carry the RAW GitHub token: the seeder skips the exchange while Copilot
    is merely discovered. Here Copilot IS the runtime target, and a raw token routes to the
    language-server integrator whose allowlist omits enterprise-only models
    (400 model_not_available_for_integrator).
    """
    if not api_key or not validate_copilot_token(api_key)[0]:
        return api_key  # already an exchanged API token
    api_token, enterprise_base_url = get_copilot_api_token(api_key, secrets=secrets, data_dir=data_dir)
    if api_token == api_key and not enterprise_base_url:
        if not _is_fine_grained_pat(api_key):
            _warn_raw_degradation_once(api_key)
        return api_key
    entry.access_token = api_token
    if enterprise_base_url:
        entry.base_url = enterprise_base_url
    return api_token


def remove_credential_source(source: str) -> Optional[tuple[tuple[str, ...], tuple[str, ...]]]:
    """The same token can be seeded under several env:<VAR> rows, so suppress every variant or the
    duplicates resurrect the entry. Shell state is left untouched."""
    if not source.startswith("env:"):
        return None
    return _POOL_SOURCES, (
        "Suppressed all copilot env token sources — they will not be re-seeded.",
        "Note: Your shell environment is unchanged.",
        "Set COPILOT_GITHUB_TOKEN or run `eva auth add copilot --api-key <token>` to re-enable."
    )


def credential_refresh_notice(reason: str) -> str:
    if reason == "stale":
        return ("Copilot credential re-exchanged after a stale-credential refusal "
                "(403 forbidden / 400 model_not_available). Retrying request...")
    return "Copilot credentials refreshed after 401. Retrying request..." if reason == "unauthorized" else ""


def is_stale_credential_error(*, status_code: Optional[int], message: str) -> bool:
    """A 400 integrator refusal or a Copilot 403 "forbidden" is a STALE / DEGRADED credential.

    Enterprise/main hosts report an expired exchanged token as a bare 403 whose body is just
    "forbidden". Core only refreshes on 401 unless the profile says the error is stale, so
    without this branch the turn fails until the token's stored expiry elapses.
    """
    lowered = (message or "").lower()
    if status_code == 403 and ("forbidden" in lowered or "permission denied" in lowered):
        return True
    if status_code != 400 and "error code: 400" not in lowered:
        return False
    return any(marker in lowered for marker in _STALE_CREDENTIAL_MARKERS)


def request_rejection_hint(*, status_code: Optional[int], base_url: str) -> tuple[str, ...]:
    """GitHub Models free tier caps requests at 8K tokens, under the system prompt + tool schema
    floor; compression can't help, so say so."""
    if status_code == 413 and helpers.base_url_host_matches(base_url, _GITHUB_MODELS_FREE_TIER_HOST):
        return _GITHUB_MODELS_HINT
    return ()


def missing_credentials_hint() -> str:
    """Appended to every "No usable credentials found" surface: name the supported token types
    and where to put one. The env vars stay out: the generic message already lists them."""
    return ("Set COPILOT_GITHUB_TOKEN to a GitHub OAuth token (gho_/ghu_) or a fine-grained PAT "
            "(github_pat_*, Copilot Requests permission), or run "
            "`eva auth add copilot --api-key <token>`. Classic ghp_* tokens are rejected by the "
            "Copilot API.")


def copilot_cli_auth_evidence(secrets: Any) -> tuple[bool, Optional[str]]:
    """Positive sign-in evidence for copilot-acp without spawning the CLI: a supported env token
    (the same vars the Copilot CLI honors). The CLI's own token files are not read, so a CLI-only
    login reads as "managed by the GitHub Copilot CLI", never as signed out."""
    try:
        for env_var in COPILOT_ENV_VARS:
            val = _secret(secrets, env_var)
            if val and validate_copilot_token(val)[0]:
                return True, f"env: {env_var}"
    except Exception as exc:  # health: allow BLE001 -- plugin hook boundary
        logger.debug("copilot-acp env token evidence check failed: %s", exc)
    return False, None


class CopilotCredentialsMixin:
    """The ``copilot`` profile's credential and failure-classification hooks.

    Every hook reads the declared secrets through ``self._services.secrets`` inside the call; the
    factory itself never touches a credential (Eva's extraction pass runs it without any).
    """

    _services: Any

    def _data_dir(self) -> Optional[Path]:
        try:
            return Path(self._services.data_dir)
        except Exception:  # no profile data dir: in-process cache still works
            return None

    def resolve_api_key_secret(self) -> tuple[str, str]:
        """The exchanged Copilot token for the first supported env token, else None.

        With no supported env token, None defers to Eva's generic ladder, whose credential pool
        rows pass through ``prepare_pool_entry`` (which exchanges a raw pooled GitHub token). A
        home holding only an unsupported token (a classic ``ghp_``) resolves to no credentials
        rather than letting the generic ladder send a token the Copilot API rejects.
        """
        secrets, data_dir = self._services.secrets, self._data_dir()
        token, source = resolve_copilot_token(secrets)
        if not token:
            if _env_attribution_token(secrets):
                return "", ""  # an unsupported env token: never hand it to the Copilot API
            return None
        api_token, _base_url = get_copilot_api_token(token, secrets=secrets, data_dir=data_dir)
        return api_token, source

    def runtime_base_url(self, *, api_key: str, default: str, env_url: str) -> str:
        """The API base comes from the token-exchange response (endpoints.api, proxy-ep fallback),
        authoritative for Enterprise / proxied accounts; falls back to the registry default."""
        base_url = env_url.rstrip("/") if env_url else default
        try:
            raw_token, _ = resolve_copilot_token(self._services.secrets)
            if raw_token:
                resolved = (get_copilot_api_token(
                    raw_token, secrets=self._services.secrets, data_dir=self._data_dir())[1] or "").strip()
                if resolved:
                    base_url = resolved
        except Exception as exc:  # health: allow BLE001 -- plugin hook boundary
            logger.debug("Copilot base URL resolution fell back to default: %s", exc)
        return base_url

    def prepare_pool_entry(self, entry: Any, api_key: str) -> str:
        return exchange_for_pool_entry(entry, api_key, self._services.secrets, self._data_dir())

    def seed_pool_credentials(self, *, suppressed_sources: frozenset,
                              explicitly_configured: bool) -> list[dict]:
        return seed_pool_credentials(
            self._services.secrets, suppressed_sources=suppressed_sources,
            explicitly_configured=explicitly_configured, data_dir=self._data_dir())

    def remove_credential_source(self, source: str) -> Optional[tuple[tuple[str, ...], tuple[str, ...]]]:
        return remove_credential_source(source)

    def refresh_runtime_credentials(self, *, reason: str) -> Optional[tuple[str, Optional[str]]]:
        return refresh_credentials(reason, self._services.secrets, self._data_dir())

    def credential_refresh_notice(self, *, reason: str) -> str:
        return credential_refresh_notice(reason)

    def is_stale_credential_error(self, *, status_code: Optional[int], message: str) -> bool:
        return is_stale_credential_error(status_code=status_code, message=message)

    def request_rejection_hint(self, *, status_code: Optional[int], base_url: str) -> tuple[str, ...]:
        return request_rejection_hint(status_code=status_code, base_url=base_url)

    def missing_credentials_hint(self) -> str:
        return missing_credentials_hint()
