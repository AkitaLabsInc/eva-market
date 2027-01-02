"""CLI for ``eva mechanic status|vin|recalls|complaints|safety|fuel|diagnose``."""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    EPA_MAX_YEAR,
    EPA_MIN_YEAR,
    EPA_VERIFIED_MAX_YEAR,
    MAX_COMPLAINT_LIMIT,
    MechanicError,
    MechanicStore,
)

ROOT_HELP = (
    "Usage: eva mechanic status [--json]\n"
    "       eva mechanic vin VIN | --vin VIN [--json]\n"
    "       eva mechanic recalls --make MAKE --model MODEL --year YEAR\n"
    "                             [--country us|canada|both] [--json]\n"
    "       eva mechanic complaints --make MAKE --model MODEL --year YEAR\n"
    "                                [--limit N] [--json]\n"
    "       eva mechanic safety --make MAKE --model MODEL --year YEAR [--json]\n"
    "       eva mechanic fuel --year YEAR --make MAKE --model MODEL [--json]\n"
    "       eva mechanic diagnose CODE|SYMPTOM | --code CODE [--symptom TEXT] [--json]\n"
    "\n"
    "  status      Sources, live-verified notes, limits and caveats (no network)\n"
    "  vin         Decode a 17-character VIN via NHTSA vPIC\n"
    "  recalls     US NHTSA recalls by make/model/year; Canada is link-only\n"
    "  complaints  NHTSA complaints, component counts and recent summaries (limit <= 20)\n"
    "  safety      NHTSA 5-star crash/rollover ratings per variant\n"
    "  fuel        EPA fueleconomy.gov options with city/highway/combined MPG\n"
    "  diagnose    OBD-II code lookup and/or symptom triage\n"
    "\n"
    "Keyless public APIs; stdlib urllib only. OBD-II and symptom output is general\n"
    "information, not a substitute for an in-person inspection. Safety first.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _stars(value: Any) -> str:
    return "Not Rated" if value is None else f"{value}★"


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result.get("sources") or {}
    config = result.get("config") or {}
    lines = [
        f"Mechanic Desk {result['version']} · keyless · verified {result['verified_date']} · "
        f"timeout {config.get('request_timeout_seconds', result.get('config', {}).get('request_timeout_seconds', '—'))}s",
        f"  coverage: {result['coverage']}",
        "  sources:",
        f"    vin        {sources.get('vin', {}).get('status')} — {sources.get('vin', {}).get('name')}",
        f"    recalls US {sources.get('recalls', {}).get('us', {}).get('status')} — "
        f"{sources.get('recalls', {}).get('us', {}).get('name')}",
        f"    recalls CA {sources.get('recalls', {}).get('canada', {}).get('status')} — "
        "Transport Canada via open.canada.ca CKAN (link-only)",
        f"    complaints {sources.get('complaints', {}).get('status')} — "
        f"{sources.get('complaints', {}).get('name')}",
        f"    safety     {sources.get('safety', {}).get('status')} — "
        f"{sources.get('safety', {}).get('name')}",
        f"    fuel       {sources.get('fuel', {}).get('status')} — "
        f"{sources.get('fuel', {}).get('name')}",
        f"    OBD        curated {sources.get('obd', {}).get('curated_subset', {}).get('codes')} codes · "
        "anetesa CC BY 4.0 · Wal33D MIT (live fallback)",
        f"    symptoms   {sources.get('symptoms', {}).get('count')} triage rules (embedded)",
        "  caveats:",
    ]
    for caveat in result.get("caveats") or []:
        lines.append(f"    - {caveat}")
    for note in result.get("notes") or []:
        lines.append(f"    · {note}")
    return "\n".join(lines)


def _format_vin(result: Mapping[str, Any]) -> str:
    lines = [
        f"VIN {result['vin']}: {_dash(result.get('model_year'))} {_dash(result.get('make'))} "
        f"{_dash(result.get('model'))} {_dash(result.get('trim'))}".rstrip(),
        f"  body: {_dash(result.get('body_class'))} · type: {_dash(result.get('vehicle_type'))} · "
        f"doors: {_dash(result.get('doors'))}",
        f"  engine: {_dash(result.get('engine_cylinders'))} cyl · "
        f"{_dash(result.get('displacement_l'))} L · {_dash(result.get('engine_hp'))} hp · "
        f"{_dash(result.get('fuel_type_primary'))}",
        f"  transmission: {_dash(result.get('transmission_style'))} · drive: {_dash(result.get('drive_type'))}",
        f"  plant: {_dash(result.get('plant_city'))}, {_dash(result.get('plant_state'))}, "
        f"{_dash(result.get('plant_country'))}",
        f"  manufacturer: {_dash(result.get('manufacturer'))} · GVWR: {_dash(result.get('gvwr'))}",
    ]
    if result.get("missing_fields"):
        lines.append("  missing fields: " + ", ".join(result["missing_fields"]))
    if result.get("warnings"):
        lines.append("  warnings:")
        for warning in result["warnings"]:
            lines.append(f"    - {warning}")
    lines.append(f"  note: {result.get('note', '')}")
    return "\n".join(lines)


def _format_recalls(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    lines = [
        f"Recalls for {query.get('year')} {query.get('make')} {query.get('model')} · "
        f"country={result.get('country')} · status={result.get('status')} · "
        f"{result.get('count', 0)} record(s) retrieved"
    ]
    for recall in result.get("recalls") or []:
        flags = []
        if recall.get("park_it"):
            flags.append("PARK IT")
        if recall.get("park_outside"):
            flags.append("park outside")
        if recall.get("over_the_air_update"):
            flags.append("OTA update")
        flag_text = f" [{' / '.join(flags)}]" if flags else ""
        lines.append(
            f"  {recall.get('campaign_number') or '—'} · {recall.get('report_received_date') or 'date n/a'} · "
            f"{recall.get('component') or 'component n/a'}{flag_text}"
        )
        if recall.get("summary"):
            lines.append(f"    summary: {recall['summary']}")
        if recall.get("remedy"):
            lines.append(f"    remedy: {recall['remedy']}")
    us = result.get("us") or {}
    if us.get("status") == "ok" and not result.get("recalls"):
        lines.append("  No US NHTSA recalls returned for this make/model/year.")
    canada = result.get("canada") or {}
    if canada.get("status") == "link_only":
        lines.append("  Canada: link-only (records not fetched)")
        lines.append(f"    portal: {canada.get('links', [''])[0] if canada.get('links') else '—'}")
        lines.append(f"    note: {canada.get('note')}")
    for warning in result.get("warnings") or []:
        lines.append(f"  warning: {warning}")
    return "\n".join(lines)


def _format_complaints(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    summary = result.get("summary") or {}
    lines = [
        f"Complaints for {query.get('year')} {query.get('make')} {query.get('model')} · "
        f"{result.get('total_reported', result.get('matched', 0))} reported · "
        f"showing {result.get('count', 0)} of {result.get('matched', 0)} retrieved "
        f"(limit {result.get('limit')})",
        f"  summary: crash {summary.get('crash_complaints', 0)} · fire {summary.get('fire_complaints', 0)} · "
        f"injuries {summary.get('injuries', 0)} · deaths {summary.get('deaths', 0)}",
    ]
    counts = result.get("component_counts") or {}
    if counts:
        top = list(counts.items())[:8]
        lines.append("  components: " + " · ".join(f"{name} {count}" for name, count in top))
    for complaint in result.get("complaints") or []:
        flags = []
        if complaint.get("crash"):
            flags.append("CRASH")
        if complaint.get("fire"):
            flags.append("FIRE")
        if complaint.get("injuries"):
            flags.append(f"injuries {complaint['injuries']}")
        if complaint.get("deaths"):
            flags.append(f"deaths {complaint['deaths']}")
        flag_text = f" [{' / '.join(flags)}]" if flags else ""
        comp = ", ".join(complaint.get("components") or []) or "—"
        lines.append(
            f"  ODI {complaint.get('odi_number') or '—'} · filed {complaint.get('date_complaint_filed') or '—'}"
            f"{flag_text} · {comp}"
        )
        if complaint.get("summary_short"):
            lines.append(f"    {complaint['summary_short']}")
    for warning in result.get("warnings") or []:
        lines.append(f"  warning: {warning}")
    if result.get("note"):
        lines.append(f"  note: {result['note']}")
    return "\n".join(lines)


def _format_safety(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    lines = [
        f"Safety ratings for {query.get('year')} {query.get('make')} {query.get('model')} · "
        f"{result.get('count', 0)} variant(s)"
    ]
    for variant in result.get("variants") or []:
        lines.append(f"  {variant.get('description') or variant.get('vehicle_id')} (id {variant.get('vehicle_id')})")
        lines.append(
            f"    overall {_stars(variant.get('overall'))} · front {_stars(variant.get('front_crash_overall'))} · "
            f"side {_stars(variant.get('side_crash_overall'))} · rollover {_stars(variant.get('rollover'))} · "
            f"side pole {_stars(variant.get('side_pole'))}"
        )
        if variant.get("detail_available"):
            lines.append(
                f"    front driver/passenger {_stars(variant.get('front_crash_driver'))}/"
                f"{_stars(variant.get('front_crash_passenger'))} · side driver/passenger "
                f"{_stars(variant.get('side_crash_driver'))}/{_stars(variant.get('side_crash_passenger'))} · "
                f"ESC {_dash(variant.get('esc'))}"
            )
            lines.append(
                f"    complaints {_dash(variant.get('complaints_count'))} · recalls "
                f"{_dash(variant.get('recalls_count'))} · investigations {_dash(variant.get('investigation_count'))}"
            )
        for note in variant.get("notes") or []:
            lines.append(f"    note: {note}")
    if not result.get("variants"):
        lines.append(f"  {result.get('note', '')}")
    else:
        lines.append(f"  note: {result.get('note', '')}")
    for warning in result.get("warnings") or []:
        lines.append(f"  warning: {warning}")
    return "\n".join(lines)


def _format_fuel(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    lines = [
        f"Fuel economy for {query.get('year')} {query.get('make')} {query.get('model')} · "
        f"{result.get('count', 0)} of {result.get('option_count', 0)} option(s) · "
        f"matched models: {', '.join(result.get('matched_models') or [])}"
    ]
    for variant in result.get("variants") or []:
        unit = variant.get("mpg_unit") or "MPG"
        cost = variant.get("annual_fuel_cost_usd")
        cost_text = f" · ${cost}/yr" if cost is not None else " · annual cost n/a"
        lines.append(
            f"  {variant.get('model')} [{variant.get('vehicle_id')}] — {variant.get('option')}"
        )
        lines.append(
            f"    {_dash(variant.get('city_mpg'))}/{_dash(variant.get('highway_mpg'))}/"
            f"{_dash(variant.get('combined_mpg'))} {unit} city/hwy/combined · "
            f"{_dash(variant.get('fuel_type'))}{cost_text}"
        )
        extra = [
            part
            for part in (
                f"{variant.get('cylinders')} cyl" if variant.get("cylinders") else None,
                f"{variant.get('displacement_l')} L" if variant.get("displacement_l") else None,
                variant.get("transmission"),
                variant.get("drive"),
            )
            if part
        ]
        if extra:
            lines.append("    " + " · ".join(str(part) for part in extra))
    if result.get("truncated"):
        lines.append(f"  truncated at {result.get('limit')} variant(s)")
    for warning in result.get("warnings") or []:
        lines.append(f"  warning: {warning}")
    if result.get("note"):
        lines.append(f"  note: {result['note']}")
    return "\n".join(lines)


def _format_diagnose(result: Mapping[str, Any]) -> str:
    mode = result.get("mode")
    lines: list[str] = []
    if mode == "code+symptom":
        lines.append(
            f"Diagnose: code {result.get('code')} + symptom {result.get('symptom')} · "
            f"urgency: {result.get('urgency')}"
        )
        code_result = result.get("code_result") or {}
        symptom_result = result.get("symptom_result") or {}
        lines.extend(_format_code_block(code_result))
        lines.extend(_format_symptom_block(symptom_result))
        lines.append(f"  disclaimer: {result.get('disclaimer', '')}")
        return "\n".join(lines)
    if mode == "code":
        return "\n".join(_format_code_block(result))
    return "\n".join(_format_symptom_block(result))


def _format_code_block(result: Mapping[str, Any]) -> list[str]:
    lines = [f"Code {result.get('code')} · urgency: {result.get('urgency')}"]
    if result.get("found"):
        lines.append(
            f"  meaning: {result.get('meaning')} · system: {_dash(result.get('system'))} · "
            f"severity: {_dash(result.get('severity'))}"
        )
    else:
        lines.append("  meaning: not found in the available generic datasets (coverage limited)")
        coverage = result.get("coverage") or {}
        if coverage.get("note"):
            lines.append(f"  note: {coverage['note']}")
    if result.get("likely_causes"):
        lines.append("  likely causes:")
        for cause in result["likely_causes"]:
            lines.append(f"    - {cause}")
    if result.get("checks"):
        lines.append("  quick checks:")
        for check in result["checks"]:
            lines.append(f"    - {check}")
    for warning in result.get("warnings") or []:
        lines.append(f"  warning: {warning}")
    if result.get("links"):
        lines.append("  links: " + " · ".join(result["links"]))
    lines.append(f"  disclaimer: {result.get('disclaimer', '')}")
    return lines


def _format_symptom_block(result: Mapping[str, Any]) -> list[str]:
    lines = [
        f"Symptom: {result.get('title') or result.get('symptom')} · urgency: {result.get('urgency')}"
    ]
    if result.get("likely_causes"):
        lines.append("  likely causes:")
        for cause in result["likely_causes"]:
            lines.append(f"    - {cause}")
    if result.get("checks"):
        lines.append("  quick checks:")
        for check in result["checks"]:
            lines.append(f"    - {check}")
    if result.get("see_a_professional"):
        lines.append("  see a professional:")
        for item in result["see_a_professional"]:
            lines.append(f"    - {item}")
    if result.get("stop_driving_now_if"):
        lines.append("  stop driving now if:")
        for item in result["stop_driving_now_if"]:
            lines.append(f"    - {item}")
    lines.append(f"  disclaimer: {result.get('disclaimer', '')}")
    return lines


def _diagnose_args(args: Mapping[str, Any]) -> tuple[Any, Any]:
    code = args.get("code")
    symptom = args.get("symptom")
    value = args.get("value")
    if value and not code and not symptom:
        text = str(value).strip()
        if re.match(r"^[PpBbCcUu][0-3][0-9A-Za-z]{3}$", text):
            code = text
        else:
            symptom = text
    return code, symptom


def register(plugin) -> None:
    @plugin.cli_command("mechanic", "Mechanic Desk — VIN, recalls, complaints, safety, fuel and OBD triage")
    def mechanic_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "mechanic status",
        "Mechanic Desk sources, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def mechanic_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MechanicStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "mechanic vin",
        "Decode a 17-character VIN via NHTSA vPIC",
        arguments=(
            CliArgument("value", "17-character VIN (alternative to --vin)", optional=True),
            CliArgument("--vin", "17-character VIN"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mechanic_vin_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MechanicStore(ctx.services).vin(args.get("vin") or args.get("value"))
        except MechanicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_vin(result))

    @plugin.cli_command(
        "mechanic recalls",
        "Recalls by make, model and year (US NHTSA; Canada link-only)",
        arguments=(
            CliArgument("--make", "Vehicle make (e.g. honda)"),
            CliArgument("--model", "Vehicle model (e.g. civic)"),
            CliArgument("--year", "Model year (e.g. 2020)", kind=int),
            CliArgument("--country", "us, canada or both (default both)", choices=("us", "canada", "both")),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mechanic_recalls_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MechanicStore(ctx.services).recalls(
                args.get("make"),
                args.get("model"),
                args.get("year"),
                args.get("country") or "both",
            )
        except MechanicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_recalls(result))

    @plugin.cli_command(
        "mechanic complaints",
        "NHTSA complaints, component counts and recent summaries",
        arguments=(
            CliArgument("--make", "Vehicle make (e.g. honda)"),
            CliArgument("--model", "Vehicle model (e.g. civic)"),
            CliArgument("--year", "Model year (e.g. 2020)", kind=int),
            CliArgument("--limit", f"Recent complaints to show (1-{MAX_COMPLAINT_LIMIT}, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mechanic_complaints_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MechanicStore(ctx.services).complaints(
                args.get("make"),
                args.get("model"),
                args.get("year"),
                limit=args.get("limit"),
            )
        except MechanicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_complaints(result))

    @plugin.cli_command(
        "mechanic safety",
        "NHTSA 5-star safety ratings per variant",
        arguments=(
            CliArgument("--make", "Vehicle make (e.g. honda)"),
            CliArgument("--model", "Vehicle model (e.g. civic)"),
            CliArgument("--year", "Model year (e.g. 2020)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mechanic_safety_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MechanicStore(ctx.services).safety(
                args.get("make"), args.get("model"), args.get("year")
            )
        except MechanicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_safety(result))

    @plugin.cli_command(
        "mechanic fuel",
        "EPA fueleconomy.gov options with city/highway/combined MPG",
        arguments=(
            CliArgument("--year", f"Model year ({EPA_MIN_YEAR}-{EPA_MAX_YEAR})", kind=int),
            CliArgument("--make", "Vehicle make (e.g. Honda)"),
            CliArgument("--model", "Vehicle model (e.g. civic)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mechanic_fuel_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MechanicStore(ctx.services).fuel(
                args.get("year"), args.get("make"), args.get("model")
            )
        except MechanicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_fuel(result))

    @plugin.cli_command(
        "mechanic diagnose",
        "OBD-II code lookup and/or symptom triage",
        arguments=(
            CliArgument("value", "OBD-II code or symptom text (alternative to --code/--symptom)", optional=True),
            CliArgument("--code", "OBD-II code (e.g. P0301, B1234, C0035)"),
            CliArgument("--symptom", "Symptom text (e.g. 'overheating', 'brake squeal/grinding')"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def mechanic_diagnose_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        code, symptom = _diagnose_args(args)
        try:
            result = MechanicStore(ctx.services).diagnose(code=code, symptom=symptom)
        except MechanicError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_diagnose(result))
