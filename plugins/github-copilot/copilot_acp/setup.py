"""GitHub Copilot ACP setup surfaces: the Accounts card that points at the Copilot CLI's own login.

The interactive ``eva model`` flow is not shipped by this plugin (Eva's generic external-process
flow handles it); ``eva auth add/status copilot-acp`` are likewise generic. Reached through
``SETUP_FIELDS`` / the profile's ``account_status`` method.
"""

from __future__ import annotations

import shutil
from typing import Any

_COMMAND_ENV_VARS = ("HERMES_COPILOT_ACP_COMMAND", "COPILOT_CLI_PATH")


def _secret(secrets: Any, name: str) -> str:
    try:
        return (secrets.get(name) or "").strip() if secrets is not None else ""
    except Exception:
        return ""


def resolved_command(secrets: Any = None) -> str:
    """The CLI binary this profile would launch: env override in order, else ``copilot``."""
    for var in _COMMAND_ENV_VARS:
        value = _secret(secrets, var)
        if value:
            return value
    return "copilot"


def cli_available(secrets: Any = None) -> bool:
    """Whether the Copilot CLI resolves on PATH (pure: no subprocess, no spawn)."""
    command = resolved_command(secrets)
    return bool(shutil.which(command)) if command else False


def account_status(*, secrets: Any = None) -> dict[str, Any]:
    """Status for copilot-acp.

    ``logged_in`` only on positive evidence (a supported env token); the CLI keeps its own login,
    which Eva does not read, so the unverified state reads "managed by the Copilot CLI" — never
    signed out.
    """
    from ..copilot.credentials import copilot_cli_auth_evidence

    verified, auth_source = copilot_cli_auth_evidence(secrets)
    command = resolved_command(secrets)
    configured = cli_available(secrets)
    if verified:
        source_label = auth_source or "Copilot credentials detected"
    elif configured:
        source_label = f"Managed by the GitHub Copilot CLI ({command})"
    else:
        source_label = "GitHub Copilot CLI not found on PATH"
    return {
        "logged_in": verified, "source": "copilot_cli", "source_label": source_label, "token_preview": None,
        "expires_at": None, "has_refresh_token": False, "configured": configured,
    }


SETUP_FIELDS: dict[str, Any] = {
    # `copilot login` is the non-interactive subcommand; `copilot /login` is not valid
    # (slash-commands only exist inside an interactive session).
    "account_card": {"name": "GitHub Copilot (ACP)", "flow": "external", "cli_command": "copilot login",
                     "docs_url": "https://docs.github.com/en/copilot"},
}
