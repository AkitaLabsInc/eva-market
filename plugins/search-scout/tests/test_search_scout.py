"""Search Scout: Tavily, Brave Search, Perplexity, tools, CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from pathlib import Path

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from search_scout_test_support import ROOT, load_package, submodule

NOW = 1_798_891_200.0  # 2027-01-02T12:00:00Z
TAVILY_KEY = "tvly-secret-key-123456"
BRAVE_KEY = "brave-secret-key-654321"
PPLX_KEY = "pplx-secret-key-987654"

TAVILY_WEB_RESPONSE = {
    "query": "eva search",
    "answer": None,
    "results": [
        {
            "title": "Alpha Source",
            "url": "https://alpha.example/story",
            "content": "Alpha snippet from Tavily",
            "score": 0.91,
            "published_date": "Fri, 01 Jan 2027 10:00:00 GMT",
            "raw_content": None,
        },
        {
            "title": "Shared Source",
            "url": "https://shared.example/page",
            "content": "Shared snippet from Tavily",
            "score": 0.72,
            "published_date": "Thu, 31 Dec 2026 08:00:00 GMT",
        },
        {
            "title": "Bad URL",
            "url": "ftp://bad.example/file",
            "content": "skip me",
            "score": 0.1,
        },
        {"title": "No URL", "content": "skip"},
    ],
    "response_time": 0.42,
    "images": [],
    "request_id": "req-tavily-1",
}

TAVILY_NEWS_RESPONSE = {
    "query": "market news",
    "answer": None,
    "results": [
        {
            "title": "Market Story",
            "url": "https://news.example/market",
            "content": "Market snippet",
            "score": 0.88,
            "published_date": "Fri, 01 Jan 2027 12:00:00 GMT",
        },
        {
            "title": "Dup Story",
            "url": "https://dup.example/a",
            "content": "Dup snippet from Tavily",
            "score": 0.5,
            "published_date": "Thu, 31 Dec 2026 12:00:00 GMT",
        },
    ],
    "response_time": 0.3,
    "images": [],
}

BRAVE_WEB_RESPONSE = {
    "type": "search",
    "query": {"original": "eva search"},
    "web": {
        "type": "search",
        "results": [
            {
                "title": "Shared Source (Brave)",
                "url": "https://shared.example/page/",
                "description": "Shared snippet from Brave with more words",
                "page_age": "2026-12-31T09:00:00",
                "extra_snippets": ["extra"],
            },
            {
                "title": "Bravo Source",
                "url": "https://bravo.example/news",
                "description": "",
                "extra_snippets": ["Bravo extra snippet"],
                "age": "2 days ago",
            },
            {
                "title": "Skip",
                "url": "javascript:alert(1)",
                "description": "bad",
            },
        ],
    },
}

BRAVE_NEWS_RESPONSE = {
    "type": "news",
    "query": {"original": "market news"},
    "results": [
        {
            "type": "news_result",
            "title": "Brave Market Story",
            "url": "https://brave-news.example/m",
            "description": "Brave news snippet",
            "page_age": "2027-01-01T09:00:00",
            "age": "1 day ago",
        },
        {
            "type": "news_result",
            "title": "Dup Story Brave",
            "url": "https://dup.example/a/",
            "description": "Brave dup snippet",
            "age": "2 days ago",
        },
    ],
}

PPLX_WEB_RESPONSE = {
    "id": "cmpl-1",
    "model": "sonar",
    "choices": [
        {
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": "Synthesized answer [1][2]."},
        }
    ],
    "citations": ["https://charlie.example/a", "https://shared.example/page"],
    "search_results": [
        {
            "title": "Charlie Source",
            "url": "https://charlie.example/a",
            "date": "2027-01-01",
            "last_updated": "2027-01-02",
            "snippet": "Charlie snippet",
            "source": "web",
        },
        {
            "title": "Shared Source",
            "url": "https://shared.example/page",
            "date": "2026-12-31",
            "snippet": "Shared snippet from Perplexity",
            "source": "web",
        },
    ],
    "usage": {"prompt_tokens": 20, "completion_tokens": 45, "total_tokens": 65},
}


def _services(tmp_path, *, settings=None, secrets=None):
    return FakeServices(
        profile_home=tmp_path,
        settings=settings or {},
        secrets=secrets or {},
    ).to_services()


def _store(services, routes=None, *, clock=lambda: NOW):
    store_mod = submodule("store")
    calls = []

    def fetch(method, url, headers, body):
        decoded = json.loads(body.decode("utf-8")) if body else None
        call = {
            "method": method,
            "url": url,
            "headers": headers,
            "body": decoded,
            "raw_body": body,
        }
        calls.append(call)
        for marker, value in (routes or {}).items():
            if marker in url:
                if callable(value):
                    value = value(call)
                if isinstance(value, BaseException):
                    raise value
                return value
        raise AssertionError(f"unexpected {method} {url}")

    return store_mod.SearchScout(services, fetcher=fetch, clock=clock), calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")
        self.status = 200

    def read(self, size=-1):
        if size is None or size < 0:
            return self._body
        return self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(url, code, payload):
    body = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload).encode()
    return urllib.error.HTTPError(url, code, f"HTTP {code}", {}, io.BytesIO(body))


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        ["search_status", "search_web", "search_news", "search_answer"]
    )
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: search-scout" in text and "manifest_version: 2" in text
    assert "kind: standalone" in text and "version: 0.1.0" in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for key in (
        "tavily_api_key",
        "brave_api_key",
        "perplexity_api_key",
        "perplexity_model",
        "request_timeout_seconds",
    ):
        assert f"  {key}:" in text
    for env_name in ("TAVILY_API_KEY", "BRAVE_API_KEY", "PERPLEXITY_API_KEY"):
        assert env_name in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "search",
        "search answer",
        "search news",
        "search status",
        "search web",
    ]


def test_status_reports_keys_sources_model_and_no_secrets(tmp_path):
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        settings={
            "tavily_api_key": TAVILY_KEY,
            "perplexity_model": "sonar-pro",
            "request_timeout_seconds": 11,
        },
        secrets={"BRAVE_API_KEY": BRAVE_KEY, "PERPLEXITY_API_KEY": PPLX_KEY},
    )
    status = store_mod.SearchScout(services).status()
    assert status["ok"] is True and status["plugin"] == "search-scout"
    assert status["configured_providers"] == ["tavily", "brave", "perplexity"]
    assert status["default_provider"] == "tavily"
    providers = status["providers"]
    assert providers["tavily"]["configured"] is True
    assert providers["tavily"]["key_source"] == "settings"
    assert providers["brave"]["configured"] is True
    assert providers["brave"]["key_source"] == "environment"
    assert providers["perplexity"]["configured"] is True
    assert providers["perplexity"]["key_source"] == "environment"
    assert providers["perplexity"]["model"] == "sonar-pro"
    assert status["models"] == {"perplexity": "sonar-pro"}
    assert status["settings"]["request_timeout_seconds"] == 11
    assert status["settings"]["max_limit"] == 20
    assert status["last_check"]["checked_on"] == "2027-01-02"
    assert status["last_check"]["probes"] and status["last_check"]["unverified"]
    payload = json.dumps(status)
    for key in (TAVILY_KEY, BRAVE_KEY, PPLX_KEY):
        assert key not in payload
    assert "Tavily" in payload and "x-subscription-token" in payload.lower()

    empty = store_mod.SearchScout(_services(tmp_path)).status()
    assert empty["configured_providers"] == []
    assert empty["default_provider"] is None
    assert all(not item["configured"] for item in empty["providers"].values())
    assert empty["providers"]["perplexity"]["model"] == "sonar"

    invalid = store_mod.SearchScout(
        _services(tmp_path, settings={"perplexity_model": "bad model with spaces"})
    ).status()
    assert invalid["models"]["perplexity"] == "sonar"
    assert "bad model with spaces" not in json.dumps(invalid)
    assert any("unsupported characters" in note for note in invalid["notes"])

    low = store_mod.SearchScout(
        _services(tmp_path, settings={"request_timeout_seconds": 1})
    ).status()
    high = store_mod.SearchScout(
        _services(tmp_path, settings={"request_timeout_seconds": 999})
    ).status()
    assert low["settings"]["request_timeout_seconds"] == 5
    assert high["settings"]["request_timeout_seconds"] == 60


def test_missing_keys_return_toolerror(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)
    store = store_mod.SearchScout(services)
    for fn in (
        lambda: store.search_web("anything"),
        lambda: store.search_news("anything"),
    ):
        with pytest.raises(store_mod.SearchError) as info:
            fn()
        assert info.value.reason == "missing_key"
        assert "TAVILY_API_KEY" in str(info.value)
    with pytest.raises(store_mod.SearchError) as info:
        store.search_answer("anything")
    assert info.value.reason == "missing_key"
    assert "Perplexity API key not configured" in str(info.value)

    web_error = tools_mod.web(services, tools_mod.WebParams(query="x"))
    assert isinstance(web_error, ToolError)
    assert web_error.details["reason"] == "missing_key"
    news_error = tools_mod.news(services, tools_mod.NewsParams(query="x"))
    assert isinstance(news_error, ToolError) and news_error.details["reason"] == "missing_key"
    answer_error = tools_mod.answer(services, tools_mod.AnswerParams(query="x"))
    assert isinstance(answer_error, ToolError) and answer_error.details["reason"] == "missing_key"


def test_tavily_web_request_shape_and_normalization(tmp_path):
    services = _services(tmp_path, settings={"tavily_api_key": TAVILY_KEY})
    store, calls = _store(services, {"api.tavily.com": TAVILY_WEB_RESPONSE})
    result = store.search_web("  eva   search  ", limit=10)
    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.tavily.com/search"
    assert call["headers"]["Authorization"] == f"Bearer {TAVILY_KEY}"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["headers"]["User-Agent"].startswith("EvaSearchScout/0.1")
    assert call["body"] == {
        "query": "eva search",
        "max_results": 10,
        "topic": "general",
        "search_depth": "basic",
        "include_answer": False,
        "include_raw_content": False,
        "include_published_date": True,
    }
    assert "api_key" not in call["body"]
    assert "time_range" not in call["body"]

    assert result["ok"] is True and result["mode"] == "web"
    assert result["query"] == "eva search" and result["limit"] == 10
    assert result["providers_requested"] == ["tavily"]
    assert result["providers_ok"] == ["tavily"] and result["partial"] is False
    assert result["errors"] == [] and result["count"] == 2
    first, second = result["results"]
    assert first == {
        "provider": "tavily",
        "providers": ["tavily"],
        "title": "Alpha Source",
        "url": "https://alpha.example/story",
        "snippet": "Alpha snippet from Tavily",
        "score": 0.91,
        "published": "Fri, 01 Jan 2027 10:00:00 GMT",
    }
    assert second["url"] == "https://shared.example/page"
    assert second["score"] == 0.72
    assert TAVILY_KEY not in json.dumps(result)

    store2, calls2 = _store(services, {"api.tavily.com": TAVILY_WEB_RESPONSE})
    store2.search_web("x", freshness="week")
    assert calls2[0]["body"]["time_range"] == "week"
    store3, calls3 = _store(services, {"api.tavily.com": TAVILY_WEB_RESPONSE})
    store3.search_web("x", freshness="pd")
    assert calls3[0]["body"]["time_range"] == "day"

    with pytest.raises(submodule("store").SearchError) as info:
        store.search_web("x", freshness="fortnight")
    assert info.value.reason == "invalid_arguments"


def test_tavily_news_request_topic_and_start_date(tmp_path):
    services = _services(tmp_path, settings={"tavily_api_key": TAVILY_KEY})
    store, calls = _store(services, {"api.tavily.com": TAVILY_NEWS_RESPONSE})
    result = store.search_news("market  news", days=3, limit=5)
    body = calls[0]["body"]
    assert calls[0]["method"] == "POST"
    assert body["query"] == "market news"
    assert body["topic"] == "news"
    assert body["max_results"] == 5
    assert body["start_date"] == "2026-12-30"
    assert body["include_published_date"] is True
    assert result["mode"] == "news" and result["days"] == 3
    assert result["count"] == 2
    assert result["results"][0]["published"] == "Fri, 01 Jan 2027 12:00:00 GMT"

    store2, calls2 = _store(services, {"api.tavily.com": TAVILY_NEWS_RESPONSE})
    result2 = store2.search_news("market news", days=None)
    assert "start_date" not in calls2[0]["body"]
    assert result2["days"] is None

    for bad_days in (0, 366, "abc", True):
        with pytest.raises(submodule("store").SearchError) as info:
            store.search_news("x", days=bad_days)
        assert info.value.reason == "invalid_arguments"


def test_brave_web_request_shape_freshness_and_normalization(tmp_path):
    services = _services(tmp_path, secrets={"BRAVE_API_KEY": BRAVE_KEY})
    store, calls = _store(services, {"api.search.brave.com": BRAVE_WEB_RESPONSE})
    result = store.search_web("eva search", limit=5, freshness="month")
    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "GET"
    parsed = urllib.parse.urlsplit(call["url"])
    assert parsed.scheme == "https" and parsed.netloc == "api.search.brave.com"
    assert parsed.path == "/res/v1/web/search"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["q"] == ["eva search"]
    assert query["count"] == ["5"]
    assert query["extra_snippets"] == ["false"]
    assert query["text_decorations"] == ["false"]
    assert query["freshness"] == ["pm"]
    assert call["headers"]["X-Subscription-Token"] == BRAVE_KEY
    assert "Authorization" not in call["headers"]
    assert call["body"] is None

    assert result["providers_ok"] == ["brave"] and result["partial"] is False
    assert result["count"] == 2
    shared, bravo = result["results"]
    assert shared["url"] == "https://shared.example/page/"
    assert shared["providers"] == ["brave"] and shared["provider"] == "brave"
    assert shared["published"] == "2026-12-31T09:00:00"
    assert "score" not in shared
    assert bravo["title"] == "Bravo Source"
    assert bravo["snippet"] == "Bravo extra snippet"
    assert bravo["published"] == "2 days ago"
    assert BRAVE_KEY not in json.dumps(result)

    for alias, expected in (("pd", "pd"), ("w", "pw"), ("365d", "py")):
        s, c = _store(services, {"api.search.brave.com": BRAVE_WEB_RESPONSE})
        s.search_web("x", freshness=alias)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(c[0]["url"]).query)
        assert params["freshness"] == [expected]


def test_brave_news_endpoint_and_days_freshness(tmp_path):
    services = _services(tmp_path, settings={"brave_api_key": BRAVE_KEY})
    store, calls = _store(services, {"api.search.brave.com": BRAVE_NEWS_RESPONSE})
    result = store.search_news("market news", days=10, limit=3)
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.path == "/res/v1/news/search"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["q"] == ["market news"]
    assert query["count"] == ["3"]
    assert query["freshness"] == ["2026-12-23to2027-01-02"]
    assert "text_decorations" not in query
    assert result["count"] == 2
    first, second = result["results"]
    assert first["title"] == "Brave Market Story"
    assert first["snippet"] == "Brave news snippet"
    assert first["published"] == "2027-01-01T09:00:00"
    assert second["published"] == "2 days ago"

    for days, expected in ((1, "pd"), (7, "pw"), (31, "pm"), (365, "py")):
        s, c = _store(services, {"api.search.brave.com": BRAVE_NEWS_RESPONSE})
        s.search_news("x", days=days)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(c[0]["url"]).query)
        assert params["freshness"] == [expected]

    store, _ = _store(services, {"api.search.brave.com": BRAVE_NEWS_RESPONSE})
    with pytest.raises(submodule("store").SearchError) as info:
        # Missing results list is an unexpected provider shape.
        bad_store, _ = _store(services, {"api.search.brave.com": {"type": "news"}})
        bad_store.search_news("x")
    assert info.value.reason == "bad_upstream_response"


def test_perplexity_web_request_and_sources(tmp_path):
    services = _services(
        tmp_path,
        settings={"perplexity_api_key": PPLX_KEY, "perplexity_model": "sonar-pro"},
    )
    store, calls = _store(services, {"api.perplexity.ai": PPLX_WEB_RESPONSE})
    result = store.search_web("who won", limit=5, freshness="day")
    call = calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.perplexity.ai/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {PPLX_KEY}"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["body"] == {
        "model": "sonar-pro",
        "messages": [{"role": "user", "content": "who won"}],
        "stream": False,
        "search_recency_filter": "day",
    }
    assert result["providers_ok"] == ["perplexity"] and result["partial"] is False
    assert result["answers"] == {"perplexity": "Synthesized answer [1][2]."}
    assert result["count"] == 2
    charlie, shared = result["results"]
    assert charlie["provider"] == "perplexity"
    assert charlie["title"] == "Charlie Source"
    assert charlie["snippet"] == "Charlie snippet"
    assert charlie["published"] == "2027-01-01"
    assert "score" not in charlie
    assert shared["url"] == "https://shared.example/page"
    assert shared["published"] == "2026-12-31"
    assert PPLX_KEY not in json.dumps(result)

    # Citations-only responses still produce normalized results.
    citations_only = {
        "choices": [{"message": {"content": "Answer text"}}],
        "citations": ["https://one.example/a", "https://two.example/b"],
    }
    s2, _ = _store(
        services,
        {"api.perplexity.ai": citations_only},
    )
    out = s2.search_web("q", providers="perplexity")
    assert [row["url"] for row in out["results"]] == [
        "https://one.example/a",
        "https://two.example/b",
    ]
    assert out["results"][0]["title"] == "one.example"
    assert out["results"][0]["snippet"] == ""

    # search_results-only responses work too; embedded error bodies are rejected.
    search_only = {
        "choices": [{"message": {"content": ""}}],
        "search_results": [
            {"title": "Only", "url": "https://only.example/x", "snippet": "S"}
        ],
    }
    s3, _ = _store(services, {"api.perplexity.ai": search_only})
    out3 = s3.search_web("q", providers="perplexity")
    assert out3["count"] == 1 and out3["results"][0]["url"] == "https://only.example/x"

    s4, _ = _store(
        services,
        {"api.perplexity.ai": {"error": {"message": "bad request", "type": "invalid"}}},
    )
    with pytest.raises(submodule("store").SearchError) as info:
        s4.search_web("q", providers="perplexity")
    assert info.value.reason == "http"
    assert "invalid" in str(info.value) and "bad request" in str(info.value)


def test_perplexity_news_prompt_and_recency_mapping(tmp_path):
    services = _services(tmp_path, settings={"perplexity_api_key": PPLX_KEY})
    store, calls = _store(services, {"api.perplexity.ai": PPLX_WEB_RESPONSE})
    result = store.search_news("election", days=2, limit=5)
    body = calls[0]["body"]
    assert body["model"] == "sonar"
    assert body["messages"][0]["role"] == "system"
    assert "news" in body["messages"][0]["content"]
    assert body["messages"][1] == {"role": "user", "content": "election"}
    assert body["search_recency_filter"] == "week"
    assert result["mode"] == "news" and result["days"] == 2
    assert result["answers"]["perplexity"].startswith("Synthesized answer")

    for days, expected in ((1, "day"), (7, "week"), (31, "month"), (365, "year")):
        s, c = _store(services, {"api.perplexity.ai": PPLX_WEB_RESPONSE})
        s.search_news("q", days=days)
        assert c[0]["body"]["search_recency_filter"] == expected

    s_none, c_none = _store(services, {"api.perplexity.ai": PPLX_WEB_RESPONSE})
    s_none.search_news("q", days=None)
    assert "search_recency_filter" not in c_none[0]["body"]

    s_fresh, c_fresh = _store(services, {"api.perplexity.ai": PPLX_WEB_RESPONSE})
    s_fresh.search_web("q", freshness="year")
    assert c_fresh[0]["body"]["search_recency_filter"] == "year"


def test_search_answer_returns_answer_citations_and_usage(tmp_path):
    services = _services(tmp_path, settings={"perplexity_api_key": PPLX_KEY})
    store, calls = _store(services, {"api.perplexity.ai": PPLX_WEB_RESPONSE})
    result = store.search_answer("What happened?", freshness="week")
    assert calls[0]["body"]["search_recency_filter"] == "week"
    assert result["ok"] is True and result["mode"] == "answer"
    assert result["provider"] == "perplexity" and result["model"] == "sonar"
    assert result["answer"] == "Synthesized answer [1][2]."
    assert result["count"] == 2
    assert result["citations"] == [
        {
            "index": 1,
            "title": "Charlie Source",
            "url": "https://charlie.example/a",
            "snippet": "Charlie snippet",
            "published": "2027-01-01",
        },
        {
            "index": 2,
            "title": "Shared Source",
            "url": "https://shared.example/page",
            "snippet": "Shared snippet from Perplexity",
            "published": "2026-12-31",
        },
    ]
    assert result["usage"] == {
        "prompt_tokens": 20,
        "completion_tokens": 45,
        "total_tokens": 65,
    }
    assert result["freshness"] == "week"
    assert "verify" in result["note"].lower()

    reversed_order = dict(PPLX_WEB_RESPONSE)
    reversed_order["citations"] = [
        "https://shared.example/page",
        "https://charlie.example/a",
    ]
    s2, _ = _store(services, {"api.perplexity.ai": reversed_order})
    out2 = s2.search_answer("q")
    assert [c["index"] for c in out2["citations"]] == [1, 2]
    assert out2["citations"][0]["title"] == "Shared Source"
    assert out2["citations"][1]["title"] == "Charlie Source"

    # Empty answer text is an upstream error for search_answer.
    empty = {
        "choices": [{"message": {"content": "   "}}],
        "citations": ["https://one.example/a"],
    }
    s3, _ = _store(services, {"api.perplexity.ai": empty})
    with pytest.raises(submodule("store").SearchError) as info:
        s3.search_answer("q")
    assert info.value.reason == "bad_upstream_response"

    # Missing Perplexity key stays a missing_key error even if Tavily is configured.
    tools_mod = submodule("tools")
    only_tavily = _services(tmp_path, settings={"tavily_api_key": TAVILY_KEY})
    err = tools_mod.answer(only_tavily, tools_mod.AnswerParams(query="q"))
    assert isinstance(err, ToolError) and err.details["reason"] == "missing_key"
    assert "Perplexity" in err.message


def test_federated_web_merges_dedupes_and_ranks(tmp_path):
    services = _services(
        tmp_path,
        settings={"tavily_api_key": TAVILY_KEY, "perplexity_api_key": PPLX_KEY},
        secrets={"BRAVE_API_KEY": BRAVE_KEY},
    )
    routes = {
        "api.tavily.com": TAVILY_WEB_RESPONSE,
        "api.search.brave.com": BRAVE_WEB_RESPONSE,
        "api.perplexity.ai": PPLX_WEB_RESPONSE,
    }
    store, calls = _store(services, routes)
    result = store.search_web("eva search", limit=10)
    assert [call["url"].split("/")[2] for call in calls] == [
        "api.tavily.com",
        "api.search.brave.com",
        "api.perplexity.ai",
    ]
    assert result["providers_requested"] == ["tavily", "brave", "perplexity"]
    assert result["providers_ok"] == ["tavily", "brave", "perplexity"]
    assert result["providers_failed"] == []
    assert result["partial"] is False and result["errors"] == []
    assert result["count"] == 4
    urls = [row["url"] for row in result["results"]]
    assert urls == [
        "https://shared.example/page",
        "https://alpha.example/story",
        "https://charlie.example/a",
        "https://bravo.example/news",
    ]
    shared = result["results"][0]
    assert shared["provider"] == "tavily"
    assert shared["providers"] == ["tavily", "brave", "perplexity"]
    assert shared["title"] == "Shared Source"
    assert shared["snippet"] == "Shared snippet from Brave with more words"
    assert shared["score"] == 0.72
    assert shared["published"] == "Thu, 31 Dec 2026 08:00:00 GMT"
    assert result["results"][1]["score"] == 0.91
    assert result["results"][2]["providers"] == ["perplexity"]
    assert result["results"][3]["providers"] == ["brave"]
    assert result["answers"] == {"perplexity": "Synthesized answer [1][2]."}
    assert "reciprocal rank fusion" in result["ranking"]

    store2, calls2 = _store(services, routes)
    limited = store2.search_web("eva search", limit=3)
    assert limited["count"] == 3
    assert [row["url"] for row in limited["results"]] == urls[:3]
    assert calls2[0]["body"]["max_results"] == 3
    brave_query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls2[1]["url"]).query)
    assert brave_query["count"] == ["3"]
    assert calls2[2]["body"]["model"] == "sonar"


def test_partial_results_when_provider_fails(tmp_path):
    services = _services(
        tmp_path,
        settings={"tavily_api_key": TAVILY_KEY, "perplexity_api_key": PPLX_KEY},
        secrets={"BRAVE_API_KEY": BRAVE_KEY},
    )
    routes = {
        "api.tavily.com": RuntimeError(f"tavily exploded with {TAVILY_KEY}"),
        "api.search.brave.com": BRAVE_WEB_RESPONSE,
        "api.perplexity.ai": RuntimeError(f"perplexity exploded with {PPLX_KEY}"),
    }
    store, _ = _store(services, routes)
    result = store.search_web("eva search")
    assert result["partial"] is True
    assert result["providers_ok"] == ["brave"]
    assert result["providers_failed"] == ["tavily", "perplexity"]
    assert result["count"] == 2
    errors = {item["provider"]: item for item in result["errors"]}
    assert errors["tavily"]["reason"] == "network"
    assert "RuntimeError" in errors["tavily"]["error"]
    assert "[REDACTED]" in errors["tavily"]["error"]
    assert errors["perplexity"]["reason"] == "network"
    assert "[REDACTED]" in errors["perplexity"]["error"]
    payload = json.dumps(result)
    for key in (TAVILY_KEY, PPLX_KEY, BRAVE_KEY):
        assert key not in payload
    assert "answers" not in result

    # A provider error embedded in a 200-style payload also marks partial.
    routes2 = {
        "api.tavily.com": {"detail": {"error": "Unauthorized: missing or invalid API key."}},
        "api.search.brave.com": BRAVE_WEB_RESPONSE,
    }
    store2, _ = _store(services, routes2)
    partial = store2.search_web("q", providers="tavily,brave")
    assert partial["partial"] is True
    assert partial["providers_ok"] == ["brave"]
    assert partial["errors"][0]["provider"] == "tavily"
    assert partial["errors"][0]["reason"] == "http"
    assert "Unauthorized" in partial["errors"][0]["error"]


def test_all_providers_fail_returns_all_failed_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(
        tmp_path,
        settings={"tavily_api_key": TAVILY_KEY, "perplexity_api_key": PPLX_KEY},
        secrets={"BRAVE_API_KEY": BRAVE_KEY},
    )
    routes = {
        "api.tavily.com": RuntimeError(f"down {TAVILY_KEY}"),
        "api.search.brave.com": RuntimeError("down"),
        "api.perplexity.ai": RuntimeError(f"down {PPLX_KEY}"),
    }
    store, _ = _store(services, routes)
    with pytest.raises(store_mod.SearchError) as info:
        store.search_web("q")
    assert info.value.reason == "all_failed"
    assert "tavily" in str(info.value) and "brave" in str(info.value)
    assert TAVILY_KEY not in str(info.value) and PPLX_KEY not in str(info.value)

    # Tool boundary: patch urlopen so the handler never touches the network.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: (_ for _ in ()).throw(
            urllib.error.URLError(f"offline {TAVILY_KEY}")
        ),
    )
    err = tools_mod.web(services, tools_mod.WebParams(query="q"))
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "all_failed"
    assert "tavily" in err.message and "[REDACTED]" in err.message

    single = tools_mod.web(
        services, tools_mod.WebParams(query="q", providers="brave")
    )
    assert isinstance(single, ToolError) and single.details["reason"] == "network"
    assert "brave" in single.message and "[REDACTED]" in single.message

    # One working provider among failures is partial, not all_failed.
    working, _ = _store(
        services,
        {
            "api.tavily.com": RuntimeError("down"),
            "api.search.brave.com": BRAVE_WEB_RESPONSE,
            "api.perplexity.ai": RuntimeError("down"),
        },
    )
    ok = working.search_web("q")
    assert ok["partial"] is True and ok["providers_ok"] == ["brave"]
    assert ok["count"] == 2


def test_provider_csv_selection_and_explicit_missing_key(tmp_path):
    services = _services(
        tmp_path,
        settings={"tavily_api_key": TAVILY_KEY},
        secrets={"BRAVE_API_KEY": BRAVE_KEY},
    )
    routes = {
        "api.tavily.com": TAVILY_WEB_RESPONSE,
        "api.search.brave.com": BRAVE_WEB_RESPONSE,
    }
    store, calls = _store(services, routes)
    result = store.search_web("x", providers=" BRAVE, tavily, brave ")
    assert result["providers_requested"] == ["brave", "tavily"]
    assert result["providers_ok"] == ["brave", "tavily"]
    assert result["partial"] is False
    assert len(calls) == 2

    partial = store.search_web("x", providers="brave,perplexity")
    assert partial["partial"] is True
    assert partial["providers_ok"] == ["brave"]
    assert partial["providers_failed"] == ["perplexity"]
    assert partial["errors"][0]["provider"] == "perplexity"
    assert partial["errors"][0]["reason"] == "missing_key"
    assert "PERPLEXITY_API_KEY" in partial["errors"][0]["error"]

    with pytest.raises(submodule("store").SearchError) as info:
        store.search_web("x", providers="perplexity")
    assert info.value.reason == "missing_key"
    assert "Perplexity API key not configured" in str(info.value)

    with pytest.raises(submodule("store").SearchError) as info:
        store.search_web("x", providers="tavily,ddg")
    assert info.value.reason == "invalid_arguments"
    assert "ddg" in str(info.value)

    blank = store.search_web("x", providers=" , ")
    assert blank["providers_ok"] == ["tavily", "brave"]


def test_query_and_argument_validation(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path, settings={"tavily_api_key": TAVILY_KEY})
    store, calls = _store(services, {"api.tavily.com": TAVILY_WEB_RESPONSE})

    for bad in ("", "   ", None, 123):
        with pytest.raises(store_mod.SearchError) as info:
            store.search_web(bad)
        assert info.value.reason == "invalid_arguments"

    with pytest.raises(store_mod.SearchError) as info:
        store.search_web("x" * 601)
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.SearchError):
        store.search_news("x" * 401)
    with pytest.raises(store_mod.SearchError):
        store.search_answer("x" * 2001)

    # Direct store calls clamp limits to 1..20; the model fields advertise 1..20.
    low = store.search_web("x", limit=0)
    assert low["limit"] == 1 and calls[-1]["body"]["max_results"] == 1
    high = store.search_web("x", limit=99)
    assert high["limit"] == 20 and calls[-1]["body"]["max_results"] == 20

    err = tools_mod.web(services, tools_mod.WebParams(query="   "))
    assert isinstance(err, ToolError) and err.details["reason"] == "invalid_arguments"
    with pytest.raises(Exception) as info:
        tools_mod.WebParams(query="x", limit=21)
    assert "limit" in str(info.value)


def test_http_path_urlopen_shapes_timeout_and_redaction(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        settings={
            "tavily_api_key": TAVILY_KEY,
            "perplexity_api_key": PPLX_KEY,
            "request_timeout_seconds": 11,
        },
        secrets={"BRAVE_API_KEY": BRAVE_KEY},
    )
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(
            {
                "request": request,
                "method": request.get_method(),
                "url": request.full_url,
                "headers": {k.lower(): v for k, v in request.header_items()},
                "body": json.loads(request.data.decode("utf-8")) if request.data else None,
                "timeout": timeout,
            }
        )
        if "api.tavily.com" in request.full_url:
            return _FakeResponse(TAVILY_WEB_RESPONSE)
        if "api.search.brave.com" in request.full_url:
            return _FakeResponse(BRAVE_WEB_RESPONSE)
        return _FakeResponse(PPLX_WEB_RESPONSE)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.SearchScout(services)
    result = store.search_web("eva search", limit=5)
    assert result["count"] == 4
    assert len(captured) == 3
    tavily, brave, perplexity = captured
    assert tavily["method"] == "POST" and _host_path(tavily["url"]) == "api.tavily.com/search"
    assert tavily["timeout"] == 11.0
    assert tavily["headers"]["authorization"] == f"Bearer {TAVILY_KEY}"
    assert tavily["headers"]["accept"] == "application/json"
    assert tavily["headers"]["user-agent"].startswith("EvaSearchScout/0.1")
    assert tavily["body"]["query"] == "eva search"
    assert brave["method"] == "GET" and "/res/v1/web/search" in brave["url"]
    assert brave["headers"]["x-subscription-token"] == BRAVE_KEY
    assert brave["timeout"] == 11.0
    assert perplexity["method"] == "POST"
    assert perplexity["url"] == "https://api.perplexity.ai/chat/completions"
    assert perplexity["headers"]["authorization"] == f"Bearer {PPLX_KEY}"
    assert perplexity["body"]["model"] == "sonar"
    for item in captured:
        assert TAVILY_KEY not in item["url"] and BRAVE_KEY not in item["url"]
        assert PPLX_KEY not in item["url"]

    # HTTP status error mapping + key redaction in error bodies.
    cases = [
        (401, {"error": {"message": f"bad key {PPLX_KEY}", "type": "invalid_api_key"}}, "auth"),
        (429, {"error": {"message": "slow down"}}, "rate_limited"),
        (400, {"detail": {"error": "bad request"}}, "invalid_arguments"),
        (403, {"error": "nope"}, "auth"),
        (434, {"detail": {"error": "busy"}}, "busy"),
        (500, {"error": {"message": "oops"}}, "http"),
    ]
    tavily_only = store_mod.SearchScout(services)
    seen_errors: dict[int, str] = {}
    for status, payload, reason in cases:
        def raise_http(request, timeout=None, status=status, payload=payload):
            raise _http_error(request.full_url, status, payload)

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", raise_http)
        with pytest.raises(store_mod.SearchError) as info:
            tavily_only.search_web("q", providers="tavily")
        assert info.value.reason == reason
        assert f"HTTP {status}" in str(info.value)
        assert TAVILY_KEY not in str(info.value)
        seen_errors[status] = str(info.value)
    assert "[REDACTED]" in seen_errors[401]
    assert "invalid_api_key" in seen_errors[401]

    def raise_network(request, timeout=None):
        raise urllib.error.URLError(f"cannot reach {PPLX_KEY}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", raise_network)
    pplx_only = store_mod.SearchScout(
        _services(tmp_path, settings={"perplexity_api_key": PPLX_KEY})
    )
    with pytest.raises(store_mod.SearchError) as info:
        pplx_only.search_web("q")
    assert info.value.reason == "network"
    assert "[REDACTED]" in str(info.value) and PPLX_KEY not in str(info.value)

    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen", lambda request, timeout=None: _FakeResponse(b"<html>no</html>")
    )
    with pytest.raises(store_mod.SearchError) as info:
        pplx_only.search_web("q")
    assert info.value.reason == "bad_upstream_response"

    # Bytes responses are decoded, shaped errors surface as bad_upstream_response.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(json.dumps(TAVILY_WEB_RESPONSE).encode()),
    )
    decoded = store_mod.SearchScout(
        _services(tmp_path, settings={"tavily_api_key": TAVILY_KEY})
    ).search_web("q")
    assert decoded["count"] == 2

    for payload in ({"results": "nope"}, {"unexpected": True}):
        monkeypatch.setattr(
            store_mod.urllib.request,
            "urlopen",
            lambda request, timeout=None, payload=payload: _FakeResponse(payload),
        )
        with pytest.raises(store_mod.SearchError) as info:
            tavily_only.search_web("q", providers="tavily")
        assert info.value.reason == "bad_upstream_response"


def _host_path(url):
    """Return host + path without the scheme for compact URL assertions."""
    parsed = urllib.parse.urlsplit(url)
    return f"{parsed.netloc}{parsed.path}"


def test_error_detail_redaction_helpers():
    store_mod = submodule("store")
    assert (
        store_mod.error_detail({"detail": {"error": "Unauthorized: missing or invalid API key."}})
        == "Unauthorized: missing or invalid API key."
    )
    assert (
        store_mod.error_detail(
            {"error": {"code": "VALIDATION", "detail": "Unable to validate request parameter(s)"}},
            "secret-key",
        )
        == "VALIDATION: Unable to validate request parameter(s)"
    )
    assert (
        store_mod.error_detail(
            {"error": {"message": "Invalid API key secret-key", "type": "invalid_api_key"}},
            "secret-key",
        )
        == "invalid_api_key: Invalid API key [REDACTED]"
    )
    assert "query: Field required" in store_mod.error_detail(
        {"detail": [{"loc": ["body", "query"], "msg": "Field required"}]}
    )
    assert store_mod.error_detail(b"{not json") == ""
    assert store_mod.error_detail(["not", "dict"]) == ""
    assert store_mod._dedupe_key("HTTPS://Example.COM/Path/?a=1#frag") == "https://example.com/Path?a=1"
    assert store_mod._dedupe_key("https://example.com/") == "https://example.com/"


def test_cli_status_web_news_answer_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(
        tmp_path, settings={"tavily_api_key": TAVILY_KEY}
    )
    ctx = CliContext(plugin_id="search-scout", services=services)
    root = _cli_handler(module, "search")
    root_result = root(ctx, {})
    assert root_result.status == 0 and "Usage: eva search" in root_result.text

    status_cmd = _cli_handler(module, "search status")
    status_result = status_cmd(ctx, {"json": False})
    assert status_result.status == 0 and "Search Scout" in status_result.text
    assert "tavily=configured (settings)" in status_result.text
    assert "brave=not configured" in status_result.text
    assert TAVILY_KEY not in status_result.text
    status_json = status_cmd(ctx, {"json": True})
    assert json.loads(status_json.text)["configured_providers"] == ["tavily"]
    assert TAVILY_KEY not in status_json.text

    monkeypatch.setattr(
        store_mod.SearchScout,
        "status",
        lambda self: (_ for _ in ()).throw(RuntimeError("broken")),
    )
    failed_status = status_cmd(ctx, {"json": False})
    assert failed_status.status == 1 and failed_status.text.startswith("✗")
    monkeypatch.undo()

    web_cmd = _cli_handler(module, "search web")
    missing = web_cmd(ctx, {"query": None, "limit": None, "providers": None, "freshness": None, "json": False})
    assert missing.status == 1 and missing.text.startswith("✗") and "query" in missing.text
    bad_limit = web_cmd(ctx, {"query": "x", "limit": 0, "providers": None, "freshness": None, "json": False})
    assert bad_limit.status == 1 and "limit" in bad_limit.text
    bad_fresh = web_cmd(ctx, {"query": "x", "limit": 10, "providers": None, "freshness": "fortnight", "json": False})
    assert bad_fresh.status == 1 and bad_fresh.text.startswith("✗")
    no_key_web = web_cmd(ctx, {"query": "x", "limit": 10, "providers": "brave", "freshness": None, "json": False})
    assert no_key_web.status == 1 and "Brave Search API key not configured" in no_key_web.text

    sample_web = {
        "mode": "web",
        "count": 1,
        "providers_ok": ["tavily"],
        "partial": True,
        "errors": [{"provider": "brave", "reason": "auth", "error": "brave: HTTP 401"}],
        "results": [
            {
                "provider": "tavily",
                "providers": ["tavily"],
                "title": "Alpha Source",
                "url": "https://alpha.example/story",
                "snippet": "Alpha snippet " + "word " * 60,
                "published": "2027-01-01",
            }
        ],
        "answers": {"perplexity": "Short answer"},
    }
    monkeypatch.setattr(
        store_mod.SearchScout, "search_web", lambda self, *a, **k: sample_web
    )
    ok = web_cmd(ctx, {"query": "alpha", "limit": 5, "providers": "tavily", "freshness": None, "json": False})
    assert ok.status == 0 and "Alpha Source" in ok.text
    assert "partial" in ok.text and "brave (auth)" in ok.text
    assert "Alpha snippet" in ok.text and "Answer (perplexity): Short answer" in ok.text
    assert len(ok.text) < 2000
    as_json = web_cmd(ctx, {"query": "alpha", "limit": 5, "providers": None, "freshness": None, "json": True})
    assert json.loads(as_json.text)["count"] == 1

    monkeypatch.setattr(
        store_mod.SearchScout,
        "search_web",
        lambda self, *a, **k: (_ for _ in ()).throw(
            store_mod.SearchError("tavily: HTTP 401 — bad key", reason="auth")
        ),
    )
    web_fail = web_cmd(ctx, {"query": "alpha", "limit": 5, "providers": None, "freshness": None, "json": False})
    assert web_fail.status == 1 and web_fail.text.startswith("✗") and "HTTP 401" in web_fail.text
    monkeypatch.setattr(
        store_mod.SearchScout,
        "search_web",
        lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    web_boom = web_cmd(ctx, {"query": "alpha", "limit": 5, "providers": None, "freshness": None, "json": False})
    assert web_boom.status == 1 and web_boom.text.startswith("✗") and "RuntimeError" in web_boom.text
    monkeypatch.undo()

    news_cmd = _cli_handler(module, "search news")
    news_missing = news_cmd(ctx, {"query": "", "days": 7, "limit": 10, "providers": None, "json": False})
    assert news_missing.status == 1 and news_missing.text.startswith("✗")
    news_bad_days = news_cmd(ctx, {"query": "x", "days": 0, "limit": 10, "providers": None, "json": False})
    assert news_bad_days.status == 1 and "days" in news_bad_days.text
    sample_news = {
        "mode": "news",
        "count": 1,
        "providers_ok": ["brave"],
        "partial": False,
        "errors": [],
        "days": 7,
        "results": [
            {
                "provider": "brave",
                "providers": ["brave"],
                "title": "News Story",
                "url": "https://news.example/story",
                "snippet": "News snippet",
            }
        ],
    }
    monkeypatch.setattr(
        store_mod.SearchScout, "search_news", lambda self, *a, **k: sample_news
    )
    news_ok = news_cmd(ctx, {"query": "news", "days": 7, "limit": 3, "providers": "brave", "json": False})
    assert news_ok.status == 0 and "News Story" in news_ok.text and "complete" in news_ok.text
    news_json = news_cmd(ctx, {"query": "news", "days": 7, "limit": 3, "providers": None, "json": True})
    assert json.loads(news_json.text)["days"] == 7

    answer_cmd = _cli_handler(module, "search answer")
    answer_missing = answer_cmd(ctx, {"query": None, "freshness": None, "json": False})
    assert answer_missing.status == 1 and answer_missing.text.startswith("✗")
    answer_no_key = answer_cmd(ctx, {"query": "why", "freshness": None, "json": False})
    assert answer_no_key.status == 1 and "Perplexity API key not configured" in answer_no_key.text
    sample_answer = {
        "provider": "perplexity",
        "model": "sonar",
        "answer": "Because [1].",
        "citations": [
            {"index": 1, "title": "Source One", "url": "https://one.example/a"}
        ],
    }
    monkeypatch.setattr(
        store_mod.SearchScout, "search_answer", lambda self, *a, **k: sample_answer
    )
    answer_ok = answer_cmd(ctx, {"query": "why", "freshness": None, "json": False})
    assert answer_ok.status == 0 and "Because [1]." in answer_ok.text
    assert "[1] Source One — https://one.example/a" in answer_ok.text
    answer_json = answer_cmd(ctx, {"query": "why", "freshness": "week", "json": True})
    assert json.loads(answer_json.text)["answer"] == "Because [1]."
    monkeypatch.setattr(
        store_mod.SearchScout,
        "search_answer",
        lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    answer_boom = answer_cmd(ctx, {"query": "why", "freshness": None, "json": False})
    assert answer_boom.status == 1 and answer_boom.text.startswith("✗")


def test_testhost_tool_contract_returns_toolerror(tmp_path):
    from hermes_sdk.testing import TestHost

    module = load_package()
    services = FakeServices(profile_home=tmp_path)
    with TestHost(module.plugin, services=services) as host:
        status = host.call_tool("search_status", {})
        assert status["ok"] is True and status["default_provider"] is None
        web_error = host.call_tool("search_web", {"query": "x"})
        assert isinstance(web_error, ToolError)
        assert web_error.details["reason"] == "missing_key"
        blank_error = host.call_tool("search_web", {"query": "   "})
        assert isinstance(blank_error, ToolError)
        assert blank_error.details["reason"] == "invalid_arguments"
        news_error = host.call_tool("search_news", {"query": "x"})
        assert isinstance(news_error, ToolError)
        assert news_error.details["reason"] == "missing_key"
        answer_error = host.call_tool("search_answer", {"query": "x"})
        assert isinstance(answer_error, ToolError)
        assert answer_error.details["reason"] == "missing_key"
