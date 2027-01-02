#!/usr/bin/env python3
"""Fetch once from Open-Meteo, validate, and render a forecast card for Eva.

This is the skill-facing command line. Live fetching goes through
``open_meteo_client``, shaping/validation through ``forecast_model``, and
HTML generation through ``card_renderer``; the bundled ``card.html``
template sits beside this file.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import card_renderer
import forecast_model
import open_meteo_client


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--city",
        help="Display city; geocoding selects the first match, inspect resolved_location in raw JSON",
    )
    parser.add_argument("--latitude", type=float)
    parser.add_argument("--longitude", type=float)
    parser.add_argument("--days", type=int, default=10)
    parser.add_argument(
        "--input",
        type=Path,
        help="Offline saved Open-Meteo JSON with Unix times and C/kmh units",
    )
    parser.add_argument("--raw-output", type=Path)
    parser.add_argument("--output", "-o", required=True, type=Path)
    parser.add_argument("--unit", choices=("F", "C"), default="F")
    parser.add_argument("--theme", choices=("auto", "light", "dark"), default="auto")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    status = 0
    try:
        if args.input is None and not args.city:
            raise ValueError("Provide --city or --input")
        if args.input is not None:
            raw = json.loads(args.input.read_text(encoding="utf-8"))
        else:
            raw = open_meteo_client.fetch_envelope(
                args.city, args.latitude, args.longitude, args.days
            )
        if args.raw_output is not None:
            args.raw_output.parent.mkdir(parents=True, exist_ok=True)
            args.raw_output.write_text(
                json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        snapshot = forecast_model.parse_saved_forecast(raw, args.city)
        page = card_renderer.render_card(snapshot, args.unit, args.theme)
    except Exception as exc:  # failures are shown on the card, never hidden
        page = card_renderer.error_card(exc)
        status = 1
        print(f"Weather error: {exc}", file=sys.stderr)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(page, encoding="utf-8")
    print(args.output.resolve())
    return status


if __name__ == "__main__":
    raise SystemExit(main())
