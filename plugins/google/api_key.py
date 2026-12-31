"""Google Gemini (AI Studio) provider profile.

Reports ``api_mode="chat_completions"`` but supplies its own client (``client.GeminiClient``): each call
goes to the Interactions API (``interactions.py``) or to ``generateContent`` (GeminiNativeClient), per
model. This profile also carries auth/endpoint metadata and the thinking_config translation hook.

Ported to the Eva Python SDK: the plugin factory receives ``ModelServices`` for declared secrets,
and all helper imports come from ``hermes_sdk``.
"""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk.gemini import (
    GEMINI_DEFAULT_MAX_OUTPUT_TOKENS,
    build_gemini_thinking_config,
    gemini_top_thinking_level,
    is_gemini_openai_compat_base_url,
    is_native_gemini_base_url,
    normalize_gemini_base_url,
    snake_case_gemini_thinking_config,
)
from hermes_sdk.models import provider_http_client
from hermes_sdk.providers import ProviderProfile

logger = logging.getLogger(__name__)

ENV_VARS: tuple[str, ...] = ("GOOGLE_API_KEY", "GEMINI_API_KEY")
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
STATIC_MODELS: tuple[str, ...] = (
    # Gemini 4 after it: [0] is the silent default when no model is configured, and a flagship never is.
    "gemini-3.8-flash", "gemini-4-neon", "gemini-4-hydrogen", "gemini-helium", "gemini-4-carbon", "gemini-4-argon",
    "gemini-3.7-flash", "gemini-3.1-pro-preview", "gemini-3-pro-preview", "gemini-3.6-flash",
    "gemini-3.1-flash-lite-preview",
)

_GEMINI_FREE_TIER_NOTICE = (
    "", "❌ This Gemini API key is on the free tier (limited daily requests for Gemini Flash models).",
    "   Eva typically makes 3-10 API calls per user turn (tool iterations + auxiliary tasks),",
    "   so the free tier is exhausted after a handful of messages and cannot sustain",
    "   an agent session.", "",
    "   To use a Gemini API key with Eva, enable billing on your Google Cloud project and regenerate",
    "   the key in a billing-enabled project: https://aistudio.google.com/apikey", "",
    "   Alternatives with workable free usage: DeepSeek, OpenRouter (free models), Groq, Nous.", "",
    "Not saving Gemini as the default provider.")


