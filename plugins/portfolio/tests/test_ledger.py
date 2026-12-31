"""Pure ledger math: FIFO/ACB lots, partial sells, fees, splits, transfers, FX."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from conftest import submodule

math = submodule("portfolio_math")


def D(value: str) -> Decimal:
    return Decimal(value)


def acct(account_id: str = "a1", currency: str = "USD") -> "math.Account":
    return math.Account(account_id, "Brokerage", "brokerage", currency)


def tx(tx_id: str, when: str, tx_type: str, **kw) -> "math.Tx":
    kw.setdefault("currency", "USD")
    return math.Tx(
        id=tx_id,
        account_id=kw.pop("account_id", "a1"),
        date=date.fromisoformat(when),
        type=tx_type,
        **kw,
    )


def fixed_fx(base: str = "USD", rates: dict[str, Decimal] | None = None, *, fallback: bool = False, source: str = "test"):
    rates = rates or {}

    def fn(currency: str, on_date):
        if currency == base:
            return math.same_currency_fx()
        if currency in rates:
            return math.FxRate(Decimal(rates[currency]), source, on_date.isoformat() if on_date else None, fallback)
        return math.FxRate(math.ONE, "unavailable", None, True)

    return fn


def test_fifo_partial_sells_and_fees():
    txs = [
        tx("t1", "2025-01-10", "buy", symbol="AAPL", quantity=D("10"), price=D("100"), fees=D("5")),
        tx("t2", "2025-02-10", "buy", symbol="AAPL", quantity=D("5"), price=D("120")),
        tx("t3", "2025-03-10", "sell", symbol="AAPL", quantity=D("12"), price=D("150"), fees=D("10")),
    ]
    result = math.replay(txs, [acct()], method="fifo", base="USD")
    pos = result.positions[("a1", "AAPL", "USD")]
    assert pos.quantity() == D("3")
    assert pos.cost_tx() == D("360")
    assert len(pos.lots) == 1
    assert pos.lots[0].qty == D("3")
    assert pos.lots[0].cost_per_share == D("120")
    # 10*150 - 10 fee - (1005 + 240) = 1790 - 1245
    assert result.realized[("a1", "AAPL", "USD")][0] == D("545")
    assert result.realized[("a1", "AAPL", "USD")][1] == D("545")
    assert result.cash["a1"]["USD"] == D("185")  # -1005 - 600 + 1790


def test_fifo_lots_are_consumed_in_order():
    txs = [
        tx("t1", "2025-01-01", "buy", symbol="X", quantity=D("2"), price=D("10")),
        tx("t2", "2025-01-02", "buy", symbol="X", quantity=D("3"), price=D("20")),
        tx("t3", "2025-01-03", "sell", symbol="X", quantity=D("2.5"), price=D("30")),
    ]
    result = math.replay(txs, [acct()], method="fifo")
    pos = result.positions[("a1", "X", "USD")]
    # first lot fully consumed (20), 0.5 of the second (10) -> remaining 2.5 at 20
    assert [lot.qty for lot in pos.lots] == [D("2.5")]
    assert pos.lots[0].date == "2025-01-02"
    assert result.realized[("a1", "X", "USD")][0] == D("75") - D("30")


def test_acb_partial_sell_pools_cost():
    txs = [
        tx("t1", "2025-01-10", "buy", symbol="ACB", quantity=D("10"), price=D("100"), fees=D("5")),
        tx("t2", "2025-02-10", "buy", symbol="ACB", quantity=D("10"), price=D("200"), fees=D("5")),
        tx("t3", "2025-03-10", "sell", symbol="ACB", quantity=D("5"), price=D("250"), fees=D("5")),
    ]
    result = math.replay(txs, [acct()], method="acb")
    pos = result.positions[("a1", "ACB", "USD")]
    assert len(pos.lots) == 1 and pos.lots[0].lot_id == "acb-pool"
    assert pos.quantity() == D("15")
    assert pos.cost_tx() == D("2257.5")  # pool 3010 - 752.5
    assert result.realized[("a1", "ACB", "USD")][0] == D("492.5")
    assert pos.lots[0].cost_per_share == D("150.5")

    fifo = math.replay(txs, [acct()], method="fifo")
    # FIFO removes the cheaper first lot: 5 * 100.5 = 502.5 -> realised 1245 - 502.5
    assert fifo.realized[("a1", "ACB", "USD")][0] == D("742.5")
    assert fifo.realized[("a1", "ACB", "USD")][0] != result.realized[("a1", "ACB", "USD")][0]


def test_acb_pool_merges_and_keeps_spanning_dates():
    txs = [
        tx("t1", "2025-02-01", "buy", symbol="Y", quantity=D("5"), price=D("10")),
        tx("t2", "2025-01-01", "buy", symbol="Y", quantity=D("5"), price=D("20")),
    ]
    # order is by date regardless of insertion order
    result = math.replay(txs, [acct()], method="acb")
    pos = result.positions[("a1", "Y", "USD")]
    assert pos.quantity() == D("10")
    assert pos.lots[0].date == "2025-01-01"
    assert pos.cost_tx() == D("150")
    assert pos.lots[0].cost_per_share == D("15")


def test_fees_on_buy_and_sell():
    txs = [
        tx("t1", "2025-01-01", "buy", symbol="F", quantity=D("10"), price=D("100"), fees=D("7")),
        tx("t2", "2025-01-02", "sell", symbol="F", quantity=D("10"), price=D("110"), fees=D("15")),
    ]
    result = math.replay(txs, [acct()], method="fifo")
    assert ("a1", "F", "USD") not in result.positions
    # proceeds 1100 - 15 = 1085; basis 1000 + 7 = 1007
    assert result.realized[("a1", "F", "USD")][0] == D("78")
    assert result.cash["a1"]["USD"] == D("78")


def test_dividend_is_income_not_cost_reduction():
    txs = [
        tx("t1", "2025-01-01", "buy", symbol="D", quantity=D("10"), price=D("100")),
        tx("t2", "2025-02-01", "dividend", symbol="D", amount=D("50")),
        tx("t3", "2025-03-01", "sell", symbol="D", quantity=D("10"), price=D("110")),
    ]
    result = math.replay(txs, [acct()], method="fifo")
    assert result.positions == {}
    assert result.realized[("a1", "D", "USD")][0] == D("100")  # 1100 - 1000, not 50 less
    assert result.cash["a1"]["USD"] == D("150")  # -1000 + 50 + 1100
    assert len(result.income) == 1
    event = result.income[0]
    assert event.type == "dividend" and event.amount == D("50") and event.amount_base == D("50")


def test_interest_and_fee_cash_events():
    txs = [
        tx("t1", "2025-01-01", "deposit", amount=D("1000")),
        tx("t2", "2025-01-02", "interest", amount=D("12.34")),
        tx("t3", "2025-01-03", "fee", amount=D("2.50")),
        tx("t4", "2025-01-04", "withdrawal", amount=D("100")),
    ]
    result = math.replay(txs, [acct()], method="fifo")
    assert result.cash["a1"]["USD"] == D("909.84")
    assert [e.type for e in result.income] == ["interest"]
    assert result.fees_total_base == D("2.50")


def test_split_fifo_scales_lots_and_per_share_cost():
    txs = [
        tx("t1", "2025-01-01", "buy", symbol="SPL", quantity=D("10"), price=D("100")),
        tx("t2", "2025-06-01", "split", symbol="SPL", quantity=D("2")),
        tx("t3", "2025-07-01", "buy", symbol="SPL", quantity=D("4"), price=D("60")),
    ]
    result = math.replay(txs, [acct()], method="fifo")
    pos = result.positions[("a1", "SPL", "USD")]
    assert pos.quantity() == D("24")
    assert pos.cost_tx() == D("1240")
    first, second = pos.lots
    assert first.qty == D("20") and first.cost_per_share == D("50")
    assert second.qty == D("4") and second.cost_per_share == D("60")

    sold = math.replay(
        txs + [tx("t4", "2025-08-01", "sell", symbol="SPL", quantity=D("21"), price=D("30"))],
        [acct()],
        method="fifo",
    )
    # consumed 20 * 50 = 1000 plus 1 * 60 = 60; proceeds 630
    assert sold.realized[("a1", "SPL", "USD")][0] == D("630") - D("1060")
    assert sold.positions[("a1", "SPL", "USD")].quantity() == D("3")
    assert sold.positions[("a1", "SPL", "USD")].cost_tx() == D("180")


def test_split_reverse_and_acb():
    txs = [
        tx("t1", "2025-01-01", "buy", symbol="R", quantity=D("10"), price=D("100"), fees=D("10")),
        tx("t2", "2025-02-01", "split", symbol="R", quantity=D("0.5")),
        tx("t3", "2025-03-01", "sell", symbol="R", quantity=D("2"), price=D("250"), fees=D("1")),
    ]
    result = math.replay(txs, [acct()], method="acb")
    pos = result.positions[("a1", "R", "USD")]
    assert pos.quantity() == D("3")
    # pooled cost 1010, sold 2/5 -> removed 404, proceeds 499, realised 95
    assert result.realized[("a1", "R", "USD")][0] == D("95")
    assert pos.cost_tx() == D("606")
    assert pos.lots[0].cost_per_share == D("202")


def test_split_requires_open_position():
    with pytest.raises(math.LedgerError):
        math.replay([tx("t1", "2025-01-01", "split", symbol="NOPE", quantity=D("2"))], [acct()])


def test_transfer_in_and_out_move_basis_without_realising():
    txs = [
        tx("t1", "2025-01-01", "transfer_in", symbol="VTI", quantity=D("5"), price=D("80")),
        tx("t2", "2025-02-01", "transfer_out", symbol="VTI", quantity=D("2"), price=D("100")),
    ]
    result = math.replay(txs, [acct()], method="fifo")
    pos = result.positions[("a1", "VTI", "USD")]
    assert pos.quantity() == D("3")
    assert pos.cost_tx() == D("240")
    assert result.realized.get(("a1", "VTI", "USD")) is None
    assert result.cash.get("a1", {}).get("USD", D("0")) == D("0")


def test_cash_transfers():
    txs = [
        tx("t1", "2025-01-01", "transfer_in", amount=D("500")),
        tx("t2", "2025-01-02", "transfer_out", amount=D("200")),
    ]
    result = math.replay(txs, [acct()], method="fifo")
    assert result.cash["a1"]["USD"] == D("300")


def test_selling_more_than_held_is_rejected():
    txs = [
        tx("t1", "2025-01-01", "buy", symbol="Z", quantity=D("2"), price=D("10")),
        tx("t2", "2025-01-02", "sell", symbol="Z", quantity=D("3"), price=D("12")),
    ]
    with pytest.raises(math.LedgerError) as exc:
        math.replay(txs, [acct()], method="fifo")
    assert "only 2 held" in str(exc.value)


def test_sell_without_position_is_rejected():
    with pytest.raises(math.LedgerError):
        math.replay([tx("t1", "2025-01-01", "sell", symbol="Z", quantity=D("1"), price=D("1"))], [acct()])


def test_multi_currency_trade_date_fx_and_realized():
    fx = fixed_fx(
        "USD",
        {
            "EUR": Decimal("1.1"),  # not used when a dated resolver is needed
        },
    )

    def dated_fx(currency: str, on_date):
        if currency == "USD":
            return math.same_currency_fx()
        rates = {"2025-01-10": Decimal("1.1"), "2025-02-10": Decimal("1.2")}
        if on_date and on_date.isoformat() in rates:
            return math.FxRate(rates[on_date.isoformat()], "test-fx", on_date.isoformat(), False)
        return math.FxRate(Decimal("1.15"), "test-fx", None, False)

    txs = [
        tx("t1", "2025-01-10", "buy", symbol="SAP", quantity=D("10"), price=D("100"), currency="EUR"),
        tx("t2", "2025-02-10", "sell", symbol="SAP", quantity=D("4"), price=D("120"), currency="EUR"),
    ]
    result = math.replay(txs, [acct()], method="fifo", base="USD", fx=dated_fx)
    pos = result.positions[("a1", "SAP", "EUR")]
    assert pos.quantity() == D("6")
    assert pos.cost_tx() == D("600")
    assert pos.cost_base() == D("660")  # 600 EUR * 1.1 trade-date FX
    realized_tx, realized_base = result.realized[("a1", "SAP", "EUR")]
    # proceeds 480 EUR (576 USD); basis removed 400 EUR (440 USD)
    assert realized_tx == D("80")
    assert realized_base == D("136")
    assert pos.lots[0].fx_rate == D("1.1")
    assert pos.lots[0].fx_source == "test-fx"
    assert result.fx_fallbacks == []
    assert result.cash["a1"]["EUR"] == D("-520")  # -1000 + 480


def test_fx_fallback_is_disclosed_on_lot_and_result():
    def fx(currency: str, on_date):
        return math.FxRate(Decimal("1.25"), "frankfurter-current-fallback", None, True)

    txs = [tx("t1", "2025-01-10", "buy", symbol="NESN", quantity=D("2"), price=D("100"), currency="CHF")]
    result = math.replay(txs, [acct()], method="fifo", base="USD", fx=fx)
    pos = result.positions[("a1", "NESN", "CHF")]
    assert pos.cost_base() == D("250")
    assert pos.lots[0].fx_fallback is True
    assert result.fx_fallbacks == [
        {"currency": "CHF", "date": "2025-01-10", "rate": "1.25", "source": "frankfurter-current-fallback"}
    ]


def test_display_helpers_round_only_at_output():
    assert math.fmt_money(D("2.345")) == "2.35"
    assert math.fmt_money(D("-1.005")) == "-1.01"
    assert math.fmt_qty(D("0.123456789012")) == "0.123456789"
    assert math.fmt_qty(D("100.00000000")) == "100"
    assert math.fmt_price(D("123.45000")) == "123.45"
    assert math.fmt_pct(D("12.345")) == "12.35"
    assert math.plain(D("10.5000")) == "10.5"
    assert math.plain(D("0.000")) == "0"


def test_parse_date_helpers_are_timezone_aware():
    from datetime import datetime, timezone

    assert math.parse_iso_date("2026-12-31") == date(2026, 12, 31)
    # 2026-01-01T01:00+02:00 is 2025-12-31T23:00Z
    assert math.parse_iso_date("2026-01-01T01:00:00+02:00") == date(2025, 12, 31)
    assert math.parse_iso_date(datetime(2026, 1, 1, 0, 30, tzinfo=timezone.utc)) == date(2026, 1, 1)
    assert math.parse_iso_datetime("2026-12-31").isoformat() == "2026-12-31T00:00:00+00:00"
    with pytest.raises(math.InputError):
        math.parse_iso_date("31/12/2026")
