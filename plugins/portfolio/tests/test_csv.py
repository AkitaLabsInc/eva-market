"""CSV import/export: header auto-detection, aliases, dry-run, validation, policy checks, round-trip."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy

from conftest import add_account, add_tx, submodule

csvmod = submodule("portfolio_csv")
Y = datetime.now(timezone.utc).year
TODAY = datetime.now(timezone.utc).date().isoformat()


def is_error(result) -> bool:
    return isinstance(result, ToolError)


# ── parser unit tests ───────────────────────────────────────────────────────


def test_header_detection_skips_preamble_and_maps_aliases():
    text = (
        "Broker export\n"
        "Generated 2026-01-01\n"
        "Trade Date,Account,Action,Ticker,Shares,Price,Amount,Commission,Currency,Description,Asset Class\n"
        "2026-01-05,Brokerage,Buy,AAPL,10,$150.00,,1.50,USD,first buy,equity\n"
        "2026-01-06,Brokerage,bought,MSFT,5,200,,,,\n"
        "2026-01-07,Brokerage,Dividend,AAPL,,,25,,USD,quarterly dividend,\n"
    )
    parsed = csvmod.parse_csv_text(text)
    assert parsed.header_row == 3
    assert parsed.total_rows == 3
    assert parsed.errors == []
    assert parsed.columns["date"] == "Trade Date"
    assert parsed.columns["type"] == "Action"
    assert parsed.columns["symbol"] == "Ticker"
    assert parsed.columns["quantity"] == "Shares"
    assert parsed.columns["fee"] == "Commission"
    assert parsed.columns["note"] == "Description"
    first, second, third = parsed.rows
    assert first.values["date"] == "2026-01-05"
    assert first.values["type"] == "buy"
    assert first.values["symbol"] == "AAPL"
    assert str(first.values["quantity"]) == "10"
    assert str(first.values["price"]) == "150.00"
    assert str(first.values["fees"]) == "1.50"
    assert first.values["currency"] == "USD"
    assert first.values["account"] == "Brokerage"
    assert first.values["note"] == "first buy"
    assert first.values["asset_class"] == "equity"
    assert second.values["type"] == "buy"  # "bought"
    assert second.values["symbol"] == "MSFT"
    assert second.values["fees"] == 0
    assert second.values["account"] == "Brokerage"
    assert third.values["type"] == "dividend"
    assert str(third.values["amount"]) == "25"


def test_number_and_date_parsing_variants():
    assert str(csvmod.parse_csv_number("$1,234.56")) == "1234.56"
    assert str(csvmod.parse_csv_number("(12.34)")) == "-12.34"
    assert str(csvmod.parse_csv_number("2 000.5")) == "2000.5"
    assert csvmod.parse_csv_number("") is None
    assert csvmod.parse_csv_number("-") is None
    assert csvmod.parse_csv_date("2026-01-05") == csvmod.parse_csv_date("2026/01/05")
    # ambiguous slash dates default to US order; a day > 12 forces day-first
    assert csvmod.parse_csv_date("02/03/2026").isoformat() == "2026-02-03"
    assert csvmod.parse_csv_date("25/01/2026").isoformat() == "2026-01-25"
    assert csvmod.parse_csv_date("05-Jan-2026").isoformat() == "2026-01-05"
    assert csvmod.parse_csv_date("Jan 5, 2026").isoformat() == "2026-01-05"
    with pytest.raises(ValueError):
        csvmod.parse_csv_date("not a date")


def test_semicolon_csv_and_row_errors():
    text = (
        "Date;Type;Ticker;Qty;Price;Fee\n"
        "2026-01-05;BUY;AAPL;10;150;1\n"
        "2026-01-06;MYSTERY;AAPL;1;1;\n"
        "bad-date;SELL;AAPL;1;1;\n"
        "2026-01-07;SELL;AAPL;abc;1;\n"
    )
    parsed = csvmod.parse_csv_text(text)
    assert len(parsed.rows) == 1
    assert parsed.rows[0].values["symbol"] == "AAPL"
    errors = {e["line"]: e["error"] for e in parsed.errors}
    assert set(errors) == {3, 4, 5}
    assert "unknown transaction type" in errors[3]
    assert "date" in errors[4]
    assert "quantity" in errors[5]


def test_mapping_override_and_missing_header():
    text = "When,What,Who,Units,Cost\n2026-01-05,Buy,Brokerage,2,5\n"
    with pytest.raises(csvmod.CsvError):
        csvmod.parse_csv_text(text)
    parsed = csvmod.parse_csv_text(
        text,
        mapping={"date": "When", "type": "What", "account": "Who", "quantity": "Units", "price": "Cost"},
    )
    assert parsed.header_row == 1
    assert parsed.rows[0].values["date"] == "2026-01-05"
    assert parsed.rows[0].values["quantity"] == csvmod.Decimal("2")
    with pytest.raises(csvmod.CsvError) as exc:
        csvmod.parse_csv_text(
            text,
            mapping={"date": "When", "type": "What", "account": "Who", "quantity": "Units", "price": "Cost", "fee": "Nope"},
        )
    assert "not found" in str(exc.value)
    with pytest.raises(csvmod.CsvError):
        csvmod.parse_csv_text("")
    with pytest.raises(csvmod.CsvError):
        csvmod.parse_csv_text("hello,world\n1,2\n")


# ── tool flows ──────────────────────────────────────────────────────────────


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def test_import_preview_then_commit(make_host, tmp_path):
    csv_path = _write(
        tmp_path / "broker.csv",
        "Broker export\n"
        "Generated today\n"
        "Trade Date,Account,Action,Ticker,Shares,Price,Amount,Commission,Currency,Description,Asset Class\n"
        f"{Y}-01-05,Brokerage,Buy,AAPL,10,$150.00,,1.50,USD,first buy,equity\n"
        f"{Y}-01-06,Brokerage,Buy,MSFT.US,5,200,,,,\n"
        f"{Y}-01-07,Brokerage,Dividend,AAPL,,,25,,USD,quarterly dividend,\n",
    )
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        preview = host.call_tool("portfolio_transactions", {"action": "import_csv", "path": str(csv_path)})
        assert preview["dry_run"] is True
        assert preview["ok"] is True
        assert preview["header_row"] == 3
        assert preview["total_rows"] == 3
        assert preview["valid_rows"] == 3
        assert preview["errors"] == []
        assert preview["would_create_accounts"] == []
        assert preview["rows"][0]["date"] == f"{Y}-01-05"
        assert preview["rows"][0]["type"] == "buy"
        assert preview["rows"][0]["symbol"] == "AAPL"
        assert preview["rows"][0]["quantity"] == "10"
        assert preview["rows"][0]["price"] == "150"
        assert preview["rows"][0]["fees"] == "1.5"
        assert preview["rows"][1]["symbol"] == "MSFT.US"
        assert preview["rows"][1]["currency"] == "USD"
        assert preview["rows"][1]["asset_class"] == "equity"
        assert preview["rows"][2]["type"] == "dividend"
        assert preview["rows"][2]["amount"] == "25"
        # dry run wrote nothing
        assert host.call_tool("portfolio_transactions", {"action": "list"})["count"] == 0

        committed = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "dry_run": False},
        )
        assert committed["dry_run"] is False and committed["ok"] is True
        assert committed["imported"] == 3
        assert len(committed["ids"]) == 3 and len(set(committed["ids"])) == 3
        assert committed["created_accounts"] == []
        rows = host.call_tool("portfolio_transactions", {"action": "list"})
        assert rows["count"] == 3
        holdings = host.call_tool("portfolio_holdings", {})
        symbols = sorted(p["symbol"] for p in holdings["positions"])
        assert symbols == ["AAPL", "MSFT.US"]
        aapl = [p for p in holdings["positions"] if p["symbol"] == "AAPL"][0]
        assert aapl["quantity"] == "10"
        assert aapl["avg_cost"] == "150.15"  # 10*150 + 1.50 fee -> 1501.50 / 10
        assert aapl["cost_basis"] == "1501.50"
        summary = host.call_tool("portfolio_summary", {})
        assert summary["dividend_income_ytd"] == "25.00"
        assert summary["cash_value"] == "-2476.50"  # -1501.50 - 1000 + 25


def test_import_creates_account_with_default_name_and_currency(make_host, tmp_path):
    csv_path = _write(
        tmp_path / "no-account.csv",
        "date,type,symbol,quantity,price,amount,fee,currency,note\n"
        f"{Y}-01-05,buy,VTI,2,250,,0,EUR,first\n"
        f"{Y}-01-06,deposit,,,,500,,EUR,cash in\n",
    )
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        preview = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "account": "New Fund"},
        )
        assert preview["ok"] is True
        assert preview["would_create_accounts"] == ["New Fund"]
        assert preview["rows"][0]["account"] == "New Fund"
        assert preview["rows"][0]["currency"] == "EUR"
        committed = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "account": "New Fund", "dry_run": False},
        )
        assert committed["imported"] == 2
        assert committed["created_accounts"] == ["New Fund"]
        accounts = host.call_tool("portfolio_accounts", {"action": "list"})["accounts"]
        new = [a for a in accounts if a["name"] == "New Fund"][0]
        assert new["kind"] == "brokerage" and new["currency"] == "EUR"
        assert host.call_tool("portfolio_transactions", {"action": "list"})["count"] == 2

        # unknown account without create_accounts is an error, not a silent create
        preview2 = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "account": "Unknown", "create_accounts": False},
        )
        assert preview2["ok"] is False
        assert any("unknown account" in e["error"] for e in preview2["errors"])


def test_import_without_account_column_or_default_fails_gracefully(make_host, tmp_path):
    csv_path = _write(tmp_path / "bare.csv", "date,type,amount\n2026-01-05,deposit,100\n")
    host = make_host(settings={"base_currency": "USD"})
    with host:
        result = host.call_tool("portfolio_transactions", {"action": "import_csv", "path": str(csv_path)})
        assert result["dry_run"] is True and result["ok"] is False
        assert result["errors"][0]["line"] == 2
        assert "no account" in result["errors"][0]["error"]
        committed = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "dry_run": False},
        )
        assert is_error(committed) and "aborted" in committed.message


def test_import_validation_errors_abort_commit(make_host, tmp_path):
    csv_path = _write(
        tmp_path / "oversell.csv",
        "date,account,type,symbol,quantity,price,amount,fee,currency,note\n"
        f"{Y}-01-05,Brokerage,buy,AAPL,2,100,,,USD,\n"
        f"{Y}-01-06,Brokerage,sell,AAPL,5,110,,,USD,oversell\n",
    )
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        preview = host.call_tool("portfolio_transactions", {"action": "import_csv", "path": str(csv_path)})
        assert preview["dry_run"] is True and preview["ok"] is False
        assert preview["valid_rows"] == 1
        assert len(preview["errors"]) == 1
        err = preview["errors"][0]
        assert err["line"] == 3 and "only 2 held" in err["error"]
        aborted = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "dry_run": False},
        )
        assert is_error(aborted) and "line 3" in aborted.message
        assert host.call_tool("portfolio_transactions", {"action": "list"})["count"] == 0


def test_import_respects_read_policy(make_host, tmp_path):
    csv_path = _write(tmp_path / "denied.csv", "date,type,amount\n2026-01-05,deposit,100\n")
    policy = FakePolicy(denied_reads={str(csv_path.resolve())})
    host = make_host(policy=policy, settings={"base_currency": "USD"})
    with host:
        result = host.call_tool("portfolio_transactions", {"action": "import_csv", "path": str(csv_path)})
        assert is_error(result) and "not allowed" in result.message
        result2 = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "dry_run": False},
        )
        assert is_error(result2) and "not allowed" in result2.message


def test_import_missing_file_and_bad_path(make_host, tmp_path):
    host = make_host(settings={"base_currency": "USD"})
    with host:
        missing = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(tmp_path / "nope.csv")},
        )
        assert is_error(missing) and "not found" in missing.message
        nopath = host.call_tool("portfolio_transactions", {"action": "import_csv"})
        assert is_error(nopath) and "path is required" in nopath.message
        noheader = _write(tmp_path / "junk.csv", "hello,world\n1,2\n")
        bad = host.call_tool("portfolio_transactions", {"action": "import_csv", "path": str(noheader)})
        assert is_error(bad) and "header" in bad.message


def test_export_roundtrip_and_write_policy(make_host, tmp_path):
    csv_path = _write(
        tmp_path / "in.csv",
        "date,account,type,symbol,quantity,price,amount,fee,currency,note\n"
        f"{Y}-01-02,Brokerage,deposit,,,,1000,0,USD,seed\n"
        f"{Y}-01-05,Brokerage,buy,AAPL,2,150.25,,1.5,USD,buy with fee\n"
        f"{Y}-01-06,Brokerage,dividend,AAPL,,,12.34,,USD,\n",
    )
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        assert host.call_tool(
            "portfolio_transactions", {"action": "import_csv", "path": str(csv_path), "dry_run": False}
        )["imported"] == 3

        out = tmp_path / "export.csv"
        exported = host.call_tool(
            "portfolio_transactions",
            {"action": "export_csv", "path": str(out), "account": "Brokerage"},
        )
        assert exported["rows"] == 3
        assert exported["path"] == str(out.resolve())
        text = out.read_text(encoding="utf-8")
        lines = text.strip().splitlines()
        assert lines[0] == "id,account,date,type,symbol,asset_class,quantity,price,amount,currency,fees,note"
        assert len(lines) == 4
        assert ",AAPL," in lines[2] and ",USD,1.5,buy with fee" in lines[2]

        # policy refusal for write
        denied = tmp_path / "denied-out.csv"
        policy = FakePolicy(denied_writes={str(denied.resolve())})
        host2 = make_host(policy=policy, settings={"base_currency": "USD"})
        with host2:
            refused = host2.call_tool(
                "portfolio_transactions",
                {"action": "export_csv", "path": str(denied)},
            )
            assert is_error(refused) and "not allowed" in refused.message
            assert not denied.exists()

    # round-trip into a fresh ledger: same positions/cash
    host3 = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host3:
        result = host3.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(out), "dry_run": False},
        )
        assert result["imported"] == 3
        assert result["created_accounts"] == ["Brokerage"]
        holdings = host3.call_tool("portfolio_holdings", {})
        pos = holdings["positions"][0]
        assert pos["symbol"] == "AAPL" and pos["quantity"] == "2"
        assert pos["cost_basis"] == "302.00"  # 2*150.25 + 1.5
        assert holdings["cash"][0]["amount"] == "710.34"  # 1000 - 302.00 + 12.34


def test_import_with_mapping_override_through_tool(make_host, tmp_path):
    csv_path = _write(
        tmp_path / "custom.csv",
        "When,What,Who,Ticker,Units,Cost,Memo\n"
        f"{Y}-01-05,buy,Brokerage,AAPL,2,12.5,hello\n",
    )
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        mapping = {"date": "When", "type": "What", "account": "Who", "symbol": "Ticker", "quantity": "Units", "price": "Cost", "note": "Memo"}
        preview = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "mapping": mapping},
        )
        assert preview["ok"] is True
        assert preview["columns"]["date"] == "When"
        assert preview["rows"][0]["quantity"] == "2"
        assert preview["rows"][0]["price"] == "12.5"
        assert preview["rows"][0]["note"] == "hello"
        committed = host.call_tool(
            "portfolio_transactions",
            {"action": "import_csv", "path": str(csv_path), "mapping": mapping, "dry_run": False},
        )
        assert committed["imported"] == 1
        tx = host.call_tool("portfolio_transactions", {"action": "list"})["transactions"][0]
        assert tx["symbol"] == "AAPL" and tx["amount"] == "25.00" and tx["note"] == "hello"
