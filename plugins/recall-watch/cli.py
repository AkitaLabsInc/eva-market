"""CLI for ``eva recall status|fda|vin|vehicle|watchlist``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import RecallError, RecallStore

ROOT_HELP = (
    "Usage: eva recall status [--json]\n"
    "       eva recall fda [SEARCH] [--category food|drug] [--limit N] [--json]\n"
    "       eva recall vin VIN [--json]\n"
    "       eva recall vehicle MAKE MODEL YEAR [--limit N] [--json]\n"
    "       eva recall watchlist [--action list|add|remove|check] [--kind fda|vehicle]\n"
    "                           [--category food|drug] [--search EXPR] [--make MAKE]\n"
    "                           [--model MODEL] [--year YEAR] [--label TEXT] [--id N]\n"
    "                           [--limit N] [--json]\n"
    "\n"
    "  status     Sources, limits, settings and watchlist size (no network)\n"
    "  fda        openFDA food/drug enforcement search (search is an openFDA expression)\n"
    "  vin        NHTSA vPIC VIN decode (17 characters)\n"
    "  vehicle    NHTSA recall campaigns by make, model and model year\n"
    "  watchlist  Local watchlist: list, add, remove or check saved searches/vehicles\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _clip(text: Any, limit: int = 120) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _int_arg(args: Mapping[str, Any], key: str, default: int | None = None) -> int | None:
    value = args.get(key)
    if value is None:
        return default
    return int(value)


def register(plugin) -> None:
    @plugin.cli_command("recall", "Recall Watch — openFDA recalls, NHTSA VIN decode and vehicle recalls")
    def recall_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "recall status", "Recall Watch sources, limits and watchlist size",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def recall_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RecallStore(ctx.services).status()
        except RecallError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        key = "configured" if result["settings"]["fda_api_key_configured"] else "not set"
        return CliResult(
            f"Recall Watch: openFDA food/drug · NHTSA vPIC decode · NHTSA recalls · "
            f"watchlist {result['watchlist']['items']}/{result['watchlist']['max_items']} item(s) · "
            f"timeout {result['limits']['request_timeout_seconds']}s · openFDA key {key}"
        )

    @plugin.cli_command(
        "recall fda", "Search openFDA food or drug enforcement recalls",
        arguments=(
            CliArgument("search", "openFDA search expression (optional)", optional=True, default=""),
            CliArgument("--category", "food or drug", choices=("food", "drug"), default="food"),
            CliArgument("--limit", "Max recalls (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def recall_fda_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RecallStore(ctx.services).fda(
                category=str(args.get("category") or "food"),
                search=str(args.get("search") or ""),
                limit=_int_arg(args, "limit", 10) or 10,
            )
        except RecallError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"openFDA {result['category']} enforcement — {result['count']} of {result['total']} recall(s)"
            + (f" for {result['search']!r}" if result["search"] else "")
        )
        if not result["recalls"]:
            return CliResult(header + "\n  No recalls matched.")
        lines = [header]
        for recall in result["recalls"]:
            lines.append(
                f"  {recall['recall_number'] or '—'} · {recall['status'] or '—'} · "
                f"{recall['classification'] or '—'} · {recall['report_date'] or '—'} — "
                f"{recall['recalling_firm'] or '—'}"
            )
            lines.append(f"    {_clip(recall['product_description'])}")
            if recall["reason_for_recall"]:
                lines.append(f"    reason: {_clip(recall['reason_for_recall'])}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "recall vin", "Decode a 17-character VIN with NHTSA vPIC",
        arguments=(
            CliArgument("vin", "17-character VIN"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def recall_vin_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RecallStore(ctx.services).vin(str(args.get("vin") or ""))
        except RecallError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        vehicle = result["vehicle"]
        title = " ".join(
            str(part)
            for part in (vehicle.get("make"), vehicle.get("model"), vehicle.get("model_year"))
            if part
        ) or "unknown vehicle"
        lines = [
            f"VIN {result['vin']} — {title}",
            f"  body: {vehicle.get('body_class') or '—'} · type: {vehicle.get('vehicle_type') or '—'} · "
            f"fuel: {vehicle.get('fuel_type_primary') or '—'} · engine: "
            f"{vehicle.get('engine_hp') if vehicle.get('engine_hp') is not None else '—'} hp / "
            f"{vehicle.get('displacement_l') if vehicle.get('displacement_l') is not None else '—'} L",
            f"  plant: {vehicle.get('plant_country') or '—'} · decode: "
            f"{'clean' if result['clean_decode'] else (result.get('error_text') or 'check error_code')}",
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "recall vehicle", "List NHTSA recall campaigns for a make, model and year",
        arguments=(
            CliArgument("make", "Vehicle make"),
            CliArgument("model", "Vehicle model"),
            CliArgument("year", "Model year", kind=int),
            CliArgument("--limit", "Max recalls (1-100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def recall_vehicle_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RecallStore(ctx.services).vehicle(
                make=str(args.get("make") or ""),
                model=str(args.get("model") or ""),
                year=_int_arg(args, "year", 0) or 0,
                limit=_int_arg(args, "limit", 20) or 20,
            )
        except RecallError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        query = result["query"]
        header = (
            f"NHTSA recalls — {query['make']} {query['model']} {query['year']} — "
            f"{result['count']} of {result['total']} campaign(s)"
        )
        if not result["recalls"]:
            return CliResult(header + "\n  No recall campaigns matched.")
        lines = [header]
        for recall in result["recalls"]:
            lines.append(
                f"  {recall['campaign_number'] or '—'} · {recall['report_received_date'] or '—'} · "
                f"{_clip(recall['component'], 90)}"
            )
            lines.append(f"    {_clip(recall['summary'])}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "recall watchlist", "Manage and check the local recall watchlist",
        arguments=(
            CliArgument("--action", "list, add, remove or check", choices=("list", "add", "remove", "check"), default="list"),
            CliArgument("--kind", "fda or vehicle (for add)", choices=("fda", "vehicle")),
            CliArgument("--category", "food or drug (for fda items)", choices=("food", "drug"), default="food"),
            CliArgument("--search", "openFDA search expression (for fda add)"),
            CliArgument("--make", "Vehicle make (for vehicle add)"),
            CliArgument("--model", "Vehicle model (for vehicle add)"),
            CliArgument("--year", "Model year (for vehicle add)", kind=int),
            CliArgument("--label", "Short label for the watch item"),
            CliArgument("--id", "Watch item id (for remove)", kind=int),
            CliArgument("--limit", "Max matches per item when checking (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def recall_watchlist_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RecallStore(ctx.services).watchlist(
                action=str(args.get("action") or "list"),
                kind=args.get("kind"),
                category=str(args.get("category") or "food"),
                search=str(args.get("search") or ""),
                make=str(args.get("make") or ""),
                model=str(args.get("model") or ""),
                year=_int_arg(args, "year"),
                label=str(args.get("label") or ""),
                item_id=_int_arg(args, "id"),
                limit=_int_arg(args, "limit", 5) or 5,
            )
        except RecallError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        action = result["action"]
        if action == "list":
            if not result["items"]:
                return CliResult("Watchlist is empty.")
            lines = [f"Watchlist — {result['count']} item(s)"]
            for item in result["items"]:
                lines.append(f"  #{item['id']} [{item['kind']}] {item['label']}")
            return CliResult("\n".join(lines))
        if action == "add":
            item = result["item"]
            prefix = "✓ saved" if result["created"] else "• already saved"
            return CliResult(f"{prefix} watch item #{item['id']} [{item['kind']}] {item['label']}")
        if action == "remove":
            return CliResult(f"✓ removed watch item #{result['removed']} ({result['count']} left)")
        lines = [f"Checked {result['checked']} watch item(s) — {result['matches']} match(es)"]
        for report in result["items"]:
            item = report["item"]
            if report.get("error"):
                lines.append(f"  #{item['id']} [{item['kind']}] {item['label']} — ERROR: {report['error']}")
                continue
            lines.append(
                f"  #{item['id']} [{item['kind']}] {item['label']} — "
                f"{report['count']} of {report.get('total', report['count'])} match(es)"
            )
            for recall in report.get("matches", [])[:3]:
                if item["kind"] == "fda":
                    lines.append(f"    {recall.get('recall_number') or '—'} · {_clip(recall.get('product_description'), 90)}")
                else:
                    lines.append(f"    {recall.get('campaign_number') or '—'} · {_clip(recall.get('component'), 90)}")
        return CliResult("\n".join(lines))