class GeminiProfile(ProviderProfile):
    """Gemini — translate reasoning_config to thinking_config in extra_body."""

    def __init__(self, *args: Any, services: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._services = services

    # ── Declared secrets ────────────────────────────────────────────────────────────────────────
    def _secret_key(self) -> str:
        """Resolve GOOGLE_API_KEY or GEMINI_API_KEY from the profile's declared secrets, if any."""
        services = getattr(self, "_services", None)
        if services is None:
            return ""
        for name in ENV_VARS:
            try:
                value = services.secrets.get(name)
            except Exception:
                logger.debug("Gemini: declared secret %s unavailable", name, exc_info=True)
                continue
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def resolve_api_key_secret(self) -> tuple[str, str] | None:
        """Provider-owned key resolution from secrets declared in plugin.yaml.

        Returning None defers to Eva's generic env/pool ladder, so shell env exports keep working.
        """
        services = getattr(self, "_services", None)
        if services is None:
            return None
        for name in ENV_VARS:
            try:
                value = services.secrets.get(name)
            except Exception:
                logger.debug("Gemini: declared secret %s unavailable", name, exc_info=True)
                continue
            if isinstance(value, str) and value.strip():
                return value.strip(), name
        return None

    def runtime_base_url(self, *, api_key: str, default: str, env_url: str) -> str | None:
        """Normalize a configured GEMINI_BASE_URL (or base URL) to the native Gemini base."""
        chosen = (env_url or "").strip()
        if not chosen:
            return None
        try:
            return normalize_gemini_base_url(chosen)
        except Exception:
            return None

    def build_extra_body(self, *, session_id: str | None = None, **context: Any) -> dict[str, Any]:
        """Native: ``thinking_config``; OpenAI-compat /openai subpath:
        ``extra_body.google.thinking_config`` (snake_case)."""
        raw = build_gemini_thinking_config(context.get("model") or "", context.get("reasoning_config"))
        if not raw:
            return {}
        raw = gemini_top_thinking_level(context.get("model"), context.get("reasoning_config"), raw)
        base_url = context.get("base_url") or self.base_url
        if self.name == "gemini" and is_gemini_openai_compat_base_url(base_url):
            thinking_config = snake_case_gemini_thinking_config(raw)
            return {"extra_body": {"google": {"thinking_config": thinking_config}}} if thinking_config else {}
        from .long_decode import long_decode_max_output_tokens

        # Long decode exists only on native generateContent (not /openai, not proxies).
        budget = long_decode_max_output_tokens(context.get("model") or "", context.get("reasoning_config"))
        return {"thinking_config": raw, **({"max_output_tokens": budget} if budget and is_native_gemini_base_url(base_url) else {})}

    def create_client(self, **client_kwargs: Any) -> Any:
        """The plugin's client (Interactions or generateContent per model) on a native Gemini base; None on
        the OpenAI-compatible ``/openai`` surface and proxies, which keep the standard OpenAI client."""
        base_url = str(client_kwargs.get("base_url") or self.base_url or "")
        if not is_native_gemini_base_url(base_url):
            return None
        allowed = {"api_key", "base_url", "default_headers", "timeout", "http_client"}
        kwargs = {k: v for k, v in client_kwargs.items() if k in allowed}
        if not str(kwargs.get("api_key") or "").strip():
            kwargs["api_key"] = self._secret_key()
        if client_kwargs.get("auxiliary_chain"):
            from .native_adapter import GeminiNativeClient

            return GeminiNativeClient(**kwargs)
        from .client import GeminiClient

        if "http_client" not in kwargs:
            try:
                kwargs["http_client"] = provider_http_client(base_url)
            except Exception:
                logger.warning("Gemini: provider HTTP client unavailable; using a default client", exc_info=True)
        return GeminiClient(**kwargs)

    def fetch_models(self, *, api_key: str | None = None, base_url: str | None = None, timeout: float = 8.0) -> list[str] | None:
        """Live Gemini model list over the native ``GET {base}/models`` endpoint."""
        key = (api_key or self._secret_key() or "").strip()
        if not key:
            return None
        base = normalize_gemini_base_url(base_url or self.base_url)
        try:
            with provider_http_client(base) as client:
                response = client.get(
                    f"{base}/models",
                    params={"pageSize": 1000},
                    headers={"x-goog-api-key": key, "Accept": "application/json"},
                    timeout=timeout,
                )
            if response.status_code != 200:
                return None
            data = response.json()
            items = data.get("models", []) if isinstance(data, dict) else []
            models = []
            for item in items:
                if isinstance(item, dict):
                    name = str(item.get("name") or "").strip()
                    if name:
                        models.append(name.removeprefix("models/"))
            return list(dict.fromkeys(models)) or None
        except Exception as exc:
            logger.debug("fetch_models(gemini) failed: %s", exc)
            return None

    def implicit_max_output_tokens(self, *, model: str | None = None, base_url: str = "") -> int | None:
        return GEMINI_DEFAULT_MAX_OUTPUT_TOKENS

    def validate_setup_api_key(self, api_key: str, *, base_url: str = "") -> bool:
        """Gemini free-tier gate: refuse free-tier keys during setup; best-effort on errors."""
        from .native_adapter import probe_gemini_tier

        print("  Checking Gemini API tier...")
        tier = probe_gemini_tier(api_key, base_url or self.base_url)
        if tier == "free":
            for line in _GEMINI_FREE_TIER_NOTICE:
                print(line)
            return False
        print("  Tier check: paid ✓" if tier == "paid" else "  Tier check: could not verify (proceeding anyway).")
        print()
        return True


def build_profile(services: Any) -> GeminiProfile:
    """Build the ``gemini`` API-key profile bound to the serving profile's declared secrets."""
    return GeminiProfile(
        services=services,
        name="gemini", aliases=("google", "google-gemini", "google-ai-studio"), api_mode="chat_completions",
        display_name="Gemini API key", description="Gemini API key (Google AI Studio)",
        signup_url="https://aistudio.google.com/apikey",
        env_vars=ENV_VARS,
        base_url=BASE_URL, auth_type="api_key",
        supports_vision=True,
        default_aux_model="gemini-3.6-flash",
        forwards_max_tokens=True,
        hostnames=("generativelanguage.googleapis.com",),
        models_dev_id="google",
        replays_tool_call_signatures=True,
        static_models=STATIC_MODELS,
        picker_group=("google", "Google", "Gemini API key"),
        catalog_aliases=True,
        base_url_env_var="GEMINI_BASE_URL",
        registry_after="lmstudio",
        strict_client=True,
    )
