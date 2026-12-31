"""GitHub Copilot ACP provider profile.

copilot-acp does not speak OpenAI-over-HTTP: it drives the installed GitHub Copilot CLI
(``copilot --acp --stdio``) over ACP on stdio. The transport is the SDK's
``ExternalProcess(acp=AcpOptions(...))`` — Eva's built-in ACP client in either plugin loader —
so this profile overrides no ``create_client`` (a plugin-hosted profile cannot carry a live
client) and the CLI keeps its own ``copilot login``.
"""

from __future__ import annotations

from typing import Any, Optional

from hermes_sdk import ModelServices
from hermes_sdk.models import AcpOptions, ExternalProcess
from hermes_sdk.providers import ProviderProfile

from ..copilot import catalog as _catalog
from ..copilot import credentials as _credentials
from . import catalog as _acp_catalog
from . import setup as _setup
from .auth_rows import AUTH_ROW_FIELDS
from .picker import PICKER_FIELDS

# The launch spec. Command/argv env overrides are resolved by the host at launch; ``keep_env``
# hands the CLI the profile's own GitHub token variables (the same ones the Copilot CLI honors),
# never a literal credential. Anything else Eva' secrets hold is stripped from the child.
ACP_TRANSPORT = ExternalProcess(
    command="copilot",
    args=("--acp", "--stdio"),
    command_env_vars=("HERMES_COPILOT_ACP_COMMAND", "COPILOT_CLI_PATH"),
    args_env_var="HERMES_COPILOT_ACP_ARGS",
    keep_env=_credentials.COPILOT_ENV_VARS,
    acp=AcpOptions(),
)

# ProviderProfile fields this profile implements as methods instead of instance fields.
_HOOK_METHODS = ("picker_catalog", "account_status")


class CopilotACPProfile(ProviderProfile):
    """GitHub Copilot ACP — external process, no REST models endpoint."""

    def __init__(self, services: ModelServices, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._services = services
        for name in _HOOK_METHODS:
            self.__dict__.pop(name, None)

    def external_auth_evidence(self) -> Optional[tuple[bool, Optional[str]]]:
        """Sign-in evidence without spawning the CLI: a supported env token only; the CLI's own
        token files are never read."""
        return _credentials.copilot_cli_auth_evidence(self._services.secrets)

    def live_context_length(self, model: str, *, api_key: str = "", base_url: str = "") -> Optional[int]:
        """Same account catalog as the HTTP ``copilot`` provider."""
        return _catalog.get_copilot_model_context(model, api_key=api_key or None, secrets=self._services.secrets)

    def normalize_model_id(self, model: str, *, api_key: str = "") -> Optional[str]:
        """Copilot id space; the ACP marker key never reaches the HTTP catalog."""
        return _catalog.normalize_copilot_model_id(model, api_key=api_key or None, secrets=self._services.secrets)

    def invalidate_catalog_cache(self) -> None:
        _catalog.clear_catalog_cache()

    def missing_command_hint(self) -> str:
        return "Install GitHub Copilot CLI or set HERMES_COPILOT_ACP_COMMAND/COPILOT_CLI_PATH."

    def missing_credentials_hint(self) -> str:
        return "Run `copilot login` to sign in to the GitHub Copilot CLI."

    def picker_catalog(self, force_refresh: bool = False):
        return _acp_catalog.acp_picker_catalog(force_refresh, secrets=self._services.secrets)

    def account_status(self) -> dict[str, Any]:
        return _setup.account_status(secrets=self._services.secrets)


def build_copilot_acp(services: ModelServices) -> CopilotACPProfile:
    """Build the ``copilot-acp`` profile for *services* from the shared ACP launch spec."""
    transport = ACP_TRANSPORT
    return CopilotACPProfile(
        services,
        name="copilot-acp",
        aliases=("github-copilot-acp", "copilot-acp-agent"),
        api_mode="chat_completions",  # ACP subprocess uses chat_completions routing
        env_vars=(),  # Auth is the CLI's own login (or a kept env token); no API-key ladder
        base_url="acp://copilot",  # ACP internal scheme
        auth_type="external_process",
        use_builtin_acp=True,
        acp_options=transport.acp,
        acp_keep_env=transport.keep_env,
        # How to launch the CLI; env var names predate this profile, so existing setups keep working.
        process_command=transport.command,
        process_args=transport.args,
        process_command_env_vars=transport.command_env_vars,
        process_args_env_var=transport.args_env_var,
        # No REST models endpoint and no HTTP health probe on the acp:// marker.
        supports_health_check=False,
        supports_model_listing=False,
        static_models=("copilot-acp",),
        **PICKER_FIELDS,
        **AUTH_ROW_FIELDS,
        **_setup.SETUP_FIELDS,
    )
