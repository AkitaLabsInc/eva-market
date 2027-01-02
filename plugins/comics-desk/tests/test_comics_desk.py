"""Comics Desk: xkcd latest/get/random, CLI and offline transport."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from comics_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC).timestamp()

LATEST = {
    "month": "1",
    "num": 3345,
    "link": "",
    "year": "2027",
    "news": "",
    "safe_title": "Cover",
    "transcript": "",
    "alt": (
        "You CAN generally judge the amount of Sonic the Hedgehog erotic fanfiction in a "
        "book by its cover, although the exceptions to that rule are probably all pretty fun."
    ),
    "img": "https://imgs.xkcd.com/comics/cover.png",
    "title": "Cover",
    "day": "1",
}

COMIC_1 = {
    "month": "1",
    "num": 1,
    "link": "",
    "year": "2006",
    "news": "",
    "safe_title": "Barrel - Part 1",
    "transcript": (
        "[[A boy sits in a barrel which is floating in an ocean.]]\n"
        "Boy: I wonder where I'll float next?\n"
        "[[The barrel drifts into the distance. Nothing else can be seen.]]\n"
        "{{Alt: Don't we all.}}"
    ),
    "alt": "Don't we all.",
    "img": "https://imgs.xkcd.com/comics/barrel_cropped_(1).jpg",
    "title": "Barrel - Part 1",
    "day": "1",
}

COMIC_2 = {
    "month": "1",
    "num": 2,
    "link": "https://example.invalid/xkcd-link",
    "year": "2006",
    "news": "Special news note",
    "safe_title": "Petit Four",
    "transcript": "",
    "alt": "Second comic alt.",
    "img": "https://imgs.xkcd.com/comics/petit_four.jpg",
    "title": "Petit Four",
    "day": "1",
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return value(url, headers)
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _routes():
    return {
        "https://xkcd.com/info.0.json": LATEST,
        "/1/info.0.json": COMIC_1,
        "/2/info.0.json": COMIC_2,
    }


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["comics_get", "comics_latest", "comics_random", "comics_status"]
    assert all(tool.toolset == "comics-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: comics-desk" in text
    assert "label: Comics Desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "comics",
        "comics get",
        "comics latest",
        "comics random",
        "comics status",
    ]


def test_status_attribution_no_search_caveats_no_network(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        raise AssertionError("status must not fetch")

    store = store_mod.ComicsStore(
        _services(tmp_path, request_timeout_seconds=11), fetcher=fetch, clock=lambda: NOW
    )
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "comics-desk"
    assert result["version"] == "0.1.0"
    assert result["verified_at"] == "2027-01-02"
    assert result["checked_at"] == "2027-01-02T12:00:00Z"
    assert result["latest_verified_num"] == 3345
    assert result["latest_verified"] == {
        "num": 3345,
        "title": "Cover",
        "date": "2027-01-01",
        "url": "https://xkcd.com/3345/",
        "explain_url": "https://www.explainxkcd.com/wiki/index.php/3345",
    }
    assert "1..latest" in result["coverage"]
    assert "404" in result["coverage"]
    assert result["limits"]["search_supported"] is False
    assert result["limits"]["min_num"] == 1
    assert result["limits"]["latest_verified_num"] == 3345
    assert result["settings"] == {"request_timeout_seconds": 11}
    assert result["license"] == "CC BY-NC 2.5"
    attribution = result["attribution"]
    assert attribution["author"] == "Randall Munroe"
    assert attribution["license"] == "CC BY-NC 2.5"
    assert attribution["license_url"] == "https://xkcd.com/license.html"
    assert "noncommercial" in attribution["text"].lower()

    source = result["sources"]["xkcd"]
    assert source["status"] == "verified"
    assert source["endpoint"] == "https://xkcd.com/info.0.json"
    assert source["comic_endpoint"] == "https://xkcd.com/{num}/info.0.json"
    assert source["license_url"] == "https://xkcd.com/license.html"
    assert "3345" in source["notes"] and "404" in source["notes"]
    assert "no search API" in source["notes"]
    assert any("No search API" in line for line in result["caveats"])
    assert any("CC BY-NC 2.5" in line for line in result["caveats"])
    assert any("transcript" in line for line in result["caveats"])
    assert any("404" in line for line in result["caveats"])
    assert any("explain xkcd" in line for line in result["caveats"])
    assert calls == []


def test_latest_normalization_and_headers(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.ComicsStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.latest()
    assert result == {
        "ok": True,
        "source": "xkcd",
        "fetched_at": "2027-01-02T12:00:00Z",
        "latest": True,
        "num": 3345,
        "title": "Cover",
        "date": "2027-01-01",
        "alt": LATEST["alt"],
        "img": "https://imgs.xkcd.com/comics/cover.png",
        "url": "https://xkcd.com/3345/",
        "explain_url": "https://www.explainxkcd.com/wiki/index.php/3345",
    }
    assert "transcript" not in result
    assert "news" not in result and "link" not in result

    url, headers = calls[0]
    assert url == "https://xkcd.com/info.0.json"
    assert headers["User-Agent"].startswith("EvaComicsDesk/0.1")
    assert headers["Accept"] == "application/json"


def test_get_normalization_transcript_and_optional_fields(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.ComicsStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    first = store.get(1)
    assert first["ok"] is True and first["source"] == "xkcd"
    assert first["num"] == 1
    assert first["title"] == "Barrel - Part 1"
    assert first["date"] == "2006-01-01"
    assert first["alt"] == "Don't we all."
    assert first["img"] == "https://imgs.xkcd.com/comics/barrel_cropped_(1).jpg"
    assert first["url"] == "https://xkcd.com/1/"
    assert first["explain_url"] == "https://www.explainxkcd.com/wiki/index.php/1"
    assert first["transcript"] == COMIC_1["transcript"]
    assert "news" not in first and "link" not in first
    assert calls[0][0] == "https://xkcd.com/1/info.0.json"

    # String input is coerced like the CLI would.
    coerced = store.get("2")
    assert coerced["num"] == 2
    assert coerced["title"] == "Petit Four"
    assert "transcript" not in coerced
    assert coerced["news"] == "Special news note"
    assert coerced["link"] == "https://example.invalid/xkcd-link"
    assert calls[1][0] == "https://xkcd.com/2/info.0.json"


def test_get_missing_number_and_invalid_numbers(tmp_path):
    store_mod = submodule("store")
    not_found = store_mod.ComicsError("xkcd: HTTP 404 (not found).", reason="not_found")
    fetch, calls = _fetcher(
        {
            "https://xkcd.com/info.0.json": LATEST,
            "/1/info.0.json": COMIC_1,
            "/404/info.0.json": not_found,
            "/9999999/info.0.json": not_found,
        }
    )
    store = store_mod.ComicsStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    for bad in (0, -1, "abc", True, None):
        with pytest.raises(store_mod.ComicsError) as info:
            store.get(bad)
        assert info.value.reason == "invalid_num"
    assert calls == []

    with pytest.raises(store_mod.ComicsError) as info:
        store.get(404)
    assert info.value.reason == "not_found"
    assert "#404" in str(info.value)
    assert "comics_latest" in str(info.value)

    with pytest.raises(store_mod.ComicsError) as info:
        store.get(9999999)
    assert info.value.reason == "not_found"
    assert calls[-1][0] == "https://xkcd.com/9999999/info.0.json"


def test_random_picker_retry_and_exhaustion(tmp_path):
    store_mod = submodule("store")
    not_found = store_mod.ComicsError("xkcd: HTTP 404 (not found).", reason="not_found")
    fetch, calls = _fetcher(
        {
            "https://xkcd.com/info.0.json": LATEST,
            "/1/info.0.json": COMIC_1,
            "/2/info.0.json": COMIC_2,
            "/404/info.0.json": not_found,
        }
    )

    store = store_mod.ComicsStore(
        _services(tmp_path), fetcher=fetch, picker=lambda latest: 1, clock=lambda: NOW
    )
    result = store.random()
    assert result["num"] == 1
    assert result["random"] is True
    assert result["latest_num"] == 3345
    assert result["title"] == "Barrel - Part 1"
    assert [url for url, _ in calls] == [
        "https://xkcd.com/info.0.json",
        "https://xkcd.com/1/info.0.json",
    ]

    picks = iter([404, 2])
    fetch2, calls2 = _fetcher(
        {
            "https://xkcd.com/info.0.json": LATEST,
            "/2/info.0.json": COMIC_2,
            "/404/info.0.json": not_found,
        }
    )
    store2 = store_mod.ComicsStore(
        _services(tmp_path), fetcher=fetch2, picker=lambda latest: next(picks), clock=lambda: NOW
    )
    retried = store2.random()
    assert retried["num"] == 2
    assert retried["random"] is True
    assert [url for url, _ in calls2] == [
        "https://xkcd.com/info.0.json",
        "https://xkcd.com/404/info.0.json",
        "https://xkcd.com/2/info.0.json",
    ]

    fetch3, calls3 = _fetcher(
        {
            "https://xkcd.com/info.0.json": LATEST,
            "/404/info.0.json": not_found,
            "/1/info.0.json": not_found,
            "/2/info.0.json": not_found,
        }
    )
    store3 = store_mod.ComicsStore(
        _services(tmp_path), fetcher=fetch3, picker=lambda latest: 404, clock=lambda: NOW
    )
    with pytest.raises(store_mod.ComicsError) as info:
        store3.random()
    assert info.value.reason == "not_found"
    assert "3 tries" in str(info.value)
    assert len(calls3) == 4

    store4 = store_mod.ComicsStore(
        _services(tmp_path), fetcher=fetch2, picker=lambda latest: 9999, clock=lambda: NOW
    )
    with pytest.raises(store_mod.ComicsError) as info:
        store4.random()
    assert info.value.reason == "error"
    assert "outside 1..3345" in str(info.value)


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {"urls": []}

    def fake_urlopen(request, timeout=None):
        captured["urls"].append(request.full_url)
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(LATEST)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.ComicsStore(
        _services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW
    )
    result = store.latest()
    assert result["num"] == 3345
    assert captured["urls"] == ["https://xkcd.com/info.0.json"]
    assert captured["headers"]["user-agent"].startswith("EvaComicsDesk/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"

    def http_404(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_404)
    with pytest.raises(store_mod.ComicsError) as info:
        store.get(404)
    assert info.value.reason == "not_found"
    assert "#404" in str(info.value) and "HTTP 404" in str(info.value)

    def http_500(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(request.full_url, 500, "server error", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_500)
    with pytest.raises(store_mod.ComicsError) as info:
        store.latest()
    assert info.value.reason == "http" and "HTTP 500" in str(info.value)

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.ComicsError) as info:
        store.latest()
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"not json"),
    )
    with pytest.raises(store_mod.ComicsError) as info:
        store.latest()
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(LATEST),
    )
    with pytest.raises(store_mod.ComicsError) as info:
        store.latest()
    assert info.value.reason == "too_large"


def test_malformed_responses_and_bytes_payload(tmp_path):
    store_mod = submodule("store")

    for payload in (["not", "a", "dict"], {"num": 3345}, {"num": 0, "title": "x"}):
        fetch, _ = _fetcher({"https://xkcd.com/info.0.json": payload})
        store = store_mod.ComicsStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
        with pytest.raises(store_mod.ComicsError) as info:
            store.latest()
        assert info.value.reason == "bad_upstream_response"

    fetch_mismatch, _ = _fetcher({"/1/info.0.json": LATEST})
    store_mismatch = store_mod.ComicsStore(
        _services(tmp_path), fetcher=fetch_mismatch, clock=lambda: NOW
    )
    with pytest.raises(store_mod.ComicsError) as info:
        store_mismatch.get(1)
    assert info.value.reason == "bad_upstream_response"
    assert "3345" in str(info.value)

    fetch_bytes, _ = _fetcher(
        {"https://xkcd.com/info.0.json": json.dumps(LATEST).encode("utf-8")}
    )
    store_bytes = store_mod.ComicsStore(
        _services(tmp_path), fetcher=fetch_bytes, clock=lambda: NOW
    )
    assert store_bytes.latest()["num"] == 3345

    fetch_bad, _ = _fetcher({"https://xkcd.com/info.0.json": b"not json"})
    store_bad = store_mod.ComicsStore(
        _services(tmp_path), fetcher=fetch_bad, clock=lambda: NOW
    )
    with pytest.raises(store_mod.ComicsError) as info:
        store_bad.latest()
    assert info.value.reason == "bad_upstream_response"

    def boom(url, headers):
        raise RuntimeError("boom")

    fetch_boom, _ = _fetcher({"https://xkcd.com/info.0.json": boom})
    store_boom = store_mod.ComicsStore(
        _services(tmp_path), fetcher=fetch_boom, clock=lambda: NOW
    )
    with pytest.raises(store_mod.ComicsError) as info:
        store_boom.latest()
    assert info.value.reason == "network" and "RuntimeError" in str(info.value)


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def fake_latest(self, *args, **kwargs):
        return {"ok": True, "num": 3345, "title": "Cover", "fetched_at": "x"}

    def fake_get(self, num, *args, **kwargs):
        if num == 404:
            raise store_mod.ComicsError("xkcd comic #404 was not found (HTTP 404).", reason="not_found")
        return {"ok": True, "num": num, "title": "Barrel - Part 1", "fetched_at": "x"}

    def fake_random(self, *args, **kwargs):
        return {"ok": True, "num": 1, "random": True, "latest_num": 3345, "fetched_at": "x"}

    monkeypatch.setattr(store_mod.ComicsStore, "latest", fake_latest)
    monkeypatch.setattr(store_mod.ComicsStore, "get", fake_get)
    monkeypatch.setattr(store_mod.ComicsStore, "random", fake_random)

    assert tools_mod.latest(services)["num"] == 3345
    assert tools_mod.get(services, tools_mod.GetParams(num=1))["num"] == 1
    assert tools_mod.random(services)["random"] is True
    status_ok = tools_mod.status(services)
    assert isinstance(status_ok, dict) and status_ok["ok"] is True

    missing = tools_mod.get(services, tools_mod.GetParams(num=404))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"
    assert "comics_latest" not in str(missing.message)
    assert "#404" in str(missing.message)

    def boom_latest(self, *args, **kwargs):
        raise store_mod.ComicsError("xkcd: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.ComicsStore, "latest", boom_latest)
    failed = tools_mod.latest(services)
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "http"
    assert "503" in str(failed.message)

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.ComicsStore, "random", kaboom)
    generic = tools_mod.random(services)
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.GetParams()
    with pytest.raises(ValidationError):
        tools_mod.GetParams(num=0)
    with pytest.raises(ValidationError):
        tools_mod.GetParams(num=-3)
    with pytest.raises(ValidationError):
        tools_mod.GetParams(num=1, extra_key="nope")
    assert tools_mod.GetParams(num=5).num == 5


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="comics-desk", services=services)

    root_cmd = _cli_handler(module, "comics")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva comics status" in root_result.text
    assert "no search API" in root_result.text

    status_cmd = _cli_handler(module, "comics status")
    plain = status_cmd(ctx, {})
    assert plain.status == 0
    assert "#3345 Cover (2027-01-01)" in plain.text
    assert "CC BY-NC 2.5" in plain.text
    assert "search: none" in plain.text
    as_json = status_cmd(ctx, {"json": True})
    assert as_json.status == 0
    parsed_status = json.loads(as_json.text)
    assert parsed_status["latest_verified_num"] == 3345
    assert parsed_status["license"] == "CC BY-NC 2.5"

    not_found = store_mod.ComicsError("xkcd: HTTP 404 (not found).", reason="not_found")

    def fake_get_json(self, source, url):
        if url == "https://xkcd.com/info.0.json":
            return LATEST
        if url.endswith("/1/info.0.json"):
            return COMIC_1
        if url.endswith("/404/info.0.json"):
            raise not_found
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.ComicsStore, "_get_json", fake_get_json)

    latest_cmd = _cli_handler(module, "comics latest")
    plain_latest = latest_cmd(ctx, {"json": False})
    assert plain_latest.status == 0
    assert "xkcd #3345: Cover (2027-01-01)" in plain_latest.text
    assert "alt:" in plain_latest.text
    json_latest = latest_cmd(ctx, {"json": True})
    assert json.loads(json_latest.text)["num"] == 3345

    get_cmd = _cli_handler(module, "comics get")
    plain_get = get_cmd(ctx, {"num": 1, "json": False})
    assert plain_get.status == 0
    assert "xkcd #1: Barrel - Part 1 (2006-01-01)" in plain_get.text
    assert "transcript:" in plain_get.text
    json_get = get_cmd(ctx, {"num": 1, "json": True})
    assert json.loads(json_get.text)["title"] == "Barrel - Part 1"
    bad_get = get_cmd(ctx, {"num": 404, "json": False})
    assert bad_get.status == 1
    assert bad_get.text.startswith("✗")
    assert "comics_latest" in bad_get.text
    bad_input = get_cmd(ctx, {"num": None, "json": False})
    assert bad_input.status == 1 and bad_input.text.startswith("✗")

    monkeypatch.setattr(store_mod.secrets, "randbelow", lambda n: 0)
    random_cmd = _cli_handler(module, "comics random")
    plain_random = random_cmd(ctx, {"json": False})
    assert plain_random.status == 0
    assert "Random xkcd (1..3345):" in plain_random.text
    assert "xkcd #1: Barrel - Part 1" in plain_random.text
    json_random = random_cmd(ctx, {"json": True})
    parsed_random = json.loads(json_random.text)
    assert parsed_random["num"] == 1
    assert parsed_random["random"] is True
    assert parsed_random["latest_num"] == 3345
