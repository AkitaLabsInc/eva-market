"""Copilot / GitHub Models provider profile.

The default route is Copilot's OpenAI-compatible chat_completions wire, with the editor
attribution headers, the per-model HTTP api_mode (Responses for GPT-5+/MAI-Code/Grok) and
catalog-gated GitHub Models reasoning.
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import ModelServices
from hermes_sdk.providers import ProviderProfile

from . import catalog as _catalog
from . import credentials as _credentials
from . import setup as _setup
from .auth_rows import AUTH_ROW_FIELDS
from .catalog import HOSTNAMES, METADATA_HOSTNAMES, MODELS_DEV_ID, STATIC_MODELS, CopilotCatalogMixin
from .credentials import CopilotCredentialsMixin
from .picker import PICKER_FIELDS
from .responses import RESPONSES_PROFILE_FIELDS, CopilotResponsesMixin
from .wire import CopilotWireMixin

# ProviderProfile fields this profile implements as methods instead of instance fields, so each
# reads the profile's declared secrets inside the call. (The dataclass __init__ assigns a default
# instance attribute for every field; drop it so the method on the class is what core sees.)
_HOOK_METHODS = ("picker_catalog", "account_status", "setup_reasoning_efforts")


class CopilotProfile(CopilotWireMixin, CopilotResponsesMixin, CopilotCatalogMixin, CopilotCredentialsMixin,
                    ProviderProfile):
    """GitHub Copilot / GitHub Models — editor headers, catalog routing and reasoning."""

    def __init__(self, services: ModelServices, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._services = services
        for name in _HOOK_METHODS:
            self.__dict__.pop(name, None)

    def build_api_kwargs_extras(
        self, *, model: str | None = None, reasoning_config: dict | None = None,
        supports_reasoning: bool = False, **ctx,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if not (supports_reasoning and model):
            return {}, {}
        try:
            supported = _catalog.github_model_reasoning_efforts(model, secrets=self._services.secrets)
            if not supported:
                return {}, {}
            if isinstance(reasoning_config, dict) and reasoning_config.get("enabled") is False:
                return ({}, {"reasoning_effort": "none"}) if "none" in supported else ({}, {})
            if not reasoning_config:
                return {}, {"reasoning_effort": _catalog.clamp_github_reasoning_effort("medium", supported)}
            # Never drop straight to medium, which inverted the ladder (ultra < high).
            effort = _catalog.clamp_github_reasoning_effort(reasoning_config.get("effort"), supported)
            return {}, {"reasoning_effort": effort}
        except Exception:
            return {}, {}

    def fetch_account_usage(self, *, base_url: str | None = None, api_key: str | None = None):
        from .usage import fetch_copilot_account_usage

        return fetch_copilot_account_usage(
            base_url=base_url, api_key=api_key, secrets=self._services.secrets)

    # ── setup / catalog hooks implemented as methods (they read declared secrets) ──

    def picker_catalog(self, force_refresh: bool = False):
        return _catalog.copilot_picker_catalog(
            force_refresh, secrets=self._services.secrets,
            data_dir=_credentials_dir(self))

    def account_status(self) -> dict[str, Any]:
        return _setup.account_status(secrets=self._services.secrets)

    def setup_reasoning_efforts(self, model: str) -> tuple:
        return _setup.setup_reasoning_efforts(model, secrets=self._services.secrets)

    def validate_setup_api_key(self, api_key: str, *, base_url: str = "") -> bool:
        """Reject a token the Copilot API will not accept before the setup flow saves it."""
        valid, message = _credentials.validate_copilot_token(api_key)
        if not valid:
            print(f"  ✗ {message}")
        return valid


def _credentials_dir(profile: CopilotProfile):
    try:
        return profile._services.data_dir
    except Exception:
        return None


# Profile fields that are not part of ``SETUP_FIELDS``/``CATALOG_FIELDS``: the picker catalog is
# the ``picker_catalog`` method above, so only ``static_models`` is passed here.
CATALOG_FIELDS = {"static_models": STATIC_MODELS}


def build_copilot(services: ModelServices) -> CopilotProfile:
    """Build the ``copilot`` profile for *services* (called at activation and per lookup)."""
    return CopilotProfile(
        services,
        name="copilot",
        aliases=("github-copilot", "github-models", "github-model", "github"),
        env_vars=_credentials.COPILOT_ENV_VARS,
        base_url=_catalog.COPILOT_BASE_URL,
        # api_key keeps Eva's generic ``eva model`` / ``eva auth`` flow; the profile owns the token
        # validation and the GitHub -> Copilot exchange.
        auth_type="api_key",
        ambient_credentials=True,
        hostnames=HOSTNAMES,
        metadata_hostnames=METADATA_HOSTNAMES,
        models_dev_id=MODELS_DEV_ID,
        **RESPONSES_PROFILE_FIELDS,
        **CATALOG_FIELDS,
        **PICKER_FIELDS,
        **AUTH_ROW_FIELDS,
        **_setup.SETUP_FIELDS,
    )
