"""Offline tests for minutes_translate (FakeHttp; no network, no real keys)."""

from __future__ import annotations

import json

import pytest
from conftest import DEEPL_KEY, fixture_text, json_response, submodule

from hermes_sdk import ToolError


def _translate_response(lang: str):
    def respond(record):
        body = record["json"]
        q = body["q"]
        return json_response({"translatedText": f"{lang}:{q}"})

    return respond


def _deepl_response(record):
    body = record["json"]
    lang = body["target_lang"].lower()
    return json_response(
        {
            "translations": [
                {"text": f"{lang}:{text}", "detected_source_language": "EN"}
                for text in body["text"]
            ]
        }
    )


def _libre_host(make_host, lang="es"):
    from conftest import FakeHttp

    http = FakeHttp([("POST", "/translate", _translate_response(lang))])
    host = make_host(settings={"libretranslate_url": "http://lt.local"}, http=http)
    return host, http


def test_translate_no_provider_configured_names_settings(make_host):
    host = make_host(settings={}, secrets={})
    with host:
        result = host.call_tool("minutes_translate", {"text": "Hello world", "target": "es"})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "translate_not_configured"
    assert "libretranslate_url" in result.message
    assert DEEPL_KEY in result.message


def test_translate_libretranslate_text_and_request_shape(make_host):
    host, http = _libre_host(make_host)
    with host:
        result = host.call_tool("minutes_translate", {"text": "Hello world", "target": "es"})
    assert isinstance(result, dict)
    assert result["mode"] == "text" and result["provider"] == "libretranslate"
    assert result["target"] == "es" and result["source"] == "auto"
    assert result["text"] == "es:Hello world"
    assert result["segments"] == 1 and result["translated_segments"] == 1 and result["cached_segments"] == 0
    assert result["chars_sent"] == len("Hello world")
    assert result["cache"]["available"] is True and result["cache"]["writes"] == 1
    assert len(http.requests) == 1
    request = http.requests[0]
    assert request["method"] == "POST" and request["url"] == "http://lt.local/translate"
    assert request["json"] == {"q": "Hello world", "source": "auto", "target": "es", "format": "text"}
    assert request["timeout"] == 20.0
    assert "Not legal advice" in result["disclosure"]


def test_translate_libretranslate_source_passed_through(make_host):
    host, http = _libre_host(make_host, "de")
    with host:
        result = host.call_tool(
            "minutes_translate", {"text": "Good morning", "target": "de", "source": "en", "provider": "libretranslate"}
        )
    assert result["text"] == "de:Good morning"
    assert result["source"] == "en" and result["source_requested"] == "en"
    assert http.requests[0]["json"]["source"] == "en"


def test_translate_deepl_selected_by_key_and_header_only(make_host):
    from conftest import FakeHttp

    key = "deepl-test-key-123:fx"
    http = FakeHttp([("POST", "api.deepl.com/v2/translate", _deepl_response)])
    host = make_host(
        settings={"translate_provider": "auto"},
        secrets={DEEPL_KEY: key},
        http=http,
    )
    with host:
        result = host.call_tool("minutes_translate", {"text": "Hello world\nSecond line", "target": "fr"})
    assert isinstance(result, dict)
    assert result["provider"] == "deepl" and result["target"] == "fr"
    assert result["text"] == "fr:Hello world\nfr:Second line"
    assert result["detected_source"] == "en" and result["source"] == "en"
    assert key not in json.dumps(result)
    assert len(http.requests) == 1
    request = http.requests[0]
    assert request["url"] == "https://api.deepl.com/v2/translate"
    assert key not in request["url"] and key not in request["query"]
    assert request["headers"]["Authorization"] == f"DeepL-Auth-Key {key}"
    assert request["json"] == {"text": ["Hello world", "Second line"], "target_lang": "FR"}


