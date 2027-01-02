"""weather-cards for Eva: real Open-Meteo forecasts rendered as inline HTML cards.

Skills-only native plugin. The bundled ``weather-cards`` skill directs the
agent to run the standard-library renderer under ``skills/weather-cards/
scripts/`` and display the generated file with ``::preview``. This module
registers no tools, hooks, middleware, settings, or background work.
"""

from __future__ import annotations

from hermes_sdk import Plugin

plugin = Plugin()

plugin.skill(
    "weather-cards",
    "skills/weather-cards/SKILL.md",
    "Render a real Open-Meteo forecast as a responsive inline HTML weather card on explicit request.",
)

__all__ = ["plugin"]
