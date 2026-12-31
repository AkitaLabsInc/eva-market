import json

from zotcore import __version__, tools
from zotcore.settings import Settings


def specs(provider=Settings):
    return {spec.name: spec for spec in tools.tool_specs(provider)}


def test_status_tool_exists_and_schema_is_well_formed():
    all_specs = specs()
    assert "zotero_status" in all_specs
    for name, spec in all_specs.items():
        assert spec.schema["name"] == name
        assert isinstance(spec.schema["description"], str) and 20 <= len(spec.schema["description"]) <= 1024
        # Tool Search lists the first ~60 characters: they must say what library this is.
        assert "Zotero" in spec.schema["description"][:60]
        assert spec.schema["parameters"]["type"] == "object"
        assert name.startswith("zotero_")


def test_status_returns_json_string():
    out = specs()["zotero_status"].handler({})
    assert isinstance(out, str)
    data = json.loads(out)
    assert data["ok"] is True
    assert data["plugin_version"] == __version__
    assert data["settings"]["libraries"] == ["user"]
    assert data["warnings"] == []


def test_handler_tolerates_junk_args_and_kwargs():
    handler = specs()["zotero_status"].handler
    assert json.loads(handler({"junk": 1}, task_id="t1"))["ok"] is True
    assert json.loads(handler(None))["ok"] is True


def test_handler_never_raises():
    def broken_provider():
        raise RuntimeError("kaboom")
    handler = specs(broken_provider)["zotero_status"].handler
    data = json.loads(handler({}))
    assert data["ok"] is False
    assert data["error"]["code"] == "internal_error"
    assert "kaboom" in data["error"]["message"]


def test_sdk_tool_schemas_expose_the_original_arguments(plugin_module):
    by_name = {t.name: t for t in plugin_module.plugin.tools}
    assert set(by_name) == {"zotero_status", "zotero_search", "zotero_read", "zotero_sync"}

    status = by_name["zotero_status"].schema
    assert status["parameters"]["properties"] == {}
    assert status["description"] == tools.STATUS_DESC

    search = by_name["zotero_search"].schema
    assert search["description"] == tools.SEARCH_DESC
    assert {"query", "doi", "collection", "tag", "library", "year_from", "year_to", "in_tables", "limit"} <= set(
        search["parameters"]["properties"]
    )

    read = by_name["zotero_read"].schema
    assert read["description"] == tools.READ_DESC
    assert read["parameters"]["required"] == ["key"]
    assert {"key", "library", "query", "offset", "max_chars", "mode", "table"} <= set(
        read["parameters"]["properties"]
    )
    assert read["parameters"]["properties"]["mode"]["enum"] == ["text", "annotations", "tables"]

    sync = by_name["zotero_sync"].schema
    assert sync["description"] == tools.SYNC_DESC
    assert set(sync["parameters"]["properties"]) == {"budget_seconds"}