def test_translate_deepl_source_language_and_batching(make_host):
    from conftest import FakeHttp

    http = FakeHttp([("POST", "api-free.deepl.com/v2/translate", _deepl_response)])
    host = make_host(
        settings={"deepl_api_url": "https://api-free.deepl.com/v2/translate"},
        secrets={DEEPL_KEY: "free-key"},
        http=http,
    )
    lines = "\n".join(f"Unique line {number}" for number in range(55))
    with host:
        result = host.call_tool("minutes_translate", {"text": lines, "target": "de", "source": "en"})
    assert result["provider"] == "deepl"
    assert result["segments"] == 55 and result["translated_segments"] == 55
    assert len(http.requests) == 2
    assert [len(request["json"]["text"]) for request in http.requests] == [50, 5]
    assert all(request["json"]["source_lang"] == "EN" for request in http.requests)
    translated_lines = result["text"].split("\n")
    assert translated_lines[0] == "de:Unique line 0"
    assert translated_lines[-1] == "de:Unique line 54"
    assert len(translated_lines) == 55


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (456, {"message": "Quota exceeded"}, "quota exceeded"),
        (403, {"message": "Forbidden"}, DEEPL_KEY),
        (429, {"message": "Too many requests"}, "rate limit"),
        (500, {"message": "Internal error"}, "unavailable"),
        (404, {"message": "Not found"}, "deepl_api_url"),
    ],
)
def test_translate_deepl_errors_are_clear_and_do_not_leak_key(make_host, status, payload, expected):
    from conftest import FakeHttp

    key = "super-secret-deepl-key"
    http = FakeHttp([("POST", "api.deepl.com/v2/translate", json_response(payload, status))])
    host = make_host(secrets={DEEPL_KEY: key}, http=http)
    with host:
        result = host.call_tool("minutes_translate", {"text": "Hello", "target": "es"})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "translate_failed"
    assert expected in result.message
    assert key not in result.message


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (403, {"error": "Need API key"}, "API key"),
        (400, {"error": "Invalid target language"}, "Invalid target language"),
        (429, {"error": "Slow down"}, "rate limit"),
        (503, {"error": "down"}, "unavailable"),
    ],
)
def test_translate_libretranslate_errors(make_host, status, payload, expected):
    from conftest import FakeHttp

    http = FakeHttp([("POST", "/translate", json_response(payload, status))])
    host = make_host(settings={"libretranslate_url": "http://lt.local"}, http=http)
    with host:
        result = host.call_tool("minutes_translate", {"text": "Hello", "target": "es"})
    assert isinstance(result, ToolError) and result.details["reason"] == "translate_failed"
    assert expected in result.message


def test_translate_libretranslate_malformed_and_http_exception(make_host):
    from conftest import FakeHttp

    bad = FakeHttp([("POST", "/translate", json_response({"unexpected": True}))])
    host = make_host(settings={"libretranslate_url": "http://lt.local"}, http=bad)
    with host:
        malformed = host.call_tool("minutes_translate", {"text": "Hello", "target": "es"})
    assert isinstance(malformed, ToolError) and malformed.details["reason"] == "translate_failed"
    assert "translatedText" in malformed.message

    boom = FakeHttp([("POST", "/translate", RuntimeError("network down"))])
    host2 = make_host(settings={"libretranslate_url": "http://lt.local"}, http=boom)
    with host2:
        failed = host2.call_tool("minutes_translate", {"text": "Hello", "target": "es"})
    assert isinstance(failed, ToolError) and failed.details["reason"] == "translate_failed"
    assert "network down" in failed.message


def test_translate_markdown_structure_preserved(make_host):
    markdown_text = (
        "# Weekly Sync\n\n"
        "Hello **team** and see `code` in [docs](https://example.com/docs).\n\n"
        "- First **point** here\n"
        "  - Nested point\n"
        "1. Numbered point\n\n"
        "| Name | Note |\n"
        "| --- | --- |\n"
        "| Alice | Hello world |\n\n"
        "```python\n"
        "print(\"do not translate\")\n"
        "```\n"
    )
    host, http = _libre_host(make_host)
    with host:
        result = host.call_tool("minutes_translate", {"text": markdown_text, "target": "es"})
    assert result["mode"] == "text"
    translated = result["text"]
    assert "# es:Weekly Sync" in translated
    assert "es:Hello **es:team** es:and see `code` es:in [es:docs](https://example.com/docs)." in translated
    assert "- es:First **es:point** es:here" in translated
    assert "  - es:Nested point" in translated
    assert "1. es:Numbered point" in translated
    assert "| es:Name | es:Note |" in translated
    assert "| --- | --- |" in translated
    assert "| es:Alice | es:Hello world |" in translated
    assert 'print("do not translate")' in translated
    assert translated.count("```") == 2
    # Protected spans were never sent to the provider.
    sent = [request["json"]["q"] for request in http.requests]
    assert not any("print(" in q or "https://" in q or "`code`" in q for q in sent)
    # Segments unique: "es:point" translated once, cached for the repeat.
    assert result["segments"] == result["translated_segments"] + result["cached_segments"]


def test_translate_cache_hits_second_call_and_sqlite_in_data_dir(make_host, built_minutes):
    host, http = _libre_host(make_host)
    with host:
        cache_path = host.services.data_dir / "translations.sqlite3"
        first = host.call_tool("minutes_translate", {"minutes": built_minutes, "target": "es"})
        assert cache_path.exists()
        second = host.call_tool("minutes_translate", {"minutes": built_minutes, "target": "es"})
    assert first["translated_segments"] == first["segments"] and first["cached_segments"] == 0
    assert second["translated_segments"] == 0 and second["cached_segments"] == second["segments"]
    assert second["cache"]["hits"] == second["segments"]
    assert len(http.requests) == first["translated_segments"]
    assert first["minutes"]["translation"]["provider"] == "libretranslate"


