"""Offline tests for SDK declarations, the CLI, security posture and end-to-end flows."""

from __future__ import annotations

import ast
import base64
import json
from pathlib import Path

import pytest
from conftest import FIXTURES, ROOT, SMTP_PASSWORD, FakeHttp, fixture_text, json_response, submodule

from hermes_sdk import CliResult, ToolError
from hermes_sdk.commands import CliCommand


# ── declarations / static posture ────────────────────────────────────────────


def test_tools_and_cli_are_declared(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {
        "minutes_build", "minutes_mindmap", "minutes_export", "minutes_email", "minutes_translate",
    }
    assert all(tool.toolset == "minutes" for tool in tools.values())
    for tool in tools.values():
        assert tool.summary and tool.__doc__ and len(tool.__doc__) > 150
    cli_names = {
        ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)
    }
    assert {
        "minutes", "minutes build", "minutes mindmap", "minutes export",
        "minutes email", "minutes translate",
    } <= cli_names
    for model in (
        plugin_module.BuildParams, plugin_module.MindmapParams, plugin_module.ExportParams,
        plugin_module.EmailParams, plugin_module.TranslateParams,
    ):
        assert issubclass(model, plugin_module.ToolParams)

    build_schema = tools["minutes_build"].schema["parameters"]["properties"]
    assert {
        "title", "date", "time", "attendees", "transcript", "chat_log", "notes", "summary",
        "agenda", "decisions", "actions", "risks", "questions", "next_steps",
    } <= set(build_schema)
    assert "title" in tools["minutes_build"].schema["parameters"]["required"]
    export_schema = tools["minutes_export"].schema["parameters"]["properties"]
    assert {"minutes", "markdown", "format", "path", "page_size", "font_size"} <= set(export_schema)
    email_schema = tools["minutes_email"].schema["parameters"]["properties"]
    assert {"minutes", "to", "cc", "subject", "body", "attach_markdown", "attach_pdf"} <= set(email_schema)
    translate_schema = tools["minutes_translate"].schema["parameters"]["properties"]
    assert {"minutes", "text", "target", "source", "provider"} <= set(translate_schema)
    mindmap_schema = tools["minutes_mindmap"].schema["parameters"]["properties"]
    assert {"minutes", "outline", "title", "max_nodes"} <= set(mindmap_schema)


def test_plugin_uses_sdk_only_no_core_imports_and_stdlib_deps():
    forbidden = ("hermes_cli", "hermes_constants", "hermes_agent", "model_tools", "gateway.platform_adapter")
    plugin_files = [path for path in ROOT.glob("*.py")]
    assert plugin_files
    for path in plugin_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden), f"{path.name}: {alias.name}"
                    assert alias.name.split(".")[0] != "eva", f"{path.name}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden), f"{path.name}: {node.module}"
                assert node.module.split(".")[0] != "eva", f"{path.name}: {node.module}"
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "dependencies = []" in pyproject
    for name in ("plugin.yaml", "README.md", "LICENSE", "pyproject.toml", ".gitignore"):
        assert (ROOT / name).exists()
    assert ".venv/" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "MIT License" in (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Akita Labs" in (ROOT / "LICENSE").read_text(encoding="utf-8")


def test_no_nul_bytes_and_sources_parse():
    for path in ROOT.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".yaml", ".json", ".md", ".txt", ".toml"}:
            data = path.read_bytes()
            assert b"\x00" not in data, f"NUL byte in {path}"
            if path.suffix == ".py":
                ast.parse(data.decode("utf-8"), filename=str(path))


def test_all_fixtures_are_synthetic_and_readable(plugin_module):
    names = {path.name for path in FIXTURES.iterdir()}
    assert {"sample_transcript.txt", "sample_chat_log.txt", "sample_notes.txt", "sample_spec.yaml", "sample_spec.json", "sample_outline.md"} <= names
    for path in FIXTURES.iterdir():
        text = path.read_text(encoding="utf-8")
        emails = __import__("re").findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+", text)
        assert all(email.endswith("@example.com") for email in emails), (path.name, emails)


# ── CLI: build ───────────────────────────────────────────────────────────────


def test_cli_root_help(make_host):
    host = make_host()
    with host:
        result = host.run_command("minutes", {})
    assert isinstance(result, CliResult) and result.status == 0
    for word in ("build", "mindmap", "export", "email", "translate"):
        assert word in result.text
    assert "Not legal advice" in result.text


