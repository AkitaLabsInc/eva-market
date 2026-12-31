"""Offline tests for the Tabella Eva SDK plugin: registration, schemas, policy and tools."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy
from hermes_sdk.tools import ArgumentError

from conftest import ROOT, load_plugin, make_host

PLUGIN_ID = "tabella"


# ── registration and schemas ──────────────────────────────────────────────────


def test_declares_three_tools_and_cli_commands():
    module = load_plugin()
    assert [tool.name for tool in module.plugin.tools] == ["doc_read", "doc_convert", "doc_create"]
    assert {tool.toolset for tool in module.plugin.tools} == {"doc"}
    assert set(module.plugin.declarations()["provides_tools"]) == {
        "doc_create", "doc_convert", "doc_read",
    }
    command_names = [
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    ]
    assert "tabella" in command_names and "tabella install" in command_names


def test_tool_schemas_match_the_mcp_input_schemas():
    module = load_plugin()
    tools = {tool.name: tool for tool in module.plugin.tools}

    read_schema = tools["doc_read"].schema["parameters"]
    assert set(read_schema["properties"]) == {"path", "max_chars", "extract_images"}
    assert set(read_schema["required"]) == {"path"}
    assert read_schema["properties"]["max_chars"]["default"] == 1_000_000
    assert read_schema["properties"]["extract_images"]["default"] is True

    convert_schema = tools["doc_convert"].schema["parameters"]
    assert set(convert_schema["properties"]) == {
        "input_path", "to_format", "from_format", "output_path", "extra_args", "category",
    }
    assert set(convert_schema["required"]) == {"input_path", "to_format"}

    create_schema = tools["doc_create"].schema["parameters"]
    assert set(create_schema["properties"]) == {
        "format", "content", "output_path", "template", "options",
    }
    assert set(create_schema["required"]) == {"format", "content"}
    fmt_schema = create_schema["properties"]["format"]
    assert set(fmt_schema["enum"] if "enum" in fmt_schema else fmt_schema["anyOf"][0]["enum"]) == {
        "docx", "xlsx", "pptx", "pdf", "odt", "ods", "odp",
    }


def test_tool_descriptions_carry_the_useful_instructions():
    module = load_plugin()
    tools = {tool.name: tool for tool in module.plugin.tools}
    assert "anydoc" in " ".join(tools["doc_read"].description.split()).lower()
    assert "pandoc" in tools["doc_convert"].description.lower()
    assert "weasyprint" in tools["doc_create"].description.lower()


def test_missing_required_arguments_are_refused_by_schema(tmp_path):
    _module, _services, host = make_host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("doc_read", {})
        with pytest.raises(ArgumentError):
            host.call_tool("doc_convert", {"input_path": "/tmp/a.md"})
        with pytest.raises(ArgumentError):
            host.call_tool("doc_create", {"format": "docx"})
        with pytest.raises(ArgumentError):
            host.call_tool("doc_create", {"format": "exe", "content": "x"})


def test_unknown_extra_keys_are_ignored(tmp_path):
    module, _services, host = make_host(tmp_path)
    src = tmp_path / "notes.md"
    src.write_text("# Title\n\nHello\n", encoding="utf-8")
    with host:
        out = host.call_tool("doc_read", {"path": str(src), "bogus": "ignored"})
    assert out["success"] is True
    assert "Hello" in out["text"]


# ── doc_read ──────────────────────────────────────────────────────────────────


def test_doc_read_text_success_shape(tmp_path):
    _module, _services, host = make_host(tmp_path)
    src = tmp_path / "notes.txt"
    src.write_text("hello world", encoding="utf-8")
    with host:
        out = host.call_tool("doc_read", {"path": str(src), "max_chars": 5})
    assert out == {
        "success": True,
        "path": str(src),
        "text": "hello",
        "length": 5,
        "message": f"Read 5 chars from {src}",
    }


def test_doc_read_missing_file_keeps_upstream_error_shape(tmp_path):
    _module, _services, host = make_host(tmp_path)
    missing = tmp_path / "nope.txt"
    with host:
        out = host.call_tool("doc_read", {"path": str(missing)})
    assert out["success"] is False
    assert out["path"] == str(missing)
    assert "FileNotFoundError" in out["error"] or "No such file" in out["error"]


def test_doc_read_refuses_a_path_the_read_policy_denies(tmp_path):
    src = tmp_path / "private.txt"
    src.write_text("secret", encoding="utf-8")
    policy = FakePolicy(denied_reads={str(src.resolve())})
    _module, _services, host = make_host(tmp_path, policy=policy)
    with host:
        out = host.call_tool("doc_read", {"path": str(src)})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "policy_refused"
    assert out.details["path"] == str(src.resolve())
    assert "refuses to read" in out.message


def test_broken_read_policy_fails_closed(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    src = tmp_path / "notes.txt"
    src.write_text("hello", encoding="utf-8")

    def broken(path):
        raise RuntimeError("policy unavailable")

    monkeypatch.setattr(host.services.policy, "check_read", broken)
    with host:
        out = host.call_tool("doc_read", {"path": str(src)})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "policy_refused"
    assert "could not check" in out.message


def test_doc_read_missing_dependency_returns_tool_error(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    src = tmp_path / "scan.png"
    src.write_bytes(b"\x89PNG\r\n\x1a\n")

    def missing(*args, **kwargs):
        from eva_tabella_plugin.utils import MissingDependency

        raise MissingDependency(["liteparse"], ["tesseract"], detail="OCR")

    monkeypatch.setattr(module.tools.read_mod, "read", missing)
    with host:
        out = host.call_tool("doc_read", {"path": str(src)})
    assert isinstance(out, ToolError)
    assert out.details["status"] == "missing_dependency"
    assert "liteparse" in out.message and "tesseract" in out.message
    assert "eva pm repair" in out.message
    assert "eva tabella install" in out.message


# ── doc_create ────────────────────────────────────────────────────────────────


def test_doc_create_refuses_a_destination_the_write_policy_denies(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    out_dir = tmp_path / "denied"
    out_dir.mkdir()
    destination = out_dir / "doc.docx"
    policy = FakePolicy(denied_writes={str(destination.resolve())})
    _module, _services, host = make_host(tmp_path, policy=policy)

    def explode(*args, **kwargs):
        raise AssertionError("create_document must not run after a policy refusal")

    monkeypatch.setattr(module.tools.create_mod, "create_document", explode)
    with host:
        out = host.call_tool(
            "doc_create",
            {"format": "docx", "content": "hello", "output_path": str(destination)},
        )
    assert isinstance(out, ToolError)
    assert out.details["status"] == "policy_refused"
    assert "refuses to write" in out.message
    assert list(out_dir.iterdir()) == []


def test_doc_create_checks_template_and_image_paths_with_read_policy(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    template = tmp_path / "template.docx"
    template.write_bytes(b"PK\x03\x04")
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    output = tmp_path / "out.docx"
    policy = FakePolicy(denied_reads={str(template.resolve())})
    _module, _services, host = make_host(tmp_path, policy=policy)

    def explode(*args, **kwargs):
        raise AssertionError("create_document must not run after a policy refusal")

    monkeypatch.setattr(module.tools.create_mod, "create_document", explode)
    with host:
        refused_template = host.call_tool(
            "doc_create",
            {"format": "docx", "content": "x", "template": str(template), "output_path": str(output)},
        )
    assert isinstance(refused_template, ToolError)
    assert refused_template.details["status"] == "policy_refused"

    policy2 = FakePolicy(denied_reads={str(image.resolve())})
    _module, _services, host = make_host(tmp_path, policy=policy2)
    monkeypatch.setattr(module.tools.create_mod, "create_document", explode)
    with host:
        refused_image = host.call_tool(
            "doc_create",
            {
                "format": "docx",
                "content": {"sections": [{"type": "image", "path": str(image)}]},
                "output_path": str(output),
            },
        )
    assert isinstance(refused_image, ToolError)
    assert refused_image.details["status"] == "policy_refused"
    assert refused_image.details["path"] == str(image.resolve())
    assert not output.exists()


def test_doc_create_default_output_path_and_missing_dependency(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    docs = tmp_path / "docs"
    monkeypatch.setenv("DOCS_OUTPUT_DIR", str(docs))
    seen = {}

    def fake_create(**kwargs):
        seen.update(kwargs)
        return {"success": True, "path": kwargs["output_path"], "format": kwargs["format"]}

    monkeypatch.setattr(module.tools.create_mod, "create_document", fake_create)
    with host:
        out = host.call_tool("doc_create", {"format": "docx", "content": "hi"})
    assert out["success"] is True
    path = Path(out["path"])
    assert path.parent == docs.resolve()
    assert re.fullmatch(r"doc_\d+\.docx", path.name)
    assert seen["format"] == "docx" and seen["template"] is None

    # Missing library surfaces as a ToolError naming the package.
    def missing(**kwargs):
        from eva_tabella_plugin.utils import MissingDependency

        raise MissingDependency(["python-docx"], detail="creating .docx")

    monkeypatch.setattr(module.tools.create_mod, "create_document", missing)
    _module, _services, host = make_host(tmp_path)
    with host:
        err = host.call_tool(
            "doc_create",
            {"format": "docx", "content": "hi", "output_path": str(docs / "x.docx")},
        )
    assert isinstance(err, ToolError)
    assert err.details["status"] == "missing_dependency"
    assert "python-docx" in err.message and "eva pm repair" in err.message


# ── doc_convert ───────────────────────────────────────────────────────────────


def test_doc_convert_refuses_input_and_output_paths_per_policy(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    src = tmp_path / "notes.md"
    src.write_text("# hi", encoding="utf-8")
    dst = tmp_path / "notes.html"

    def explode(*args, **kwargs):
        raise AssertionError("doc_convert must not run after a policy refusal")

    monkeypatch.setattr(module.tools.convert_mod, "doc_convert", explode)

    policy = FakePolicy(denied_reads={str(src.resolve())})
    _module, _services, host = make_host(tmp_path, policy=policy)
    with host:
        refused_read = host.call_tool(
            "doc_convert", {"input_path": str(src), "to_format": "html", "output_path": str(dst)}
        )
    assert isinstance(refused_read, ToolError)
    assert refused_read.details["status"] == "policy_refused"

    policy2 = FakePolicy(denied_writes={str(dst.resolve())})
    _module, _services, host = make_host(tmp_path, policy=policy2)
    with host:
        refused_write = host.call_tool(
            "doc_convert", {"input_path": str(src), "to_format": "html", "output_path": str(dst)}
        )
    assert isinstance(refused_write, ToolError)
    assert refused_write.details["status"] == "policy_refused"
    assert not dst.exists()


def test_doc_convert_default_output_path_honours_category(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    docs = tmp_path / "docs"
    monkeypatch.setenv("DOCS_OUTPUT_DIR", str(docs))
    src = tmp_path / "notes.md"
    src.write_text("# hi", encoding="utf-8")
    seen = {}

    def fake_convert(**kwargs):
        seen.update(kwargs)
        return {"success": True, "output_path": kwargs["output_path"], "from_format": "markdown",
                "to_format": "html", "pdf_engine": None, "extracted_text": False, "message": "ok"}

    monkeypatch.setattr(module.tools.convert_mod, "doc_convert", fake_convert)
    with host:
        out = host.call_tool(
            "doc_convert", {"input_path": str(src), "to_format": "HTML", "category": "reports"}
        )
    assert out["success"] is True
    assert out["output_path"] == str((docs / "reports" / "notes.html").resolve())
    assert seen["category"] is None
    assert seen["input_path"] == str(src.resolve())


def test_doc_convert_rejects_category_traversal(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    src = tmp_path / "notes.md"
    src.write_text("# hi", encoding="utf-8")

    def explode(*args, **kwargs):
        raise AssertionError("doc_convert must not run with a bad category")

    monkeypatch.setattr(module.tools.convert_mod, "doc_convert", explode)
    with host:
        out = host.call_tool(
            "doc_convert", {"input_path": str(src), "to_format": "html", "category": "../escape"}
        )
    assert isinstance(out, ToolError)
    assert out.details["status"] == "bad_request"


def test_doc_convert_missing_dependency_returns_tool_error(tmp_path, monkeypatch):
    module, _services, host = make_host(tmp_path)
    src = tmp_path / "notes.md"
    src.write_text("# hi", encoding="utf-8")

    def missing(**kwargs):
        from eva_tabella_plugin.utils import MissingDependency

        raise MissingDependency(["python-docx"], detail="PDF conversion")

    monkeypatch.setattr(module.tools.convert_mod, "doc_convert", missing)
    with host:
        out = host.call_tool(
            "doc_convert",
            {"input_path": str(src), "to_format": "docx", "output_path": str(tmp_path / "x.docx")},
        )
    assert isinstance(out, ToolError)
    assert out.details["status"] == "missing_dependency"
    assert "python-docx" in out.message


# ── manifest/version/CLI ──────────────────────────────────────────────────────


def test_version_is_synced_between_manifest_and_pyproject():
    import tomllib

    plugin_yaml = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    match = re.search(r"^version:\s*([^\s#]+)", plugin_yaml, re.MULTILINE)
    assert match, "plugin.yaml has no version line"
    yaml_version = match.group(1).strip().strip('"\'')
    with open(ROOT / "pyproject.toml", "rb") as fh:
        py_version = tomllib.load(fh)["project"]["version"]
    assert yaml_version == py_version == "2.1.0"
    assert "requires_hermes" in plugin_yaml and '">=1.1.0"' in plugin_yaml


def test_cli_group_prints_usage(tmp_path):
    _module, _services, host = make_host(tmp_path)
    with host:
        result = host.run_command("tabella", [])
    assert result.status == 2
    assert "eva tabella install" in result.text
