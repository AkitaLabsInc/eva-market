"""GitHub Copilot setup surfaces: the reasoning-effort picker and the Accounts card.

Core reaches these only through the generic ``ProviderProfile`` setup fields. The interactive
``eva model`` flow, the device-code sign-in and the credential-pool ``auth_handler`` are not
shipped by this plugin: Eva's SDK has no seam for an in-app device-code grant or for writing a
credential-pool row, so the generic API-key flow (env token or
``eva auth add copilot --api-key <token>``) owns sign-in.
"""

from __future__ import annotations

from typing import Any


def setup_reasoning_efforts(model: str, *, secrets: Any = None) -> tuple:
    """Copilot publishes a per-model effort set; ``()`` when the model takes none."""
    from .catalog import github_model_reasoning_efforts

    return tuple(github_model_reasoning_efforts(model, secrets=secrets) or ())


def account_status(*, secrets: Any = None) -> dict[str, Any]:
    """Card status from the declared env-token ladder (no token exchange, no subprocess).

    A token kept only in the credential pool (``eva auth add copilot --api-key``) is not visible
    through the SDK's secret reader, so such a home reads as not signed in on the Accounts card.
    """
    from .credentials import COPILOT_ENV_VARS, validate_copilot_token

    for var in COPILOT_ENV_VARS:
        try:
            token = (secrets.get(var) or "").strip() if secrets is not None else ""
        except Exception:
            token = ""
        if token and validate_copilot_token(token)[0]:
            return {"logged_in": True, "source": "env_var", "source_label": var, "token_preview": None,
                    "expires_at": None, "has_refresh_token": False}
    return {"logged_in": False, "source": None}


SETUP_FIELDS: dict[str, Any] = {
    "account_card": {"name": "GitHub Copilot", "docs_url": "https://docs.github.com/en/copilot"},
}
