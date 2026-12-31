"""Offline tests for the PDF Shrink Eva SDK plugin.

Uses the SDK's TestHost/FakeServices and stubs the pikepdf-backed engine calls:
no PDF wheels, no network, no subprocesses. Pure engine helpers are exercised for
real, including the lazy pikepdf import failing as MissingDependency.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy, FakeRedaction, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "pdf-shrink"


def _plugin():
    name = "eva_pdf_shrink_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _host(tmp_path, *, policy=None, redaction=None):
    services = FakeServices(
        profile_home=tmp_path,
        profile="default",
        policy=policy,
        redaction=redaction,
    )
    module = _plugin()
    return module, services, TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


def _make_pdf(path: Path, size: int = 4096) -> Path:
    """A file that passes the %PDF header check; the engine is stubbed."""
    header = b"%PDF-1.7\n% PDF Shrink test input\n"
    path.write_bytes(header + b"0" * max(0, size - len(header)))
    return path


def _engine():
    return _plugin().tools._engine()


def _inspection(engine_mod, *, total=5_000_000, image_bytes=4_000_000, pages=2):
    record = engine_mod.ImageRecord(
        key=("mem", 1),
        raw_bytes=image_bytes,
        width=1400,
        height=1900,
        filter_names=("/DCTDecode",),
        bits=8,
        colorspace="/DeviceRGB",
        display_pt=(595.0, 842.0),
        pages=[0, 1],
        mode="RGB",
    )
    return engine_mod.Inspection(
        path=Path("scan.pdf"),
        bytes=total,
        pages=pages,
        pdf_version="1.7",
        encrypted=False,
        linearized=False,
        has_xmp=False,
        attachments=0,
        attachment_bytes=0,
        images={record.key: record},
        fonts=0,
        image_bytes=image_bytes,
        elapsed=0.02,
    )


def _attempt(engine_mod, path: Path, *, preset_index=2, size=1_600_000, downsampled=1, skipped=0):
    return engine_mod.Attempt(
        preset=engine_mod.PRESETS[preset_index],
        path=path,
        bytes=size,
        images_downsampled=downsampled,
        images_skipped=skipped,
        image_bytes_saved=100_000,
        seconds=0.1,
    )


def _result(
    engine_mod,
    *,
    source: Path,
    output: Path | None,
    reason: str = "fits",
    ok: bool = True,
    source_bytes: int = 5_000_000,
    output_bytes: int = 1_600_000,
    target_bytes: int = 1_000_000,
    chosen=None,
    floor=None,
    verification=None,
    inspection=None,
    source_untouched: bool = True,
    aggressive: bool = False,
    drop_attachments: bool = False,
    pages: int = 2,
):
    if chosen is None and ok:
        chosen = _attempt(engine_mod, output or source, size=output_bytes)
    if verification is None:
        verification = {
            "ok": True,
            "opens": True,
            "pages": pages,
            "pages_equal": True,
            "blank_pages": 0,
            "syntax_errors": 0,
            "attachments": 0,
        }
    attempts = [chosen] if chosen is not None else []
    return engine_mod.ShrinkResult(
        ok=ok,
        reason=reason,
        source=source,
        source_bytes=source_bytes,
        source_sha256="a" * 64,
        target_bytes=target_bytes,
        output=output,
        output_bytes=output_bytes,
        chosen=chosen,
        attempts=attempts,
        floor=floor,
        pages=pages,
        verified=bool(verification.get("ok")),
        verification=verification,
        drop_attachments=drop_attachments,
        seconds=0.4,
        inspection=inspection,
        source_untouched=source_untouched,
        aggressive=aggressive,
    )


# ── registration and schemas ──────────────────────────────────────────────────


def test_declares_two_tools_in_pdf_toolset_and_bundled_skill():
    module = _plugin()
    assert [tool.name for tool in module.plugin.tools] == ["pdf_shrink", "pdf_inspect"]
    assert {tool.toolset for tool in module.plugin.tools} == {"pdf"}
    assert module.plugin.declarations()["provides_tools"] == ["pdf_inspect", "pdf_shrink"]
    skills = [ext for ext in module.plugin.extensions if type(ext).__name__ == "Skill"]
    assert [skill.name for skill in skills] == ["pdf-shrink"]
    assert skills[0].resolve(ROOT).is_file()


def test_tool_schemas_match_the_old_json_schemas():
    module = _plugin()
    tools = {tool.name: tool for tool in module.plugin.tools}
    shrink = tools["pdf_shrink"].schema["parameters"]
    assert set(shrink["properties"]) == {
        "path", "target_size", "output_path", "aggressive", "drop_attachments", "show_preview",
    }
    assert set(shrink["required"]) == {"path", "target_size"}
    shrink_doc = " ".join(tools["pdf_shrink"].description.split())
    assert "never modifies the original" in shrink_doc
    inspect = tools["pdf_inspect"].schema["parameters"]
    assert set(inspect["properties"]) == {"path"}
    assert set(inspect["required"]) == {"path"}
    inspect_doc = " ".join(tools["pdf_inspect"].description.split())
    assert "without changing anything" in inspect_doc


def test_missing_required_arguments_are_refused_by_schema(tmp_path):
    _module, _services, host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("pdf_shrink", {"target_size": "2 MB"})
        with pytest.raises(ArgumentError):
            host.call_tool("pdf_inspect", {})


def test_unknown_extra_keys_are_ignored(tmp_path, monkeypatch):
    module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")
    monkeypatch.setattr(engine_mod, "inspect_pdf", lambda path: _inspection(engine_mod))
    with host:
        out = host.call_tool("pdf_inspect", {"path": str(source), "bogus": "ignored"})
    assert out["ok"] is True and out["status"] == "inspected"


# ── lazy engine / pure helpers ────────────────────────────────────────────────


def test_engine_imports_without_pikepdf_and_reports_it_lazily(tmp_path, monkeypatch):
    engine_mod = _engine()
    assert engine_mod.parse_size("2 MB") == 2_000_000
    monkeypatch.setattr(engine_mod, "_PIKEPDF", None)
    monkeypatch.setitem(sys.modules, "pikepdf", None)
    with pytest.raises(engine_mod.MissingDependency) as info:
        engine_mod.inspect_pdf(_make_pdf(tmp_path / "scan.pdf"))
    assert info.value.module == "pikepdf"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2 MB", 2_000_000),
        ("2mb", 2_000_000),
        ("1.5 MB", 1_500_000),
        ("500 KB", 500_000),
        ("500kb", 500_000),
        ("2 MiB", 2 * 1024**2),
        ("950000", 950_000),
        ("1,200 KB", 1_200_000),
        (2048, 2048),
    ],
)
def test_parse_size_accepts(text, expected):
    assert _engine().parse_size(text) == expected


@pytest.mark.parametrize("text", ["", "MB", "two megabytes", "2 XB", 0, -5])
def test_parse_size_rejects(text):
    with pytest.raises(ValueError):
        _engine().parse_size(text)


def test_human_size_is_decimal():
    engine_mod = _engine()
    assert engine_mod.human_size(2_000_000) == "2 MB"
    assert engine_mod.human_size(1_690_000) == "1.69 MB"
    assert engine_mod.human_size(950) == "950 B"


def test_destination_refusal_requires_pdf_extension(tmp_path):
    engine_mod = _engine()
    refusal = engine_mod.destination_refusal(tmp_path / "notes.txt")
    assert refusal is not None and ".pdf" in refusal
    assert engine_mod.destination_refusal(tmp_path / "out.pdf") is None


def test_destination_refusal_uses_write_check_and_fails_closed(tmp_path):
    engine_mod = _engine()
    destination = tmp_path / "out.pdf"
    refusal = engine_mod.destination_refusal(
        destination, write_check=lambda path: "Write denied: protected"
    )
    assert refusal is not None and "does not allow" in refusal
    assert "Write denied: protected" in refusal

    def explode(path):
        raise RuntimeError("policy unavailable")

    refusal = engine_mod.destination_refusal(destination, write_check=explode)
    assert refusal is not None and "does not allow" in refusal


def test_should_deliver_rules():
    engine_mod = _engine()
    assert engine_mod._should_deliver(True, 999, 1_000)
    assert not engine_mod._should_deliver(False, 999, 1_000)
    assert engine_mod._should_deliver(False, 980, 1_000)


def test_default_destination_never_collides(tmp_path):
    engine_mod = _engine()
    source = tmp_path / "doc.pdf"
    (tmp_path / "doc-compressed.pdf").write_bytes(b"placeholder")
    assert engine_mod._default_destination(source).name == "doc-compressed-2.pdf"


def test_suggested_target_is_reachable():
    tools = _plugin().tools
    assert tools._suggest_target(1_132_128, 1_133_080) is None
    text = tools._suggest_target(1_693_542, 29_131_000)
    assert text is not None
    assert 1_693_542 <= _engine().parse_size(text) < 29_131_000


# ── pdf_inspect ───────────────────────────────────────────────────────────────


def test_inspect_returns_the_structured_report(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")
    monkeypatch.setattr(engine_mod, "inspect_pdf", lambda path: _inspection(engine_mod))
    with host:
        out = host.call_tool("pdf_inspect", {"path": str(source)})
    assert out["ok"] is True
    assert out["status"] == "inspected"
    assert out["images"]["count"] == 1
    assert out["verdict"] == "images_dominate"
    assert out["message"]
    assert out["reclaimable"]["bytes"] == 4_000_000


@pytest.mark.parametrize("kind", ["missing", "not_pdf"])
def test_inspect_rejects_bad_inputs(tmp_path, kind):
    _module, _services, host = _host(tmp_path)
    if kind == "missing":
        target = tmp_path / "nope.pdf"
    else:
        target = tmp_path / "notes.pdf"
        target.write_text("hello")
    with host:
        out = host.call_tool("pdf_inspect", {"path": str(target)})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "not_a_pdf"
    assert out.details["path"] == str(target.resolve())


def test_inspect_refuses_a_path_the_read_policy_denies(tmp_path):
    source = _make_pdf(tmp_path / "private.pdf")
    policy = FakePolicy(denied_reads={str(source.resolve())})
    _module, _services, host = _host(tmp_path, policy=policy)
    with host:
        out = host.call_tool("pdf_inspect", {"path": str(source)})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "read_not_allowed"
    assert "refuses to read" in out.message


def test_inspect_maps_password_and_missing_dependency_errors(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")

    class PasswordError(Exception):
        pass

    def locked(path):
        raise PasswordError("password required")

    monkeypatch.setattr(engine_mod, "inspect_pdf", locked)
    with host:
        locked_out = host.call_tool("pdf_inspect", {"path": str(source)})
        assert isinstance(locked_out, ToolError)
        assert locked_out.details["status"] == "password_protected"

        def missing(path):
            raise engine_mod.MissingDependency("pikepdf")

        monkeypatch.setattr(engine_mod, "inspect_pdf", missing)
        missing_out = host.call_tool("pdf_inspect", {"path": str(source)})
    assert isinstance(missing_out, ToolError)
    assert missing_out.details["status"] == "missing_dependency"
    assert missing_out.details["missing"] == "pikepdf"
    assert "eva plugins install pdf-shrink --force" in missing_out.message


# ── pdf_shrink: inputs and policy ─────────────────────────────────────────────


def test_shrink_input_errors_never_run_the_engine(tmp_path, monkeypatch):
    module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")

    def explode(*args, **kwargs):
        raise AssertionError("the shrink engine must not run")

    monkeypatch.setattr(engine_mod, "shrink_to_target", explode)
    with host:
        bad_size = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "two megs"})
        same = host.call_tool(
            "pdf_shrink",
            {"path": str(source), "target_size": "2 MB", "output_path": str(source)},
        )
        non_pdf = host.call_tool(
            "pdf_shrink",
            {"path": str(source), "target_size": "2 MB", "output_path": str(tmp_path / "notes.txt")},
        )
        missing = host.call_tool("pdf_shrink", {"path": str(tmp_path / "nope.pdf"), "target_size": "2 MB"})
    assert bad_size.details["status"] == "bad_size"
    assert same.details["status"] == "bad_request"
    assert non_pdf.details["status"] == "destination_not_writable"
    assert ".pdf" in non_pdf.message
    assert missing.details["status"] == "not_a_pdf"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["scan.pdf"]


def test_shrink_refuses_a_path_the_read_policy_denies(tmp_path, monkeypatch):
    source = _make_pdf(tmp_path / "private.pdf")
    policy = FakePolicy(denied_reads={str(source.resolve())})
    module, _services, host = _host(tmp_path, policy=policy)
    engine_mod = _engine()

    def explode(*args, **kwargs):
        raise AssertionError("the shrink engine must not run")

    monkeypatch.setattr(engine_mod, "shrink_to_target", explode)
    with host:
        out = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "500 KB"})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "read_not_allowed"


def test_shrink_refuses_a_destination_the_write_policy_denies(tmp_path, monkeypatch):
    source = _make_pdf(tmp_path / "scan.pdf")
    destination = tmp_path / "denied" / "copy.pdf"
    destination.parent.mkdir()
    policy = FakePolicy(denied_writes={str(destination.resolve())})
    module, _services, host = _host(tmp_path, policy=policy)
    engine_mod = _engine()

    def explode(*args, **kwargs):
        raise AssertionError("the shrink engine must not run")

    monkeypatch.setattr(engine_mod, "shrink_to_target", explode)
    with host:
        out = host.call_tool(
            "pdf_shrink",
            {"path": str(source), "target_size": "500 KB", "output_path": str(destination), "show_preview": False},
        )
    assert isinstance(out, ToolError)
    assert out.details["status"] == "destination_not_writable"
    assert "does not allow" in out.message
    assert "Write denied" in out.message
    assert list(destination.parent.iterdir()) == []


def test_shrink_write_policy_failure_refuses_closed(tmp_path, monkeypatch):
    source = _make_pdf(tmp_path / "scan.pdf")
    destination = tmp_path / "copy.pdf"
    policy = FakePolicy()
    module, _services, host = _host(tmp_path, policy=policy)
    engine_mod = _engine()

    def explode(*args, **kwargs):
        raise AssertionError("the shrink engine must not run")

    monkeypatch.setattr(engine_mod, "shrink_to_target", explode)

    def broken(path):
        raise RuntimeError("policy unavailable")

    monkeypatch.setattr(policy, "check_write", broken)
    with host:
        out = host.call_tool(
            "pdf_shrink",
            {"path": str(source), "target_size": "500 KB", "output_path": str(destination), "show_preview": False},
        )
    assert isinstance(out, ToolError)
    assert out.details["status"] == "destination_not_writable"
    assert "does not allow" in out.message
    assert not destination.exists()


# ── pdf_shrink: reports and preview ───────────────────────────────────────────


def test_shrink_success_payload_and_engine_kwargs(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")
    output = tmp_path / "scan-compressed.pdf"
    calls = {}

    def fake_shrink(path, target_bytes, **kwargs):
        calls["path"] = path
        calls["target_bytes"] = target_bytes
        calls.update(kwargs)
        output.write_bytes(b"%PDF-1.7\n%fake")
        return _result(engine_mod, source=source.resolve(), output=output, output_bytes=20_000, target_bytes=target_bytes, source_bytes=40_000)

    monkeypatch.setattr(engine_mod, "shrink_to_target", fake_shrink)
    with host:
        out = host.call_tool(
            "pdf_shrink",
            {"path": str(source), "target_size": "20 KB", "show_preview": False, "unexpected": 1},
        )
        policy_refusal = calls["write_check"](output)
    assert out["ok"] is True
    assert out["status"] == "fits"
    assert out["output"]["path"] == str(output)
    assert out["output"]["fits"] is True
    assert out["original"]["untouched"] is True
    assert out["verified"]["page_count_matches"] is True
    assert "→" in out["message"]
    assert "Original untouched" in out["message"]
    assert "preview_image" not in out
    assert calls["path"] == source.resolve()
    assert calls["target_bytes"] == 20_000
    assert calls["destination"] is None
    assert calls["aggressive"] is False
    assert calls["drop_attachments"] is False
    assert policy_refusal is None


def test_shrink_string_flags_are_parsed(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")
    output = tmp_path / "out.pdf"
    calls = {}

    def fake_shrink(path, target_bytes, **kwargs):
        calls.update(kwargs)
        output.write_bytes(b"%PDF-1.7\n%fake")
        return _result(engine_mod, source=source.resolve(), output=output, output_bytes=20_000, target_bytes=target_bytes, source_bytes=40_000, aggressive=True, drop_attachments=True)

    monkeypatch.setattr(engine_mod, "shrink_to_target", fake_shrink)
    with host:
        out = host.call_tool(
            "pdf_shrink",
            {
                "path": str(source),
                "target_size": "20 KB",
                "aggressive": "true",
                "drop_attachments": "yes",
                "show_preview": "false",
            },
        )
    assert calls["aggressive"] is True
    assert calls["drop_attachments"] is True
    assert "preview_image" not in out


def test_shrink_preview_lands_in_the_media_folder(tmp_path, monkeypatch):
    module, services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")
    output = tmp_path / "compressed.pdf"
    seen = {}

    class FakePreview:
        @staticmethod
        def available():
            return True

        @staticmethod
        def comparison_sheet(original, compressed, sheet_path, **kwargs):
            seen["caption"] = kwargs.get("caption")
            seen["sheet_path"] = Path(sheet_path)
            Path(sheet_path).parent.mkdir(parents=True, exist_ok=True)
            Path(sheet_path).write_bytes(b"\xff\xd8\xff")
            return Path(sheet_path)

    monkeypatch.setattr(module.tools, "_preview", lambda: FakePreview)
    monkeypatch.setattr(
        engine_mod,
        "shrink_to_target",
        lambda path, target_bytes, **kwargs: (
            output.write_bytes(b"%PDF-1.7\n%fake"),
            _result(engine_mod, source=source.resolve(), output=output, output_bytes=20_000, target_bytes=target_bytes, source_bytes=40_000),
        )[1],
    )
    with host:
        out = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "20 KB"})
        preview = Path(out["preview_image"])
        assert preview.is_file()
        assert preview.name == "scan-compressed.jpg"
        assert preview.parent == services.media_dir("images")
        assert seen["caption"] == "2 pages · 160 DPI / JPEG quality 74"


def test_shrink_target_unreachable_returns_the_honest_report(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")
    output = tmp_path / "floor.pdf"
    inspection = _inspection(engine_mod)
    floor = _attempt(engine_mod, output, preset_index=5, size=1_600_000)

    def fake_shrink(path, target_bytes, **kwargs):
        output.write_bytes(b"%PDF-1.7\n%floor")
        return _result(
            engine_mod,
            source=source.resolve(),
            output=output,
            reason="target_unreachable",
            ok=False,
            source_bytes=5_000_000,
            output_bytes=1_600_000,
            target_bytes=target_bytes,
            chosen=floor,
            floor=floor,
            inspection=inspection,
        )

    monkeypatch.setattr(engine_mod, "shrink_to_target", fake_shrink)
    with host:
        out = host.call_tool(
            "pdf_shrink",
            {"path": str(source), "target_size": "1 MB", "show_preview": False},
        )
    assert isinstance(out, dict)
    assert out["ok"] is False
    assert out["status"] == "target_unreachable"
    assert out["smallest_safe"]["size"] == "1.6 MB"
    assert out["output"]["path"] == str(output)
    assert out["suggestions"]
    assert out["message"].startswith("I could not get this under")


def test_shrink_no_gain_report_writes_nothing(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")
    inspection = _inspection(engine_mod)
    chosen = _attempt(engine_mod, source, preset_index=0, size=5_000_000, downsampled=0)

    monkeypatch.setattr(
        engine_mod,
        "shrink_to_target",
        lambda path, target_bytes, **kwargs: _result(
            engine_mod,
            source=source.resolve(),
            output=None,
            reason="target_unreachable",
            ok=False,
            source_bytes=5_000_000,
            output_bytes=5_000_000,
            target_bytes=target_bytes,
            chosen=chosen,
            floor=chosen,
            inspection=inspection,
        ),
    )
    with host:
        out = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "1 MB", "show_preview": False})
    assert out["ok"] is False
    assert out["status"] == "no_gain"
    assert out["output"] is None
    assert "Every safe setting came out at or above the original size" in out["message"]
    assert out["suggestions"][0] == "Check what is inside with pdf_inspect."


def test_shrink_verification_failed_and_source_changed_reports(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")
    floor = _attempt(engine_mod, source, size=1_600_000)

    monkeypatch.setattr(
        engine_mod,
        "shrink_to_target",
        lambda path, target_bytes, **kwargs: _result(
            engine_mod,
            source=source.resolve(),
            output=None,
            reason="verification_failed",
            ok=False,
            chosen=floor,
            floor=floor,
            verification={
                "ok": False,
                "opens": True,
                "pages": 1,
                "pages_equal": False,
                "blank_pages": 0,
                "syntax_errors": 0,
            },
        ),
    )
    with host:
        failed = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "1 MB", "show_preview": False})
        assert failed["ok"] is False
        assert failed["status"] == "verification_failed"
        assert failed["output"] is None
        assert "failed the re-open check" in failed["message"]
        assert "The original is untouched" in failed["message"]

        output = tmp_path / "changed.pdf"
        output.write_bytes(b"%PDF-1.7\n%copy")
        monkeypatch.setattr(
            engine_mod,
            "shrink_to_target",
            lambda path, target_bytes, **kwargs: _result(
                engine_mod,
                source=source.resolve(),
                output=output,
                reason="source_changed",
                ok=False,
                source_untouched=False,
                chosen=floor,
            ),
        )
        changed = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "1 MB", "show_preview": False})
    assert changed["ok"] is False
    assert changed["status"] == "source_changed"
    assert changed["original"]["untouched"] is False
    assert "cannot claim" in changed["message"]
    assert "Original untouched" not in changed["message"]


def test_shrink_already_small_enough_report(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "small.pdf", size=2_000)
    monkeypatch.setattr(
        engine_mod,
        "shrink_to_target",
        lambda path, target_bytes, **kwargs: _result(
            engine_mod,
            source=source.resolve(),
            output=source.resolve(),
            reason="already_small_enough",
            ok=True,
            source_bytes=2_000,
            output_bytes=2_000,
            target_bytes=target_bytes,
            chosen=None,
        ),
    )
    with host:
        out = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "2 MB"})
    assert out["ok"] is True
    assert out["status"] == "already_small_enough"
    assert out["output"] is None
    assert out["message"].startswith("Already")


@pytest.mark.parametrize(
    "exc_kind,status,expected_text",
    [
        ("DestinationExists", "destination_exists", "Choose a different output name"),
        ("DestinationNotWritable", "destination_not_writable", "Nothing was written"),
        ("SourceOverwrite", "bad_request", "never overwrites"),
        ("PasswordError", "password_protected", "password-protected"),
        ("PdfError", "unreadable", "looks damaged"),
        ("RuntimeError", "failed", "failed"),
    ],
)
def test_shrink_engine_exceptions_map_to_tool_errors(tmp_path, monkeypatch, exc_kind, status, expected_text):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")

    class DestinationExists(engine_mod.DestinationExists):
        pass

    class DestinationNotWritable(engine_mod.DestinationNotWritable):
        pass

    class SourceOverwrite(engine_mod.SourceOverwrite):
        pass

    class PasswordError(Exception):
        pass

    class PdfError(Exception):
        pass

    error_type = {
        "DestinationExists": DestinationExists,
        "DestinationNotWritable": DestinationNotWritable,
        "SourceOverwrite": SourceOverwrite,
        "PasswordError": PasswordError,
        "PdfError": PdfError,
        "RuntimeError": RuntimeError,
    }[exc_kind]

    def explode(*args, **kwargs):
        raise error_type("boom")

    monkeypatch.setattr(engine_mod, "shrink_to_target", explode)
    with host:
        out = host.call_tool(
            "pdf_shrink",
            {
                "path": str(source),
                "target_size": "1 MB",
                "output_path": str(tmp_path / "out.pdf"),
                "show_preview": False,
            },
        )
    assert isinstance(out, ToolError)
    assert out.details["status"] == status
    assert expected_text in out.message


def test_shrink_missing_dependency_maps_to_tool_error(tmp_path, monkeypatch):
    _module, _services, host = _host(tmp_path)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")

    def explode(*args, **kwargs):
        raise engine_mod.MissingDependency("pikepdf")

    monkeypatch.setattr(engine_mod, "shrink_to_target", explode)
    with host:
        out = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "1 MB"})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "missing_dependency"
    assert out.details["missing"] == "pikepdf"


def test_error_messages_are_redacted(tmp_path, monkeypatch):
    redaction = FakeRedaction(secrets=["hunter2-secret"])
    _module, _services, host = _host(tmp_path, redaction=redaction)
    engine_mod = _engine()
    source = _make_pdf(tmp_path / "scan.pdf")

    def explode(*args, **kwargs):
        raise RuntimeError("failed while reading hunter2-secret")

    monkeypatch.setattr(engine_mod, "shrink_to_target", explode)
    with host:
        out = host.call_tool("pdf_shrink", {"path": str(source), "target_size": "1 MB"})
    assert isinstance(out, ToolError)
    assert "hunter2-secret" not in out.message
    assert "[REDACTED]" in out.message


def test_pkg_hint_names_the_right_bsd_installer(monkeypatch):
    import sys as _sys
    tools_mod = _plugin().tools
    hint = tools_mod._pkg_hint
    monkeypatch.setattr(_sys, "platform", "netbsd11")
    assert hint("pikepdf").startswith(" On NetBSD install it with `pkgin install py")
    monkeypatch.setattr(_sys, "platform", "freebsd14")
    monkeypatch.setattr(tools_mod.shutil, "which", lambda _name: None)
    assert hint("pikepdf").startswith(" On FreeBSD install it with `pkg install py")
    monkeypatch.setattr(tools_mod.shutil, "which", lambda name: "/usr/local/bin/adam" if name == "adam" else None)
    adam = hint("pikepdf")
    assert "sudo adam apps install py" in adam and "pkg install py" in adam
    monkeypatch.setattr(_sys, "platform", "linux")
    assert hint("pikepdf") == ""
    assert hint("other") == ""
