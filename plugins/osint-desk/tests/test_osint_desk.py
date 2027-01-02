"""OSINT Desk: manifest, source normalizers, dossiers, CLI and errors (offline)."""
from __future__ import annotations

import io
import json
import re
import urllib.parse
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from hermes_sdk import CliContext, HttpError, HttpResponse, ToolError
from hermes_sdk.testing import FakeServices

from osint_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()

DDG_HTML = """
<html><body>
<a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fclimate&amp;rut=abc" class='result-link'>What is <b>Climate</b> Change?</a>
<td class='result-snippet'><b>Climate</b> change snippet &amp; more</td>
<a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fclimate&amp;rut=xyz" class='result-link'>Duplicate Climate</a>
<td class='result-snippet'>A much longer duplicate snippet that should win the merge over the short one</td>
<a href="https://example.net/direct" class="result-link">Direct &amp; Plain</a>
<td class="result-snippet">Direct snippet</td>
<a href="javascript:alert(1)" class='result-link'>Bad link</a>
<td class='result-snippet'>bad snippet</td>
</body></html>
"""

BRAVE_PAYLOAD = {
    "web": {
        "results": [
            {
                "title": "Brave <b>Climate</b>",
                "url": "https://example.com/climate",
                "description": "Brave snippet that is by far the longest snippet among all of the merged providers here",
            },
            {"title": "Brave Two", "url": "https://brave.example.org/two", "description": "second"},
            {"title": "Bad", "url": "javascript:alert(1)", "description": "nope"},
        ]
    }
}

TAVILY_PAYLOAD = {
    "results": [
        {
            "title": "Tavily Climate",
            "url": "https://tavily.example.com/a",
            "content": "Tavily content snippet",
            "score": 0.75,
            "published_date": "2027-01-01",
        }
    ]
}

GDELT_PAYLOAD = {
    "articles": [
        {
            "url": "https://www.gdelt.example.com/a",
            "title": "GDELT <b>Story</b> &amp; More",
            "seendate": "20270102T080000Z",
            "domain": "WWW.GDELT.EXAMPLE.COM",
            "language": "English",
            "sourcecountry": "Canada",
        },
        {"url": "javascript:alert(1)", "title": "bad", "domain": "evil.example"},
        {"url": "https://www.gdelt.example.com/a", "title": "dup", "seendate": "20270102T090000Z"},
    ]
}

GOOGLE_RSS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<rss version="2.0"><channel><title>Google News</title>'
    "<item><title>Google &amp; Climate</title>"
    "<link>https://news.example.com/story1</link>"
    "<pubDate>Thu, 02 Jan 2027 08:00:00 GMT</pubDate>"
    "<description>&lt;p&gt;Snippet &lt;b&gt;text&lt;/b&gt; here&lt;/p&gt;</description>"
    '<source url="https://news.example.com">Example News</source></item>'
    "<item><title>Duplicate Story</title>"
    "<link>https://www.gdelt.example.com/a</link>"
    "<pubDate>Thu, 02 Jan 2027 09:00:00 GMT</pubDate>"
    "<description>dupe</description></item>"
    "</channel></rss>"
)

WIKI_SEARCH_PAYLOAD = {
    "query": {
        "search": [
            {
                "title": "Climate change",
                "pageid": 123,
                "snippet": '<span class="searchmatch">Climate</span> change snippet',
                "timestamp": "2027-01-01T00:00:00Z",
            },
            {"title": "Climate", "pageid": 124, "snippet": "short snippet"},
        ]
    }
}

WIKI_SUMMARIES_PAYLOAD = {
    "query": {
        "pages": {
            "123": {
                "title": "Climate change",
                "extract": "Summary text here. Second sentence.",
                "pageprops": {"wikibase_item": "Q125928"},
            },
            "124": {"title": "Climate", "extract": "Other summary.", "pageprops": {}},
        }
    }
}


def _claims(mapping):
    return {
        prop: [
            {"mainsnak": {"datavalue": {"value": {"id": value_id}}}}
            for value_id in value_ids
        ]
        for prop, value_ids in mapping.items()
    }


def _entity_payload(qid, label, description, claims):
    return {
        "entities": {
            qid: {
                "id": qid,
                "labels": {"en": {"value": label}},
                "descriptions": {"en": {"value": description}},
                "claims": claims,
            }
        }
    }


ENTITIES = {
    "Q125928": _entity_payload(
        "Q125928",
        "climate change",
        "change in the climate system",
        {
            **_claims({"P31": ["Q16686448"], "P279": ["Q5280", "Q125928"], "P18": ["Q999"]}),
            "P170": [{"mainsnak": {"datavalue": {"value": "not-an-item"}}}],
        },
    ),
    "Q999": _entity_payload("Q999", "example image", "an image entity", _claims({"P279": ["Q125928"]})),
    "Q5280": _entity_payload("Q5280", "geological era", "an era", {}),
    "Q16686448": _entity_payload(
        "Q16686448", "phenomenon", "a phenomenon", _claims({"P279": ["Q777"]})
    ),
    "Q777": _entity_payload("Q777", "deep entity", "two hops away", {}),
}

CANADA_SEARCH_PAYLOAD = {
    "success": True,
    "result": {
        "count": 2,
        "results": [
            {
                "id": "ca-id-1",
                "name": "ca-one",
                "title": {"en": "Canadian One", "fr": "Canadien Un"},
                "notes": "<p>Notes <b>one</b></p>",
                "organization": {"title": "Dept One", "name": "dept-one"},
                "url": "https://open.canada.ca/data/en/dataset/ca-id-1",
                "num_resources": 3,
                "metadata_modified": "2027-01-01T00:00:00Z",
            },
            {
                "id": "ca-id-2",
                "name": "ca-two",
                "title": None,
                "notes": "",
                "organization": "Plain Org",
                "url": "javascript:alert(1)",
                "num_resources": "many",
                "metadata_modified": None,
            },
        ],
    },
}

CANADA_DETAIL_PAYLOAD = {
    "success": True,
    "result": {
        "id": "ca-id-1",
        "name": "ca-one",
        "title": {"en": "Canadian One"},
        "notes": "Detail notes",
        "organization": {"title": "Dept One"},
        "url": "https://open.canada.ca/data/en/dataset/ca-id-1",
        "num_resources": 2,
        "metadata_modified": "2027-01-01T00:00:00Z",
        "resources": [
            {"name": "CSV file", "format": "CSV", "url": "https://example.com/data.csv"},
            {"name": "bad", "format": "JSON", "url": "javascript:alert(1)"},
        ],
    },
}

