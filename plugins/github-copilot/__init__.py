"""GitHub Copilot model providers for Eva: ``copilot`` (Copilot API) and ``copilot-acp`` (Copilot CLI over ACP).

Eva loads this directory as a ``kind: model-provider`` package: the module-level ``plugin``
declares two model-provider factories and nothing else. Each factory receives ``ModelServices``
and returns the ProviderProfile Eva registers under the profile's own name; credentials are read
from the profile's declared secrets (``optional_env`` in ``plugin.yaml``) inside each hook, never
at declaration time.

The submodules are imported inside the factories so this file also imports cleanly as a bare
module (pytest's package setup imports a plugin root's ``__init__.py`` without a parent package).
"""

from __future__ import annotations

from hermes_sdk import ModelServices, Plugin

PROVIDER_NAMES = ("copilot", "copilot-acp")

plugin = Plugin()


def copilot_profile(services: ModelServices):
    """Build the ``copilot`` profile (Copilot API over HTTP)."""
    from .copilot import build_copilot

    return build_copilot(services)


def copilot_acp_profile(services: ModelServices):
    """Build the ``copilot-acp`` profile (GitHub Copilot CLI over ACP)."""
    from .copilot_acp import build_copilot_acp

    return build_copilot_acp(services)


plugin.model_provider(copilot_profile)
plugin.model_provider(copilot_acp_profile)