def test_cli_build_from_yaml_json_and_overrides(make_host, tmp_path):
    host = make_host()
    spec_path = FIXTURES / "sample_spec.json"
    with host:
        markdown_result = host.run_command("minutes build", ["--input", str(spec_path)])
        json_result = host.run_command("minutes build", ["--input", str(spec_path), "--format", "json", "--date", "2027-02-03"])
        full_result = host.run_command("minutes build", ["--input", str(spec_path), "--json"])
        transcript_path = tmp_path / "transcript.txt"
        transcript_path.write_text(fixture_text("sample_transcript.txt"), encoding="utf-8")
        from_transcript = host.run_command(
            "minutes build",
            ["--transcript", str(transcript_path), "--title", "Transcript Only", "--summary", "A summary.",
             "--notes", "Extra note.", "--date", "2027-03-01"],
        )
    assert markdown_result.status == 0
    assert markdown_result.text.startswith("# Design Review")
    assert "## Action items" in markdown_result.text
    parsed = json.loads(json_result.text)
    assert parsed["title"] == "Design Review" and parsed["event"]["date"] == "2027-02-03"
    full = json.loads(full_result.text)
    assert full["minutes"]["schema"] == "eva.minutes/1" and "markdown" in full
    assert from_transcript.status == 0
    assert "# Transcript Only" in from_transcript.text
    assert "Extra note." in from_transcript.text
    assert "**Date:** 2027-03-01" in from_transcript.text
    assert "## Timeline" in from_transcript.text and "## Discussion" not in from_transcript.text
    assert "## Notes" in from_transcript.text


def test_cli_build_writes_output_and_respects_policy(make_host, tmp_path):
    from hermes_sdk.testing import FakePolicy

    out = tmp_path / "out" / "minutes.md"
    host = make_host()
    with host:
        result = host.run_command("minutes build", ["--input", str(FIXTURES / "sample_spec.json"), "--out", str(out)])
    assert result.status == 0 and f"Wrote {out.resolve()}" in result.text
    assert out.read_text(encoding="utf-8").startswith("# Design Review")

    denied_target = (tmp_path / "denied.md").resolve()
    denied = make_host(policy=FakePolicy(denied_writes={str(denied_target)}))
    with denied:
        failure = denied.run_command(
            "minutes build", ["--input", str(FIXTURES / "sample_spec.json"), "--out", str(denied_target)]
        )
    assert failure.status == 1 and "Write denied" in failure.text
    assert not denied_target.exists()


