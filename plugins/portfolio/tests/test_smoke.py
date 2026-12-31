"""Smoke test: package imports, tools register, first account can be added."""

from __future__ import annotations


def test_plugin_registers_six_tools(plugin_module):
    names = sorted(tool.name for tool in plugin_module.plugin.tools)
    assert names == [
        "portfolio_accounts",
        "portfolio_history",
        "portfolio_holdings",
        "portfolio_price",
        "portfolio_summary",
        "portfolio_transactions",
    ]
    assert all(tool.toolset == "portfolio" for tool in plugin_module.plugin.tools)


def test_accounts_add_and_list(make_host):
    host = make_host(settings={"base_currency": "USD"})
    with host:
        added = host.call_tool(
            "portfolio_accounts",
            {"action": "add", "name": "Brokerage", "kind": "brokerage"},
        )
        assert added["account"]["name"] == "Brokerage"
        assert added["account"]["currency"] == "USD"
        listed = host.call_tool("portfolio_accounts", {"action": "list"})
        assert listed["count"] == 1
