"""Slice 1 (tracer): the SDK tool_execution wrapper swaps a default read_file page of a large CSV
for a structural map, and the data_lens_query tool aggregates records from the middle of the file
with exact Decimal sums (through TestHost/FakeServices)."""
import csv
import json
from decimal import Decimal

from hermes_sdk.middleware import Return
from hermes_sdk.testing import TestHost


def make_csv(path, n=4000):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["trade_id", "symbol", "qty", "fee", "fee_currency", "note"])
        for i in range(n):
            cur = "USD"
            fee = "0.10"
            if i == n // 2:
                cur, fee = "EUR", "9999.99"   # anomaly in the middle of the file
            w.writerow([i, "SYN-%d" % (i % 7), i % 13 + 1, fee, cur, "synthetic filler text " * 3])
    return path


def test_tracer_swap_and_middle_aggregate(env):
    f = make_csv(env.root / "trades.csv")
    svc = env.services()
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        raw_profile = host.call_tool("data_lens_profile", {"path": str(f)})
        assert isinstance(raw_profile, str)
        direct = json.loads(raw_profile)
        assert direct["record_count"] == 4000 and direct["format"] == "csv"

        base = json.dumps({
            "content": "1|trade_id,symbol,qty,fee,fee_currency,note\n",
            "total_lines": 4001,
            "file_size": f.stat().st_size,
            "truncated": True,
        })
        out, calls, forwarded = env.call_middleware(
            svc.to_services(), args={"path": str(f)}, base=base
        )
        assert len(calls) == 1 and calls[0] == {"path": str(f)}
        assert isinstance(out, Return), "large in-root CSV default page should be replaced"
        m = json.loads(out.value)
        assert m["data_lens_map"] is True
        assert m["data_lens"]["record_count"] == 4000
        assert m["data_lens"]["format"] == "csv"
        assert "content" not in m
        assert m["data_lens"]["fingerprint"] == direct["fingerprint"]

        q = host.call_tool("data_lens_query", {
            "path": str(f),
            "group_by": ["fee_currency"],
            "aggregates": [{"fn": "count"}, {"fn": "sum", "field": "fee", "as": "fee_sum"}],
        })
        assert isinstance(q, str)
        parsed = json.loads(q)
        assert parsed["fingerprint"] == m["data_lens"]["fingerprint"]

    got = {g["key"][0]: g for g in parsed["groups"]}
    with open(f, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    exp_eur = sum(Decimal(r["fee"]) for r in rows if r["fee_currency"] == "EUR")
    exp_usd = sum(Decimal(r["fee"]) for r in rows if r["fee_currency"] == "USD")
    assert got["EUR"]["aggregates"]["fee_sum"] == format(exp_eur, "f")
    assert got["USD"]["aggregates"]["fee_sum"] == format(exp_usd, "f")
