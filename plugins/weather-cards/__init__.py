"""weather-cards — real Open-Meteo forecasts as responsive inline HTML cards for Eva.

Skills-only native plugin: the bundled ``weather-cards`` skill tells the agent to run the
stdlib ``scripts/weather_card.py`` renderer and show the result with ``::preview``. No tools,
hooks, middleware, environment variables, subprocesses or background work.
"""

from __future__ import annotations

from hermes_sdk import Plugin

plugin = Plugin()

plugin.skill(
    "weather-cards",
    "skills/weather-cards/SKILL.md",
    "Fetch a real Open-Meteo forecast on explicit request and render it as a responsive inline HTML card.",
)

__all__ = ["plugin"]
