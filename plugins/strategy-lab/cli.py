"""CLI handlers for ``eva strategy list|backtest|walk-forward|save|show|delete``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .errors import StrategyError
from .service import StrategyLabService

ROOT_HELP = (
    "Usage: eva strategy list | backtest SYMBOL (...) | walk-forward SYMBOL (...) | save NAME (...) | "
    "show NAME | delete NAME\n"
    "  list          Built-in templates, the YAML rule schema and saved strategies\n"
    "  backtest      Run a strategy (--strategy NAME | --yaml TEXT | --yaml-file PATH) over OHLCV history\n"
    "                (symbol, --csv PATH, or keyless crypto pairs such as BTC-USD)\n"
    "  walk-forward  Rolling train/test grid search (--grid 'indicators.fast.period=10,20;...')\n"
    "  save          Validate and store a YAML strategy in the plugin SQLite database\n"
    "  show          Print a saved strategy (or a built-in template)\n"
    "  delete        Delete a saved strategy\n"
    "Signals use closed bars only and fill at the next bar's open. Backtests are hypothetical; no orders "
    "are placed and nothing here is investment advice. Use --json on any subcommand for the full result."
)


def _redacted(ctx: CliContext, text: str) -> str:
    redaction = getattr(ctx.services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(str(text))
        except Exception:  # noqa: BLE001
            return str(text)
    return str(text)


def _fail(ctx: CliContext, exc: BaseException, label: str) -> CliResult:
    if isinstance(exc, (ValueError, StrategyError)):
        return CliResult(_redacted(ctx, str(exc)), 1)
    return CliResult(f"{label} ({type(exc).__name__}).", 1)


def _service(ctx: CliContext) -> StrategyLabService:
    return StrategyLabService(ctx.services)


def _fmt_num(value: Any, places: int = 2) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(number) >= 1000 and number == int(number):
        return f"{int(number):,}"
    return f"{number:,.{places}f}"


def _fmt_pct(value: Any, places: int = 2, *, signed: bool = False) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if signed:
        return f"{number:+.{places}f}%"
    return f"{number:.{places}f}%"


def _fmt_ratio(value: Any, places: int = 2) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{places}f}"
    except (TypeError, ValueError):
        return str(value)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _dump(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, default=str)


def parse_grid_text(text: str) -> dict[str, list[float]]:
    """Parse ``--grid``: ``path=a,b;path2=c`` or a JSON object of path -> [numbers]."""
    raw = str(text or "").strip()
    if not raw:
        raise StrategyError(
            "--grid must not be empty, e.g. 'indicators.fast.period=10,20;indicators.slow.period=50,100'",
            reason="invalid_arguments",
        )
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise StrategyError(f"--grid JSON could not be parsed: {exc}", reason="invalid_arguments") from exc
        if not isinstance(parsed, dict):
            raise StrategyError("--grid JSON must be an object of path -> list of numbers", reason="invalid_arguments")
        grid: dict[str, list[float]] = {}
        for path, values in parsed.items():
            if not isinstance(values, list) or not values:
                raise StrategyError(f"--grid value for '{path}' must be a non-empty list of numbers", reason="invalid_arguments")
            numbers: list[float] = []
            for item in values:
                if isinstance(item, bool) or not isinstance(item, (int, float)):
                    raise StrategyError(f"--grid value for '{path}' must contain numbers only", reason="invalid_arguments")
                numbers.append(float(item))
            grid[str(path)] = numbers
        return grid
    grid = {}
    for chunk in raw.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            raise StrategyError(
                f"--grid chunk '{chunk}' needs the form path=value1,value2", reason="invalid_arguments"
            )
        path, _, values_text = chunk.partition("=")
        path = path.strip()
        numbers = []
        for item in values_text.split(","):
            item = item.strip()
            if not item:
                continue
            try:
                numbers.append(float(item))
            except ValueError as exc:
                raise StrategyError(
                    f"--grid value '{item}' for '{path}' is not a number", reason="invalid_arguments"
                ) from exc
        if not path or not numbers:
            raise StrategyError(
                f"--grid chunk '{chunk}' needs a path and at least one numeric value", reason="invalid_arguments"
            )
        grid[path] = numbers
    if not grid:
        raise StrategyError("--grid did not define any parameters", reason="invalid_arguments")
    return grid


def _resolve_inline(ctx: CliContext, args: Mapping[str, Any], service: StrategyLabService) -> tuple[str | None, str | None]:
    """Return ``(strategy_name, inline_yaml)`` from --strategy / --yaml / --yaml-file."""
    name = args.get("strategy")
    yaml_text = args.get("yaml")
    yaml_file = args.get("yaml_file")
    if yaml_text and yaml_file:
        raise StrategyError("use --yaml or --yaml-file, not both", reason="invalid_arguments")
    if yaml_file:
        yaml_text = service.read_text_file(str(yaml_file))
    return (str(name) if name else None), (str(yaml_text) if yaml_text else None)


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def list_command(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        data = _service(ctx).list_strategies(include_yaml=bool(args.get("json")))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Strategy list failed")
    if args.get("json"):
        return CliResult(_dump(data), 0)
    lines = ["Built-in templates:"]
    for template in data.get("templates") or []:
        lines.append(f"  {template['name']:<22} {template['title']}")
    lines.append("")
    saved = data.get("saved") or []
    if saved:
        lines.append("Saved strategies:")
        for item in saved:
            description = f" — {item['description']}" if item.get("description") else ""
            lines.append(f"  {item['name']:<22} updated {item['updated_at'][:10]}{description}")
    else:
        lines.append("Saved strategies: none yet (eva strategy save NAME --file strategy.yaml)")
    lines.append("")
    lines.append("Indicators: " + ", ".join(data.get("indicator_types") or []))
    lines.append("Objectives: " + ", ".join(data.get("objectives") or []))
    lines.append(
        "Run `eva strategy backtest SYMBOL --strategy NAME` or `eva strategy backtest --strategy NAME "
        "--csv FILE`; use --json on `eva strategy list` for the full YAML rule schema."
    )
    for warning in data.get("warnings") or []:
        lines.append(f"Note: {warning}")
    return CliResult("\n".join(lines), 0)


def _print_backtest(data: Mapping[str, Any], *, json_output: bool) -> CliResult:
    if json_output:
        return CliResult(_dump(data), 0)
    strategy = data.get("strategy") or {}
    info = data.get("data") or {}
    metrics = data.get("metrics") or {}
    summary = data.get("equity_summary") or {}
    costs = data.get("costs") or {}
    interval = info.get("interval") or "1d"
    lines = [
        f"{data.get('symbol')} · {strategy.get('name')} ({strategy.get('source')}) · {info.get('label')} · "
        f"{info.get('bars')} {interval} bars {info.get('first_bar')} → {info.get('last_bar')}"
        + (f" · cache {info.get('cache')}" if info.get("stale") or info.get("cache") == "hit" else "")
    ]
    lines.append(
        f"Costs: fees {_fmt_num(costs.get('fees_bps'), 1)} bps · slippage {_fmt_num(costs.get('slippage_bps'), 1)} bps · "
        f"initial cash {_fmt_num(costs.get('initial_cash'))}"
    )
    lines.append(
        f"Equity: {_fmt_num(metrics.get('initial_equity'))} → {_fmt_num(metrics.get('final_equity'))} "
        f"({_fmt_pct(metrics.get('total_return_percent'), signed=True)}) · "
        f"CAGR {_fmt_pct(metrics.get('cagr_percent'), signed=True)} · "
        f"vol {_fmt_pct(metrics.get('annualized_volatility_percent'))} · "
        f"Sharpe {_fmt_ratio(metrics.get('sharpe'))} · Sortino {_fmt_ratio(metrics.get('sortino'))} · "
        f"Calmar {_fmt_ratio(metrics.get('calmar'))}"
    )
    drawdown = f"Max drawdown: {_fmt_pct(metrics.get('max_drawdown_percent'))}"
    if metrics.get("max_drawdown_peak_date"):
        drawdown += (
            f" ({metrics.get('max_drawdown_peak_date')} → {metrics.get('max_drawdown_trough_date')}"
            + (
                f", recovered {metrics.get('max_drawdown_recovery_date')}"
                if metrics.get("max_drawdown_recovery_date")
                else ", not recovered"
            )
            + ")"
        )
    drawdown += (
        f" · exposure {_fmt_pct(metrics.get('exposure_percent'), 1)}"
        f" (primary {_fmt_pct(metrics.get('primary_exposure_percent'), 1)}, risk-off {_fmt_pct(metrics.get('risk_off_exposure_percent'), 1)})"
        f" · turnover {_fmt_ratio(metrics.get('turnover'))} ({_fmt_ratio(metrics.get('turnover_per_year'))}/yr)"
    )
    lines.append(drawdown)
    lines.append(
        f"Trades: {metrics.get('trade_count')} closed (hit rate {_fmt_pct(metrics.get('hit_rate_percent'), 1)}, "
        f"profit factor {_fmt_ratio(metrics.get('profit_factor'))}) · fills {metrics.get('fill_count')} · "
        f"fees {_fmt_num(metrics.get('total_fees'))} · slippage {_fmt_num(metrics.get('total_slippage'))}"
    )
    open_position = summary.get("open_position")
    if open_position:
        lines.append(
            f"Open position: {open_position.get('asset')} since {open_position.get('entry_date')} at "
            f"{_fmt_num(open_position.get('entry_price'), 4)}, mark {_fmt_num(open_position.get('mark_price'), 4)}, "
            f"unrealized {_fmt_pct(open_position.get('unrealized_return_percent'), signed=True)}"
        )
    if summary.get("unexecuted_signal"):
        note = summary["unexecuted_signal"]
        lines.append(
            f"Unfilled signal: {note.get('reason')} → {note.get('target')} on {note.get('signal_date')} "
            "(last closed bar; no next open to fill it)"
        )
    trades = data.get("trades") or []
    if trades:
        lines.append("")
        rows = []
        for number, trade in enumerate(trades[:20], start=1):
            rows.append(
                [
                    str(number),
                    str(trade.get("asset")),
                    str(trade.get("entry_date")),
                    str(trade.get("exit_date")),
                    _fmt_num(trade.get("entry_price"), 4),
                    _fmt_num(trade.get("exit_price"), 4),
                    _fmt_num(trade.get("pnl")),
                    _fmt_pct(trade.get("return_percent"), signed=True),
                    str(trade.get("bars_held")),
                    str(trade.get("exit_reason")),
                ]
            )
        lines.append(_table(["#", "ASSET", "ENTRY", "EXIT", "ENTRY PX", "EXIT PX", "PNL", "RETURN", "BARS", "REASON"], rows))
        if data.get("trades_truncated"):
            lines.append(f"… {data.get('trade_count')} trades in total; --json returns up to max_rows (default 200).")
    for warning in data.get("warnings") or []:
        lines.append(f"Warning: {warning}")
    for note in data.get("notes") or []:
        lines.append(f"Note: {note}")
    lines.append(
        "Hypothetical backtest: signals on closed bars fill at the next open; fees and slippage are applied per "
        "side; one historical path, no survivorship or corporate-action correction. Not investment advice; no "
        "orders are placed. Use --json for the full assumption list."
    )
    return CliResult("\n".join(lines), 0)


def backtest(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    service = _service(ctx)
    try:
        name, yaml_text = _resolve_inline(ctx, args, service)
        data = service.backtest(
            symbol=args.get("symbol"),
            strategy=name,
            yaml_text=yaml_text,
            data_path=args.get("csv"),
            risk_off_data_path=args.get("risk_off_csv"),
            interval=str(args.get("interval") or "1d"),
            asset_class=str(args.get("asset_class") or "auto"),
            max_bars=args.get("max_bars"),
            risk_off_symbol=args.get("risk_off"),
            fees_bps=args.get("fees_bps"),
            slippage_bps=args.get("slippage_bps"),
            initial_cash=args.get("initial_cash"),
            risk_free_rate=args.get("risk_free_rate"),
            include_equity_curve=bool(args.get("equity_curve")),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Backtest failed")
    return _print_backtest(data, json_output=bool(args.get("json")))


def _print_walk_forward(data: Mapping[str, Any], *, json_output: bool) -> CliResult:
    if json_output:
        return CliResult(_dump(data), 0)
    strategy = data.get("strategy") or {}
    info = data.get("data") or {}
    block = data.get("walk_forward") or {}
    aggregate = block.get("oos_aggregate") or {}
    metrics = aggregate.get("metrics") or {}
    lines = [
        f"{data.get('symbol')} · {strategy.get('name')} ({strategy.get('source')}) · {info.get('label')} · "
        f"{info.get('bars')} {info.get('interval')} bars {info.get('first_bar')} → {info.get('last_bar')}"
    ]
    lines.append(
        f"Walk-forward: objective {block.get('objective')} · train {block.get('train_bars')} / test "
        f"{block.get('test_bars')} / step {block.get('step_bars')} bars · grid {block.get('grid_size')} combinations · "
        f"{block.get('windows_valid')}/{block.get('windows_total')} windows valid"
    )
    grid_bits = []
    for path, values in (block.get("grid") or {}).items():
        grid_bits.append(f"{path}=[{', '.join(_fmt_num(value, 4).rstrip('0').rstrip('.') for value in values)}]")
    lines.append("Grid: " + ("; ".join(grid_bits) if grid_bits else "—"))
    windows = block.get("windows") or []
    if windows:
        lines.append("")
        rows = []
        for record in windows:
            best = record.get("best_params")
            if isinstance(best, dict):
                params = ", ".join(f"{key.split('.')[-1]}={_fmt_num(value, 4).rstrip('0').rstrip('.')}" for key, value in best.items())
            else:
                params = "—"
            test = record.get("test_metrics") or {}
            train_metrics = record.get("train_metrics") or {}
            rows.append(
                [
                    str(record.get("window")),
                    f"{record.get('train_start')} → {record.get('train_end')}",
                    f"{record.get('test_start')} → {record.get('test_end')}",
                    params,
                    f"{block.get('objective')} {_fmt_ratio(record.get('train_score'))}",
                    _fmt_pct(test.get("total_return_percent"), signed=True) if test else str(record.get("status")),
                    str(train_metrics.get("trade_count", "—")) if train_metrics else "—",
                    str(test.get("trade_count", "—")) if test else "—",
                ]
            )
        lines.append(_table(["WIN", "TRAIN WINDOW", "TEST WINDOW", "BEST PARAMS", "TRAIN", "TEST RETURN", "TRADES", "OOS TRADES"], rows))
    lines.append("")
    lines.append(
        f"OUT-OF-SAMPLE AGGREGATE ({aggregate.get('windows')} windows, {aggregate.get('positive_windows')} positive, "
        f"{aggregate.get('negative_windows')} negative, win rate {_fmt_pct((aggregate.get('window_win_rate') or 0) * 100.0, 1)})"
    )
    lines.append(
        f"Equity: {_fmt_num(metrics.get('initial_equity'))} → {_fmt_num(metrics.get('final_equity'))} "
        f"({_fmt_pct(metrics.get('total_return_percent'), signed=True)}) · CAGR {_fmt_pct(metrics.get('cagr_percent'), signed=True)} · "
        f"vol {_fmt_pct(metrics.get('annualized_volatility_percent'))} · Sharpe {_fmt_ratio(metrics.get('sharpe'))} · "
        f"Sortino {_fmt_ratio(metrics.get('sortino'))} · Calmar {_fmt_ratio(metrics.get('calmar'))} · "
        f"max drawdown {_fmt_pct(metrics.get('max_drawdown_percent'))}"
    )
    lines.append(
        f"Trades: {metrics.get('trade_count')} closed (hit rate {_fmt_pct(metrics.get('hit_rate_percent'), 1)}, "
        f"profit factor {_fmt_ratio(metrics.get('profit_factor'))}) · exposure {_fmt_pct(metrics.get('exposure_percent'), 1)} · "
        f"turnover {_fmt_ratio(metrics.get('turnover'))} · fees {_fmt_num(metrics.get('total_fees'))} · "
        f"slippage {_fmt_num(metrics.get('total_slippage'))}"
    )
    for warning in data.get("warnings") or []:
        lines.append(f"Warning: {warning}")
    for note in data.get("notes") or []:
        lines.append(f"Note: {note}")
    lines.append(
        "Walk-forward reduces but does not remove overfitting: each parameter choice is an in-sample grid "
        "search and one historical path is not statistical evidence. Not investment advice."
    )
    return CliResult("\n".join(lines), 0)


def walk_forward(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    service = _service(ctx)
    try:
        name, yaml_text = _resolve_inline(ctx, args, service)
        grid_text = args.get("grid")
        grid_file = args.get("grid_file")
        if grid_text and grid_file:
            raise StrategyError("use --grid or --grid-file, not both", reason="invalid_arguments")
        if grid_file:
            try:
                grid_text = service.read_text_file(str(grid_file))
            except StrategyError:
                raise
        grid = parse_grid_text(str(grid_text or ""))
        data = service.walk_forward(
            symbol=args.get("symbol"),
            strategy=name,
            yaml_text=yaml_text,
            data_path=args.get("csv"),
            risk_off_data_path=args.get("risk_off_csv"),
            interval=str(args.get("interval") or "1d"),
            asset_class=str(args.get("asset_class") or "auto"),
            max_bars=args.get("max_bars"),
            risk_off_symbol=args.get("risk_off"),
            grid=grid,
            train_bars=args.get("train_bars") if args.get("train_bars") is not None else 252,
            test_bars=args.get("test_bars") if args.get("test_bars") is not None else 63,
            step_bars=args.get("step_bars"),
            objective=str(args.get("objective") or "sharpe"),
            fees_bps=args.get("fees_bps"),
            slippage_bps=args.get("slippage_bps"),
            initial_cash=args.get("initial_cash"),
            risk_free_rate=args.get("risk_free_rate"),
            include_windows=not bool(args.get("no_windows")),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Walk-forward failed")
    return _print_walk_forward(data, json_output=bool(args.get("json")))


def save(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    service = _service(ctx)
    name = args.get("name")
    if not name:
        return CliResult("Usage: eva strategy save NAME --file strategy.yaml [--description TEXT] [--no-overwrite]", 1)
    try:
        yaml_text = args.get("yaml")
        file_path = args.get("file")
        if yaml_text and file_path:
            raise StrategyError("use --file or --yaml, not both", reason="invalid_arguments")
        if file_path:
            yaml_text = service.read_text_file(str(file_path))
        if not yaml_text:
            raise StrategyError("provide the strategy YAML with --file PATH or --yaml TEXT", reason="invalid_arguments")
        data = service.save_strategy(
            str(name),
            str(yaml_text),
            description=args.get("description"),
            overwrite=not bool(args.get("no_overwrite")),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Save failed")
    if args.get("json"):
        return CliResult(_dump(data), 0)
    verb = "Created" if data.get("created") else "Updated"
    lines = [
        f"{verb} saved strategy '{data['name']}' ({data['updated_at'][:10]}).",
        f"Description: {data.get('description') or '—'}",
        f"Indicators: {len((data.get('summary') or {}).get('indicators') or [])} · warm-up "
        f"{(data.get('summary') or {}).get('warmup_bars')} bars",
        f"Run it: eva strategy backtest SYMBOL --strategy {data['name']}",
    ]
    return CliResult("\n".join(lines), 0)


def show(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    service = _service(ctx)
    name = args.get("name")
    if not name:
        return CliResult("Usage: eva strategy show NAME", 1)
    try:
        data = service.get_strategy(str(name))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Show failed")
    if args.get("json"):
        return CliResult(_dump(data), 0)
    header = (
        f"{data['name']} ({data['source']}"
        + (f", updated {data['updated_at'][:10]}" if data.get("updated_at") else "")
        + ")"
    )
    lines = [header]
    if data.get("description"):
        lines.append(str(data["description"]))
    lines.append("")
    lines.append(str(data.get("yaml") or "").rstrip())
    return CliResult("\n".join(lines), 0)


def delete(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    service = _service(ctx)
    name = args.get("name")
    if not name:
        return CliResult("Usage: eva strategy delete NAME", 1)
    try:
        data = service.delete_strategy(str(name))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Delete failed")
    if args.get("json"):
        return CliResult(_dump(data), 0)
    return CliResult(f"Deleted saved strategy '{data['name']}'.", 0)
