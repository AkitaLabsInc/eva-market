"""CLI for ``eva entity status|search|detail|relationships``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    EntityError,
    detail,
    relationships,
    search,
    status,
)

ROOT_HELP = (
    "Usage: eva entity status [--json]\n"
    "       eva entity search <query> [--country CC] [--page N] [--limit N] [--json]\n"
    "       eva entity detail <lei> [--json]\n"
    "       eva entity relationships <lei> [--limit N] [--json]\n"
    "\n"
    "Global Legal Entity Identifier (LEI) lookup via the keyless GLEIF API.\n"
    "An LEI record is an identity record, not a company-registry extract — verify\n"
    "status and registry facts against official sources."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _format_address(address: Mapping[str, Any] | None) -> str:
    if not address:
        return "—"
    parts = list(address.get("lines") or [])
    locality = " ".join(
        part
        for part in (
            address.get("city"),
            address.get("region"),
            address.get("postal_code"),
        )
        if part
    )
    if locality:
        parts.append(locality)
    if address.get("country"):
        parts.append(str(address["country"]))
    return ", ".join(parts) if parts else "—"


def register(plugin) -> None:
    @plugin.cli_command("entity", "GLEIF LEI entity lookup (entity-desk)")
    def entity_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "entity status",
        "Show GLEIF entity desk endpoints, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def entity_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except EntityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Entity desk: GLEIF LEI API (keyless) · timeout "
            f"{result['timeout_seconds']}s · search ≤{result['limits']['search_limit_max']} · "
            f"relationships ≤{result['limits']['relationship_limit_max']} · "
            "LEI is an identity record, not a company-registry extract — verify status "
            "and registry facts"
        )

    @plugin.cli_command(
        "entity search",
        "Search GLEIF LEI records by legal name",
        arguments=(
            CliArgument("query", "Legal entity name to search"),
            CliArgument("--country", "Optional ISO 3166-1 alpha-2 country filter"),
            CliArgument("--page", "Result page (default 1)", kind=int),
            CliArgument("--limit", "Maximum results (1-25, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def entity_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                args.get("query") or "",
                country=args.get("country"),
                page=int(args["page"]) if args.get("page") is not None else 1,
                limit=int(args["limit"]) if args.get("limit") is not None else 10,
            )
        except EntityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        scope = f" · country {result['country']}" if result.get("country") else ""
        total = result.get("total")
        header = (
            f"GLEIF LEI search '{result['query']}'{scope} · page {result['page']} · "
            f"{result['count']} shown"
            + (f" of {total}" if total is not None else "")
        )
        lines = [header]
        for index, item in enumerate(result["results"], 1):
            locality = ", ".join(
                part for part in (item.get("city"), item.get("country")) if part
            )
            status_bits = " ".join(
                part
                for part in (
                    f"entity={item['entity_status']}" if item.get("entity_status") else "",
                    f"registration={item['registration_status']}"
                    if item.get("registration_status")
                    else "",
                )
                if part
            )
            line = f"  {index}. {item.get('name') or '(no name)'} — {item['lei']}"
            if locality:
                line += f" [{locality}]"
            if status_bits:
                line += f" {status_bits}"
            if item.get("jurisdiction"):
                line += f" jurisdiction={item['jurisdiction']}"
            lines.append(line)
            lines.append(f"     {item['url']}")
        if not result["results"]:
            lines.append(str(result.get("note") or "No results."))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "entity detail",
        "Fetch a GLEIF LEI record by LEI",
        arguments=(
            CliArgument("lei", "20-character Legal Entity Identifier"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def entity_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detail(ctx.services, args.get("lei") or "")
        except EntityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']}",
            f"LEI: {result['lei']}",
            f"Legal address: {_format_address(result.get('legal_address'))}",
            f"Headquarters address: {_format_address(result.get('headquarters_address'))}",
            "Jurisdiction: "
            + (result.get("jurisdiction") or "—")
            + " · Legal form: "
            + (
                str((result.get("legal_form") or {}).get("id") or "—")
                if result.get("legal_form")
                else "—"
            ),
            "Entity status: "
            + (result.get("entity_status") or "—")
            + " · Registration status: "
            + (result.get("registration_status") or "—"),
            "Initial registration: "
            + (result.get("initial_registration") or "—")
            + " · Last update: "
            + (result.get("last_update") or "—")
            + " · Next renewal: "
            + (result.get("next_renewal") or "—"),
            "Managing LOU: "
            + (result.get("managing_lou") or "—")
            + " · Conformity: "
            + (result.get("conformity_flag") or "—"),
        ]
        if result.get("registered_as"):
            lines.append(
                "Registered as: "
                + str(result["registered_as"])
                + (" at " + str(result["registered_at"]) if result.get("registered_at") else "")
            )
        if result.get("other_names"):
            lines.append("Other names: " + "; ".join(result["other_names"]))
        lines.append(f"URL: {result['url']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "entity relationships",
        "Fetch GLEIF direct parent and direct children for an LEI",
        arguments=(
            CliArgument("lei", "20-character Legal Entity Identifier"),
            CliArgument("--limit", "Maximum children (1-25, default 25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def entity_relationships_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = relationships(
                ctx.services,
                args.get("lei") or "",
                limit=int(args["limit"]) if args.get("limit") is not None else 25,
            )
        except EntityError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("relationships", exc)
        if args.get("json"):
            return CliResult(_json(result))
        title = result.get("name") or "(no name)"
        lines = [f"{title} ({result['lei']})"]
        parent = result.get("parent")
        if parent:
            lines.append(
                "Parent: "
                + (parent.get("name") or "(no name)")
                + f" ({parent['lei']})"
            )
        else:
            lines.append("Parent: none reported")
        children = result.get("children") or []
        total = result.get("children_total")
        if children:
            suffix = f" of {total}" if total is not None else ""
            lines.append(f"Direct children: {len(children)}{suffix}")
            for child in children:
                lines.append(
                    f"  - {(child.get('name') or '(no name)')} ({child['lei']})"
                )
        else:
            lines.append("Direct children: none reported")
        if result.get("note"):
            lines.append(f"Note: {result['note']}")
        lines.append(f"URL: {result['url']}")
        return CliResult("\n".join(lines))
