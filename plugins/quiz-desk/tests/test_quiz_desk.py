"""Quiz Desk tests: Open Trivia DB questions, categories, counts and CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from quiz_desk_test_support import ROOT, load_package, submodule

CATEGORIES_FIXTURE = {
    "trivia_categories": [
        {"id": 17, "name": "Science &amp; Nature"},
        {"id": 9, "name": "General Knowledge"},
        {"id": 13, "name": "Entertainment: Musicals &amp; Theatres"},
    ]
}

QUESTIONS_FIXTURE = {
    "response_code": 0,
    "results": [
        {
            "type": "multiple",
            "difficulty": "easy",
            "category": "General Knowledge",
            "question": "What&#039;s the capital of &quot;France&quot;?",
            "correct_answer": "Paris",
            "incorrect_answers": ["Lyon &amp; Co", "Marseille", "Nice"],
        },
        {
            "type": "multiple",
            "difficulty": "medium",
            "category": "Science &amp; Nature",
            "question": "Which planet is known as the Red Planet?",
            "correct_answer": "Mars",
            "incorrect_answers": ["Venus", "Jupiter", "Saturn"],
        },
    ],
}

COUNT_FIXTURE = {
    "category_id": 9,
    "category_question_count": {
        "total_question_count": 469,
        "total_easy_question_count": 215,
        "total_medium_question_count": 177,
        "total_hard_question_count": 77,
    },
}

BOOLEAN_FIXTURE = {
    "response_code": 0,
    "results": [
        {
            "type": "boolean",
            "difficulty": "hard",
            "category": "Science: Computers",
            "question": "There are 86400 seconds in a day.",
            "correct_answer": "True",
            "incorrect_answers": ["False"],
        }
    ],
}


def _services(tmp_path, *, settings=None, secrets=None):
    return FakeServices(
        profile_home=tmp_path, settings=settings or {}, secrets=secrets or {}
    ).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, *, timeout=15):
        self.calls.append({"url": url, "timeout": timeout})
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {url}")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["quiz_categories", "quiz_count", "quiz_questions", "quiz_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "quiz-desk"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: quiz-desk" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [line.strip()[2:].strip() for line in block.splitlines() if line.strip().startswith("- ")]
    assert sorted(declared) == names
    for line in (
        "request_timeout_seconds:",
        "default: 15",
        "default_amount:",
        "default: 5",
        "max_amount:",
        "default: 10",
    ):
        assert line in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {"quiz", "quiz status", "quiz categories", "quiz count", "quiz questions"} <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_reports_source_limits_and_notes_without_network(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not touch the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = tools.handle_status(_services(tmp_path))
    assert isinstance(result, dict)
    assert result["ok"] is True
    assert result["provider"] == "Open Trivia DB"
    assert result["source"] == "https://opentdb.com"
    assert result["docs"] == "https://opentdb.com/api_config.php"
    assert result["endpoints"] == {
        "questions": "https://opentdb.com/api.php",
        "categories": "https://opentdb.com/api_category.php",
        "count": "https://opentdb.com/api_count.php",
    }
    limits = result["limits"]
    assert limits["min_amount"] == 1
    assert limits["default_amount"] == 5
    assert limits["max_amount"] == 10
    assert limits["public_api_max_amount"] == 50
    assert limits["difficulties"] == ["easy", "medium", "hard"]
    assert limits["types"] == ["multiple", "boolean"]
    assert limits["default_type"] == "multiple"
    assert limits["category_id_optional"] is True
    assert limits["token_sessions_used"] is False
    assert limits["cached"] is False
    assert result["request_timeout_seconds"] == 15
    assert result["known_categories"]["count"] == 24
    assert result["known_categories"]["id_min"] == 9
    assert result["known_categories"]["id_max"] == 32
    assert result["known_categories"]["verified"] == "2027-01-02"
    assert "5 seconds" in result["rate_limit"]
    assert "CC BY-SA 4.0" in result["license"]
    assert "html.unescape" in result["encoding"]


@pytest.mark.parametrize(
    ("settings", "timeout", "default_amount", "max_amount"),
    [
        ({}, 15, 5, 10),
        ({"request_timeout_seconds": 30}, 30, 5, 10),
        ({"request_timeout_seconds": 1}, 5, 5, 10),
        ({"request_timeout_seconds": 1000}, 120, 5, 10),
        ({"request_timeout_seconds": "oops"}, 15, 5, 10),
        ({"max_amount": 50}, 15, 5, 10),
        ({"max_amount": 3}, 15, 3, 3),
        ({"max_amount": 3, "default_amount": 8}, 15, 3, 3),
        ({"default_amount": 0}, 15, 1, 10),
        ({"default_amount": 7, "max_amount": 9}, 15, 7, 9),
    ],
)
def test_status_clamps_settings(tmp_path, settings, timeout, default_amount, max_amount):
    store = submodule("store")
    result = store.status(_services(tmp_path, settings=settings))
    assert result["request_timeout_seconds"] == timeout
    assert result["limits"]["default_amount"] == default_amount
    assert result["limits"]["max_amount"] == max_amount


# ── categories ────────────────────────────────────────────────────────────────


def test_categories_normalizes_decodes_and_sorts(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("api_category.php", CATEGORIES_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.categories(_services(tmp_path))
    assert result["ok"] is True
    assert result["provider"] == "Open Trivia DB"
    assert result["count"] == 3
    assert result["categories"] == [
        {"id": 9, "name": "General Knowledge"},
        {"id": 13, "name": "Entertainment: Musicals & Theatres"},
        {"id": 17, "name": "Science & Nature"},
    ]
    assert fake.calls == [{"url": "https://opentdb.com/api_category.php", "timeout": 15}]
    assert "CC BY-SA 4.0" in result["note"]


def test_categories_skips_invalid_rows_and_uses_timeout_setting(tmp_path, monkeypatch):
    store = submodule("store")
    fixture = {
        "trivia_categories": [
            {"id": 12, "name": "Music"},
            "junk",
            {"id": 0, "name": "Zero"},
            {"id": 11, "name": ""},
            {"name": "Missing id"},
            {"id": True, "name": "Boolean id"},
            {"id": 10, "name": "Books &amp; More"},
        ]
    }
    fake = FakeFetcher([("api_category.php", fixture)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.categories(_services(tmp_path, settings={"request_timeout_seconds": 25}))
    assert result["categories"] == [
        {"id": 10, "name": "Books & More"},
        {"id": 12, "name": "Music"},
    ]
    assert result["count"] == 2
    assert fake.calls[0]["timeout"] == 25


@pytest.mark.parametrize("payload", [[], {"trivia_categories": "nope"}, {}])
def test_categories_invalid_response(tmp_path, monkeypatch, payload):
    store = submodule("store")
    tools = submodule("tools")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api_category.php", payload)]))
    services = _services(tmp_path)
    with pytest.raises(store.QuizError) as info:
        store.categories(services)
    assert info.value.reason == "invalid_response"
    result = tools.handle_categories(services)
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"


# ── category counts ───────────────────────────────────────────────────────────


def test_category_count_normalizes(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("api_count.php", COUNT_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.category_count(_services(tmp_path), 9)
    assert result["ok"] is True
    assert result["provider"] == "Open Trivia DB"
    assert result["category_id"] == 9
    assert result["total"] == 469
    assert result["easy"] == 215
    assert result["medium"] == 177
    assert result["hard"] == 77
    assert fake.calls == [{"url": "https://opentdb.com/api_count.php?category=9", "timeout": 15}]
    assert "api_count.php" in result["note"]


@pytest.mark.parametrize("category_id", [None, 0, -4, True, "9"])
def test_category_count_validates_category_id(tmp_path, category_id):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    with pytest.raises(store.QuizError) as info:
        store.category_count(services, category_id)
    assert info.value.reason == "invalid_category"
    if isinstance(category_id, int) and not isinstance(category_id, bool):
        result = tools.handle_count(services, tools.CountParams(category_id=category_id))
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "invalid_category"


def test_category_count_maps_empty_response_and_missing_counts(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("api_count.php", store.QuizError("empty", reason="empty_response"))]),
    )
    result = tools.handle_count(services, tools.CountParams(category_id=9))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"
    assert "category 9" in result.message

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api_count.php", {"category_id": 9})]))
    result = tools.handle_count(services, tools.CountParams(category_id=9))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("api_count.php", store.QuizError("slow down", reason="rate_limited", status=429))]),
    )
    result = tools.handle_count(services, tools.CountParams(category_id=9))
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "rate_limited", "status": 429}


# ── questions ─────────────────────────────────────────────────────────────────


def test_questions_defaults_decode_and_shuffle(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("api.php", QUESTIONS_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_questions(_services(tmp_path), tools.QuestionsParams())
    assert isinstance(result, dict)
    assert result["ok"] is True
    assert result["provider"] == "Open Trivia DB"
    assert result["count"] == 2
    assert len(result["questions"]) == 2
    assert "CC BY-SA 4.0" in result["note"]

    first = result["questions"][0]
    assert set(first) == {
        "question", "correct_answer", "incorrect_answers", "all_answers",
        "category", "difficulty", "type",
    }
    assert first["question"] == 'What\'s the capital of "France"?'
    assert first["correct_answer"] == "Paris"
    assert first["incorrect_answers"] == ["Lyon & Co", "Marseille", "Nice"]
    assert sorted(first["all_answers"]) == sorted(["Paris", "Lyon & Co", "Marseille", "Nice"])
    assert len(first["all_answers"]) == 4
    assert first["category"] == "General Knowledge"
    assert first["difficulty"] == "easy"
    assert first["type"] == "multiple"

    second = result["questions"][1]
    assert second["question"] == "Which planet is known as the Red Planet?"
    assert second["category"] == "Science & Nature"

    assert fake.calls == [{"url": "https://opentdb.com/api.php?amount=5&type=multiple", "timeout": 15}]
    params = _query(fake.calls[0]["url"])
    assert params == {"amount": ["5"], "type": ["multiple"]}
    assert "token" not in params and "encode" not in params


def test_questions_passes_filters_and_boolean_type(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("api.php", BOOLEAN_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    args = tools.QuestionsParams(amount=3, category_id=18, difficulty="hard", type="boolean")
    result = tools.handle_questions(_services(tmp_path), args)
    assert isinstance(result, dict)
    assert result["count"] == 1
    item = result["questions"][0]
    assert item["type"] == "boolean"
    assert item["difficulty"] == "hard"
    assert item["category"] == "Science: Computers"
    assert item["correct_answer"] == "True"
    assert item["incorrect_answers"] == ["False"]
    assert sorted(item["all_answers"]) == ["False", "True"]
    assert len(item["all_answers"]) == 2
    params = _query(fake.calls[0]["url"])
    assert params == {
        "amount": ["3"],
        "type": ["boolean"],
        "category": ["18"],
        "difficulty": ["hard"],
    }


def test_questions_uses_default_amount_and_max_amount_settings(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("api.php", QUESTIONS_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    store.questions(
        _services(tmp_path, settings={"default_amount": 7, "max_amount": 10})
    )
    assert _query(fake.calls[-1]["url"])["amount"] == ["7"]
    store.questions(
        _services(tmp_path, settings={"default_amount": 9, "max_amount": 4})
    )
    assert _query(fake.calls[-1]["url"])["amount"] == ["4"]
    store.questions(
        _services(tmp_path, settings={"request_timeout_seconds": 25})
    )
    assert fake.calls[-1]["timeout"] == 25


def test_questions_omits_empty_or_any_filters(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("api.php", QUESTIONS_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    store.questions(services, difficulty="any", question_type="")
    assert _query(fake.calls[-1]["url"]) == {"amount": ["5"], "type": ["multiple"]}
    store.questions(services, difficulty=" Medium ", category_id=9)
    assert _query(fake.calls[-1]["url"]) == {
        "amount": ["5"],
        "type": ["multiple"],
        "category": ["9"],
        "difficulty": ["medium"],
    }


def test_questions_shuffle_uses_rng_without_mutating_inputs(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")

    class ReverseRng:
        def shuffle(self, items):
            items.reverse()

    monkeypatch.setattr(store, "_RNG", ReverseRng())
    incorrect = ["B", "C"]
    assert store._shuffled_options("A", incorrect) == ["C", "B", "A"]
    assert incorrect == ["B", "C"]

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.php", QUESTIONS_FIXTURE)]))
    result = tools.handle_questions(_services(tmp_path), tools.QuestionsParams(amount=2))
    assert result["questions"][0]["all_answers"] == ["Nice", "Marseille", "Lyon & Co", "Paris"]


def test_questions_note_when_fewer_returned(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("api.php", QUESTIONS_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.questions(_services(tmp_path), amount=5)
    assert result["count"] == 2
    assert result["note"].startswith("Returned 2 of 5 requested. ")


@pytest.mark.parametrize(
    ("code", "reason", "needle"),
    [
        (1, "no_results", "not enough"),
        (2, "invalid_parameter", "parameter"),
        (3, "token_not_found", "session token"),
        (4, "token_empty", "session token"),
        (5, "rate_limited", "5 seconds"),
        (99, "provider_error", "99"),
    ],
)
def test_questions_response_codes(tmp_path, monkeypatch, code, reason, needle):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("api.php", {"response_code": code, "results": []})])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    result = tools.handle_questions(services, tools.QuestionsParams())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == reason
    assert result.details["response_code"] == code
    assert needle in result.message.lower()
    with pytest.raises(store.QuizError) as info:
        store.questions(services)
    assert info.value.reason == reason
    assert info.value.response_code == code


@pytest.mark.parametrize(
    "payload",
    [
        {"results": []},
        {"response_code": "zero", "results": []},
        {"response_code": 0},
        {"response_code": 0, "results": "nope"},
        [],
    ],
)
def test_questions_invalid_response(tmp_path, monkeypatch, payload):
    store = submodule("store")
    tools = submodule("tools")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.php", payload)]))
    services = _services(tmp_path)
    with pytest.raises(store.QuizError) as info:
        store.questions(services)
    assert info.value.reason == "invalid_response"
    result = tools.handle_questions(services, tools.QuestionsParams())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"


def test_questions_tolerates_non_dict_and_bad_incorrect_answers(tmp_path, monkeypatch):
    store = submodule("store")
    fixture = {
        "response_code": 0,
        "results": [
            "junk",
            None,
            {
                "question": "Plain question",
                "correct_answer": "Yes",
                "incorrect_answers": "not-a-list",
                "category": None,
                "difficulty": None,
                "type": None,
            },
        ],
    }
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.php", fixture)]))
    result = store.questions(_services(tmp_path))
    assert result["count"] == 1
    item = result["questions"][0]
    assert item["incorrect_answers"] == []
    assert item["all_answers"] == ["Yes"]
    assert item["category"] == "" and item["difficulty"] == "" and item["type"] == ""


@pytest.mark.parametrize("amount", [0, 11, -1, 1.5, True, "5"])
def test_questions_invalid_amount(tmp_path, amount):
    store = submodule("store")
    services = _services(tmp_path)
    with pytest.raises(store.QuizError) as info:
        store.questions(services, amount=amount)
    assert info.value.reason == "invalid_amount"


def test_questions_invalid_filters(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    for kwargs, reason in (
        ({"amount": 0}, "invalid_amount"),
        ({"amount": 11}, "invalid_amount"),
        ({"difficulty": "impossible"}, "invalid_difficulty"),
        ({"question_type": "essay"}, "invalid_type"),
        ({"category_id": 0}, "invalid_category"),
        ({"category_id": -3}, "invalid_category"),
    ):
        with pytest.raises(store.QuizError) as info:
            store.questions(services, **kwargs)
        assert info.value.reason == reason, kwargs
    for args, reason in (
        (tools.QuestionsParams(amount=0), "invalid_amount"),
        (tools.QuestionsParams(amount=11), "invalid_amount"),
        (tools.QuestionsParams(category_id=0), "invalid_category"),
    ):
        result = tools.handle_questions(services, args)
        assert isinstance(result, ToolError)
        assert result.details["reason"] == reason


# ── fetch_json transport ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "http://opentdb.com/api.php?amount=1",
        "https://user:pass@opentdb.com/api.php",
        "opentdb.com/api.php",
        "https:///api.php",
    ],
)
def test_fetch_json_refuses_non_https_or_credentials(monkeypatch, url):
    store = submodule("store")

    def fail_urlopen(*args, **kwargs):
        raise AssertionError("urlopen must not be called")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    with pytest.raises(store.QuizError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_url"


def test_fetch_json_success_sets_headers_method_and_timeout(monkeypatch):
    store = submodule("store")
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["timeout"] = timeout
        seen["method"] = request.get_method()
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        return _FakeUrlResponse(b'{"response_code": 0, "results": []}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert store.fetch_json("https://opentdb.com/api.php?amount=1", timeout=7) == {
        "response_code": 0,
        "results": [],
    }
    assert seen["url"] == "https://opentdb.com/api.php?amount=1"
    assert seen["method"] == "GET"
    assert seen["timeout"] == 7
    assert seen["headers"]["user-agent"].startswith("EvaQuizDesk/")
    assert seen["headers"]["accept"] == "application/json"


def test_fetch_json_maps_http_errors(monkeypatch):
    store = submodule("store")

    def rate_limited(request, timeout=0):
        body = b'{"error": "Too many requests"}'
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", rate_limited)
    with pytest.raises(store.QuizError) as info:
        store.fetch_json("https://opentdb.com/api.php?amount=1")
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert "5 seconds" in str(info.value)

    def upstream(request, timeout=0):
        body = b'{"message": "upstream down"}'
        raise urllib.error.HTTPError(
            request.full_url, 503, "Service Unavailable", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", upstream)
    with pytest.raises(store.QuizError) as info:
        store.fetch_json("https://opentdb.com/api.php?amount=1")
    assert info.value.reason == "http_error"
    assert info.value.status == 503
    assert "upstream down" in str(info.value)

    def bare(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, 500, "Server Error", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", bare)
    with pytest.raises(store.QuizError) as info:
        store.fetch_json("https://opentdb.com/api.php?amount=1")
    assert info.value.reason == "http_error"
    assert "HTTP 500" in str(info.value)


def test_fetch_json_maps_network_parse_and_size_errors(monkeypatch):
    store = submodule("store")

    def offline(request, timeout=0):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(urllib.request, "urlopen", offline)
    with pytest.raises(store.QuizError) as info:
        store.fetch_json("https://opentdb.com/api.php?amount=1")
    assert info.value.reason == "network_error"
    assert "dns failure" in str(info.value)

    def slow(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", slow)
    with pytest.raises(store.QuizError) as info:
        store.fetch_json("https://opentdb.com/api.php?amount=1")
    assert info.value.reason == "network_error"
    assert "timed out" in str(info.value)

    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"{not json"),
    )
    with pytest.raises(store.QuizError) as info:
        store.fetch_json("https://opentdb.com/api.php?amount=1")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"   \n"),
    )
    with pytest.raises(store.QuizError) as info:
        store.fetch_json("https://opentdb.com/api.php?amount=1")
    assert info.value.reason == "empty_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"x" * 33),
    )
    with pytest.raises(store.QuizError) as info:
        store.fetch_json("https://opentdb.com/api.php?amount=1")
    assert info.value.reason == "response_too_large"


# ── tools and CLI ─────────────────────────────────────────────────────────────


def test_handlers_return_tool_error_on_unexpected_exception(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store, "fetch_json", boom)
    services = _services(tmp_path)
    for result in (
        tools.handle_categories(services),
        tools.handle_count(services, tools.CountParams(category_id=9)),
        tools.handle_questions(services, tools.QuestionsParams()),
    ):
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "internal_error"
    assert tools.handle_status(services)["ok"] is True


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([
        ("api_category.php", CATEGORIES_FIXTURE),
        ("api_count.php", COUNT_FIXTURE),
        ("api.php", QUESTIONS_FIXTURE),
    ]))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="quiz-desk") as host:
        status_result = host.call_tool("quiz_status", {})
        assert status_result["ok"] is True
        assert status_result["limits"]["max_amount"] == 10
        categories = host.call_tool("quiz_categories", {})
        assert categories["count"] == 3
        count = host.call_tool("quiz_count", {"category_id": 9})
        assert count["total"] == 469
        questions = host.call_tool(
            "quiz_questions", {"amount": 2, "category_id": 9, "difficulty": "easy"}
        )
        assert isinstance(questions, dict)
        assert questions["count"] == 2
        assert questions["questions"][0]["question"] == 'What\'s the capital of "France"?'

        for bad_args in (
            {"difficulty": "impossible"},
            {"type": "essay"},
            {"amount": True},
            {"category_id": "9"},
            {"bogus": 1},
        ):
            with pytest.raises(ArgumentError):
                host.call_tool("quiz_questions", bad_args)

        monkeypatch.setattr(
            store, "fetch_json",
            FakeFetcher([("api.php", {"response_code": 1, "results": []})]),
        )
        failed = host.call_tool("quiz_questions", {})
        assert isinstance(failed, ToolError)
        assert failed.details == {"reason": "no_results", "response_code": 1}


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([
        ("api_category.php", CATEGORIES_FIXTURE),
        ("api_count.php", COUNT_FIXTURE),
        ("api.php", QUESTIONS_FIXTURE),
    ]))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="quiz-desk") as host:
        root = host.run_command("quiz", {})
        assert root.status == 0 and "Usage:" in root.text

        status_json = host.run_command("quiz status", {"json": True})
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["provider"] == "Open Trivia DB"
        assert payload["limits"]["default_amount"] == 5
        status_text = host.run_command("quiz status", {})
        assert status_text.status == 0
        assert "5 seconds" in status_text.text
        assert "CC BY-SA 4.0" in status_text.text

        categories_json = host.run_command("quiz categories", {"json": True})
        assert categories_json.status == 0
        assert json.loads(categories_json.text)["count"] == 3
        categories_text = host.run_command("quiz categories", {})
        assert "Entertainment: Musicals & Theatres" in categories_text.text

        count_json = host.run_command("quiz count", {"category_id": 9, "json": True})
        assert count_json.status == 0
        assert json.loads(count_json.text)["total"] == 469
        count_text = host.run_command("quiz count", {"category_id": 9})
        assert "Category 9" in count_text.text and "469" in count_text.text

        questions_json = host.run_command(
            "quiz questions", {"amount": 2, "category_id": 9, "difficulty": "easy", "json": True}
        )
        assert questions_json.status == 0
        payload = json.loads(questions_json.text)
        assert payload["count"] == 2 and len(payload["questions"]) == 2
        questions_text = host.run_command("quiz questions", {"amount": 2, "category_id": 9})
        assert questions_text.status == 0
        assert 'What\'s the capital of "France"?' in questions_text.text
        assert "Answer: Paris" in questions_text.text

        parsed = host.run_command(
            "quiz questions",
            ["--amount", "2", "--category-id", "9", "--difficulty", "easy",
             "--type", "multiple", "--json"],
        )
        assert parsed.status == 0
        assert json.loads(parsed.text)["count"] == 2

        bad_amount = host.run_command("quiz questions", {"amount": 99})
        assert bad_amount.status == 1 and bad_amount.text.startswith("✗")
        assert "amount" in bad_amount.text
        bad_difficulty = host.run_command("quiz questions", {"difficulty": "impossible"})
        assert bad_difficulty.status == 1 and bad_difficulty.text.startswith("✗")
        bad_count = host.run_command("quiz count", {})
        assert bad_count.status == 1 and bad_count.text.startswith("✗")

        monkeypatch.setattr(
            store, "fetch_json",
            FakeFetcher([("api.php", {"response_code": 1, "results": []})]),
        )
        failed = host.run_command("quiz questions", {})
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "no results" in failed.text.lower()
