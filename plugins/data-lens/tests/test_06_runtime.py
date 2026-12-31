"""Slice 6: SDK runtime contract (TestHost/FakeServices + tool_execution middleware).

The original file booted Hermes' PluginManager and dispatcher in subprocesses. This port exercises
the same behaviours through the SDK's public TestHost, FakeServices and ``plugin.wrappers``: the
registered ``tool_execution`` wrapper receives ``(ctx, event, next_call)``, calls ``next_call()``
exactly once first, and replaces the result only by returning ``middleware.Return``.
"""
import csv
import json
import os
import threading

import pytest

from hermes_sdk.middleware import Forward, MiddlewareContext, Return, ToolExecution
from hermes_sdk.testing import FakeSession, TestHost

from helpers import write_csv
from test_01_tracer import make_csv


def big_rows(n=3000):
    return [{"id": i, "cur": "EUR" if i == n // 2 else "USD", "fee": "9999.99" if i == n // 2 else "0.10",
             "pad": "synthetic filler text " * 3} for i in range(n)]


def make_all(root, n=3000):
    rows = big_rows(n)
    with open(root / "t.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (root / "t.json").write_text(json.dumps(rows))
    (root / "t.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return rows


def _truncated_base(path, **extra):
    return json.dumps({
        "content": "1|head\n",
        "file_size": path.stat().st_size,
        "total_lines": 1,
        "truncated": True,
        **extra,
    })


@pytest.mark.parametrize("ext", ["csv", "json", "jsonl"])
def test_all_formats_swap_and_middle_record_query(env, ext):
    make_all(env.root)
    f = env.root / ("t." + ext)
    svc = env.services()
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        out, calls, forwarded = env.call_middleware(
            svc.to_services(), args={"path": str(f)}, base=_truncated_base(f)
        )
        assert len(calls) == 1
        assert isinstance(out, Return), f"{ext} default page should be replaced"
        m = json.loads(out.value)
        assert m["data_lens_map"] is True and m["data_lens"]["record_count"] == 3000
        assert "content" not in m
        assert m["data_lens"]["format"] == ext and m["data_lens"]["coverage"] == "full"
        q = host.call_tool("data_lens_query", {
            "path": str(f),
            "where": [{"field": "cur", "op": "eq", "value": "EUR"}],
            "select": ["id", "fee"],
        })
        assert isinstance(q, str)
        q = json.loads(q)
        assert [r["values"] for r in q["rows"]] == [{"id": "1500", "fee": "9999.99"}]     # record in the MIDDLE
        assert q["fingerprint"] == m["data_lens"]["fingerprint"]


def test_pass_through_cases_return_exact_builtin_result(env):
    outside = env.tmp_path / "outside"
    outside.mkdir()
    make_all(env.root)
    make_csv(outside / "o.csv")                                     # large, supported, but outside the roots
    (env.root / "small.csv").write_text("a,b\n1,2\n")
    (env.root / "big.txt").write_text("line of text number one\n" * 20000)
    (env.root / "obj.json").write_text(json.dumps({"rows": big_rows(3000)}))      # unsupported JSON shape, large
    (env.root / "bad.jsonl").write_text("\n".join(json.dumps(r) for r in big_rows(1000)) + "\nnot json\n")
    (env.root / "rel.csv").write_text("x\n")
    t_csv, t_json = env.root / "t.csv", env.root / "t.json"
    cases = {
        "offset_only": ({"path": str(t_csv), "offset": 1}, _truncated_base(t_csv), "read_file"),
        "limit_only": ({"path": str(t_csv), "limit": 200}, _truncated_base(t_csv), "read_file"),
        "offset_limit": ({"path": str(t_json), "offset": 5, "limit": 20}, _truncated_base(t_json), "read_file"),
        "small_file": ({"path": str(env.root / "small.csv")}, _truncated_base(env.root / "small.csv"), "read_file"),
        "other_ext": ({"path": str(env.root / "big.txt")}, _truncated_base(env.root / "big.txt"), "read_file"),
        "outside_root": ({"path": str(outside / "o.csv")}, _truncated_base(outside / "o.csv"), "read_file"),
        "unsupported_json_shape": ({"path": str(env.root / "obj.json")}, _truncated_base(env.root / "obj.json"), "read_file"),
        "invalid_jsonl": ({"path": str(env.root / "bad.jsonl")}, _truncated_base(env.root / "bad.jsonl"), "read_file"),
        "relative_path": ({"path": "rel.csv"}, json.dumps({"content": "x", "truncated": True, "file_size": 100000}), "read_file"),
        "missing": ({"path": str(env.root / "nope.csv")}, json.dumps({"content": "x", "truncated": True, "file_size": 100000}), "read_file"),
        "directory": ({"path": str(env.root)}, json.dumps({"error": "is a directory", "file_size": 100000}), "read_file"),
        "error_result": ({"path": str(t_csv)}, json.dumps({"error": "denied", "content": "c", "truncated": True, "file_size": 100000}), "read_file"),
        "dedup_stub": ({"path": str(t_csv)}, json.dumps({"status": "unchanged", "dedup": True, "content_returned": False}), "read_file"),
        "binary": ({"path": str(t_csv)}, json.dumps({"content": "", "truncated": True, "is_binary": True, "file_size": 100000}), "read_file"),
        "not_truncated": ({"path": str(t_csv)}, json.dumps({"content": "c", "truncated": False, "file_size": 100000}), "read_file"),
        "other_tool": ({"path": str(t_csv)}, _truncated_base(t_csv), "not_read_file"),
    }
    svc = env.services()
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        for name, (args, base, tool) in cases.items():
            out, calls, forwarded = env.call_middleware(
                svc.to_services(), args=args, base=base, tool_name=tool
            )
            assert len(calls) == 1, name
            assert out is forwarded, f"{name} must return the downstream result unchanged"


def test_explicit_pagination_after_map_returns_raw_lines(env):
    make_all(env.root)
    f = env.root / "t.csv"
    svc = env.services()
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        first, calls, _ = env.call_middleware(
            svc.to_services(), args={"path": str(f)}, base=_truncated_base(f)
        )
        assert isinstance(first, Return) and first.value.startswith('{"data_lens_map":true')
        again, calls2, fwd2 = env.call_middleware(
            svc.to_services(), args={"path": str(f)},
            base=json.dumps({"status": "unchanged", "dedup": True, "content_returned": False}),
        )
        assert again is fwd2 and calls2 and len(calls2) == 1     # built-in dedup stub passes through unchanged
        raw_base = json.dumps({"content": "1|id,cur,fee,pad\n2|0,USD,0.10,pad\n", "truncated": False, "file_size": f.stat().st_size})
        raw, calls3, fwd3 = env.call_middleware(
            svc.to_services(), args={"path": str(f), "offset": 1, "limit": 5}, base=raw_base
        )
        assert raw is fwd3 and calls3 and len(calls3) == 1
        raw_json = json.loads(raw.value)
        assert raw_json["content"].startswith("1|id,cur,fee,pad") and "data_lens" not in raw_json


def test_refused_or_failed_builtin_read_is_unchanged_and_plugin_never_opens_it(env, monkeypatch):
    make_all(env.root)
    locked = env.root / "locked.csv"
    locked.write_bytes((env.root / "t.csv").read_bytes())
    opened = []
    real_open = os.open

    def spy(path, *a, **k):
        opened.append(str(path))
        return real_open(path, *a, **k)

    monkeypatch.setattr(env.L.source.os, "open", spy)
    svc = env.services()
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        base = json.dumps({"error": "permission denied", "success": False, "content": "", "file_size": locked.stat().st_size})
        out, calls, forwarded = env.call_middleware(
            svc.to_services(), args={"path": str(locked)}, base=base
        )
        assert out is forwarded and len(calls) == 1
        assert [p for p in opened if "locked.csv" in p] == []      # plugin did not touch a failed built-in read


def test_denied_eva_internal_path_returns_builtin_error_and_plugin_refuses(env):
    from helpers import write_csv

    home = env.profile_home
    home.mkdir(parents=True, exist_ok=True)
    p = write_csv(home / "catalog.csv", ["a", "b"], [["1", "2"]] * 400)
    base = json.dumps({"error": "Cannot read internal Eva cache"})
    svc = env.services(roots=[env.root, home])      # deliberately wide: the profile home itself is a root
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        out, calls, forwarded = env.call_middleware(
            svc.to_services(), args={"path": str(p)}, base=base
        )
        assert out is forwarded and "internal Eva cache" in json.loads(out.value)["error"]   # built-in refusal wins; no map
        r = host.call_tool("data_lens_profile", {"path": str(p)})
        assert r.details["code"] == "path_not_permitted"


def test_middleware_calls_next_once_and_tools_identity_untouched(env):
    make_all(env.root)
    f = env.root / "t.csv"
    svc = env.services()
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        assert sorted(t.name for t in env.L.pkg.plugin.tools) == ["data_lens_profile", "data_lens_query"]
        assert {t.toolset for t in env.L.pkg.plugin.tools} == {"file"}
        wrappers = [w for w in env.L.pkg.plugin.wrappers if w.target.name == "tool_execution"]
        assert len(wrappers) == 1
        args = {"path": str(f)}
        snapshot = dict(args)
        out, calls, forwarded = env.call_middleware(
            svc.to_services(), args=args, base=_truncated_base(f)
        )
        assert len(calls) == 1 and calls[0] == snapshot and args == snapshot
        assert isinstance(out, Return) and out.value.startswith('{"data_lens_map":true')


def test_agent_loop_composition_runs_middleware_once(env):
    """Two sequential wrapper invocations: the first replaces, the second passes through; no state leaks."""
    make_all(env.root)
    f = env.root / "t.jsonl"
    svc = env.services()
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        first, calls, _ = env.call_middleware(svc.to_services(), args={"path": str(f)}, base=_truncated_base(f))
        assert len(calls) == 1 and isinstance(first, Return)
        small_base = json.dumps({"content": "c", "truncated": False, "file_size": f.stat().st_size})
        second, calls2, fwd2 = env.call_middleware(svc.to_services(), args={"path": str(f)}, base=small_base)
        assert len(calls2) == 1 and second is fwd2


def test_parallel_dispatch_from_threads(env):
    make_all(env.root)
    outs, errs = [], []

    def work(i):
        try:
            ext = ["csv", "json", "jsonl"][i % 3]
            p = env.root / ("t." + ext)
            q = env.query(p, group_by=["cur"], aggregates=[{"fn": "sum", "field": "fee", "as": "s"}])
            outs.append((ext, q["record_count"], {g["key"][0]: g["aggregates"]["s"] for g in q["groups"]}))
        except Exception as e:   # pragma: no cover
            errs.append(repr(e))

    ts = [threading.Thread(target=work, args=(i,)) for i in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errs == [] and len(outs) == 12
    assert all(n == 3000 and s == {"EUR": "9999.99", "USD": "299.90"} for _e, n, s in outs)


def test_config_driven_settings_and_default_is_inert(env):
    make_all(env.root)
    f = env.root / "t.csv"
    base = _truncated_base(f)

    # default: no roots
    with env.open_host(roots=[]) as (host, svc):
        qa = host.call_tool("data_lens_query", {"path": str(f), "aggregates": [{"fn": "count"}]})
        assert qa.details["code"] == "roots_not_configured"
        out, calls, fwd = env.call_middleware(svc.to_services(), args={"path": str(f)}, base=base)
        assert out is fwd and len(calls) == 1

    # host_local not opted in
    with env.open_host(host_local=False) as (host, svc):
        out, calls, fwd = env.call_middleware(svc.to_services(), args={"path": str(f)}, base=base)
        assert out is fwd
        r = host.call_tool("data_lens_profile", {"path": str(f)})
        assert r.details["code"] == "host_local_not_enabled"

    # interception off; tools still work
    with env.open_host(settings={"intercept_read_file": False}) as (host, svc):
        out, calls, fwd = env.call_middleware(svc.to_services(), args={"path": str(f)}, base=base)
        assert out is fwd
        prof = host.call_tool("data_lens_profile", {"path": str(f)})
        assert isinstance(prof, str) and json.loads(prof)["record_count"] == 3000

    # row bound: map is disabled and the query tool reports the bound
    with env.open_host(limits={"max_rows": 100}) as (host, svc):
        out, calls, fwd = env.call_middleware(svc.to_services(), args={"path": str(f)}, base=base)
        assert out is fwd
        qd = host.call_tool("data_lens_query", {"path": str(f), "aggregates": [{"fn": "count"}]})
        assert qd.details["code"] == "row_limit_exceeded"

    # below the configured min_bytes
    with env.open_host(limits={"min_bytes": 10**9}) as (host, svc):
        out, calls, fwd = env.call_middleware(svc.to_services(), args={"path": str(f)}, base=base)
        assert out is fwd


def test_unit_middleware_contract_with_counting_next_call(L, env, monkeypatch):
    """SDK middleware invocation: next_call exactly once, no argument replacement, any plugin-side
    exception returns the downstream Forward itself, and a downstream exception propagates."""
    p = env.root / "t.csv"
    rows = [[str(i), "x" * 40] for i in range(6000)]
    write_csv(p, ["id", "pad"], rows)
    size = p.stat().st_size
    base = json.dumps({"content": "1|id,pad\n", "total_lines": 6001, "file_size": size, "truncated": True})
    cases = [
        ("ok", {"path": str(p)}, base, "read_file", True),
        ("other_tool", {"path": str(p)}, base, "other", False),
        ("explicit_offset", {"path": str(p), "offset": 1}, base, "read_file", False),
        ("error_result", {"path": str(p)}, json.dumps({"error": "x", "content": "c", "truncated": True, "file_size": size}), "read_file", False),
        ("dedup_stub", {"path": str(p)}, json.dumps({"status": "unchanged", "dedup": True, "content_returned": False}), "read_file", False),
        ("binary", {"path": str(p)}, json.dumps({"content": "", "truncated": True, "is_binary": True, "file_size": size}), "read_file", False),
        ("not_truncated", {"path": str(p)}, json.dumps({"content": "c", "truncated": False, "file_size": size}), "read_file", False),
        ("size_mismatch", {"path": str(p)}, json.dumps({"content": "c", "truncated": True, "file_size": size + 1}), "read_file", False),
        ("not_json", {"path": str(p)}, "plain text", "read_file", False),
        ("non_str", {"path": str(p)}, {"content": "x"}, "read_file", False),
    ]
    svc = env.services()
    with TestHost(L.pkg.plugin, services=svc, plugin_id="data-lens") as host:
        for name, args, result, tool, expect_map in cases:
            snapshot = args.copy() if isinstance(args, dict) else args
            out, calls, forwarded = env.call_middleware(
                svc.to_services(), args=args, base=result, tool_name=tool
            )
            assert len(calls) == 1, name
            assert (isinstance(out, Return) and isinstance(out.value, str)
                    and out.value.startswith('{"data_lens_map"')) is expect_map, name
            if not expect_map:
                assert out is forwarded, name
            assert args == snapshot, name

        # non-mapping args (outside ToolExecution's typed payload) also pass through unchanged
        from types import SimpleNamespace
        bad_ctx = SimpleNamespace(services=svc.to_services())
        bad_event = SimpleNamespace(tool_name="read_file", args="weird")
        bad_forward = Forward(base)
        bad_out = L.middleware.read_file_middleware(bad_ctx, bad_event, lambda: bad_forward)
        assert bad_out is bad_forward

        # plugin-side failure (settings reader explodes) => downstream Forward returned untouched
        with monkeypatch.context() as patch:
            patch.setattr(L.middleware, "load_settings", lambda _services: (_ for _ in ()).throw(RuntimeError("boom")))
            out, calls, forwarded = env.call_middleware(svc.to_services(), args={"path": str(p)}, base=base)
            assert out is forwarded and len(calls) == 1

        # a downstream exception is NOT swallowed (the chain owns that semantics)
        wrapper = L.pkg.plugin.wrappers[0]
        ctx = MiddlewareContext("data-lens", FakeSession("s1").to_session_service(), svc.to_services())
        event = ToolExecution(tool_name="read_file", args={"path": str(p)}, original_args={"path": str(p)})

        def raising():
            raise ValueError("downstream")

        with pytest.raises(ValueError):
            wrapper.callback(ctx, event, raising)
