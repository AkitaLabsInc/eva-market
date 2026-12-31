"""`eva portfolio` CLI through TestHost: summary, holdings, accounts, snapshot, export."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from hermes_sdk import CliResult

from conftest import FakeHttp, add_account, add_tx

Y = datetime.now(timezone.utc).year
TODAY = datetime.now(timezone.utc).date().isoformat()


def _setup(host):
    add_account(host, "Brokerage", "brokerage", "USD")
    add_tx(host, account="Brokerage", date=f"{Y - 1}-12-01", type="deposit", amount="5000")
    add_tx(host, account="Brokerage", date=f"{Y - 1}-12-10", type="buy", symbol="AAPL", quantity="10", price="100", fees="5")
    add_tx(host, account="Brokerage", date=f"{Y - 1}-12-20", type="sell", symbol="AAPL", quantity="4", price="150", fees="2")
    add_tx(host, account="Brokerage", date=f"{Y}-01-05", type="dividend", symbol="AAPL", amount="10")
    host.call_tool("portfolio_price", {"symbol": "AAPL", "price": "120"})


def test_cli_root_and_accounts(make_host):
    host = make_host(settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        root = host.run_command("portfolio", [])
        assert isinstance(root, CliResult) and root.status == 0
        assert "summary" in root.text and "holdings" in root.text

        add_account(host, "Brokerage", "brokerage", "USD")
        text = host.run_command("portfolio accounts", [])
        assert isinstance(text, CliResult) and text.status == 0
        assert "Brokerage" in text.text and "brokerage" in text.text

        as_json = host.run_command("portfolio accounts", ["--json"])
        data = json.loads(as_json.text)
        assert data["count"] == 1
        assert data["accounts"][0]["name"] == "Brokerage"


def test_cli_summary_and_holdings_json_and_text(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        _setup(host)
        summary = host.run_command("portfolio summary", ["--json"])
        assert isinstance(summary, CliResult) and summary.status == 0
        data = json.loads(summary.text)
        # cash: 5000 - 1005 + 598 + 10 = 4603; position: 6 * 120 = 720
        assert data["total_value"] == "5323.00"
        assert data["positions_value"] == "720.00"
        assert data["cash_value"] == "4603.00"
        assert data["dividend_income_ytd"] == "10.00"
        assert data["realized_pnl"] == "196.00"  # 600-2 - 4*100.5 = 598 - 402
        assert data["unrealized_pnl"] == "117.00"  # 720 - 603

        text = host.run_command("portfolio summary", [])
        assert text.status == 0
        assert "Portfolio summary" in text.text
        assert "Total value" in text.text
        assert "5323.00" in text.text
        assert "Allocation by asset class" in text.text
        assert "Top symbols" in text.text
        assert "AAPL" in text.text

        holdings = host.run_command("portfolio holdings", ["--json"])
        hdata = json.loads(holdings.text)
        assert hdata["positions"][0]["symbol"] == "AAPL"
        assert hdata["positions"][0]["quantity"] == "6"
        assert hdata["positions"][0]["priced_by"] == "manual"
        assert hdata["totals"]["total_value"] == "5323.00"

        htext = host.run_command("portfolio holdings", [])
        assert htext.status == 0
        assert "Holdings" in htext.text and "AAPL" in htext.text
        assert "Totals:" in htext.text

        filtered = host.run_command("portfolio holdings", ["--account", "Brokerage", "--json"])
        assert json.loads(filtered.text)["account"] == "Brokerage"

        eur = host.run_command("portfolio summary", ["--base-currency", "USD", "--json"])
        assert json.loads(eur.text)["base_currency"] == "USD"
        bad_ccy = host.run_command("portfolio summary", ["--base-currency", "US"])
        assert isinstance(bad_ccy, CliResult) and bad_ccy.status == 1
        assert bad_ccy.text.startswith("Error:")

        missing = host.run_command("portfolio holdings", ["--account", "Ghost"])
        assert isinstance(missing, CliResult) and missing.status == 1
        assert "Error:" in missing.text and "not found" in missing.text


def test_cli_snapshot_and_export(make_host, tmp_path):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        _setup(host)
        snap = host.run_command("portfolio snapshot", ["--json"])
        assert isinstance(snap, CliResult) and snap.status == 0
        payload = json.loads(snap.text)
        assert payload["base_currency"] == "USD"
        assert payload["snapshot"]["date"] == TODAY
        assert payload["snapshot"]["total_value"] == "5323.00"

        snap_text = host.run_command("portfolio snapshot", [])
        assert snap_text.status == 0
        assert "Snapshot" in snap_text.text and "5323.00" in snap_text.text

        history = host.run_command("portfolio summary", ["--json"])
        assert json.loads(history.text)["base_currency"] == "USD"

        out = tmp_path / "cli-export.csv"
        exported = host.run_command("portfolio export", [str(out), "--json"])
        assert isinstance(exported, CliResult) and exported.status == 0
        data = json.loads(exported.text)
        assert data["rows"] == 4
        assert out.exists()

        exported_text = host.run_command("portfolio export", [str(tmp_path / "cli-export-2.csv")])
        assert exported_text.status == 0
        assert "Exported 4 transaction(s)" in exported_text.text
