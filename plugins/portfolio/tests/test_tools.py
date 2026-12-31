"""Tool-level behaviour through TestHost: accounts, transactions, holdings, summary, history, price."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices
from hermes_sdk.tools import ArgumentError

from conftest import FakeHttp, add_account, add_tx, submodule

DB = submodule("portfolio_db")
TODAY = datetime.now(timezone.utc).date().isoformat()
Y = datetime.now(timezone.utc).year


def is_error(result) -> bool:
    return isinstance(result, ToolError)


def _seed_trades(host):
    """deposit 20000; buy 10@100 (fee 5); buy 5@120; sell 12@150 (fee 10); div 20 last year; div 30 this year."""
    add_account(host)
    add_tx(host, account="Brokerage", date=f"{Y - 1}-12-01", type="deposit", amount="20000")
    add_tx(host, account="Brokerage", date=f"{Y - 1}-12-10", type="buy", symbol="AAPL", quantity="10", price="100", fees="5")
    add_tx(host, account="Brokerage", date=f"{Y - 1}-12-15", type="buy", symbol="AAPL", quantity="5", price="120")
    add_tx(host, account="Brokerage", date=f"{Y - 1}-12-20", type="sell", symbol="AAPL", quantity="12", price="150", fees="10")
    add_tx(host, account="Brokerage", date=f"{Y - 1}-12-28", type="dividend", symbol="AAPL", amount="20")
    add_tx(host, account="Brokerage", date=f"{Y}-01-15", type="dividend", symbol="AAPL", amount="30")


# ── accounts ────────────────────────────────────────────────────────────────


def test_accounts_lifecycle(make_host):
    host = make_host(settings={"base_currency": "USD"})
    with host:
        acc = add_account(host, "Main Broker", "brokerage", "EUR")
        assert acc["currency"] == "EUR"
        assert acc["kind"] == "brokerage"
        assert acc["closed"] is False
        assert acc["id"].startswith("acc_")

        # duplicate open name (case-insensitive) is refused
        dup = host.call_tool("portfolio_accounts", {"action": "add", "name": "main broker", "kind": "cash"})
        assert is_error(dup) and "already exists" in dup.message

        # invalid kind is rejected by the typed schema before the handler
        with pytest.raises(ArgumentError):
            host.call_tool("portfolio_accounts", {"action": "add", "name": "Bad", "kind": "bank"})

        # invalid currency reaches the handler
        bad_ccy = host.call_tool("portfolio_accounts", {"action": "add", "name": "Bad", "kind": "cash", "currency": "US"})
        assert is_error(bad_ccy) and "3-letter" in bad_ccy.message

        renamed = host.call_tool("portfolio_accounts", {"action": "rename", "name": "main broker", "new_name": "Core Broker"})
        assert renamed["account"]["name"] == "Core Broker"
        missing = host.call_tool("portfolio_accounts", {"action": "rename", "id": "acc_nope", "new_name": "X"})
        assert is_error(missing) and "not found" in missing.message

        host.call_tool("portfolio_accounts", {"action": "add", "name": "Second", "kind": "cash", "currency": "USD"})
        listed = host.call_tool("portfolio_accounts", {"action": "list"})
        assert listed["count"] == 2
        assert [a["name"] for a in listed["accounts"]] == ["Core Broker", "Second"]


def test_close_account_refuses_open_positions_unless_forced(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        acc = add_account(host, "Trading", "brokerage", "USD")
        add_tx(host, account="Trading", date=f"{Y}-01-05", type="buy", symbol="MSFT", quantity="1", price="100")
        refused = host.call_tool("portfolio_accounts", {"action": "close", "name": "Trading"})
        assert is_error(refused) and "open positions" in refused.message

        forced = host.call_tool("portfolio_accounts", {"action": "close", "id": acc["id"], "force": True})
        assert forced["closed"] is True
        assert forced["account"]["closed"] is True

        # hidden from the default list, visible with include_closed
        assert host.call_tool("portfolio_accounts", {"action": "list"})["count"] == 0
        everything = host.call_tool("portfolio_accounts", {"action": "list", "include_closed": True})
        assert everything["count"] == 1

        # idempotent close
        again = host.call_tool("portfolio_accounts", {"action": "close", "id": acc["id"]})
        assert again["already_closed"] is True

        # closed accounts refuse new transactions
        blocked = add_tx(host, account="Trading", date=f"{Y}-01-06", type="deposit", amount="10")
        assert is_error(blocked) and "closed" in blocked.message

        # force-closed positions are still valued (not silently hidden)
        holdings = host.call_tool("portfolio_holdings", {})
        assert holdings["positions"][0]["symbol"] == "MSFT"


def test_close_cash_only_account_without_force(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host, "Wallet", "cash", "USD")
        add_tx(host, account="Wallet", date=f"{Y}-01-05", type="deposit", amount="100")
        refused = host.call_tool("portfolio_accounts", {"action": "close", "name": "Wallet"})
        assert is_error(refused) and "cash" in refused.message
        closed = host.call_tool("portfolio_accounts", {"action": "close", "name": "Wallet", "force": True})
        assert closed["closed"] is True


# ── transactions ────────────────────────────────────────────────────────────


def test_add_list_filter_and_delete_transactions(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        add_account(host, "Cash", "cash", "USD")
        dep = add_tx(host, account="Brokerage", date=f"{Y}-01-02", type="deposit", amount="5000", note="wire")
        buy = add_tx(
            host,
            account="Brokerage",
            date=f"{Y}-01-03",
            type="buy",
            symbol="aapl",
            quantity="10",
            price="150",
            fees="1.5",
            note="initial",
        )
        assert buy["transaction"]["symbol"] == "AAPL"
        assert buy["transaction"]["asset_class"] == "equity"
        assert buy["transaction"]["amount"] == "1500.00"
        assert buy["transaction"]["fees"] == "1.50"
        add_tx(host, account="Cash", date=f"{Y}-01-04", type="deposit", amount="300")

        all_rows = host.call_tool("portfolio_transactions", {"action": "list"})
        assert all_rows["count"] == 3
        assert [t["id"] for t in all_rows["transactions"]] == [dep["id"], buy["id"], all_rows["transactions"][2]["id"]]

        by_account = host.call_tool("portfolio_transactions", {"action": "list", "account": "brokerage"})
        assert by_account["count"] == 2
        by_symbol = host.call_tool("portfolio_transactions", {"action": "list", "symbol": "aapl"})
        assert by_symbol["count"] == 1 and by_symbol["transactions"][0]["id"] == buy["id"]
        by_type = host.call_tool("portfolio_transactions", {"action": "list", "type": "deposit"})
        assert by_type["count"] == 2
        by_date = host.call_tool("portfolio_transactions", {"action": "list", "since": f"{Y}-01-03", "until": f"{Y}-01-03"})
        assert by_date["count"] == 1
        limited = host.call_tool("portfolio_transactions", {"action": "list", "limit": 1})
        assert limited["count"] == 1 and limited["transactions"][0]["date"] == f"{Y}-01-04"

        deleted = host.call_tool("portfolio_transactions", {"action": "delete", "id": buy["id"]})
        assert deleted["deleted"]["symbol"] == "AAPL"
        assert host.call_tool("portfolio_transactions", {"action": "list"})["count"] == 2
        gone = host.call_tool("portfolio_transactions", {"action": "delete", "id": buy["id"]})
        assert is_error(gone) and "not found" in gone.message


def test_add_validation_errors(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        # oversell
        add_tx(host, account="Brokerage", date=f"{Y}-01-02", type="buy", symbol="AAPL", quantity="2", price="10")
        oversell = add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="sell", symbol="AAPL", quantity="3", price="11")
        assert is_error(oversell) and "only 2 held" in oversell.message
        # sell without a position
        nosell = add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="sell", symbol="MSFT", quantity="1", price="11")
        assert is_error(nosell) and "no position" in nosell.message
        # sell without symbol
        nosym = add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="sell", quantity="1", price="11")
        assert is_error(nosym) and "symbol" in nosym.message
        # buy without price or amount
        noprice = add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="buy", symbol="MSFT", quantity="1")
        assert is_error(noprice) and "price or an amount" in noprice.message
        # negative quantity / fee / amount
        neg = add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="buy", symbol="MSFT", quantity="-1", price="5")
        assert is_error(neg) and "cannot be negative" in neg.message
        negfee = add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="buy", symbol="MSFT", quantity="1", price="5", fees="-2")
        assert is_error(negfee) and "cannot be negative" in negfee.message
        # bad date
        baddate = add_tx(host, account="Brokerage", date="01/03/2026", type="deposit", amount="10")
        assert is_error(baddate) and "ISO date" in baddate.message
        # split without any open position
        badsplit = add_tx(host, account="Brokerage", date=f"{Y}-01-04", type="split", symbol="NOPE", quantity="2")
        assert is_error(badsplit) and "no open" in badsplit.message
        # unknown account
        noacct = add_tx(host, account="Ghost", date=f"{Y}-01-04", type="deposit", amount="1")
        assert is_error(noacct) and "not found" in noacct.message
        # invalid type is rejected by the pydantic schema
        with pytest.raises(ArgumentError):
            host.call_tool("portfolio_transactions", {"action": "add", "account": "Brokerage", "date": f"{Y}-01-04", "type": "short", "symbol": "X"})
        # after all failures only the original buy remains
        assert host.call_tool("portfolio_transactions", {"action": "list"})["count"] == 1


def test_buy_with_amount_only_and_sell_then_edit_via_delete_add(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date=f"{Y}-01-02", type="deposit", amount="1000")
        bought = add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="buy", symbol="XYZ", quantity="4", amount="400")
        assert bought["transaction"]["price"] == "100"
        assert bought["transaction"]["amount"] == "400.00"

        edited = host.call_tool("portfolio_transactions", {"action": "delete", "id": bought["id"]})
        assert edited["deleted"]["id"] == bought["id"]
        corrected = add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="buy", symbol="XYZ", quantity="4", price="90")
        assert corrected["id"] != bought["id"]

        manual = host.call_tool("portfolio_price", {"symbol": "XYZ", "price": "100"})
        assert manual["manual"] is True
        data = host.call_tool("portfolio_holdings", {})
        pos = data["positions"][0]
        assert pos["quantity"] == "4"
        assert pos["avg_cost"] == "90"
        assert pos["cost_basis"] == "360.00"
        assert pos["market_value"] == "400.00"
        assert pos["unrealized_pnl"] == "40.00"


def test_income_amount_derivation_and_split_via_tool(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date=f"{Y}-01-02", type="deposit", amount="5000")
        add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="buy", symbol="ABC", quantity="10", price="100")
        div = add_tx(host, account="Brokerage", date=f"{Y}-02-01", type="dividend", symbol="ABC", quantity="10", price="2.5")
        assert div["transaction"]["amount"] == "25.00"
        # half-year 2-for-1 split
        split = add_tx(host, account="Brokerage", date=f"{Y}-03-01", type="split", symbol="ABC", quantity="2")
        assert split["transaction"]["quantity"] == "2"
        assert split["transaction"]["price"] is None

        data = host.call_tool("portfolio_holdings", {})
        pos = data["positions"][0]
        assert pos["quantity"] == "20"
        assert pos["avg_cost"] == "50"
        assert pos["cost_basis"] == "1000.00"
        assert pos["lots"][0]["quantity"] == "20"
        assert pos["lots"][0]["cost_per_share"] == "50"
        summary = host.call_tool("portfolio_summary", {})
        assert summary["dividend_income_ytd"] == "25.00"
        assert summary["income_ytd"] == "25.00"


def test_timezone_aware_datetime_is_normalised_to_utc_date(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        tx = add_tx(host, account="Brokerage", date=f"{Y}-01-01T01:00:00+02:00", type="deposit", amount="10")
        assert tx["transaction"]["date"] == f"{Y - 1}-12-31"


# ── holdings + summary ──────────────────────────────────────────────────────


def test_holdings_fifo_lots_and_summary_math(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        _seed_trades(host)
        host.call_tool("portfolio_price", {"symbol": "AAPL", "price": "140", "as_of": f"{Y}-03-01"})
        data = host.call_tool("portfolio_holdings", {})
        assert data["base_currency"] == "USD"
        assert data["cost_basis_method"] == "fifo"
        assert data["account"] is None
        pos = data["positions"][0]
        assert pos["symbol"] == "AAPL"
        assert pos["quantity"] == "3"
        assert pos["avg_cost"] == "120"
        assert pos["cost_basis"] == "360.00"
        assert pos["cost_basis_local"] == "360.00"
        assert pos["market_price"] == "140"
        assert pos["market_value"] == "420.00"
        assert pos["unrealized_pnl"] == "60.00"
        assert pos["unrealized_pnl_pct"] == "16.67"
        assert pos["realized_pnl"] == "545.00"
        assert pos["priced_by"] == "manual"
        assert pos["stale"] is False
        assert pos["pct_of_portfolio"] == "2.03"
        assert len(pos["lots"]) == 1
        lot = pos["lots"][0]
        assert lot["date"] == f"{Y - 1}-12-15"
        assert lot["quantity"] == "3"
        assert lot["cost_per_share"] == "120"
        assert lot["cost_basis"] == "360.00"
        assert data["totals"] == {
            "positions_value": "420.00",
            "cash_value": "20235.00",
            "total_value": "20655.00",
            "cost_basis": "360.00",
            "unrealized_pnl": "60.00",
            "unrealized_pnl_pct": "16.67",
            "realized_pnl": "545.00",
        }
        cash = data["cash"][0]
        assert cash["account"] == "Brokerage" and cash["currency"] == "USD"
        assert cash["amount"] == "20235.00"
        assert cash["pct_of_portfolio"] == "97.97"
        assert data["stale"] is False and data["priced_by_cost"] == 0

        summary = host.call_tool("portfolio_summary", {})
        assert summary["total_value"] == "20655.00"
        assert summary["positions_value"] == "420.00"
        assert summary["cash_value"] == "20235.00"
        assert summary["cost_basis"] == "360.00"
        assert summary["unrealized_pnl"] == "60.00"
        assert summary["unrealized_pnl_pct"] == "16.67"
        assert summary["realized_pnl"] == "545.00"
        assert summary["dividend_income_ytd"] == "30.00"  # last year's 20 excluded
        assert summary["interest_income_ytd"] == "0.00"
        assert summary["income_ytd"] == "30.00"
        assert summary["positions_count"] == 1
        assert summary["accounts"][0]["name"] == "Brokerage"
        assert summary["accounts"][0]["total_value"] == "20655.00"
        assert summary["accounts"][0]["positions_value"] == "420.00"
        assert summary["accounts"][0]["cash_value"] == "20235.00"
        assert summary["accounts"][0]["realized_pnl"] == "545.00"
        assert summary["accounts"][0]["dividend_income_ytd"] == "30.00"
        allocation = {row["asset_class"]: row for row in summary["allocation"]}
        assert allocation["equity"]["market_value"] == "420.00"
        assert allocation["equity"]["pct"] == "2.03"
        assert allocation["cash"]["market_value"] == "20235.00"
        assert allocation["cash"]["pct"] == "97.97"
        assert summary["by_currency"] == [
            {"currency": "USD", "positions_value": "420.00", "cash_value": "20235.00", "total_value": "20655.00", "pct": "100.00"}
        ]
        assert summary["top_symbols"][0]["symbol"] == "AAPL"
        assert summary["top_symbols"][0]["quantity"] == "3"
        assert summary["top_symbols"][0]["market_value"] == "420.00"
        assert summary["cash_balances"] == [
            {"account": "Brokerage", "account_id": pos["account_id"], "currency": "USD", "amount": "20235.00", "amount_base": "20235.00"}
        ]
        assert summary["income"] == {"dividend_ytd": "30.00", "interest_ytd": "0.00", "total_ytd": "30.00"}


def test_acb_method_setting_changes_basis_and_lots(make_host):
    host = make_host(
        http=FakeHttp([]),
        settings={"base_currency": "USD", "auto_snapshot": False, "cost_basis_method": "acb"},
    )
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date=f"{Y - 1}-12-10", type="buy", symbol="AAPL", quantity="10", price="100", fees="5")
        add_tx(host, account="Brokerage", date=f"{Y - 1}-12-15", type="buy", symbol="AAPL", quantity="5", price="120")
        add_tx(host, account="Brokerage", date=f"{Y - 1}-12-20", type="sell", symbol="AAPL", quantity="12", price="150", fees="10")
        host.call_tool("portfolio_price", {"symbol": "AAPL", "price": "140"})
        data = host.call_tool("portfolio_holdings", {})
        assert data["cost_basis_method"] == "acb"
        pos = data["positions"][0]
        assert pos["quantity"] == "3"
        # pooled ACB 1605; sold 12/15 = 1284 removed; remaining 321; realised 1790 - 1284
        assert pos["cost_basis"] == "321.00"
        assert pos["avg_cost"] == "107"
        assert pos["realized_pnl"] == "506.00"
        assert pos["unrealized_pnl"] == "99.00"
        assert len(pos["lots"]) == 1
        lot = pos["lots"][0]
        assert lot["lot_id"] == "acb-pool"
        assert lot["date"] == f"{Y - 1}-12-10"
        assert lot["quantity"] == "3"
        assert lot["cost_per_share"] == "107"
        assert lot["cost_basis"] == "321.00"


def test_account_filter_and_unknown_account(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host, "One", "brokerage", "USD")
        add_account(host, "Two", "brokerage", "USD")
        add_tx(host, account="One", date=f"{Y}-01-02", type="deposit", amount="100")
        add_tx(host, account="Two", date=f"{Y}-01-02", type="deposit", amount="250")
        one = host.call_tool("portfolio_holdings", {"account": "one"})
        assert one["account"] == "One"
        assert one["totals"]["cash_value"] == "100.00"
        assert len(one["cash"]) == 1
        whole = host.call_tool("portfolio_holdings", {})
        assert whole["totals"]["cash_value"] == "350.00"
        assert len(whole["cash"]) == 2
        bad = host.call_tool("portfolio_holdings", {"account": "Ghost"})
        assert is_error(bad) and "not found" in bad.message


def test_summary_top_ten_symbols_and_asset_classes(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date=f"{Y}-01-02", type="deposit", amount="1000")
        for i in range(1, 13):
            add_tx(
                host,
                account="Brokerage",
                date=f"{Y}-01-03",
                type="buy",
                symbol=f"SYM{i:02d}",
                quantity="1",
                price=str(i),
                asset_class="etf" if i % 2 == 0 else None,
            )
        summary = host.call_tool("portfolio_summary", {})
        assert summary["positions_count"] == 12
        assert len(summary["top_symbols"]) == 10
        assert [row["symbol"] for row in summary["top_symbols"]] == [f"SYM{i:02d}" for i in range(12, 2, -1)]
        assert summary["top_symbols"][0]["market_value"] == "12.00"
        classes = {row["asset_class"] for row in summary["allocation"]}
        assert {"equity", "etf", "cash"} <= classes
        # every position was priced at cost because no provider/manual price exists
        assert summary["priced_by_cost"] == 12
        assert summary["stale"] is True


# ── price tool edge cases ───────────────────────────────────────────────────


def test_manual_price_currency_and_validation(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host, "Brokerage", "brokerage", "EUR")
        add_tx(host, account="Brokerage", date=f"{Y}-01-05", type="buy", symbol="SAP", quantity="1", price="100", currency="EUR")
        # default currency is the base (USD), so this manual price does not match the EUR position
        host.call_tool("portfolio_price", {"symbol": "SAP", "price": "150"})
        first = host.call_tool("portfolio_holdings", {})
        assert first["positions"][0]["priced_by"] == "cost"
        # currency-matched manual price applies
        host.call_tool("portfolio_price", {"symbol": "SAP", "price": "150", "currency": "EUR"})
        second = host.call_tool("portfolio_holdings", {})
        assert second["positions"][0]["priced_by"] == "manual"
        assert second["positions"][0]["market_price"] == "150"

        missing = host.call_tool("portfolio_price", {"symbol": "SAP"})
        assert is_error(missing) and "price is required" in missing.message
        negative = host.call_tool("portfolio_price", {"symbol": "SAP", "price": "-1"})
        assert is_error(negative) and "negative" in negative.message
        badsym = host.call_tool("portfolio_price", {"symbol": "BAD/SYM", "price": "1"})
        assert is_error(badsym)
        badasof = host.call_tool("portfolio_price", {"symbol": "SAP", "price": "1", "as_of": "yesterday"})
        assert is_error(badasof) and "as_of" in badasof.message

        cleared = host.call_tool("portfolio_price", {"symbol": "SAP", "currency": "EUR", "clear": True})
        assert cleared["cleared"] is True
        again = host.call_tool("portfolio_price", {"symbol": "SAP", "currency": "EUR", "clear": True})
        assert again["cleared"] is False


# ── history / snapshots ─────────────────────────────────────────────────────


def test_holdings_auto_snapshot_once_per_day(make_host):
    host = make_host(settings={"base_currency": "USD"})
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date=f"{Y}-01-02", type="deposit", amount="1000")
        first = host.call_tool("portfolio_holdings", {})
        assert first["snapshot_recorded"] == TODAY

        history = host.call_tool("portfolio_history", {})
        assert history["count"] == 1
        snap = history["snapshots"][0]
        assert snap["date"] == TODAY
        assert snap["base_currency"] == "USD"
        assert snap["total_value"] == "1000.00"
        assert snap["cash_value"] == "1000.00"
        assert snap["positions_value"] == "0.00"
        assert snap["positions_count"] == 0
        assert snap["stale"] is False

        # same-day call updates the one row instead of adding another
        add_tx(host, account="Brokerage", date=f"{Y}-01-03", type="deposit", amount="250")
        second = host.call_tool("portfolio_holdings", {})
        assert second["snapshot_recorded"] == TODAY
        history = host.call_tool("portfolio_history", {})
        assert history["count"] == 1
        assert history["snapshots"][0]["total_value"] == "1250.00"

        # filtered holdings never records a snapshot
        add_account(host, "Other", "cash", "USD")
        filtered = host.call_tool("portfolio_holdings", {"account": "Other"})
        assert filtered["snapshot_recorded"] is None


def test_auto_snapshot_false_and_explicit_snapshot(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date=f"{Y}-01-02", type="deposit", amount="100")
        data = host.call_tool("portfolio_holdings", {})
        assert data["snapshot_recorded"] is None
        assert host.call_tool("portfolio_history", {})["count"] == 0

        recorded = host.call_tool("portfolio_history", {"snapshot": True})
        assert recorded["count"] == 1
        assert recorded["snapshots"][0]["total_value"] == "100.00"
        # per-call override turns auto snapshot on
        host.services.settings.set("auto_snapshot", True)
        on = host.call_tool("portfolio_holdings", {})
        assert on["snapshot_recorded"] == TODAY
        host.services.settings.set("auto_snapshot", False)
        off = host.call_tool("portfolio_holdings", {})
        assert off["snapshot_recorded"] is None


def test_history_limit_and_base_currency_isolation(make_host):
    fakes = FakeServices(settings={"base_currency": "USD", "auto_snapshot": False})
    with make_host(services=fakes) as host:
        with DB.PortfolioDB(fakes.to_services()) as db:
            for day, total in (("2026-01-01", "100.00"), ("2026-01-02", "200.00"), ("2026-01-03", "300.00")):
                db.upsert_snapshot(
                    {
                        "date": day,
                        "base_currency": "USD",
                        "total_value": total,
                        "positions_value": total,
                        "cash_value": "0.00",
                        "cost_basis": total,
                        "unrealized_pnl": "0.00",
                        "realized_pnl": "0.00",
                        "dividend_income_ytd": "0.00",
                        "payload": {"positions_count": 1},
                        "created_at": f"{day}T12:00:00+00:00",
                    }
                )
            db.upsert_snapshot(
                {
                    "date": "2026-01-03",
                    "base_currency": "EUR",
                    "total_value": "999.00",
                    "positions_value": "999.00",
                    "cash_value": "0.00",
                    "cost_basis": "999.00",
                    "unrealized_pnl": "0.00",
                    "realized_pnl": "0.00",
                    "dividend_income_ytd": "0.00",
                    "payload": {},
                    "created_at": "2026-01-03T12:00:00+00:00",
                }
            )
            db.commit()
        history = host.call_tool("portfolio_history", {"limit": 2})
        assert history["count"] == 2
        assert [s["date"] for s in history["snapshots"]] == ["2026-01-02", "2026-01-03"]
        assert history["snapshots"][0]["total_value"] == "200.00"
        eur = host.call_tool("portfolio_history", {"base_currency": "EUR"})
        assert eur["count"] == 1 and eur["snapshots"][0]["total_value"] == "999.00"
        bad = host.call_tool("portfolio_history", {"limit": 0})
        assert bad["count"] >= 1  # clamped to 1
        assert host.call_tool("portfolio_history", {"limit": 1})["count"] == 1


def test_transfer_fee_and_withdrawal_paths(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host, "A", "brokerage", "USD")
        add_tx(host, account="A", date=f"{Y}-01-02", type="deposit", amount="1000")
        # transfer out before anything is held fails
        bad = add_tx(host, account="A", date=f"{Y}-01-03", type="transfer_out", symbol="VTI", quantity="2", price="50")
        assert is_error(bad) and "no position" in bad.message
        tin = add_tx(host, account="A", date=f"{Y}-01-03", type="transfer_in", symbol="VTI", quantity="4", price="50")
        assert tin["transaction"]["amount"] == "200.00"
        add_tx(host, account="A", date=f"{Y}-01-04", type="transfer_out", symbol="VTI", quantity="1")
        # cash transfers
        add_tx(host, account="A", date=f"{Y}-01-05", type="transfer_in", amount="100")
        add_tx(host, account="A", date=f"{Y}-01-06", type="transfer_out", amount="50")
        add_tx(host, account="A", date=f"{Y}-01-07", type="fee", amount="2.5")
        add_tx(host, account="A", date=f"{Y}-01-08", type="withdrawal", amount="100")
        # transfer without symbol requires amount
        bad_cash = add_tx(host, account="A", date=f"{Y}-01-09", type="transfer_in", quantity="1")
        assert is_error(bad_cash) and "cash amount" in bad_cash.message

        data = host.call_tool("portfolio_holdings", {})
        pos = data["positions"][0]
        assert pos["symbol"] == "VTI"
        assert pos["quantity"] == "3"
        assert pos["cost_basis"] == "150.00"
        assert pos["realized_pnl"] == "0.00"  # transfers never realise a gain
        # cash: 1000 + 100 - 50 - 2.5 - 100
        assert data["cash"][0]["amount"] == "947.50"
        summary = host.call_tool("portfolio_summary", {})
        assert summary["fees_total"] == "2.50"
        assert summary["realized_pnl"] == "0.00"


def test_manual_zero_price_is_an_override(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date=f"{Y}-01-02", type="buy", symbol="OLD", quantity="2", price="10")
        host.call_tool("portfolio_price", {"symbol": "OLD", "price": "0"})
        data = host.call_tool("portfolio_holdings", {})
        pos = data["positions"][0]
        assert pos["priced_by"] == "manual"
        assert pos["market_price"] == "0"
        assert pos["market_value"] == "0.00"
        assert pos["unrealized_pnl"] == "-20.00"