def test_translate_minutes_fields_ids_owners_timestamps_preserved(make_host, built_minutes):
    host, http = _libre_host(make_host)
    with host:
        result = host.call_tool("minutes_translate", {"minutes": built_minutes, "target": "es"})
    assert result["mode"] == "minutes"
    minutes = result["minutes"]
    assert minutes["title"] == "es:Q1 Launch Sync"
    assert minutes["summary"] == "es:The team confirmed the May 1 launch date and assigned the launch checklist."
    assert minutes["decisions"][0]["id"] == "D1"
    assert minutes["decisions"][0]["decision"] == "es:Launch on May 1"
    assert minutes["decisions"][0]["rationale"] == "es:Venue and campaign window are confirmed"
    assert minutes["decisions"][0]["owner"] == "Alice Smith"  # names are not translated
    assert minutes["actions"][0] == {
        "id": "A1", "action": "es:Finalise launch checklist", "owner": "Priya Nair",
        "due": "2027-02-14", "status": "open",
    }
    assert minutes["actions"][1]["due"] == "2027-02-20"
    assert minutes["risks"][0]["id"] == "R1" and minutes["risks"][0]["owner"] == "Alice Smith"
    assert minutes["risks"][0]["risk"] == "es:Venue deposit deadline could slip"
    assert minutes["questions"][0]["id"] == "Q1" and minutes["questions"][0]["owner"] == "Bob Jones"
    assert minutes["attendees"] == built_minutes["attendees"]
    assert minutes["event"] == built_minutes["event"]
    assert minutes["timeline"][0]["speaker"] == "Alice Smith"
    assert minutes["timeline"][0]["timestamp"] == "00:00:05"
    assert minutes["timeline"][0]["text"] == "es:Good morning everyone, thanks for joining the Q1 launch sync."
    tr = minutes["translation"]
    assert tr["target"] == "es" and tr["provider"] == "libretranslate"
    assert tr["segments"] == result["segments"]
    assert result["markdown"].startswith("# es:Q1 Launch Sync")
    assert "| A1 | es:Finalise launch checklist | Priya Nair | 2027-02-14 | open |" in result["markdown"]
    assert "`00:00:05` **Alice Smith:** es:Good morning everyone" in result["markdown"]
    # Original minutes object was not mutated.
    assert built_minutes["title"] == "Q1 Launch Sync"
    sent = [request["json"]["q"] for request in http.requests]
    assert "Alice Smith" not in sent and "Priya Nair" not in sent and "2027-02-14" not in sent


def test_translate_validation_and_provider_override(make_host, built_minutes):
    host = make_host(settings={"libretranslate_url": "http://lt.local"}, secrets={DEEPL_KEY: "dk"})
    with host:
        bad_lang = host.call_tool("minutes_translate", {"text": "Hello", "target": "not a language"})
        bad_provider = host.call_tool(
            "minutes_translate", {"text": "Hello", "target": "es", "provider": "google"}
        )
        both = host.call_tool(
            "minutes_translate", {"text": "Hello", "minutes": built_minutes, "target": "es"}
        )
        neither = host.call_tool("minutes_translate", {"target": "es"})
        bad_source = host.call_tool(
            "minutes_translate", {"text": "Hello", "target": "es", "source": "english please"}
        )
    for result in (bad_lang, bad_provider, both, neither, bad_source):
        assert isinstance(result, ToolError) and result.details["reason"] == "invalid_arguments"
    # provider override selects DeepL even though LibreTranslate is configured
    from conftest import FakeHttp

    http = FakeHttp([("POST", "api.deepl.com/v2/translate", _deepl_response)])
    host2 = make_host(
        settings={"libretranslate_url": "http://lt.local"},
        secrets={DEEPL_KEY: "dk"},
        http=http,
    )
    with host2:
        deepl = host2.call_tool(
            "minutes_translate", {"text": "Hello", "target": "it", "provider": "deepl"}
        )
    assert deepl["provider"] == "deepl" and deepl["text"] == "it:Hello"
    assert len(http.requests) == 1


def test_translate_provider_configuration_gaps(make_host):
    host = make_host(settings={"translate_provider": "deepl"}, secrets={})
    with host:
        no_key = host.call_tool("minutes_translate", {"text": "Hello", "target": "es"})
    assert isinstance(no_key, ToolError) and no_key.details["reason"] == "translate_not_configured"
    assert DEEPL_KEY in no_key.message

    host2 = make_host(settings={"translate_provider": "libretranslate"}, secrets={})
    with host2:
        no_url = host2.call_tool("minutes_translate", {"text": "Hello", "target": "es"})
    assert isinstance(no_url, ToolError) and no_url.details["reason"] == "translate_not_configured"
    assert "libretranslate_url" in no_url.message
