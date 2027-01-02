"""CLI for ``eva parts status|search|links``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_LIMIT,
    PartsDesk,
    PartsError,
)

ROOT_HELP = (
    "Usage: eva parts status [--json]\n"
    "       eva parts search [QUERY] [--query TEXT] [--market ca|com|both]\n"
    "                          [--limit N] [--min-price X] [--max-price X] [--json]\n"
    "       eva parts links [VALUE] [--part-number PN] [--query TEXT]\n"
    "                        [--year YYYY] [--make MAKE] [--model MODEL] [--json]\n"
    "\n"
    "  status  Markets, retailer link builders, verification notes and caveats\n"
    "  search  Amazon.ca / Amazon.com search results (max 10 per market)\n"
    "  links   Verified search links: Amazon, eBay, RockAuto, AutoZone, NAPA Canada,\n"
    "          O'Reilly, Canadian Tire and PartSource\n"
    "\n"
    "No free OEM part-catalog API is verified. Never buys, logs in or stores\n"
    "credentials. Verify fitment against the OEM part number or VIN.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(name: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Auto Parts Desk {name} failed ({type(exc).__name__})", 1)


def register(plugin) -> None:
    @plugin.cli_command("parts", "Auto Parts Desk — parts lookup and retailer links")
    def parts_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "parts status",
        "Auto parts sources, markets and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def parts_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PartsDesk(ctx.services).status()
        except PartsError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        markets = ", ".join(
            f"{item['retailer']} ({item['market']})" for item in result["markets"]
        )
        return CliResult(
            f"Auto Parts Desk {result['version']} — markets: {markets} · "
            f"{len(result['retailers'])} retailer link builders · "
            f"max {result['limits']['max_results_per_market']} results/market\n"
            f"{result['no_free_oem_api']}\n"
            "Amazon search pages can block, captcha or change; no purchases, logins or credentials."
        )

    @plugin.cli_command(
        "parts search",
        "Search Amazon.ca / Amazon.com for a part number or keywords",
        arguments=(
            CliArgument("value", "Part number or keywords", optional=True),
            CliArgument("--query", "Part number or keywords (alternative to positional)"),
            CliArgument("--market", "ca, com or both (default both)"),
            CliArgument("--limit", "Max results per market (1-10)", kind=int),
            CliArgument("--min-price", "Minimum displayed price filter", kind=float),
            CliArgument("--max-price", "Maximum displayed price filter", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parts_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query") if args.get("query") is not None else args.get("value")
        if query is None or not str(query).strip():
            return CliResult("✗ query is required: a part number or keywords", 1)
        try:
            result = PartsDesk(ctx.services).search(
                str(query),
                market=str(args.get("market") or "both"),
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_LIMIT,
                min_price=args.get("min_price"),
                max_price=args.get("max_price"),
            )
        except PartsError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Amazon search for '{result['query']}' — {result['count']} result(s) "
            f"across {', '.join(result['markets'])} (limit {result['limit']}/market)"
        ]
        for index, item in enumerate(result["results"], 1):
            price = (
                f"{item['currency'] or ''} {item['price']:.2f}".strip()
                if item.get("price") is not None
                else "price n/a"
            )
            rating = (
                f"{item['rating']}★ ({item['review_count'] or 0})"
                if item.get("rating") is not None
                else "no rating"
            )
            lines.append(
                f"  {index}. [{item['market'].upper()}] {item['title']} — {price} · "
                f"{rating} · {item['url']}"
            )
        for error in result.get("errors") or []:
            lines.append(f"  ! [{error['market']}] {error['message']}")
        if not result["results"]:
            lines.append("  No results parsed.")
            for code, url in result["search_urls"].items():
                lines.append(f"  {code}: {url}")
        lines.append(f"Retrieved: {result['retrieved_at']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "parts links",
        "Build verified retailer parts search links",
        arguments=(
            CliArgument("value", "Part number or keywords", optional=True),
            CliArgument("--part-number", "OEM or aftermarket part number"),
            CliArgument("--query", "Keywords describing the part"),
            CliArgument("--year", "Vehicle model year (1900-2100)", kind=int),
            CliArgument("--make", "Vehicle make"),
            CliArgument("--model", "Vehicle model"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parts_links_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        part_number = args.get("part_number")
        query = args.get("query")
        value = args.get("value")
        if value is not None and part_number is None and query is None:
            token = str(value).strip()
            if " " in token:
                query = token
            else:
                part_number = token
        try:
            result = PartsDesk(ctx.services).links(
                part_number=part_number,
                query=query,
                year=args.get("year"),
                make=args.get("make"),
                model=args.get("model"),
            )
        except PartsError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("links", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Parts search links for '{result['keyword']}' ({result['count']} retailers)"
        ]
        for item in result["links"]:
            lines.append(f"  {item['retailer']} — {item['url']}")
        lines.append(
            "Links only — no pages fetched, no prices, no orders. Verify fitment against the OEM part number or VIN."
        )
        lines.append(f"Built: {result['retrieved_at']}")
        return CliResult("\n".join(lines))
