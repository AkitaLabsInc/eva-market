"""Render a validated forecast snapshot as a self-contained HTML card."""

from __future__ import annotations

import html
import json
from pathlib import Path

from forecast_model import build_hour_timeline

TEMPLATE_PATH = Path(__file__).with_name("card.html")
_JSON_ESCAPES = {ord("<"): "\\u003c", ord(">"): "\\u003e", ord("&"): "\\u0026"}


def _embedded_payload(snapshot, unit) -> str:
    model = dict(snapshot)
    model["events"] = build_hour_timeline(snapshot)
    model["initial_unit"] = unit
    raw = json.dumps(model, ensure_ascii=True, allow_nan=False)
    # Keep a city such as "</script>" from terminating the JSON script block.
    return raw.translate(_JSON_ESCAPES)


def render_card(snapshot, unit="F", theme="auto") -> str:
    if unit not in ("F", "C") or theme not in ("auto", "light", "dark"):
        raise ValueError("Unsupported unit or theme")
    page = TEMPLATE_PATH.read_text(encoding="utf-8")
    return (
        page.replace("__WC_TITLE__", html.escape(snapshot["city"], quote=True))
        .replace("__WC_THEME__", theme)
        .replace("__WC_DATA__", _embedded_payload(snapshot, unit))
    )


def error_card(error) -> str:
    message = html.escape(str(error))
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Weather unavailable</title></head>"
        '<body style="font:16px system-ui;padding:24px"><main>'
        "<h2>Weather unavailable</h2>"
        f'<p role="alert">{message}</p>'
        "<p>No previous forecast was substituted. Retry explicitly when ready.</p>"
        "</main></body></html>"
    )