US_SEARCH_PAYLOAD = {
    "results": [
        {
            "title": "US One",
            "slug": "us-one",
            "identifier": "id-us-1",
            "description": "Desc <b>us</b> text",
            "organization": {"title": "Agency One", "slug": "agency-one"},
            "publisher": "Publisher One",
            "dcat": {"modified": "2027-01-02", "distribution": [{}, {}, {}]},
        },
        {"title": "Other", "slug": "other", "identifier": "id-other", "description": "", "dcat": {}},
    ]
}

CDX_PAYLOAD = [
    ["urlkey", "timestamp", "original", "mimetype", "statuscode", "digest",
     "redirect", "robotflags", "length", "filename"],
    ["com,example)", "20270102000000", "https://example.com/", "text/html", "200",
     "ABC123", "-", "", "1234", "file.warc.gz"],
    ["com,example)", "20260102000000", "https://example.com/", "text/html", "404",
     "DEF456", "-", "", "222", "file2.warc.gz"],
    "junk-row",
]

GITHUB_REPOS_PAYLOAD = {
    "total_count": 99,
    "incomplete_results": False,
    "items": [
        {
            "full_name": "example/climate",
            "name": "climate",
            "html_url": "https://github.com/example/climate",
            "description": "Climate tools",
            "stargazers_count": 12,
            "forks_count": 3,
            "language": "Python",
            "updated_at": "2027-01-01T00:00:00Z",
            "owner": {"login": "example"},
        },
        {"full_name": "bad/repo", "html_url": "javascript:alert(1)"},
    ],
}

GITHUB_CODE_PAYLOAD = {
    "total_count": 1,
    "incomplete_results": False,
    "items": [
        {
            "name": "main.py",
            "path": "src/main.py",
            "html_url": "https://github.com/example/climate/blob/main/src/main.py",
            "repository": {"full_name": "example/climate"},
            "text_matches": [{"fragment": "the <b>climate</b> code"}],
        }
    ],
}


def _payload_for(url):
    """Router used by wiki/deep/CLI tests (substring priority order matters)."""
    entity_match = re.search(r"Special:EntityData/(Q[0-9]+)\.json", url)
    if entity_match:
        return ENTITIES[entity_match.group(1)]
    if "wbsearchentities" in url:
        return {"search": [{"id": "Q125928", "label": "climate change"}]}
    if "extracts" in url:
        return WIKI_SUMMARIES_PAYLOAD
    if "list=search" in url:
        return WIKI_SEARCH_PAYLOAD
    if "api.gdeltproject.org" in url:
        return GDELT_PAYLOAD
    if "news.google.com" in url:
        return GOOGLE_RSS
    if "lite.duckduckgo.com" in url:
        return DDG_HTML
    if "package_show" in url:
        return CANADA_DETAIL_PAYLOAD
    if "package_search" in url:
        return CANADA_SEARCH_PAYLOAD
    if "catalog.data.gov" in url:
        return US_SEARCH_PAYLOAD
    if "cdx/search/cdx" in url:
        return CDX_PAYLOAD
    if "wayback/available" in url:
        return {
            "archived_snapshots": {
                "closest": {
                    "available": True,
                    "url": "https://web.archive.org/web/20270102000000/https://example.com/",
                    "timestamp": "20270102000000",
                    "status": "200",
                }
            }
        }
    if "advancedsearch.php" in url:
        return {
            "response": {
                "numFound": 42,
                "docs": [
                    {
                        "identifier": "abc123",
                        "title": "Title <b>One</b>",
                        "description": "A description",
                        "year": "2020",
                        "mediatype": "texts",
                    },
                    {"title": "missing identifier"},
                ],
            }
        }
    if "search/repositories" in url:
        return GITHUB_REPOS_PAYLOAD
    if "search/code" in url:
        return GITHUB_CODE_PAYLOAD
    if "api.search.brave.com" in url:
        return BRAVE_PAYLOAD
    if "api.tavily.com" in url:
        return TAVILY_PAYLOAD
    raise AssertionError(f"unexpected URL: {url}")


def _services(tmp_path, http=None, secrets=None, **settings):
    return FakeServices(
        profile_home=tmp_path, settings=settings, secrets=secrets or {}, http=http
    ).to_services()


def _store(tmp_path, fetcher=None, http=None, secrets=None, **settings):
    store_mod = submodule("store")
    return store_mod.OsintStore(
        _services(tmp_path, http=http, secrets=secrets, **settings),
        fetcher=fetcher,
        clock=lambda: NOW,
    )


def _fetcher(routes):
    calls = []

    def fetch(method, url, headers, body):
        calls.append((method, url, dict(headers), body))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {method} {url}")

    return fetch, calls


def _router_fetcher():
    calls = []

    def fetch(method, url, headers, body):
        calls.append((method, url, dict(headers), body))
        return _payload_for(url)

    return fetch, calls


def _q(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeHttp:
    """services.http stand-in routing by the same payload table."""

    def __init__(self, router=True):
        self.calls = []
        self.router = router
        self.error = None

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}),
             "content": content, "timeout": timeout}
        )
        if self.error is not None:
            raise self.error
        payload = _payload_for(url)
        if isinstance(payload, (bytes, bytearray)):
            body = bytes(payload)
        elif isinstance(payload, str):
            body = payload.encode("utf-8")
        else:
            body = json_module_dumps(payload)
        return HttpResponse(200, {}, body)


def json_module_dumps(payload):
    return json.dumps(payload).encode("utf-8")


class _FakeResponse:
    def __init__(self, payload, status=200):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# ---------------------------------------------------------------- manifest/status

