"""CLI handlers for ``eva alerts watch|rule|check|history|schedule``.

Thin formatting layer over ``AlertsService``. Exit status is 1 for bad usage, missing
objects and a check where every enabled rule failed because its symbol's data could not
be fetched (so a cron wrapper can notice), 0 otherwise.
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import CliContext, CliResult

from .engine import RULE_TYPES
from .service import AlertsError, AlertsService, RULE_PARAM_FIELDS
from .store import StoreError
from .util import fmt_num


def _fmt_watch(watch: dict[str, Any]) -> str:
    label = f'  label "{watch["label"]}"' if watch.get("label") else ""
    counts = ""
    if "rule_count" in watch:
        counts = f"  rules {watch.get('enabled_rules', 0)}/{watch.get('rule_count', 0)} enabled"
    return (
        f"[{watch['id']}] {watch['symbol']} ({watch['asset_class']}){label}{counts}  "
        f"added {watch.get('created_at', '—')}"
    )


def _fmt_rule(rule: dict[str, Any]) -> str:
    label = f'  label "{rule["label"]}"' if rule.get("label") else ""
    quiet = "respects quiet hours" if rule.get("respect_quiet_hours") else "ignores quiet hours"
    cooldown = rule.get("cooldown_minutes", 0)
    cooldown_text = f"cooldown {cooldown}m" + ("" if rule.get("cooldown_explicit") else " (default)")
    state = rule.get("state", "ok")
    enabled = "enabled" if rule.get("enabled") else "disabled"
    last = (
        f"  last {fmt_num(rule.get('last_value'))}"
        if rule.get("last_value") is not None
        else ""
    )
    alert = (
        f"  last alert {rule['last_alert_type']} at {rule['last_alert_at']}"
        if rule.get("last_alert_type")
        else ""
    )
    return (
        f"[{rule['id']}] {rule.get('symbol', '?')} ({rule.get('asset_class', '?')})  "
        f"{rule.get('type')}  {rule.get('condition')}{label}  {state}{last}  "
        f"{cooldown_text}  {quiet}  {enabled}{alert}"
    )


def _fmt_alert(alert: dict[str, Any]) -> str:
    return f"{alert.get('at', '?')}  [{str(alert.get('type', '?')).upper()}]  {alert.get('message', '')}"


def _error_text(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


# ── root ───────────────────────────────────────────────────────────────────────


def root(ctx: CliContext, args) -> CliResult:
    lines = [
        "Market Alerts — watchlists and a persistent rule engine over quotes and indicators.",
        "",
        "Subcommands:",
        "  eva alerts watch [list|add|remove] ...     manage watch symbols (crypto, FX, equities)",
        "  eva alerts rule  [list|add|update|remove]  manage alert rules (price, % change, RSI, SMA cross,",
        "                                             volume spike, 52-week high/low, spread)",
        "  eva alerts check [--text] [--symbol SYM]   evaluate enabled rules now",
        "  eva alerts history [--limit N] ...         recent alert log (emitted alert text)",
        "  eva alerts schedule [--minutes N]          print the recommended Eva cron job",
        "",
        "Rules live in market-alerts.sqlite3 under the plugin data directory. `alerts_check`",
        "returns ready-to-send text; the plugin itself never pushes notifications.",
        "Not investment advice.",
    ]
    return CliResult("\n".join(lines))


# ── watch ──────────────────────────────────────────────────────────────────────


def watch(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    action = args.get("action") or "list"
    try:
        service = AlertsService(services)
        if action == "list":
            watches = service.list_watches()
            if not watches:
                return CliResult(
                    'No watches yet. Add one: eva alerts watch add BTC-USD --label "Bitcoin"'
                )
            lines = [f"{len(watches)} watch(es):"]
            lines.extend(_fmt_watch(item) for item in watches)
            return CliResult("\n".join(lines))
        if action == "add":
            symbol = args.get("symbol")
            if not symbol or not str(symbol).strip():
                return CliResult(
                    "Usage: eva alerts watch add SYMBOL [--asset-class auto|crypto|fx|equity] [--label TEXT]",
                    1,
                )
            result = service.add_watch(
                symbol, args.get("asset_class") or "auto", args.get("label")
            )
            item = result["watch"]
            verb = "Added" if result["created"] else "Already watching"
            label = f' — {item["label"]}' if item.get("label") else ""
            return CliResult(
                f"{verb} watch #{item['id']} {item['symbol']} ({item['asset_class']}){label}"
            )
        if action == "remove":
            if args.get("id") is None and not (
                args.get("symbol") and str(args.get("symbol")).strip()
            ):
                return CliResult(
                    "Usage: eva alerts watch remove SYMBOL | --id WATCH_ID", 1
                )
            result = service.remove_watch(watch_id=args.get("id"), symbol=args.get("symbol"))
            item = result["removed"]
            return CliResult(
                f"Removed watch #{item['id']} {item['symbol']} "
                f"({result['rules_removed']} rule(s) removed)."
            )
        return CliResult(f"Unknown action {action!r}; use list, add or remove.", 1)
    except (ValueError, AlertsError, StoreError) as exc:
        return CliResult(f"alerts watch: {_error_text(exc)}", 1)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"alerts watch failed ({type(exc).__name__})", 1)


# ── rule ───────────────────────────────────────────────────────────────────────


def rule(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    action = args.get("action") or "list"
    try:
        service = AlertsService(services)
        if action == "list":
            rules = service.list_rules(watch_id=args.get("watch_id"), symbol=args.get("symbol"))
            if not rules:
                return CliResult(
                    "No rules yet. Add one: eva alerts rule add --symbol BTC-USD --type price_above --threshold 50000"
                )
            lines = [f"{len(rules)} rule(s):"]
            lines.extend(_fmt_rule(item) for item in rules)
            return CliResult("\n".join(lines))

        params_raw = {
            key: args.get(key)
            for key in RULE_PARAM_FIELDS
            if args.get(key) is not None
        }
        if action == "add":
            rule_type = args.get("type")
            if not rule_type:
                return CliResult(
                    "Usage: eva alerts rule add --symbol SYM --type TYPE [params]; types: "
                    + ", ".join(RULE_TYPES),
                    1,
                )
            if args.get("watch_id") is None and not (
                args.get("symbol") and str(args.get("symbol")).strip()
            ):
                return CliResult(
                    "alerts rule add needs the watch symbol (--symbol) or --watch-id.", 1
                )
            ignore_quiet = bool(args.get("ignore_quiet_hours"))
            respect_flag = bool(args.get("respect_quiet_hours"))
            if ignore_quiet and respect_flag:
                return CliResult(
                    "Use either --ignore-quiet-hours or --respect-quiet-hours, not both.", 1
                )
            result = service.add_rule(
                rule_type=rule_type,
                params_raw=params_raw,
                symbol=args.get("symbol"),
                watch_id=args.get("watch_id"),
                label=args.get("label"),
                cooldown_minutes=args.get("cooldown_minutes"),
                respect_quiet_hours=False if ignore_quiet else True,
                enabled=not bool(args.get("disable")),
            )
            return CliResult(f"Added rule {_fmt_rule(result['rule'])}")

        if action == "update":
            if args.get("id") is None:
                return CliResult("Usage: eva alerts rule update --id RULE_ID [fields to change]", 1)
            changes: dict[str, Any] = dict(params_raw)
            if args.get("label") is not None:
                changes["label"] = args.get("label")
            if args.get("cooldown_minutes") is not None:
                changes["cooldown_minutes"] = args.get("cooldown_minutes")
            ignore_quiet = bool(args.get("ignore_quiet_hours"))
            respect_flag = bool(args.get("respect_quiet_hours"))
            if ignore_quiet and respect_flag:
                return CliResult(
                    "Use either --ignore-quiet-hours or --respect-quiet-hours, not both.", 1
                )
            if ignore_quiet:
                changes["respect_quiet_hours"] = False
            elif respect_flag:
                changes["respect_quiet_hours"] = True
            if bool(args.get("enable")) and bool(args.get("disable")):
                return CliResult("Use either --enable or --disable, not both.", 1)
            if args.get("enable"):
                changes["enabled"] = True
            elif args.get("disable"):
                changes["enabled"] = False
            if not changes:
                return CliResult(
                    "alerts rule update needs at least one field to change "
                    "(--threshold, --label, --cooldown-minutes, --enable/--disable, ...).",
                    1,
                )
            result = service.update_rule(args.get("id"), changes)
            return CliResult(f"Updated rule {_fmt_rule(result['rule'])}")

        if action == "remove":
            if args.get("id") is None:
                return CliResult("Usage: eva alerts rule remove --id RULE_ID", 1)
            result = service.remove_rule(args.get("id"))
            return CliResult(f"Removed rule {_fmt_rule(result['removed'])}")

        return CliResult(f"Unknown action {action!r}; use list, add, update or remove.", 1)
    except (ValueError, AlertsError, StoreError) as exc:
        return CliResult(f"alerts rule: {_error_text(exc)}", 1)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"alerts rule failed ({type(exc).__name__})", 1)


# ── check ──────────────────────────────────────────────────────────────────────


def check(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    try:
        result = AlertsService(services).check(args.get("symbol"))
    except (ValueError, AlertsError, StoreError) as exc:
        return CliResult(f"alerts check: {_error_text(exc)}", 1)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"alerts check failed ({type(exc).__name__})", 1)
    alert_text = result.get("text") or ""
    error_lines = [
        f"- {error.get('symbol', '?')} ({error.get('source', 'data')}"
        + (f" {error['interval']}" if error.get("interval") else "")
        + f"): {error.get('error', 'failed')}"
        for error in result.get("errors", [])
    ]
    status = (
        1
        if result.get("errors")
        and result.get("rules_evaluated", 0) == 0
        and result.get("rules_checked", 0) > 0
        else 0
    )
    if args.get("text"):
        lines = [alert_text or "Market alerts: no alerts."]
        if error_lines:
            lines.append("Check errors:")
            lines.extend(error_lines)
        return CliResult("\n".join(lines), status)

    lines = [
        f"Market alerts: {result.get('rules_checked', 0)} enabled rule(s) on "
        f"{result.get('watches_checked', 0)} watch(es); "
        f"{result.get('rules_evaluated', 0)} evaluated, {result.get('alerts_count', 0)} alert(s)."
    ]
    quiet = result.get("quiet_hours") or {}
    if quiet.get("active"):
        lines.append(
            f"Quiet hours active ({quiet.get('start')}–{quiet.get('end')} {quiet.get('timezone')})."
        )
    if alert_text:
        lines.append(alert_text)
    if result.get("suppressed"):
        lines.append("Suppressed:")
        for entry in result["suppressed"]:
            detail = f" — {entry['detail']}" if entry.get("detail") else ""
            lines.append(
                f"- rule #{entry.get('rule_id')} {entry.get('symbol')} "
                f"{entry.get('rule_type')}: {entry.get('reason')}{detail}"
            )
    if result.get("skipped"):
        lines.append("Skipped:")
        for entry in result["skipped"]:
            lines.append(
                f"- rule #{entry.get('rule_id')} {entry.get('symbol')} "
                f"{entry.get('rule_type')}: {entry.get('reason')}"
            )
    if error_lines:
        lines.append("Check errors:")
        lines.extend(error_lines)
    return CliResult("\n".join(lines), status)


# ── history ────────────────────────────────────────────────────────────────────


def history(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    try:
        result = AlertsService(services).history(
            limit=args.get("limit") if args.get("limit") is not None else 20,
            symbol=args.get("symbol"),
            alert_type=args.get("type"),
            since_hours=args.get("hours"),
        )
    except (ValueError, AlertsError, StoreError) as exc:
        return CliResult(f"alerts history: {_error_text(exc)}", 1)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"alerts history failed ({type(exc).__name__})", 1)
    alerts = result.get("alerts") or []
    if not alerts:
        return CliResult(
            "No alerts logged yet. Run `eva alerts check` after adding watches and rules."
        )
    lines = [f"{len(alerts)} alert(s) (newest first; emitted alert text, not a delivery receipt):"]
    lines.extend(_fmt_alert(alert) for alert in alerts)
    return CliResult("\n".join(lines))


# ── schedule ───────────────────────────────────────────────────────────────────


def schedule(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    try:
        spec = AlertsService(services).schedule_spec(
            minutes=args.get("minutes") if args.get("minutes") is not None else 15,
            deliver=args.get("deliver"),
        )
    except (ValueError, AlertsError, StoreError) as exc:
        return CliResult(f"alerts schedule: {_error_text(exc)}", 1)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"alerts schedule failed ({type(exc).__name__})", 1)
    lines = [
        "Recommended Eva cron job for market-alerts:",
        "",
        f"  name:     {spec['name']}",
        f"  schedule: {spec['schedule']} (every {spec['minutes']} minute(s))",
        f"  deliver:  {spec['deliver_label']}",
        f"  prompt:   {spec['prompt']}",
        "",
        "Create it with:",
        f"  {spec['command']}",
        "",
        spec["note"],
        "",
        "Nothing is scheduled by printing this. Run the command above to add the job "
        "(adjust --minutes/--deliver as needed); the plugin itself never pushes a notification.",
    ]
    return CliResult("\n".join(lines))
