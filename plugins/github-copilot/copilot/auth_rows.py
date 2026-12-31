"""The provider-registry row this profile mirrors into Eva's ``PROVIDER_REGISTRY``.

Credentials resolve like an api-key provider (declared env tokens, credential pool, pasted token),
with ``auth_type="api_key"`` so ``eva model`` and ``eva auth`` use the generic API-key flow; the
row keeps its historical place right after LM Studio.
"""

from typing import Any

AUTH_ROW_FIELDS: dict[str, Any] = {
    "registry_auth_type": "api_key",
    "base_url_env_var": "COPILOT_API_BASE_URL",
    "registry_after": "lmstudio",
}
