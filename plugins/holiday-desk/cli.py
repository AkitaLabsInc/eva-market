"""CLI for ``eva holiday status|countries|list|next|long-weekend``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    HolidayError,
    countries,
    list_holidays,
    long_weekend,
    next_holidays,
    status,
)

ROOT_HELP = (
    "Usage: eva holiday status [--json]\n"
    "       eva holiday countries [query] [--limit N] [--json]\n"
    "       eva holiday list <country> [--year N] [--json]\n"
    "       eva holiday next [--country CC] [--limit N] [--json]\n"
    "       eva holiday long-weekend <country> [--year N] [--json]\n"
    "\n"
    "Public holidays via the keyless Nager.Date API v3 (countries, year lists,\n"
    "upcoming holidays and long-weekend suggestions).\n"
    "Nager.Date is community-maintained — verify official sources for legal,\n"
    "payroll and travel decisions."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _holiday_line(index: int, item: Mapping[str, Any], *, show_country: bool) -> str:
    local_name = item.get("local_name")
    has_distinct_local = bool(local_name and local_name != item["name"])
    if show_country:
        code = item.get("country_code") or "??"
        name = item.get("country_name")
        line = f"  {index}. {item['date']}  {code}"
        if name:
            line += f" ({name})"
        line += f"  {item['name']}"
        if has_distinct_local:
            line += f" / {local_name}"
    else:
        line = f"  {index}. {item['date']}  {item['name']}"
        if has_distinct_local:
            line += f" ({local_name})"
    if item.get("global") is False:
        counties = item.get("counties") or []
        line += " [regional" + (": " + ", ".join(counties) if counties else "") + "]"
    elif item.get("global") is True:
        line += " [global]"
    if item.get("types"):
        line += " {" + ",".join(item["types"]) + "}"
    return line


def register(plugin) -> None:
    @plugin.cli_command("holiday", "Nager.Date public holidays (holiday-desk)")
    def holiday_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "holiday status",
        "Show Nager.Date endpoints, coverage limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def holiday_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except HolidayError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        limits = result["limits"]
        return CliResult(
            f"Holiday desk: Nager.Date v3 (keyless) · years "
            f"{limits['year_min']}-{limits['year_max']} · next ≤{limits['next_limit_max']} · "
            f"timeout {result['timeout_seconds']}s · community-maintained — verify official "
            "sources"
        )

    @plugin.cli_command(
        "holiday countries",
        "List Nager.Date countries and codes",
        arguments=(
            CliArgument("query", "Optional name or code filter", optional=True),
            CliArgument("--limit", "Maximum countries (1-200, default 200)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def holiday_countries_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = countries(
                ctx.services,
                query=args.get("query"),
                limit=int(args["limit"]) if args.get("limit") is not None else 200,
            )
        except HolidayError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("countries", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = f"Nager.Date countries: {result['count']} shown of {result['matched']} matching ({result['total']} total)"
        lines = [header]
        for item in result["countries"]:
            lines.append(f"  {item['code']} — {item['name']}")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "holiday list",
        "List public holidays for a country and year",
        arguments=(
            CliArgument("country", "ISO 3166-1 alpha-2 country code (e.g. CA)"),
            CliArgument("--year", "Calendar year 2020-2035 (default current year)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def holiday_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = list_holidays(
                ctx.services,
                args.get("country") or "",
                year=args.get("year"),
            )
        except HolidayError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("list", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Public holidays for {result['country']} {result['year']}: "
            f"{result['count']} ({result['regional_count']} regional)"
        ]
        for index, item in enumerate(result["holidays"], 1):
            lines.append(_holiday_line(index, item, show_country=False))
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "holiday next",
        "List upcoming public holidays worldwide or for one country",
        arguments=(
            CliArgument("--country", "ISO 3166-1 alpha-2 country code (omit for worldwide)"),
            CliArgument("--limit", "Maximum holidays (1-10, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def holiday_next_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = next_holidays(
                ctx.services,
                country=args.get("country"),
                limit=int(args["limit"]) if args.get("limit") is not None else 10,
            )
        except HolidayError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("next", exc)
        if args.get("json"):
            return CliResult(_json(result))
        scope = f"for {result['country']}" if result.get("country") else "worldwide"
        lines = [
            f"Upcoming holidays ({scope}): {result['count']} shown of {result['total']}"
        ]
        for index, item in enumerate(result["holidays"], 1):
            lines.append(_holiday_line(index, item, show_country=True))
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "holiday long-weekend",
        "Find long-weekend opportunities for a country and year",
        arguments=(
            CliArgument("country", "ISO 3166-1 alpha-2 country code (e.g. CA)"),
            CliArgument("--year", "Calendar year 2020-2035 (default current year)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def holiday_long_weekend_cmd(
        ctx: CliContext, args: Mapping[str, Any]
    ) -> CliResult:
        try:
            result = long_weekend(
                ctx.services,
                args.get("country") or "",
                year=args.get("year"),
            )
        except HolidayError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("long-weekend", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Long weekends for {result['country']} {result['year']}: {result['count']}"
        ]
        for index, item in enumerate(result["long_weekends"], 1):
            line = (
                f"  {index}. {item['start_date']} → {item['end_date']} "
                f"({item.get('day_count') if item.get('day_count') is not None else '?'} days)"
            )
            if item.get("need_bridge_day"):
                bridges = ", ".join(item.get("bridge_days") or []) or "?"
                line += f" · bridge day: {bridges}"
            lines.append(line)
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))
