"""CLI for ``eva owner status|history-links|insurance|rentals|roadside|forums``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import CarOwnerDesk, CarOwnerError

ROOT_HELP = (
    "Usage: eva owner status [--json]\n"
    "       eva owner history-links [--vin VIN] [--json]\n"
    "       eva owner insurance [REGION] [--region REGION] [--make M] [--model M]\n"
    "                            [--year YYYY] [--json]\n"
    "       eva owner rentals [--pickup-location LOC] [--pickup-date YYYY-MM-DD]\n"
    "                         [--dropoff-date YYYY-MM-DD] [--json]\n"
    "       eva owner roadside [REGION] [--region REGION] [--json]\n"
    "       eva owner forums [--make MAKE] [--model MODEL] [--json]\n"
    "\n"
    "  status         Verified sources, coverage, free-API gaps and disclaimers\n"
    "  history-links  CARFAX, NMVTIS, UVIP, ICBC, NICB and VIN decoder links\n"
    "  insurance      Regulator/industry links and rate factors for a region\n"
    "  rentals        Rental search links and booking checklist (optional KAYAK pre-fill)\n"
    "  roadside       Verified CAA and AAA links and phone numbers\n"
    "  forums         Owner forum directory and make/model Reddit search links\n"
    "\n"
    "Static links and checklists only: no network requests, no quotes or prices.\n"
    "Not legal, insurance, financial or safety advice. In an emergency call 911.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(name: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Car Owner Desk {name} failed ({type(exc).__name__})", 1)


def register(plugin) -> None:
    @plugin.cli_command("owner", "Car Owner Desk — history, insurance, rentals and roadside links")
    def owner_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "owner status",
        "Car ownership sources, gaps and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def owner_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CarOwnerDesk(ctx.services).status()
        except CarOwnerError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Car Owner Desk {result['version']} — {len(result['tools'])} tools · "
            f"network: {result['network']} · verified {result['verified_on']}",
            "No free APIs: " + "; ".join(result["free_apis"]["not_available"]),
            "Free but limited: " + "; ".join(result["free_apis"]["verified_available"]),
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "owner history-links",
        "Vehicle history report links and optional VIN check",
        arguments=(
            CliArgument("--vin", "Optional 17-character VIN to validate and carry"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def owner_history_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CarOwnerDesk(ctx.services).history_links(vin=args.get("vin"))
        except CarOwnerError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("history-links", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Vehicle history links ({result['count']})"
            + (f" — VIN {result['vin']}" if result.get("vin") else " — no VIN supplied")
        ]
        for item in result["links"]:
            lines.append(f"  {item['service']} — {item['url']}")
            lines.append(f"    {item['note']}")
        lines.append(result["no_free_history_api"])
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "owner insurance",
        "Auto insurance regulator links and rate factors for a region",
        arguments=(
            CliArgument("value", "Province/territory or US state (code or name)", optional=True),
            CliArgument("--region", "Province/territory/state, 'canada' or 'us'"),
            CliArgument("--make", "Vehicle make"),
            CliArgument("--model", "Vehicle model"),
            CliArgument("--year", "Vehicle model year (1900-2100)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def owner_insurance_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        region = args.get("region") if args.get("region") is not None else args.get("value")
        if region is None or not str(region).strip():
            return CliResult("✗ region is required (e.g. ON, Ontario, CA, California, canada, us)", 1)
        try:
            result = CarOwnerDesk(ctx.services).insurance(
                region=region,
                make=args.get("make"),
                model=args.get("model"),
                year=args.get("year"),
            )
        except CarOwnerError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("insurance", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Auto insurance links for {result['region']['name']} ({result['region']['country']})"
        ]
        for item in result["links"]:
            lines.append(f"  {item['name']} — {item['url']}")
        lines.append(f"Rate factors ({len(result['factors'])}):")
        for factor in result["factors"]:
            lines.append(f"  • {factor}")
        lines.append("Not insurance advice and no quotes — premiums come from licensed insurers or brokers.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "owner rentals",
        "Rental car search links and booking checklist",
        arguments=(
            CliArgument("--pickup-location", "Pickup city or airport (e.g. 'Toronto, ON')"),
            CliArgument("--pickup-date", "Pickup date (YYYY-MM-DD)"),
            CliArgument("--dropoff-date", "Dropoff date (YYYY-MM-DD)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def owner_rentals_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CarOwnerDesk(ctx.services).rentals(
                pickup_location=args.get("pickup_location"),
                pickup_date=args.get("pickup_date"),
                dropoff_date=args.get("dropoff_date"),
            )
        except CarOwnerError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("rentals", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Rental search links ({result['count']})"]
        trip = result["trip"]
        if trip.get("pickup_location") or trip.get("pickup_date") or trip.get("dropoff_date"):
            lines.append(
                f"Trip: {trip.get('pickup_location') or '—'} · "
                f"{trip.get('pickup_date') or '—'} → {trip.get('dropoff_date') or '—'}"
                + (f" ({result['rental_days']} day(s))" if result.get("rental_days") is not None else "")
            )
        for item in result["links"]:
            lines.append(f"  {item['name']} — {item['url']}")
        lines.append(f"Booking checklist ({len(result['checklist'])}):")
        for item in result["checklist"]:
            lines.append(f"  • {item}")
        lines.append("No live prices or availability are fetched.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "owner roadside",
        "CAA and AAA roadside assistance links and numbers",
        arguments=(
            CliArgument("value", "Province/territory/state or 'canada'/'us'", optional=True),
            CliArgument("--region", "Province/territory/state or 'canada'/'us'"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def owner_roadside_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        region = args.get("region") if args.get("region") is not None else args.get("value")
        try:
            result = CarOwnerDesk(ctx.services).roadside(region=region)
        except CarOwnerError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("roadside", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Roadside providers ({result['count']})"
            + (f" for {result['region']['name']}" if result.get("region") else "")
        ]
        for item in result["providers"]:
            phone = f" · {item['phone']}" if item.get("phone") else ""
            lines.append(f"  {item['name']} — {item['url']}{phone}")
        lines.append("No dispatch API — call the provider yourself. In an emergency call 911 first.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "owner forums",
        "Owner forum directory and make/model search links",
        arguments=(
            CliArgument("--make", "Vehicle make"),
            CliArgument("--model", "Vehicle model"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def owner_forums_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CarOwnerDesk(ctx.services).forums(
                make=args.get("make"), model=args.get("model")
            )
        except CarOwnerError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("forums", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Forums and communities ({result['count']})"]
        for item in result["forums"]:
            lines.append(f"  {item['name']} — {item['url']}")
        lines.append("Links only — no forums are scraped; community posts are not professional advice.")
        return CliResult("\n".join(lines))
