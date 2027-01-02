"""CLI for ``eva uscg status|alerts|recalls|notices``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import UscgError, UscgStore

ROOT_HELP = (
    "Usage: eva uscg status [--json]\n"
    "       eva uscg alerts [--area XX] [--zone ZONE] [--event TEXT] [--limit N] [--json]\n"
    "       eva uscg recalls [--query TEXT] [--limit N] [--json]\n"
    "       eva uscg notices [--kind all|discrepancy|temporary] [--district N]\n"
    "                        [--query TEXT] [--limit N] [--json]\n"
    "\n"
    "  status     Sources, limits, link-only items and caveats (no network)\n"
    "  alerts     Active NOAA/NWS marine alerts (area, zone or event filters)\n"
    "  recalls    Recent USCG Boating Safety recalls (latest 25 on recalls.php)\n"
    "  notices    USCG NAVCEN daily LNM open discrepancies and temporary changes\n"
    "\n"
    "NOT a live distress or navigation service. For emergencies call VHF Channel 16\n"
    "(Mayday), 911 or the nearest Coast Guard unit. Official USCG broadcasts\n"
    "(VHF 16/22, NAVTEX), Local Notices to Mariners and NWS marine warnings prevail.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result["sources"]
    lines = [
        f"USCG Notice {result['version']} · keyless · timeout {result['timeout_seconds']}s",
        "  sources:",
        f"    nws alerts       {sources['nws_marine_alerts']['endpoint']} (region_type=marine etc.)",
        f"    nws zones        {sources['nws_marine_zones']['endpoint']}",
        f"    uscg recalls     {sources['uscg_boating_recalls']['endpoint']} (HTML)",
        f"    navcen lnm xml   {sources['navcen_lnm_xml']['endpoint']}",
        f"  attribution: {result['attribution']}",
        "  link-only:",
    ]
    for item in result.get("link_only") or []:
        lines.append(f"    - {item['name']}: {item['url']}")
    if result.get("caveats"):
        lines.append("  caveats:")
        for caveat in result["caveats"]:
            lines.append(f"    - {caveat}")
    lines.append(f"  safety: {result['safety']}")
    return "\n".join(lines)


def _format_alerts(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result['count']} of {result['matched']} NWS marine alert(s) · "
        f"updated {_dash(result.get('updated'))}"
    ]
    for alert in result.get("alerts") or []:
        bits = [str(alert.get("event") or "(alert)")]
        if alert.get("severity"):
            bits.append(str(alert["severity"]))
        if alert.get("expires"):
            bits.append(f"expires {alert['expires']}")
        lines.append("  " + " · ".join(bits))
        if alert.get("headline"):
            lines.append(f"    {alert['headline']}")
        if alert.get("area_desc"):
            lines.append(f"    areas: {alert['area_desc']}")
        if alert.get("url"):
            lines.append(f"    {alert['url']}")
    lines.append(f"  note: {result.get('note', '')}")
    lines.append(
        "  NOT a distress service — official NWS warnings/forecasts and USCG broadcasts prevail."
    )
    return "\n".join(lines)


def _format_recalls(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result['count']} of {result['matched']} matching recall(s) · "
        f"page {result.get('page_size')} of {_dash(result.get('total_records'))} total"
    ]
    for recall in result.get("recalls") or []:
        bits = [str(recall.get("title") or recall.get("id") or "(recall)")]
        if recall.get("date"):
            bits.append(str(recall["date"]))
        lines.append("  " + " · ".join(bits))
        if recall.get("summary"):
            lines.append(f"    {recall['summary']}")
        if recall.get("url"):
            lines.append(f"    {recall['url']}")
    lines.append(f"  note: {result.get('note', '')}")
    return "\n".join(lines)


def _format_notices(result: Mapping[str, Any]) -> str:
    totals = result.get("totals") or {}
    lines = [
        f"{result['count']} of {result['matched']} notice(s) ({result['kind']}) · "
        f"LNM week {_dash(result.get('lnm_week'))} · totals discrepancies="
        f"{totals.get('discrepancies', 0)} temporary={totals.get('temporary_changes', 0)}"
    ]
    for notice in result.get("notices") or []:
        bits = [
            str(notice.get("kind") or "notice"),
            str(notice.get("aid_name") or "(unnamed aid)"),
        ]
        if notice.get("district") is not None:
            bits.append(f"D{notice['district']}")
        if notice.get("status"):
            bits.append(str(notice["status"]))
        lines.append("  " + " · ".join(bits))
        where = notice.get("waterway")
        if where:
            lines.append(f"    waterway: {where}")
        if notice.get("latitude") is not None and notice.get("longitude") is not None:
            lines.append(f"    position: {notice['latitude']}, {notice['longitude']}")
        if notice.get("url"):
            lines.append(f"    {notice['url']}")
    lines.append(f"  note: {result.get('note', '')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("uscg", "USCG Notice — marine alerts, boating recalls and NAVCEN notices")
    def uscg_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "uscg status",
        "USCG Notice sources, limits, link-only items and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def uscg_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UscgStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "uscg alerts",
        "Active NOAA/NWS marine alerts",
        arguments=(
            CliArgument("--area", "NWS marine area code (e.g. LM, PZ, AN)"),
            CliArgument("--zone", "NWS marine zone id (e.g. ANZ335, LMZ740)"),
            CliArgument("--event", "Event-name filter (case-insensitive substring)"),
            CliArgument("--limit", "Max alerts (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def uscg_alerts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UscgStore(ctx.services).alerts(
                args.get("area"), args.get("zone"), args.get("event"), args.get("limit")
            )
        except UscgError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_alerts(result))

    @plugin.cli_command(
        "uscg recalls",
        "Recent USCG Boating Safety recalls",
        arguments=(
            CliArgument("--query", "Filter the latest recalls page"),
            CliArgument("--limit", "Max recalls (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def uscg_recalls_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UscgStore(ctx.services).recalls(args.get("limit"), args.get("query"))
        except UscgError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_recalls(result))

    @plugin.cli_command(
        "uscg notices",
        "USCG NAVCEN daily LNM discrepancies and temporary changes",
        arguments=(
            CliArgument(
                "--kind",
                "Notice kind",
                choices=("all", "discrepancy", "temporary"),
            ),
            CliArgument("--district", "USCG district 1-20", kind=int),
            CliArgument("--query", "Filter aid name, waterway, status, chart, id, BNM"),
            CliArgument("--limit", "Max notices (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def uscg_notices_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = UscgStore(ctx.services).notices(
                args.get("kind"),
                args.get("district"),
                args.get("query"),
                args.get("limit"),
            )
        except UscgError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_notices(result))
