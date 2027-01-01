"""Market Alerts for Eva — watchlists plus a persistent rule engine over quotes and
indicators, with dedupe/cooldown, optional quiet hours and cron-ready alert text.

Tools (toolset ``alerts``):
- ``alerts_watch``    add / list / remove watched symbols or FX pairs (optional label)
- ``alerts_rule``     add / list / update / remove rules bound to a watch symbol
- ``alerts_check``    evaluate enabled rules now; returns alerts, dedupe state and text
- ``alerts_history``  recent alert log from SQLite

CLI: ``eva alerts watch | rule | check | history | schedule``.

Rules: price_above, price_below, pct_change_above/below (day change), rsi_above/below
(Wilder RSI, period + interval), sma_cross (fast/slow golden or death cross),
volume_spike (multiplier vs average daily volume), high_52w / low_52w and spread_above
(crypto bid/ask). Each rule has its own cooldown and quiet-hours flag.

Data: keyless crypto (Coinbase Exchange, Kraken fallback), keyless FX (Frankfurter, ECB
fallback) and US equities with the user's optional EVA_FINANCE_* keys (Finnhub, Twelve
Data, FMP, Alpha Vantage). All network access is ``services.http.request``; one SQLite
file, ``market-alerts.sqlite3``, under ``services.data_dir`` holds the cache, watches,
rules and alert log. The plugin never pushes a notification: ``alerts_check`` returns
ready-to-send text and logs it, and delivery happens only where the caller routes it
(e.g. the Eva cron job ``eva alerts schedule`` prints). Not investment advice.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .engine import RULE_TYPES
from .tools import CheckArgs, HistoryArgs, RuleArgs, WatchArgs

plugin = Plugin()

TOOLSET = "alerts"


# ── tools ──────────────────────────────────────────────────────────────────────


@plugin.tool(
    toolset=TOOLSET,
    emoji="👁️",
    summary="Manage market-alert watch symbols (crypto, FX, equities)",
)
def alerts_watch(ctx: ToolCall, args: WatchArgs) -> object:
    """Add, list or remove the symbols the alert engine watches.

    `action='list'` (default) returns `{watches: [{id, symbol, asset_class, label,
    created_at, rule_count, enabled_rules}], count}`.
    `action='add'` takes `symbol` — an equity/ETF ticker ('AAPL'), a crypto pair
    ('BTC-USD'; a bare 'BTC' becomes BTC-USD) or an FX pair ('EUR/USD'; 'EURUSD' and
    'EURUSD=X' are accepted) — and an optional `label`. Use `asset_class` ('auto'
    default, or crypto/fx/equity) only when auto-detection would guess wrong. Adding an
    existing symbol returns `{created: false, watch}` and updates its label when one is
    given; otherwise `{created: true, watch}`.
    `action='remove'` takes `watch_id` or `symbol` and returns `{removed, rules_removed}`
    — every rule bound to that watch is removed with it.

    Watches do not fetch anything; `alerts_check` fetches quotes and history when it
    runs. Crypto and FX need no API key; equity quotes need at least one configured
    EVA_FINANCE_* key (Finnhub, Twelve Data, FMP or Alpha Vantage). Errors return a
    ToolError with `reason` (`invalid_arguments`, `not_found`, `policy`, `storage`)."""
    return _tools.handle_watch(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚙️",
    summary="Manage price, indicator and FX alert rules",
)
def alerts_rule(ctx: ToolCall, args: RuleArgs) -> object:
    """Add, list, update or remove an alert rule bound to one watch symbol.

    `action='list'` (optional `symbol` or `watch_id` filter) returns `{rules: [...],
    count}`. Each rule has id, watch_id, symbol, asset_class, type, label, params,
    condition (human text), cooldown_minutes (effective; cooldown_explicit false when the
    plugin default applies), respect_quiet_hours, enabled, state ('ok', 'triggered' or
    'pending' while a quiet-hours-held trigger waits), last_value, last_alert_type,
    last_alert_at, last_triggered_at, last_checked_at, last_note.

    `action='add'` needs `symbol` (or `watch_id`) and `type`:
    - price_above / price_below — `threshold` (price)
    - pct_change_above / pct_change_below — `threshold` in percent points of the day's
      change (e.g. 5 for +5%, -5 for -5%). FX quotes have no day change, so these are
      rejected for FX watches.
    - rsi_above / rsi_below — `threshold` 0-100, optional `period` (default 14, 2-100)
      and `interval` (default 1d). Wilder's RSI over closes.
    - sma_cross — optional `fast` (default 50), `slow` (default 200, must exceed fast),
      `direction` 'golden' (fast crosses above slow) or 'death', and `interval`. Alerts
      once on the bar where the cross occurs (event dedupe by bar time).
    - volume_spike — optional `multiplier` (default 2.0) and `avg_period` (default 20)
      comparing the latest daily bar's volume with the mean of the prior avg_period daily
      bars.
    - high_52w / low_52w — optional `lookback_days` (default 365, 180-400); compares the
      current price with the 52-week high/low from the provider's quote range when it
      publishes one, otherwise from daily bars covering the window.
    - spread_above — `threshold` percent of mid price; uses bid/ask, available on crypto
      quotes only.
    Every rule accepts optional `label`, `cooldown_minutes` (0-10080; 0 = never repeat
    while still triggered; omit to use the plugin's default_cooldown_minutes),
    `respect_quiet_hours` (default true) and `enabled` (default true).

    `action='update'` takes `rule_id` plus any fields to change (threshold, period,
    interval, fast, slow, direction, multiplier, avg_period, lookback_days, label,
    cooldown_minutes, respect_quiet_hours, enabled). The rule type cannot be changed;
    remove and add a new rule instead. Changing a rule's params or re-enabling it clears
    its dedupe state so the next check starts fresh.
    `action='remove'` takes `rule_id` and returns `{removed}`.

    Rules are validated when added: bad thresholds, fast >= slow, fields that do not
    apply to the type, FX rules beyond price_above/price_below, spread_above on equities
    and intervals unsupported by the asset class return a ToolError with
    `reason='invalid_arguments'`."""
    return _tools.handle_rule(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📡",
    summary="Evaluate enabled alert rules and return ready-to-send alert text",
)
def alerts_check(ctx: ToolCall, args: CheckArgs) -> object:
    """Evaluate every enabled rule now against fresh or freshly cached data.

    Quotes: keyless crypto Coinbase Exchange (Kraken fallback), keyless FX Frankfurter
    (ECB fallback), equities only with the configured EVA_FINANCE_* keys (Finnhub ->
    Twelve Data -> FMP -> Alpha Vantage). History for indicator rules: keyless crypto
    Coinbase/Kraken candles, equity Twelve Data -> FMP -> Alpha Vantage bars. Optional
    `symbol` restricts the run to one watch's rules; every rule for other symbols is left
    untouched.

    Returns a JSON object:
    - checked_at, quiet_hours {active, configured, start, end, timezone, local_time, note},
      settings {default_cooldown_minutes, timezone}
    - watches_checked, rules_checked, rules_evaluated, alerts_count
    - alerts: alerts emitted by this run, each {id, type: 'triggered' | 'still_triggered'
      | 'resolved', rule_id, watch_id, symbol, label, rule_type, condition, value, note,
      message, at, deferred}
    - triggered: every rule whose condition is true after this run, with value,
      alert_emitted and suppressed reason
    - dedupe: one row per enabled rule {rule_id, symbol, rule_type, state: 'ok' |
      'triggered' | 'pending' | 'unknown', last_value, last_checked_at,
      last_alert_type, last_alert_at, next_repeat_at, cooldown_minutes, pending_since,
      last_note, suppressed}
    - suppressed: rules that were true/triggered but not alerted this run, with reason
      'cooldown', 'quiet_hours', 'dedupe_event' or 'pending_resolved'
    - skipped: rules that could not be evaluated (missing quote field, insufficient
      history, FX history unsupported) with a reason — never guessed
    - errors: per-symbol failures {symbol, source: 'quote' | 'history', interval?,
      error}; other symbols still run and a failed symbol's rules keep their prior state
    - text: ready-to-send alert text — one header line and one line per alert, empty
      string when nothing is due
    - delivery: {pushed: false, note}. This tool never pushes a notification: `text` is
      logged in alerts_history and delivered only where the caller routes it (for
      example the Eva cron job `eva alerts schedule` prints, whose prompt replies
      [SILENT] when text is empty).

    Dedupe/cooldown: a false -> true transition alerts once as 'triggered'. While a rule
    stays triggered it is silent until its cooldown (rule cooldown or
    default_cooldown_minutes) has elapsed, then alerts as 'still_triggered' (cooldown 0
    never repeats). true -> false alerts once as 'resolved'. sma_cross alerts once per
    crossing bar and has no 'resolved' notice. Quiet hours: when active, a rule with
    respect_quiet_hours=true holds its trigger (state 'pending') and delivers it as
    'triggered' with deferred=true after quiet hours end; resolution notices due during
    quiet hours are suppressed. Note text always carries the provider and delay label
    ('realtime', 'delayed' or 'eod') and quote/bar timestamp so data freshness is
    visible. Not investment advice."""
    return _tools.handle_check(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📜",
    summary="Recent market alert log from SQLite",
)
def alerts_history(ctx: ToolCall, args: HistoryArgs) -> object:
    """Return the most recent entries from the alert log, newest first.

    Optional filters: `symbol` (a watch symbol; bare 'BTC' resolves to BTC-USD),
    `type` ('triggered', 'still_triggered' or 'resolved') and `since_hours` (1-8760).
    `limit` is 1-200 (default 20). Returns `{alerts: [{id, rule_id, watch_id, symbol,
    rule_type, type, condition, value, note, message, deferred, at}], count, filters,
    note}`. The log records the alert text `alerts_check` emitted (and that its `text`
    carried); it is not a delivery receipt — the plugin never pushes notifications, so
    delivery depends on where the caller (e.g. an Eva cron job) routed that text."""
    return _tools.handle_history(ctx.services, args)


# ── CLI: eva alerts watch | rule | check | history | schedule ──────────────────


@plugin.cli_command("alerts", "Market alerts: watch, rule, check, history, schedule")
def alerts(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "alerts watch",
    "Manage watch symbols: list, add SYMBOL, remove SYMBOL|--id",
    arguments=(
        CliArgument(
            "action",
            choices=("list", "add", "remove"),
            default="list",
            optional=True,
            help="list (default), add or remove",
        ),
        CliArgument(
            "symbol",
            optional=True,
            help="Symbol to add (AAPL, BTC-USD, EUR/USD) or remove (alternative to --id)",
        ),
        CliArgument(
            "--asset-class",
            choices=("auto", "crypto", "fx", "equity"),
            default="auto",
            help="Asset class for add (default auto)",
        ),
        CliArgument("--label", help="Optional display label for the watch"),
        CliArgument("--id", kind=int, help="Watch id for remove"),
    ),
)
def alerts_watch_cli(ctx: CliContext, args) -> CliResult:
    return _cli.watch(ctx, args)


@plugin.cli_command(
    "alerts rule",
    "Manage alert rules: list, add, update, remove",
    arguments=(
        CliArgument(
            "action",
            choices=("list", "add", "update", "remove"),
            default="list",
            optional=True,
            help="list (default), add, update or remove",
        ),
        CliArgument("--symbol", help="Watch symbol (bind on add / filter on list)"),
        CliArgument("--watch-id", kind=int, help="Watch id (bind on add / filter on list)"),
        CliArgument("--id", kind=int, help="Rule id for update or remove"),
        CliArgument("--type", choices=RULE_TYPES, help="Rule type for add"),
        CliArgument("--label", help="Optional rule label"),
        CliArgument("--threshold", kind=float, help="Threshold (price, percent, RSI 0-100 or spread percent)"),
        CliArgument("--period", kind=int, help="RSI period (default 14)"),
        CliArgument("--interval", help="Bar interval (1m, 5m, 15m, 30m, 1h, 4h, 6h, 1d, 1w, 1M)"),
        CliArgument("--fast", kind=int, help="sma_cross fast period (default 50)"),
        CliArgument("--slow", kind=int, help="sma_cross slow period (default 200)"),
        CliArgument("--direction", choices=("golden", "death"), help="sma_cross direction"),
        CliArgument("--multiplier", kind=float, help="volume_spike multiplier (default 2.0)"),
        CliArgument("--avg-period", kind=int, help="volume_spike average period (default 20)"),
        CliArgument("--lookback-days", kind=int, help="high_52w/low_52w window in days (default 365)"),
        CliArgument("--cooldown-minutes", kind=int, help="Repeat cooldown in minutes (0-10080)"),
        CliArgument("--ignore-quiet-hours", flag=True, help="Do not hold this rule's alerts during quiet hours"),
        CliArgument("--respect-quiet-hours", flag=True, help="Hold this rule's alerts during quiet hours (default)"),
        CliArgument("--enable", flag=True, help="update: enable the rule"),
        CliArgument("--disable", flag=True, help="add/update: disable the rule"),
    ),
)
def alerts_rule_cli(ctx: CliContext, args) -> CliResult:
    return _cli.rule(ctx, args)


@plugin.cli_command(
    "alerts check",
    "Evaluate enabled alert rules now",
    arguments=(
        CliArgument(
            "--text",
            flag=True,
            help="Print only the ready-to-send alert text (or 'Market alerts: no alerts.'), for cron",
        ),
        CliArgument("--symbol", help="Only evaluate rules of this watch symbol"),
    ),
)
def alerts_check_cli(ctx: CliContext, args) -> CliResult:
    return _cli.check(ctx, args)


@plugin.cli_command(
    "alerts history",
    "Show recent alerts emitted by alerts_check",
    arguments=(
        CliArgument("--limit", kind=int, default=20, help="Number of alerts to show (1-200, default 20)"),
        CliArgument("--symbol", help="Only alerts for this watch symbol"),
        CliArgument("--hours", kind=int, help="Only alerts from the last N hours (1-8760)"),
        CliArgument(
            "--type",
            choices=("triggered", "still_triggered", "resolved"),
            help="Only alerts of this type",
        ),
    ),
)
def alerts_history_cli(ctx: CliContext, args) -> CliResult:
    return _cli.history(ctx, args)


@plugin.cli_command(
    "alerts schedule",
    "Print the recommended Eva cron job that runs alerts_check and delivers alert text",
    arguments=(
        CliArgument("--minutes", kind=int, help="Poll every N minutes (1-1440, default 15)"),
        CliArgument("--deliver", help="Eva cron --deliver target (default: the deliver setting, else Eva's default)"),
    ),
)
def alerts_schedule_cli(ctx: CliContext, args) -> CliResult:
    return _cli.schedule(ctx, args)


__all__ = [
    "CheckArgs",
    "HistoryArgs",
    "RuleArgs",
    "TOOLSET",
    "WatchArgs",
    "alerts",
    "alerts_check",
    "alerts_check_cli",
    "alerts_history",
    "alerts_history_cli",
    "alerts_rule",
    "alerts_rule_cli",
    "alerts_schedule_cli",
    "alerts_watch",
    "alerts_watch_cli",
    "plugin",
]