def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "osint_archive", "osint_deep", "osint_github", "osint_govdata",
        "osint_news", "osint_search", "osint_status", "osint_wiki",
    ]
    assert all(tool.toolset == "osint-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: osint-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    for key in ("brave_api_key:", "tavily_api_key:", "github_token:", "request_timeout_seconds:"):
        assert f"  {key}" in text
    for env in ("BRAVE_API_KEY", "TAVILY_API_KEY", "GITHUB_TOKEN"):
        assert env in text
    assert "catalog.data.gov" in text and "404" in text
    cli_names = sorted(
        item.name for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "osint", "osint archive", "osint deep", "osint github", "osint govdata",
        "osint news", "osint search", "osint status", "osint wiki",
    ]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "assets/banner.png" in readme and "1200×600" in readme


def test_status_no_network_and_key_presence(tmp_path):
    store = _store(
        tmp_path,
        secrets={"TAVILY_API_KEY": "placeholder-tavily-key"},
        brave_api_key="placeholder-brave-key",
        github_token="placeholder-github-token",
        request_timeout_seconds=9,
    )
    # Any fetch would explode: status must not touch the network.
    fetch, _calls = _fetcher({})
    store_no_fetch = _store(
        tmp_path, fetcher=fetch,
        secrets={"TAVILY_API_KEY": "placeholder-tavily-key"},
        brave_api_key="placeholder-brave-key",
        github_token="placeholder-github-token",
        request_timeout_seconds=9,
    )
    status = store_no_fetch.status()
    assert status["ok"] is True
    assert status["plugin"] == "osint-desk"
    assert status["version"] == "0.1.0"
    assert status["checked_at"] == "2027-01-02T16:00:00Z"
    assert status["timeout_seconds"] == 9.0
    assert status["settings"] == {
        "request_timeout_seconds": 9.0,
        "brave_api_key_configured": True,
        "tavily_api_key_configured": True,
        "github_token_configured": True,
    }
    assert status["settings_errors"] == []
    sources = status["sources"]
    assert sources["brave"]["configured"] is True
    assert sources["brave"]["key_source"] == "settings"
    assert sources["tavily"]["configured"] is True
    assert sources["tavily"]["key_source"] == "environment"
    assert sources["github"]["configured"] is True
    assert sources["github"]["key_source"] == "settings"
    assert sources["duckduckgo_lite"]["key_required"] is False
    assert sources["gdelt"]["verified"] is True
    assert sources["us_catalog"]["verified"] is True
    assert "404" in sources["us_catalog"]["verification"]
    assert sources["wayback_cdx"]["verified"] is False
    assert "timed out" in sources["wayback_cdx"]["verification"]
    assert sources["brave"]["verified"] is False
    assert sources["tavily"]["verified"] is False
    assert status["uses_sdk_http"] is False
    assert "api.github.com" in status["allowed_hosts"]
    assert status["limits"]["wiki"]["max_depth"] == 2
    # Secrets never appear anywhere in the status payload.
    blob = json.dumps(status)
    for placeholder in ("placeholder-brave-key", "placeholder-tavily-key", "placeholder-github-token"):
        assert placeholder not in blob
    # Invalid timeout setting is reported, with the 20s default applied.
    bad = _store(tmp_path, request_timeout_seconds="not-a-number").status()
    assert bad["timeout_seconds"] == 20.0
    assert bad["settings_errors"] and "request_timeout_seconds" in bad["settings_errors"][0]
    assert store.status()["sources"]["duckduckgo_lite"]["configured"] is True


def test_source_files_have_no_emails_or_placeholder_secrets():
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    for name in ("__init__.py", "cli.py", "tools.py", "store.py", "plugin.yaml", "README.md", "pyproject.toml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert not email_re.search(text), f"email-like text in {name}"
        assert "placeholder-" not in text, f"placeholder secret leaked into {name}"


def test_banner_png_dimensions():
    data = (ROOT / "assets" / "banner.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    assert (width, height) == (1200, 600)


# ---------------------------------------------------------------- web search

BING_HTML = """
<html><body><ol id="b_results">
<li class="b_algo" data-id="1"><div class="b_title"><h2><a href="https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9leGFtcGxlLm9yZy9jYW5hbA==&amp;p=xyz" target="_blank">Canal Guide &amp; Locks</a></h2></div>
<div class="b_caption"><p>Guides to canal locks, visitor centres and viewing spots.</p></div></li>
<li class="b_algo" data-id="2"><h2><a href="https://example.net/locks" target="_blank">Lock Schedules</a></h2>
<p>Seasonal lock hours and notices for visitors.</p></li>
</ol></body></html>
"""

DDG_ANOMALY_HTML = "<html><body><p>Unfortunately, bots use DuckDuckGo too. anomaly-modal</p></body></html>"


def test_search_duckduckgo_parse_and_dedupe(tmp_path):
    fetch, calls = _fetcher({"lite.duckduckgo.com": DDG_HTML})
    store = _store(tmp_path, fetcher=fetch)
    result = store.search("climate change")
    assert result["provider"] == "auto"
    assert result["providers_ok"] == ["duckduckgo"]
    assert result["partial"] is False
    assert result["count"] == 2
    first, second = result["results"]
    assert first["url"] == "https://example.com/climate"
    assert first["title"] == "What is Climate Change?"
    # The longer duplicate snippet wins the merge.
    assert first["snippet"].startswith("A much longer duplicate snippet")
    assert second["url"] == "https://example.net/direct"
    assert second["title"] == "Direct & Plain"
    assert _q(calls[0][1]) == {"q": ["climate change"]}
    assert calls[0][3] is None


def test_search_brave_tavily_auto_merge_and_headers(tmp_path):
    fetch, calls = _fetcher(
        {
            "lite.duckduckgo.com": DDG_HTML,
            "api.search.brave.com": BRAVE_PAYLOAD,
            "api.tavily.com": TAVILY_PAYLOAD,
        }
    )
    store = _store(
        tmp_path, fetcher=fetch,
        brave_api_key="placeholder-brave-key",
        tavily_api_key="placeholder-tavily-key",
    )
    result = store.search("climate", provider="auto", limit=10)
    assert result["providers_ok"] == ["duckduckgo", "brave", "tavily"]
    urls = [r["url"] for r in result["results"]]
    assert urls[0] == "https://example.com/climate"
    merged = result["results"][0]
    assert merged["providers"] == ["duckduckgo", "brave"]
    assert merged["snippet"].startswith("Brave snippet")
    tavily_row = [r for r in result["results"] if r["provider"] == "tavily"][0]
    assert tavily_row["score"] == 0.75
    assert tavily_row["published"] == "2027-01-01"
    # Provider request shapes (secrets live only in captured headers).
    brave_call = [c for c in calls if "brave" in c[1]][0]
    assert brave_call[0] == "GET"
    assert brave_call[2]["X-Subscription-Token"] == "placeholder-brave-key"
    assert _q(brave_call[1])["q"] == ["climate"]
    tavily_call = [c for c in calls if "tavily" in c[1]][0]
    assert tavily_call[0] == "POST"
    assert tavily_call[2]["Authorization"] == "Bearer placeholder-tavily-key"
    body = json.loads(tavily_call[3].decode("utf-8"))
    assert body["query"] == "climate" and body["topic"] == "general" and body["max_results"] == 10
    blob = json.dumps(result)
    assert "placeholder-brave-key" not in blob and "placeholder-tavily-key" not in blob


def test_search_missing_key_and_partial_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({})
    store = _store(tmp_path, fetcher=fetch)
    for provider in ("brave", "tavily"):
        with pytest.raises(store_mod.OsintError) as info:
            store.search("climate", provider=provider)
        assert info.value.reason == "missing_key"
    with pytest.raises(store_mod.OsintError) as info:
        store.search("climate", provider="alta-vista-x")
    assert info.value.reason == "invalid_provider"

    # Auto: DuckDuckGo fails, Brave (configured) still returns -> partial.
    fetch, _ = _fetcher(
        {"lite.duckduckgo.com": RuntimeError("boom"), "api.search.brave.com": BRAVE_PAYLOAD}
    )
    store = _store(tmp_path, fetcher=fetch, brave_api_key="placeholder-brave-key")
    result = store.search("climate")
    assert result["partial"] is True
    assert result["providers_ok"] == ["brave"]
    assert result["errors"][0]["provider"] == "duckduckgo"
    assert result["errors"][0]["reason"] == "network"

    # All providers fail -> ToolError-shaped OsintError from the store.
    fetch, _ = _fetcher({"lite.duckduckgo.com": RuntimeError("boom")})
    store = _store(tmp_path, fetcher=fetch)
    with pytest.raises(store_mod.OsintError) as info:
        store.search("climate")
    assert info.value.reason == "network"

    fetch, _ = _fetcher({"lite.duckduckgo.com": DDG_HTML})
    store = _store(tmp_path, fetcher=fetch)
    assert store.search("climate", limit=999)["limit"] == 20
    assert store.search("climate", limit=0)["limit"] == 1
    for bad_limit in (True, "abc"):
        with pytest.raises(store_mod.OsintError) as info:
            store.search("climate", limit=bad_limit)
        assert info.value.reason == "invalid_limit"
    for bad_query in (None, "", "   ", "a\nb", "x" * 501):
        with pytest.raises(store_mod.OsintError) as info:
            store.search(bad_query)
        assert info.value.reason == "invalid_query"


# ---------------------------------------------------------------- news

def test_news_gdelt_google_dedupe_and_shape(tmp_path):
    fetch, calls = _fetcher(
        {"api.gdeltproject.org": GDELT_PAYLOAD, "news.google.com": GOOGLE_RSS}
    )
    store = _store(tmp_path, fetcher=fetch)
    result = store.news("climate", source="auto", limit=10, timespan="7d")
    assert result["sources_ok"] == ["gdelt", "google"]
    assert result["partial"] is False
    assert result["duplicates"] == 2  # one inside GDELT, one Google copy of the GDELT story
    assert result["count"] == 2
    first = result["articles"][0]
    assert first["source"] == "gdelt"
    assert first["title"] == "GDELT Story & More"
    assert first["published"] == "2027-01-02T08:00:00Z"
    assert first["domain"] == "www.gdelt.example.com"
    second = result["articles"][1]
    assert second["source"] == "google_news"
    assert second["title"] == "Google & Climate"
    assert second["published"] == "2027-01-02T08:00:00Z"
    assert second["outlet"] == "Example News"
    assert second["snippet"] == "Snippet text here"
    gdelt_url = [c[1] for c in calls if "gdelt" in c[1]][0]
    query = _q(gdelt_url)
    assert query["mode"] == ["artlist"] and query["format"] == ["json"]
    assert query["timespan"] == ["7d"] and query["sort"] == ["hybridrel"]


def test_news_partial_rate_limit_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(
        {"api.gdeltproject.org": RuntimeError("boom"), "news.google.com": GOOGLE_RSS}
    )
    store = _store(tmp_path, fetcher=fetch)
    result = store.news("climate")
    assert result["partial"] is True
    assert result["sources_ok"] == ["google"]
    assert result["errors"][0]["source"] == "gdelt"

    fetch, _ = _fetcher(
        {"api.gdeltproject.org": (429, {}, b"Please limit requests to one every 5 seconds.")}
    )
    store = _store(tmp_path, fetcher=fetch)
    with pytest.raises(store_mod.OsintError) as info:
        store.news("climate", source="gdelt")
    assert info.value.reason == "rate_limited"

    fetch, _ = _fetcher(
        {"api.gdeltproject.org": RuntimeError("boom"), "news.google.com": RuntimeError("bang")}
    )
    store = _store(tmp_path, fetcher=fetch)
    with pytest.raises(store_mod.OsintError):
        store.news("climate")

    fetch, _ = _fetcher({"news.google.com": GOOGLE_RSS})
    store = _store(tmp_path, fetcher=fetch)
    with pytest.raises(store_mod.OsintError) as info:
        store.news("climate", timespan="2h")
    assert info.value.reason == "invalid_timespan"
    with pytest.raises(store_mod.OsintError) as info:
        store.news("climate", source="rss")
    assert info.value.reason == "invalid_source"
    assert store.news("climate", source="GOOGLE")["requested_source"] == "google"


# ---------------------------------------------------------------- wiki

def test_wiki_search_summaries_and_wikidata_depth0(tmp_path):
    fetch, calls = _router_fetcher()
    store = _store(tmp_path, fetcher=fetch)
    result = store.wiki("climate change", limit=5, depth=0)
    assert result["count"] == 2
    first = result["results"][0]
    assert first["title"] == "Climate change"
    assert first["snippet"] == "Climate change snippet"
    assert first["summary"] == "Summary text here. Second sentence."
    assert first["wikidata_id"] == "Q125928"
    assert first["url"] == "https://en.wikipedia.org/wiki/Climate_change"
    entity = result["wikidata"]["entity"]
    assert entity["id"] == "Q125928"
    assert entity["label"] == "climate change"
    assert entity["description"] == "change in the climate system"
    # Sorted, deduped, item-valued claims only (string P170 value excluded).
    assert entity["relations"] == [
        {"property": "P18", "value_id": "Q999"},
        {"property": "P279", "value_id": "Q125928"},
        {"property": "P279", "value_id": "Q5280"},
        {"property": "P31", "value_id": "Q16686448"},
    ]
    assert entity["relations_count"] == 4
    assert result["wikidata"]["expanded"] == []
    entity_calls = [c for c in calls if "Special:EntityData" in c[1]]
    assert len(entity_calls) == 1 and "Q125928.json" in entity_calls[0][1]


def test_wiki_rabbit_hole_depth1_and_depth2_cycle_safe(tmp_path):
    fetch, calls = _router_fetcher()
    store = _store(tmp_path, fetcher=fetch)
    depth1 = store.wiki("climate change", depth=1)
    expanded1 = depth1["wikidata"]["expanded"]
    # Root relations in sorted order; self-loop Q125928 is visited and skipped.
    assert [n["id"] for n in expanded1] == ["Q999", "Q5280", "Q16686448"]
    assert all(n["depth"] == 1 for n in expanded1)
    assert expanded1[0]["via"] == {"from_id": "Q125928", "property": "P18"}
    assert expanded1[0]["relations"] == [{"property": "P279", "value_id": "Q125928"}]

    fetch, calls = _router_fetcher()
    store = _store(tmp_path, fetcher=fetch)
    depth2 = store.wiki("climate change", depth=2)
    expanded2 = depth2["wikidata"]["expanded"]
    ids = [n["id"] for n in expanded2]
    assert ids == ["Q999", "Q5280", "Q16686448", "Q777"]
    assert expanded2[-1]["depth"] == 2
    assert expanded2[-1]["via"] == {"from_id": "Q16686448", "property": "P279"}
    entity_calls = [c[1] for c in calls if "Special:EntityData" in c[1]]
    # Root once + each related entity once (cycle-safe, no refetch of Q125928).
    assert len(entity_calls) == 5
    assert entity_calls.count("https://www.wikidata.org/wiki/Special:EntityData/Q125928.json") == 1
    assert depth2["caps"] == {"max_depth": 2, "max_related_per_entity": 5, "max_entities": 12}


def test_wiki_summary_failure_warns_and_depth_validation(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(method, url, headers, body):
        calls.append(url)
        if "extracts" in url:
            raise RuntimeError("extracts down")
        return _payload_for(url)

    store = _store(tmp_path, fetcher=fetch)
    result = store.wiki("climate change", depth=0)
    assert result["count"] == 2
    assert "summary" not in result["results"][0]
    assert result["warnings"][0]["section"] == "wikipedia_summaries"
    assert result["wikidata"]["entity"]["id"] == "Q125928"

    fetch, _ = _router_fetcher()
    store = _store(tmp_path, fetcher=fetch)
    assert store.wiki("climate", depth=99)["depth"] == 2  # clamped at store level
    assert store.wiki("climate", limit=999)["limit"] == 10
    with pytest.raises(store_mod.OsintError) as info:
        store.wiki("climate", depth=True)
    assert info.value.reason == "invalid_depth"
    with pytest.raises(store_mod.OsintError) as info:
        store.wiki("x" * 301)
    assert info.value.reason == "invalid_query"


# ---------------------------------------------------------------- govdata

def test_govdata_canada_search_normalize_and_params(tmp_path):
    fetch, calls = _fetcher({"package_search": CANADA_SEARCH_PAYLOAD})
    store = _store(tmp_path, fetcher=fetch)
    result = store.govdata("climate", portal="canada", limit=5, start=10)
    assert result["mode"] == "search" and result["total"] == 2 and result["count"] == 2
    first = result["datasets"][0]
    assert first["title"] == "Canadian One"
    assert first["description"] == "Notes one"
    assert first["organization"] == "Dept One"
    assert first["resources_count"] == 3
    second = result["datasets"][1]
    assert second["title"] == "ca-id-2"  # falls back to id
    assert second["url"] == "https://open.canada.ca/data/en/dataset/ca-id-2"
    assert second["resources_count"] is None
    query = _q(calls[0][1])
    assert query == {"q": ["climate"], "rows": ["5"], "start": ["10"]}
    assert calls[0][1].startswith("https://open.canada.ca/data/api/3/action/package_search?")


def test_govdata_us_search_and_auto_partial(tmp_path):
    fetch, calls = _fetcher({"catalog.data.gov": US_SEARCH_PAYLOAD})
    store = _store(tmp_path, fetcher=fetch)
    result = store.govdata("climate", portal="us", limit=5, start=3)
    assert result["count"] == 2 and result["total"] is None
    first = result["datasets"][0]
    assert first["title"] == "US One"
    assert first["name"] == "us-one" and first["id"] == "id-us-1"
    assert first["organization"] == "Agency One"
    assert first["resources_count"] == 3
    assert first["url"] == "https://catalog.data.gov/dataset/us-one"
    assert result["warnings"] and "start is ignored" in result["warnings"][0]["message"]
    query = _q(calls[0][1])
    assert query["_format"] == ["json"] and query["q"] == ["climate"] and query["per_page"] == ["5"]

    fetch, _ = _fetcher(
        {"package_search": CANADA_SEARCH_PAYLOAD, "catalog.data.gov": RuntimeError("down")}
    )
    store = _store(tmp_path, fetcher=fetch)
    auto = store.govdata("climate", portal="auto")
    assert auto["partial"] is True
    assert auto["portals_ok"] == ["canada"]
    assert auto["errors"][0]["portal"] == "us"
    assert auto["count"] == 2


def test_govdata_detail_modes_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"package_show": CANADA_DETAIL_PAYLOAD})
    store = _store(tmp_path, fetcher=fetch)
    detail = store.govdata(portal="canada", dataset_id="ca-id-1")
    assert detail["mode"] == "detail" and detail["count"] == 1
    dataset = detail["datasets"][0]
    assert dataset["resources"][0]["url"] == "https://example.com/data.csv"
    assert dataset["resources"][1]["url"] is None
    assert _q(calls[0][1]) == {"id": ["ca-id-1"]}

    fetch, _ = _fetcher({"catalog.data.gov": US_SEARCH_PAYLOAD})
    store = _store(tmp_path, fetcher=fetch)
    us_detail = store.govdata(portal="us", dataset_id="us-one")
    assert us_detail["datasets"][0]["title"] == "US One"
    assert us_detail["datasets"][0]["resources"] == []
    with pytest.raises(store_mod.OsintError) as info:
        store.govdata(portal="us", dataset_id="missing-slug")
    assert info.value.reason == "not_found"

    with pytest.raises(store_mod.OsintError) as info:
        store.govdata(portal="auto", dataset_id="ca-id-1")
    assert info.value.reason == "invalid_portal"
    with pytest.raises(store_mod.OsintError) as info:
        store.govdata(portal="canada", dataset_id="bad id!")
    assert info.value.reason == "invalid_dataset_id"
    with pytest.raises(store_mod.OsintError) as info:
        store.govdata(portal="france")
    assert info.value.reason == "invalid_portal"
    with pytest.raises(store_mod.OsintError) as info:
        store.govdata(portal="canada", start=True)
    assert info.value.reason == "invalid_start"
    with pytest.raises(store_mod.OsintError) as info:
        store.govdata(None, portal="canada")
    assert info.value.reason == "invalid_query"

    fetch, _ = _fetcher(
        {"package_search": {"success": False, "error": {"message": "plain bad thing"}}}
    )
    store = _store(tmp_path, fetcher=fetch)
    with pytest.raises(store_mod.OsintError) as info:
        store.govdata("climate", portal="canada")
    assert info.value.reason == "upstream_error"
    assert "plain bad thing" in str(info.value)


# ---------------------------------------------------------------- archive

def test_archive_cdx_availability_ia(tmp_path):
    fetch, calls = _fetcher({"cdx/search/cdx": CDX_PAYLOAD})
    store = _store(tmp_path, fetcher=fetch)
    result = store.archive("example.com", mode="cdx", limit=10, from_year=2023, to_year=2024)
    assert result["count"] == 2
    first = result["captures"][0]
    assert first["timestamp"] == "20270102000000"
    assert first["url"] == "https://web.archive.org/web/20270102000000/https://example.com/"
    assert first["statuscode"] == "200"
    query = _q(calls[0][1])
    assert query["url"] == ["example.com"] and query["output"] == ["json"]
    assert query["from"] == ["2023"] and query["to"] == ["2024"]

    fetch, _ = _fetcher(
        {
            "wayback/available": {
                "archived_snapshots": {
                    "closest": {
                        "available": True,
                        "url": "https://web.archive.org/web/20270102000000/https://example.com/",
                        "timestamp": "20270102000000",
                        "status": "200",
                    }
                }
            }
        }
    )
    store = _store(tmp_path, fetcher=fetch)
    avail = store.archive("example.com/page", mode="availability", timestamp="20270101")
    assert avail["count"] == 1
    assert avail["snapshot"]["available"] is True
    assert avail["snapshot"]["timestamp"] == "20270102000000"

    fetch, _ = _fetcher({"wayback/available": {"archived_snapshots": {}}})
    store = _store(tmp_path, fetcher=fetch)
    none_avail = store.archive("example.com", mode="availability")
    assert none_avail["count"] == 0 and none_avail["snapshot"] is None

    fetch, calls = _fetcher(
        {
            "advancedsearch.php": {
                "response": {
                    "numFound": 42,
                    "docs": [
                        {"identifier": "abc123", "title": "Title <b>One</b>",
                         "description": "A description", "year": "2020", "mediatype": "texts"},
                        {"title": "missing identifier"},
                    ],
                }
            }
        }
    )
    store = _store(tmp_path, fetcher=fetch)
    ia = store.archive("climate", mode="ia", limit=5)
    assert ia["count"] == 1 and ia["total"] == 42
    doc = ia["documents"][0]
    assert doc["identifier"] == "abc123"
    assert doc["url"] == "https://archive.org/details/abc123"
    assert doc["title"] == "Title One"
    query = _q(calls[0][1])
    assert query["fl[]"] == ["identifier", "title", "description", "year", "mediatype"]
    assert query["output"] == ["json"] and query["rows"] == ["5"]


def test_archive_validation(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({})
    store = _store(tmp_path, fetcher=fetch)
    with pytest.raises(store_mod.OsintError) as info:
        store.archive("example.com", mode="snapshots")
    assert info.value.reason == "invalid_mode"
    for bad_url in ("not a host", "nodot", "http://"):
        with pytest.raises(store_mod.OsintError) as info:
            store.archive(bad_url, mode="cdx")
        assert info.value.reason == "invalid_query"
    with pytest.raises(store_mod.OsintError) as info:
        store.archive("example.com", mode="cdx", from_year=2025, to_year=2020)
    assert info.value.reason == "invalid_year"
    with pytest.raises(store_mod.OsintError) as info:
        store.archive("example.com", mode="cdx", from_year=1700)
    assert info.value.reason == "invalid_year"
    with pytest.raises(store_mod.OsintError) as info:
        store.archive("example.com", mode="availability", timestamp="20x70101")
    assert info.value.reason == "invalid_timestamp"


# ---------------------------------------------------------------- github

def test_github_repositories_normalize_sort_language_token(tmp_path):
    fetch, calls = _fetcher({"search/repositories": GITHUB_REPOS_PAYLOAD})
    store = _store(tmp_path, fetcher=fetch, github_token="placeholder-github-token")
    result = store.github("climate", mode="repositories", limit=5, sort="stars", language="Python")
    assert result["count"] == 1 and result["total_count"] == 99
    assert result["token_configured"] is True
    row = result["results"][0]
    assert row["full_name"] == "example/climate"
    assert row["stars"] == 12 and row["forks"] == 3 and row["owner"] == "example"
    assert result["effective_query"] == "climate language:Python"
    query = _q(calls[0][1])
    assert query["q"] == ["climate language:Python"]
    assert query["sort"] == ["stars"] and query["order"] == ["desc"]
    assert calls[0][2]["Authorization"] == "Bearer placeholder-github-token"
    assert calls[0][2]["X-GitHub-Api-Version"] == "2022-11-28"
    assert "placeholder-github-token" not in json.dumps(result)

    # Default sort is omitted from the request.
    fetch, calls = _fetcher({"search/repositories": GITHUB_REPOS_PAYLOAD})
    store = _store(tmp_path, fetcher=fetch)
    store.github("climate")
    assert "sort" not in _q(calls[0][1])
    assert "Authorization" not in calls[0][2]


def test_github_code_and_auth_error(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"search/code": GITHUB_CODE_PAYLOAD})
    store = _store(tmp_path, fetcher=fetch, github_token="placeholder-github-token")
    result = store.github("climate", mode="code")
    row = result["results"][0]
    assert row["repository"] == "example/climate"
    assert row["path"] == "src/main.py"
    assert row["fragments"] == ["the climate code"]
    assert result["sort"] is None

    fetch, _ = _fetcher({"search/code": (401, {}, b'{"message":"Requires authentication"}')})
    store = _store(tmp_path, fetcher=fetch)
    with pytest.raises(store_mod.OsintError) as info:
        store.github("climate", mode="code")
    assert info.value.reason == "auth"
    assert "Requires authentication" in str(info.value)

    fetch, _ = _fetcher({})
    store = _store(tmp_path, fetcher=fetch)
    with pytest.raises(store_mod.OsintError) as info:
        store.github("climate", mode="users")
    assert info.value.reason == "invalid_mode"
    with pytest.raises(store_mod.OsintError) as info:
        store.github("climate", sort="newest")
    assert info.value.reason == "invalid_sort"
    with pytest.raises(store_mod.OsintError) as info:
        store.github("climate", language="bad lang!")
    assert info.value.reason == "invalid_language"


# ---------------------------------------------------------------- deep

def test_deep_dossier_combines_sections(tmp_path):
    fetch, calls = _router_fetcher()
    store = _store(tmp_path, fetcher=fetch)
    result = store.deep("climate change", limit=5, depth=1)
    assert result["fetched_at"] == "2027-01-02T16:00:00Z"
    assert result["partial"] is False
    assert result["errors"] == []
    assert set(result["sections"]) == {"wiki", "news", "web", "govdata"}
    assert result["counts"] == {
        "wiki_results": 2,
        "news_articles": 2,
        "web_results": 2,
        "gov_datasets": 4,
    }
    assert [s["section"] for s in result["sources"]] == ["wiki", "news", "web", "govdata"]
    assert all(s["fetched_at"] == "2027-01-02T16:00:00Z" for s in result["sources"])
    assert result["sections"]["wiki"]["wikidata"]["entity"]["id"] == "Q125928"
    assert result["sections"]["news"]["articles"][0]["source"] == "gdelt"
    assert result["sections"]["web"]["results"][0]["url"] == "https://example.com/climate"
    assert result["sections"]["govdata"]["datasets"][0]["portal"] == "canada"


def test_deep_partial_and_all_sources_failed(tmp_path):
    store_mod = submodule("store")
    base_fetch, _calls = _router_fetcher()

    def fetch(method, url, headers, body):
        if "open.canada.ca" in url or "catalog.data.gov" in url:
            raise RuntimeError("govdata down")
        return base_fetch(method, url, headers, body)

    store = _store(tmp_path, fetcher=fetch)
    result = store.deep("climate change", limit=3, depth=0)
    assert result["partial"] is True
    assert result["sections"]["govdata"] is None
    assert result["counts"]["gov_datasets"] is None
    assert result["errors"][0]["section"] == "govdata"
    assert result["errors"][0]["reason"] == "network"

    def dead_fetch(method, url, headers, body):
        raise RuntimeError("everything down")

    store = _store(tmp_path, fetcher=dead_fetch)
    with pytest.raises(store_mod.OsintError) as info:
        store.deep("climate change")
    assert info.value.reason == "all_sources_failed"


# ---------------------------------------------------------------- transport

def test_httpservice_path_and_refused(tmp_path):
    store_mod = submodule("store")
    http = _FakeHttp()
    store = _store(tmp_path, http=http, request_timeout_seconds=7)
    assert store.uses_sdk_http is True
    result = store.news("climate", source="gdelt", limit=5)
    assert result["count"] == 1
    call = http.calls[0]
    assert call["method"] == "GET"
    assert call["url"].startswith("https://api.gdeltproject.org/api/v2/doc/doc?")
    assert call["headers"]["User-Agent"].startswith("EvaOsintDesk/0.1")
    assert call["timeout"] == 7.0
    assert call["content"] is None

    http.error = HttpError("blocked by policy", reason="refused")
    with pytest.raises(store_mod.OsintError) as info:
        store.news("climate", source="gdelt")
    assert info.value.reason == "refused"
    assert "blocked by policy" in str(info.value)

    http.error = HttpError("connection reset", reason="failed")
    with pytest.raises(store_mod.OsintError) as info:
        store.news("climate", source="gdelt")
    assert info.value.reason == "network"


def test_httpservice_tavily_post_content(tmp_path):
    http = _FakeHttp()
    store = _store(tmp_path, http=http, tavily_api_key="placeholder-tavily-key")
    result = store.search("climate", provider="tavily", limit=3)
    assert result["count"] == 1
    call = http.calls[0]
    assert call["method"] == "POST"
    sent = json.loads(call["content"].decode("utf-8"))
    assert sent["query"] == "climate" and sent["max_results"] == 3
    assert call["headers"]["Authorization"] == "Bearer placeholder-tavily-key"
    assert "placeholder-tavily-key" not in json.dumps(result)


def test_allowed_hosts_enforced_before_fetch(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({})
    store = _store(tmp_path, fetcher=fetch)
    for bad_url in (
        "https://evil.example.com/x",
        "http://api.github.com/search/repositories",
        "https://user:pass@api.github.com/x",
        "ftp://archive.org/x",
    ):
        with pytest.raises(store_mod.OsintError) as info:
            store._request("test", "GET", bad_url)
        assert info.value.reason == "refused"
    assert calls == []
    assert store._check_allowed("https://api.github.com/search/repositories") == "api.github.com"


def test_urllib_fallback_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["timeout"] = timeout
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        return _FakeResponse(GITHUB_REPOS_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    # FakeServices without an http service -> guarded urllib fallback.
    store = _store(tmp_path, request_timeout_seconds=11)
    assert store.uses_sdk_http is False
    result = store.github("climate", limit=3)
    assert result["count"] == 1
    assert captured["url"].startswith("https://api.github.com/search/repositories?")
    assert captured["method"] == "GET" and captured["timeout"] == 11.0
    assert captured["headers"]["user-agent"].startswith("EvaOsintDesk/0.1")

    def rate_limited(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"slow down")
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    with pytest.raises(store_mod.OsintError) as info:
        store.github("climate")
    assert info.value.reason == "rate_limited"

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.OsintError) as info:
        store.github("climate")
    assert info.value.reason == "network"


def test_helpers():
    store_mod = submodule("store")
    assert store_mod._valid_http_url("javascript:alert(1)") is None
    assert store_mod._valid_http_url("https://example.com/a b") is None
    assert store_mod._valid_http_url(" https://example.com/a ") == "https://example.com/a"
    assert store_mod._normalize_ddg_href(
        "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fx&amp;rut=1"
    ) == "https://example.com/x"
    assert store_mod._normalize_ddg_href("https://example.com/direct") == "https://example.com/direct"
    assert store_mod._normalize_gdelt_seendate("20270102T080000Z") == "2027-01-02T08:00:00Z"
    assert store_mod._normalize_rfc822_date("Thu, 02 Jan 2027 08:00:00 GMT") == "2027-01-02T08:00:00Z"
    cleaned = store_mod._clean_title("<p>" + "a" * 400 + "</p>")
    assert len(cleaned) == 300 and cleaned.endswith("…")
    assert store_mod._dedupe_key("HTTPS://EXAMPLE.com/A/#frag") == "https://example.com/A"


# ---------------------------------------------------------------- tool handlers

def test_tool_handlers_toolerror_and_params(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def limited(self, *args, **kwargs):
        raise store_mod.OsintError("GDELT: HTTP 429 slow down.", reason="rate_limited")

    monkeypatch.setattr(store_mod.OsintStore, "news", limited)
    result = tools_mod.news(services, tools_mod.NewsParams(query="climate"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"

    # Blank (spaces-only) query passes pydantic min_length but fails in the store.
    blank = tools_mod.search(services, tools_mod.SearchParams(query="   "))
    assert isinstance(blank, ToolError)
    assert blank.details["reason"] == "invalid_query"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.OsintStore, "search", kaboom)
    generic = tools_mod.search(services, tools_mod.SearchParams(query="climate"))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    monkeypatch.setattr(store_mod.OsintStore, "status", kaboom)
    generic_status = tools_mod.status(services)
    assert isinstance(generic_status, ToolError)
    assert generic_status.details["reason"] == "error"

    from pydantic import ValidationError

    defaults = tools_mod.NewsParams(query="climate")
    assert defaults.source == "auto" and defaults.timespan == "24h" and defaults.limit == 10
    wiki_defaults = tools_mod.WikiParams(query="climate")
    assert wiki_defaults.limit == 5 and wiki_defaults.depth == 1
    gov_defaults = tools_mod.GovDataParams()
    assert gov_defaults.query is None and gov_defaults.dataset_id is None and gov_defaults.start == 0
    with pytest.raises(ValidationError):
        tools_mod.SearchParams()
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="")
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", limit=21)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", provider="bing")
    with pytest.raises(ValidationError):
        tools_mod.WikiParams(query="x", depth=3)
    with pytest.raises(ValidationError):
        tools_mod.ArchiveParams(query="x", mode="snapshots")
    with pytest.raises(ValidationError):
        tools_mod.GithubParams(query="x", sort="newest")
    with pytest.raises(ValidationError):
        tools_mod.DeepParams(query="x", limit=11)
    with pytest.raises(ValidationError):
        tools_mod.GovDataParams(portal="france")


# ---------------------------------------------------------------- CLI

def test_cli_commands(tmp_path):
    module = load_package()
    http = _FakeHttp()
    services = _services(
        tmp_path, http=http,
        brave_api_key="placeholder-brave-key",
        github_token="placeholder-github-token",
    )
    ctx = CliContext(plugin_id="osint-desk", services=services)

    root = _cli_handler(module, "osint")(ctx, {})
    assert root.status == 0
    for word in ("status", "search", "news", "wiki", "govdata", "archive", "github", "deep"):
        assert f"eva osint {word}" in root.text
    assert "never shown" in root.text

    status_cmd = _cli_handler(module, "osint status")
    human = status_cmd(ctx, {})
    assert human.status == 0
    assert "OSINT Desk v0.1.0" in human.text
    assert "brave: configured (settings)" in human.text
    assert "github: token configured (settings)" in human.text
    parsed = json.loads(status_cmd(ctx, {"json": True}).text)
    assert parsed["ok"] is True and parsed["sources"]["brave"]["configured"] is True
    assert "placeholder-brave-key" not in human.text
    assert "placeholder-github-token" not in json.dumps(parsed)

    search_cmd = _cli_handler(module, "osint search")
    missing = search_cmd(ctx, {"query": None})
    assert missing.status == 1 and missing.text.startswith("✗") and "query is required" in missing.text
    human = search_cmd(ctx, {"query": "climate", "provider": "duckduckgo", "limit": 5})
    assert human.status == 0 and "web search 'climate'" in human.text
    assert "https://example.com/climate" in human.text
    as_json = json.loads(search_cmd(ctx, {"query": "climate", "provider": "brave", "limit": 5, "json": True}).text)
    assert as_json["count"] >= 1
    bad_limit = search_cmd(ctx, {"query": "climate", "limit": 99})
    assert bad_limit.status == 1 and "limit must be between" in bad_limit.text

    news_cmd = _cli_handler(module, "osint news")
    human = news_cmd(ctx, {"query": "climate", "source": "auto", "timespan": "24h", "limit": 5})
    assert human.status == 0 and "not fact-checked" in human.text
    assert "GDELT Story & More" in human.text

    wiki_cmd = _cli_handler(module, "osint wiki")
    human = wiki_cmd(ctx, {"query": "climate change", "limit": 5, "depth": 1})
    assert human.status == 0
    assert "Climate change" in human.text and "Q125928" in human.text
    assert "depth 2" in wiki_cmd(ctx, {"query": "climate change", "depth": 2}).text
    bad_depth = wiki_cmd(ctx, {"query": "climate change", "depth": 9})
    assert bad_depth.status == 1 and "depth" in bad_depth.text

    gov_cmd = _cli_handler(module, "osint govdata")
    human = gov_cmd(ctx, {"query": "climate", "portal": "canada", "limit": 5, "start": 0})
    assert human.status == 0 and "Canadian One" in human.text
    detail = gov_cmd(ctx, {"portal": "canada", "id": "ca-id-1", "json": True})
    detail_parsed = json.loads(detail.text)
    assert detail_parsed["mode"] == "detail"
    assert detail_parsed["datasets"][0]["resources"][0]["format"] == "CSV"
    no_query = gov_cmd(ctx, {"portal": "canada"})
    assert no_query.status == 1 and "query" in no_query.text

    archive_cmd = _cli_handler(module, "osint archive")
    human = archive_cmd(ctx, {"query": "example.com", "mode": "cdx", "limit": 5})
    assert human.status == 0 and "20270102000000" in human.text
    avail = archive_cmd(ctx, {"query": "example.com", "mode": "availability", "json": True})
    assert json.loads(avail.text)["snapshot"]["available"] is True
    ia = archive_cmd(ctx, {"query": "climate", "mode": "ia", "json": True})
    assert json.loads(ia.text)["documents"][0]["identifier"] == "abc123"

    github_cmd = _cli_handler(module, "osint github")
    human = github_cmd(ctx, {"query": "climate", "mode": "repositories", "limit": 5})
    assert human.status == 0 and "example/climate" in human.text
    code_json = json.loads(github_cmd(ctx, {"query": "climate", "mode": "code", "json": True}).text)
    assert code_json["results"][0]["fragments"] == ["the climate code"]
    assert "placeholder-github-token" not in json.dumps(code_json)

    deep_cmd = _cli_handler(module, "osint deep")
    human = deep_cmd(ctx, {"query": "climate change", "limit": 3, "depth": 1})
    assert human.status == 0
    assert "OSINT deep dossier" in human.text
    assert "wiki 2" in human.text and "govdata 4" in human.text
    deep_json = json.loads(deep_cmd(ctx, {"query": "climate change", "json": True}).text)
    assert deep_json["sections"]["news"]["count"] == 2

    # A store error surfaces as exit 1 with the ✗ prefix.
    http.error = HttpError("blocked by policy", reason="refused")
    failed = search_cmd(ctx, {"query": "climate", "provider": "duckduckgo"})
    assert failed.status == 1 and failed.text.startswith("✗")


def test_search_bing_fallback_when_duckduckgo_challenged(tmp_path):
    fetch, calls = _fetcher(
        {
            "lite.duckduckgo.com": DDG_ANOMALY_HTML,
            "www.bing.com": BING_HTML,
        }
    )
    store = _store(tmp_path, fetcher=fetch)
    result = store.search("canal locks", provider="auto", limit=5)
    assert result["providers_ok"] == ["duckduckgo", "bing"]  # DDG ran (0 rows, challenged), Bing delivered
    assert result["count"] == 2
    first = result["results"][0]
    assert first["url"] == "https://example.org/canal"  # Bing /ck/a redirect unwrapped
    assert first["title"] == "Canal Guide & Locks"
    assert first["provider"] == "bing"
    assert first["snippet"].startswith("Guides to canal locks")


def test_search_bing_explicit_provider(tmp_path):
    fetch, calls = _fetcher({"www.bing.com": BING_HTML})
    store = _store(tmp_path, fetcher=fetch)
    result = store.search("canal locks", provider="bing", limit=5)
    assert result["source"] == "Bing"
    assert result["providers_ok"] == ["bing"]
    assert result["count"] == 2
    bing_call = [c for c in calls if "bing.com" in c[1]][0]
    assert "Mozilla" in bing_call[2].get("User-Agent", "")