def test_cli_build_read_policy_and_usage_errors(make_host, tmp_path):
    from hermes_sdk.testing import FakePolicy

    spec_path = (FIXTURES / "sample_spec.json").resolve()
    host = make_host(policy=FakePolicy(denied_reads={str(spec_path)}))
    with host:
        denied = host.run_command("minutes build", ["--input", str(spec_path)])
        no_args = host.run_command("minutes build", {})
    assert denied.status == 1 and "Read denied" in denied.text
    assert no_args.status == 1 and "Usage:" in no_args.text

    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{not json or yaml: [", encoding="utf-8")
    host2 = make_host()
    with host2:
        bad = host2.run_command("minutes build", ["--input", str(bad_file)])
    assert bad.status == 1 and "neither valid JSON" in bad.text

    host3 = make_host()
    with host3:
        bad_direct = host3.run_command("minutes build", ["--title", "T", "--date", "nope"])
    assert bad_direct.status == 1 and "YYYY-MM-DD" in bad_direct.text


# ── CLI: mindmap / export ────────────────────────────────────────────────────


def test_cli_mindmap_formats_and_out(make_host, tmp_path, built_minutes):
    minutes_path = tmp_path / "minutes.json"
    minutes_path.write_text(json.dumps(built_minutes), encoding="utf-8")
    outline_path = tmp_path / "outline.md"
    outline_path.write_text(fixture_text("sample_outline.md"), encoding="utf-8")
    html_out = tmp_path / "map.html"
    host = make_host()
    with host:
        mermaid = host.run_command("minutes mindmap", ["--input", str(minutes_path), "--format", "mermaid"])
        outline = host.run_command("minutes mindmap", ["--outline", str(outline_path), "--format", "outline"])
        html_written = host.run_command(
            "minutes mindmap",
            ["--outline-text", "- A\n  - B\n", "--title", "Inline", "--format", "html", "--out", str(html_out)],
        )
        json_result = host.run_command("minutes mindmap", ["--input", str(minutes_path), "--json", "--max-nodes", "8"])
        bad = host.run_command("minutes mindmap", {})
    assert mermaid.status == 0 and mermaid.text.startswith("mindmap\n  root((Q1 Launch Sync))")
    assert outline.status == 0 and outline.text.startswith("# Project Atlas Kickoff")
    assert html_written.status == 0 and "Wrote" in html_written.text
    html_text = html_out.read_text(encoding="utf-8")
    assert html_text.startswith("<!doctype html>") and "<details" in html_text and "Inline" in html_text
    full = json.loads(json_result.text)
    assert full["truncated"] is True and full["node_count"] <= 8
    assert bad.status == 1 and "Usage:" in bad.text


def test_cli_export_pdf_html_markdown_and_policy(make_host, tmp_path, built_minutes):
    minutes_path = tmp_path / "minutes.json"
    minutes_path.write_text(json.dumps(built_minutes), encoding="utf-8")
    md_path = tmp_path / "notes.md"
    md_path.write_text("# Standalone Notes\n\n- one\n- two\n", encoding="utf-8")
    pdf_out = tmp_path / "minutes.pdf"
    html_out = tmp_path / "minutes.html"
    host = make_host()
    with host:
        pdf_result = host.run_command(
            "minutes export",
            ["--input", str(minutes_path), "--format", "pdf", "--page-size", "Letter", "--font-size", "12", "--out", str(pdf_out)],
        )
        pdf_json = host.run_command("minutes export", ["--input", str(minutes_path), "--format", "pdf", "--json"])
        html_result = host.run_command(
            "minutes export", ["--input", str(minutes_path), "--format", "html", "--out", str(html_out)]
        )
        md_inline = host.run_command("minutes export", ["--markdown", str(md_path), "--format", "markdown"])
        pdf_no_out = host.run_command("minutes export", ["--input", str(minutes_path), "--format", "pdf"])
        bad = host.run_command("minutes export", {})
    assert pdf_result.status == 0 and "Wrote" in pdf_result.text
    raw = pdf_out.read_bytes()
    assert raw.startswith(b"%PDF-1.4\n")
    meta = submodule("pdf")
    assert meta.pdf_media_box(raw) == (612.0, 792.0)
    full = json.loads(pdf_json.text)
    assert full["pdf"]["page_size"] == "A4" and base64.b64decode(full["content_base64"]).startswith(b"%PDF")
    assert html_result.status == 0 and "@media print" in html_out.read_text(encoding="utf-8")
    assert md_inline.status == 0 and md_inline.text.startswith("# Standalone Notes")
    assert pdf_no_out.status == 1 and "--out" in pdf_no_out.text
    assert bad.status == 1 and "Usage:" in bad.text


# ── CLI: email / translate ───────────────────────────────────────────────────


def test_cli_email_sends_via_fake_smtp(make_host, fake_smtp, smtp_settings, tmp_path):
    host = make_host(settings=smtp_settings, secrets={SMTP_PASSWORD: "cli-pw"})
    with host:
        result = host.run_command(
            "minutes email",
            [
                "--input", str(FIXTURES / "sample_spec.json"),
                "--to", "bob@example.com", "--to", "priya@example.com",
                "--cc", "carol@example.com", "--subject", "CLI minutes", "--no-pdf",
            ],
        )
        json_result = host.run_command(
            "minutes email",
            ["--input", str(FIXTURES / "sample_spec.json"), "--to", "bob@example.com", "--json"],
        )
        no_to = host.run_command("minutes email", ["--input", str(FIXTURES / "sample_spec.json")])
    assert result.status == 0 and 'Sent "CLI minutes"' in result.text
    assert "minutes-design-review.md" in result.text and ".pdf" not in result.text
    client = fake_smtp.instances[0]
    assert ("send", "minutes@example.com", ["bob@example.com", "priya@example.com", "carol@example.com"]) in client.calls
    sent_json = json.loads(json_result.text)
    assert sent_json["sent"] is True and [a["filename"] for a in sent_json["attachments"]] == [
        "minutes-design-review.md", "minutes-design-review.pdf",
    ]
    assert no_to.status == 1


def test_cli_translate_text_and_minutes(make_host, tmp_path):
    def respond(record):
        q = record["json"]["q"]
        return json_response({"translatedText": "es:" + q})

    http = FakeHttp([("POST", "/translate", respond)])
    host = make_host(settings={"libretranslate_url": "http://lt.local"}, http=http)
    out_path = tmp_path / "translated.md"
    text_path = tmp_path / "text.md"
    text_path.write_text("# Note\n\n- Hello world\n", encoding="utf-8")
    with host:
        text_result = host.run_command("minutes translate", ["--text", "Hello world", "--to", "es"])
        file_result = host.run_command(
            "minutes translate", ["--text-file", str(text_path), "--to", "es", "--out", str(out_path)]
        )
        minutes_result = host.run_command(
            "minutes translate", ["--input", str(FIXTURES / "sample_spec.json"), "--to", "es", "--json"]
        )
        missing_to = host.run_command("minutes translate", ["--text", "Hello"])
        multi_source = host.run_command("minutes translate", ["--text", "Hello", "--text-file", str(text_path), "--to", "es"])
    assert text_result.status == 0 and text_result.text == "es:Hello world"
    assert file_result.status == 0 and "Wrote" in file_result.text
    assert out_path.read_text(encoding="utf-8") == "# es:Note\n\n- es:Hello world\n"
    payload = json.loads(minutes_result.text)
    assert payload["mode"] == "minutes" and payload["minutes"]["title"] == "es:Design Review"
    assert payload["markdown"].startswith("# es:Design Review")
    assert missing_to.status == 1 and "Usage:" in missing_to.text
    assert multi_source.status == 1 and "exactly one" in multi_source.text


# ── full tool flow through TestHost ──────────────────────────────────────────


def test_end_to_end_tool_flow(make_host, fake_smtp, smtp_settings, built_minutes):
    http = FakeHttp([("POST", "/translate", lambda record: json_response({"translatedText": "de:" + record["json"]["q"]}))])
    host = make_host(
        settings={**smtp_settings, "libretranslate_url": "http://lt.local"},
        secrets={SMTP_PASSWORD: "pw"},
        http=http,
    )
    with host:
        built = host.call_tool(
            "minutes_build",
            {
                "title": "Flow Test",
                "summary": "End-to-end check.",
                "transcript": fixture_text("sample_transcript.txt"),
                "attendees": "Alice Smith <alice@example.com>",
                "actions": [{"action": "Ship", "owner": "Alice Smith", "due": "2027-02-01"}],
            },
        )
        mindmap = host.call_tool("minutes_mindmap", {"minutes": built["minutes"]})
        exported = host.call_tool("minutes_export", {"minutes": built["minutes"], "format": "pdf"})
        translated = host.call_tool("minutes_translate", {"minutes": built["minutes"], "target": "de"})
        emailed = host.call_tool(
            "minutes_email",
            {"minutes": translated["minutes"], "to": ["bob@example.com"], "attach_pdf": False},
        )
    assert isinstance(built, dict) and built["minutes"]["counts"]["timeline"] == 5
    assert mindmap["mermaid"].startswith("mindmap\n  root((Flow Test))")
    assert base64.b64decode(exported["content_base64"]).startswith(b"%PDF-1.4")
    assert translated["minutes"]["title"] == "de:Flow Test"
    assert emailed["sent"] is True and emailed["subject"] == "Minutes: de:Flow Test"
    assert fake_smtp.instances and fake_smtp.instances[0].sent


def test_tool_schema_is_strict_for_extra_keys(make_host):
    from hermes_sdk.tools import ArgumentError

    host = make_host()
    with host:
        for tool_name, payload in (
            ("minutes_mindmap", {"outline": "- A", "extra": 1}),
            ("minutes_export", {"markdown": "# A", "format": "markdown", "extra": 1}),
            ("minutes_email", {"markdown": "# A", "to": ["a@b.com"], "extra": 1}),
            ("minutes_translate", {"text": "x", "target": "es", "extra": 1}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool_name, payload)
        with pytest.raises(ArgumentError):
            host.call_tool("minutes_export", {"markdown": "# A", "format": "docx"})
