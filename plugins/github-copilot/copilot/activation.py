"""When the plugin may talk to GitHub without the user having asked for Copilot.

GH_TOKEN / GITHUB_TOKEN are general-purpose GitHub variables (gh, git hosting tools, CI), so their
presence alone is not a choice of Copilot. Ambient paths — the provider picker's live catalog and
the credential-pool seeding, both driven by provider listings — must not turn a token kept for
another tool into Copilot API traffic.

The profile's own credential hooks (``resolve_api_key_secret``, ``runtime_base_url`` and
``prepare_pool_entry``) run when Eva resolves or uses Copilot, so they exchange the token without
consulting this gate. What counts as "chosen" here is the Copilot-only env var or a user-started
Copilot flow.
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import Iterator, Optional

# The provider ids that select this plugin's Copilot API profile.
COPILOT_PROVIDER_IDS = frozenset({"copilot", "github-copilot", "github-models", "github-model", "github"})
# Written only for Copilot (a device-code login or a hand-pasted Copilot token).
COPILOT_ONLY_ENV_VAR = "COPILOT_GITHUB_TOKEN"

_user_flow: contextvars.ContextVar[bool] = contextvars.ContextVar("copilot_user_flow", default=False)


@contextlib.contextmanager
def copilot_user_flow() -> Iterator[None]:
    """Mark a Copilot flow the user started: GitHub calls inside it are the user's request."""
    token = _user_flow.set(True)
    try:
        yield
    finally:
        _user_flow.reset(token)


def github_calls_allowed(secrets: Optional[object] = None) -> bool:
    """Whether ambient Copilot work may exchange a token at GitHub or fetch the account catalog.

    *secrets* is the profile's declared-secret reader (``services.secrets``). True inside a
    user-started flow or when the Copilot-only ``COPILOT_GITHUB_TOKEN`` is set. A reader that
    refuses the name (it should be declared in ``optional_env``) reads as "not chosen".
    """
    if _user_flow.get():
        return True
    if secrets is None:
        return False
    try:
        return bool((secrets.get(COPILOT_ONLY_ENV_VAR) or "").strip())
    except Exception:  # an undeclared or unreadable secret reads as "not chosen": no GitHub call
        return False
