"""Google Gemini model-provider plugin for Eva.

Declares the ``gemini`` (Gemini API key) provider profile from the plugin's SDK model-provider
factory. The Google AI Ultra account profile is not registered: the SDK model-provider services
expose no OAuth client, so see README.md for the supported credential path.
"""

from __future__ import annotations

from hermes_sdk import Plugin
from hermes_sdk.services import ModelServices

from .api_key import build_profile

plugin = Plugin()


def gemini_factory(services: ModelServices):
    """Build the Gemini API-key ProviderProfile with this profile's ModelServices."""
    return build_profile(services)


plugin.model_provider(gemini_factory)
