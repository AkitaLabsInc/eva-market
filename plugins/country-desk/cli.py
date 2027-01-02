"""CLI for ``eva country status|lookup|search|postal``."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    CountryError,
    lookup,
    postal_lookup,
    search,
    status,
)

ROOT_HELP = (
    "Usage: eva country status [--json]\n"
    "       eva country lookup <code-or-name> [--code CODE] [--name NAME] [--json]\n"
    "       eva country search [--query TEXT] [--region REGION] [--limit N] [--json]\n"
    "       eva country postal <country_code> <postal_code> [--json]\n"
    "\n"
    "Country profiles (REST Countries v3.1 dataset) and postal lookups (Zippopotam.us).\n"
    "Both sources are community-maintained and not authoritative; verify official decisions.\n"
)

_LOOKS_LIKE_CODE = re.compile(r"^(?:[A-Za-z]{2}|[A-Za-z]{3}|\d{3})$")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _number(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return "—"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if value.is_integer():
            return f"{int(value):,}"
        return f"{value:,.2f}"
    return str(value)


def register(plugin) -> None:
    @plugin.cli_command("country", "Country profiles and postal lookups")
    def country_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "country status",
        "Show country/postal sources, coverage, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def country_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except CountryError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            "Country desk: keyless · countries 250-record REST Countries v3.1 dataset "
            f"(GitHub) · postal {result['coverage']['postal_countries']} countries "
            f"(Zippopotam.us) · timeout {result['timeout_seconds']}s · "
            "community data, not authoritative"
        )

    @plugin.cli_command(
        "country lookup",
        "Look up a country by code (CA, CAN, 124) or name",
        arguments=(
            CliArgument(
                "value",
                "Country code or name (optional if --code or --name is given)",
                optional=True,
            ),
            CliArgument("--code", "Country code: alpha-2, alpha-3 or ccn3"),
            CliArgument("--name", "Country common or official name"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def country_lookup_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        value = args.get("value")
        code = args.get("code")
        name = args.get("name")
        if value is not None and code is None and name is None:
            token = str(value).strip()
            if _LOOKS_LIKE_CODE.fullmatch(token):
                code = token
            else:
                name = token
        try:
            result = lookup(ctx.services, code=code, name=name)
        except CountryError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("lookup", exc)
        if args.get("json"):
            return CliResult(_json(result))
        codes = result.get("codes") or {}
        code_bits = [str(codes.get(key)) for key in ("cca2", "cca3", "ccn3") if codes.get(key)]
        region = str(result.get("region") or "—")
        if result.get("subregion"):
            region += f" / {result['subregion']}"
        lines = [f"{result['name']} ({' · '.join(code_bits)}) — {region}"]
        if result.get("official_name") and result["official_name"] != result["name"]:
            lines.append(f"Official name: {result['official_name']}")
        lines.append(f"Capital: {', '.join(result.get('capital') or []) or '—'}")
        lines.append(
            f"Population: {_number(result.get('population'))} · "
            f"Area: {_number(result.get('area_km2'))} km²"
        )
        if result.get("languages"):
            lines.append(f"Languages: {', '.join(result['languages'])}")
        if result.get("currencies"):
            rendered = []
            for currency in result["currencies"]:
                text = f"{currency['code']} {currency['name']}"
                if currency.get("symbol"):
                    text += f" ({currency['symbol']})"
                rendered.append(text)
            lines.append(f"Currencies: {'; '.join(rendered)}")
        if result.get("timezones"):
            lines.append(f"Timezones: {', '.join(result['timezones'])}")
        lines.append(f"Borders: {', '.join(result.get('borders') or []) or '—'}")
        extras = []
        if result.get("calling_code"):
            extras.append(f"Calling code: {result['calling_code']}")
        if result.get("driving_side"):
            extras.append(f"Drives on the {result['driving_side']}")
        if extras:
            lines.append(" · ".join(extras))
        if result.get("flag_png"):
            lines.append(f"Flag: {result['flag_png']}")
        if result.get("map_url"):
            lines.append(f"Map: {result['map_url']}")
        lines.append(f"Source: {result.get('source')} ({result.get('source_url')})")
        lines.append(
            "REST Countries data is community-maintained; verify official decisions."
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "country search",
        "Search countries by name substring and/or region",
        arguments=(
            CliArgument("--query", "Name substring (case/accent-insensitive)"),
            CliArgument("--region", "Exact region filter (Africa, Americas, Asia, Europe, Oceania)"),
            CliArgument("--limit", "Maximum results (1-50, default 20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def country_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                query=args.get("query"),
                region=args.get("region"),
                limit=int(args["limit"]) if args.get("limit") is not None else 20,
            )
        except CountryError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        filters = []
        if result.get("query"):
            filters.append(f"query '{result['query']}'")
        if result.get("region"):
            filters.append(f"region {result['region']}")
        label = f"Countries ({', '.join(filters)})" if filters else "Countries"
        lines = [
            f"{label}: {result['count']} result(s)"
            + (
                f" of {result['total_matched']} matched"
                if result["total_matched"] != result["count"]
                else ""
            )
        ]
        for index, item in enumerate(result["results"], 1):
            region = str(item.get("region") or "—")
            if item.get("subregion"):
                region += f" / {item['subregion']}"
            lines.append(
                f"  {index}. {item['name']} ({item.get('cca2')}/{item.get('cca3')}) — "
                f"{region} · pop. {_number(item.get('population'))}"
            )
        if not result["results"]:
            lines.append(str(result.get("note") or "No results."))
        lines.append(f"Source: {result.get('source_url')}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "country postal",
        "Look up places for a postal code (Zippopotam.us)",
        arguments=(
            CliArgument("country_code", "Two-letter country code (e.g. US, CA, GB, MX)"),
            CliArgument("postal_code", "Postal code (e.g. 90210, M5V, SW1A)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def country_postal_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = postal_lookup(
                ctx.services,
                args.get("country_code") or "",
                args.get("postal_code") or "",
            )
        except CountryError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("postal lookup", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['postal_code']} ({result['country_code']}) — {result['country']}: "
            f"{result['count']} place(s)"
        ]
        for place in result["places"]:
            bits = [place["name"]]
            if place.get("state"):
                bits.append(place["state"])
            if place.get("state_abbr"):
                bits[-1] = f"{bits[-1]} ({place['state_abbr']})"
            if place.get("lat") is not None and place.get("lon") is not None:
                bits.append(f"{place['lat']}, {place['lon']}")
            lines.append(f"  - {', '.join(bits)}")
        if result.get("note"):
            lines.append(str(result["note"]))
        lines.append(f"Source: {result['source_url']}")
        return CliResult("\n".join(lines))
