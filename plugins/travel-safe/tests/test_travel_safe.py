"""Travel Safe: manifest, status, countries, advice, warnings and CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from travel_safe_fixtures import (
    ADVICE_URL,
    FRANCE_PAYLOAD,
    ICELAND_PAYLOAD,
    INDEX_PAYLOAD,
    LONG_PAYLOAD,
    MANY_WARNINGS_PAYLOAD,
    NOW,
    NOW_ISO,
    QUIET_PAYLOAD,
    RUSSIA_PAYLOAD,
    SOUTH_KOREA_PAYLOAD,
    UAE_PAYLOAD,
    USA_PAYLOAD,
    FakeResponse,
    _cli_handler,
    _fetcher,
    _services,
    country_url,
)
from travel_safe_test_support import ROOT, load_package, submodule


def _store(tmp_path, routes, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    store = store_mod.TravelSafeStore(
        _services(tmp_path, **settings), fetcher=fetch, clock=lambda: NOW
    )
    return store, calls


def _fake_urlopen(routes):
    calls = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        calls.append(
            {
                "url": url,
                "headers": {
                    "User-Agent": request.get_header("User-agent"),
                    "Accept": request.get_header("Accept"),
                },
                "timeout": timeout,
            }
        )
        for fragment, payload in routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    return FakeResponse(payload(url))
                return FakeResponse(payload)
        raise AssertionError(f"unexpected URL: {url}")

    return fake_urlopen, calls


def _http_error(status, body=b'{"error": "nope"}'):
    def raise_it(url):
        raise urllib.error.HTTPError(url, status, "error", {}, io.BytesIO(body))

    return raise_it


def test_manifest_tools_cli_and_files():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "travel_advice",
        "travel_countries",
        "travel_status",
        "travel_warnings",
    ]
    assert module.TOOLSET == "travel-safe"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: travel-safe" in text
    assert "label: Travel Safe" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "GOV.UK Content API" in text
    assert "FCDO" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "travel",
        "travel advice",
        "travel countries",
        "travel status",
        "travel warnings",
    ]
    for filename in (
        "README.md",
        "LICENSE",
        ".gitignore",
        "plugin.yaml",
        "__init__.py",
        "store.py",
        "tools.py",
        "cli.py",
    ):
        assert (ROOT / filename).is_file()
    assert (ROOT / "tests" / "conftest.py").is_file()
    assert (ROOT / "tests" / "travel_safe_test_support.py").is_file()


def test_status_sources_caveats_and_settings(tmp_path):
    store_mod = submodule("store")
    result = store_mod.TravelSafeStore(_services(tmp_path)).status()

    assert result["ok"] is True
    assert result["plugin"] == "travel-safe"
    assert result["version"] == "0.1.0"
    assert result["toolset"] == "travel-safe"
    assert result["tools"] == [
        "travel_advice",
        "travel_countries",
        "travel_status",
        "travel_warnings",
    ]
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 15
    assert result["settings"] == {"request_timeout_seconds": 15}
    uk = result["sources"]["uk_fcdo"]
    assert uk["base_url"] == "https://www.gov.uk/api/content"
    assert uk["protocol"] == "https"
    assert uk["keyless"] is True and uk["verified"] is True
    assert "226" in uk["coverage"]
    assert result["endpoints"]["index"] == (
        "https://www.gov.uk/api/content/foreign-travel-advice"
    )
    assert result["endpoints"]["official_page"].endswith("/foreign-travel-advice/{slug}")
    others = result["sources"]["other_governments"]
    us = others["us_state_dept"]
    assert us["url"].startswith("https://travel.state.gov/")
    assert us["rss_url"] == "https://travel.state.gov/_res/rss/TAsTWs.xml"
    assert "RSS" in us["api_status"]
    ca = others["canada"]
    assert ca["url"] == "https://travel.gc.ca/travelling/advisories"
    assert "link-only" in ca["role"] or "no keyless" in ca["api_status"]
    caveats = " ".join(result["caveats"])
    assert "UK nationals" in caveats
    assert "source_url" in caveats
    assert "legal" in caveats and "medical" in caveats
    assert "risk score" in caveats
    assert "2000 characters" in caveats
    notes = " ".join(result["notes"])
    assert "2027-01-02" in notes
    assert "226" in notes
    assert "218 items" in notes
    assert "403" in notes
    assert "timed out" in notes
    assert "urllib" in notes
    assert result["limits"]["countries_limit_default"] == 50
    assert result["limits"]["countries_limit_max"] == 200
    assert result["limits"]["section_chars"] == 2000
    assert result["limits"]["summary_short_chars"] == 500
    assert result["limits"]["excerpts_max"] == 12
    assert result["limits"]["excerpt_chars"] == 600
    assert result["docs_url"] == "https://content-api.publishing.service.gov.uk/"


def test_status_timeout_clamping(tmp_path):
    store_mod = submodule("store")
    for raw, expected in (
        (30, 30),
        (999, 60),
        (0, 1),
        (-5, 1),
        ("x", 15),
        (True, 15),
        (15.5, 15),
    ):
        result = store_mod.TravelSafeStore(
            _services(tmp_path, request_timeout_seconds=raw)
        ).status()
        assert result["timeout_seconds"] == expected, raw


def test_countries_index_normalization_and_sort(tmp_path):
    store, calls = _store(
        tmp_path, [("/api/content/foreign-travel-advice", INDEX_PAYLOAD)]
    )
    result = store.countries()

    assert len(calls) == 1
    assert calls[0]["url"] == ADVICE_URL
    assert "EvaTravelSafe" in calls[0]["headers"]["User-Agent"]
    assert calls[0]["headers"]["Accept"] == "application/json"

    assert result["ok"] is True
    assert result["source"] == "gov.uk-content-api"
    assert result["query"] is None
    assert result["limit"] == 50
    assert result["total"] == 7
    assert result["matched"] == 7
    assert result["count"] == 7
    assert result["truncated"] is False
    assert result["fetched_at"] == NOW_ISO
    assert result["source_url"] == ADVICE_URL
    names = [row["name"] for row in result["results"]]
    assert names == [
        "Côte d'Ivoire",
        "France",
        "Nauru",
        "North Korea",
        "South Korea",
        "United Arab Emirates",
        "USA",
    ]
    for row in result["results"]:
        assert set(row) == {"slug", "name", "url"}
        assert row["url"] == f"https://www.gov.uk/foreign-travel-advice/{row['slug']}"
    by_slug = {row["slug"]: row for row in result["results"]}
    assert by_slug["naoero"]["name"] == "Nauru"  # from details.country.name
    assert by_slug["north-korea"]["name"] == "North Korea"  # title suffix stripped


def test_countries_query_limit_and_validation(tmp_path):
    routes = [("/api/content/foreign-travel-advice", INDEX_PAYLOAD)]
    store, _ = _store(tmp_path, routes)

    def names(**kwargs):
        return [row["name"] for row in store.countries(**kwargs)["results"]]

    assert names(query="united") == ["United Arab Emirates", "USA"]
    assert names(query="korea") == ["North Korea", "South Korea"]
    assert names(query="america") == ["USA"]
    assert names(query="dubai") == ["United Arab Emirates"]
    assert names(query="United States") == ["USA"]
    assert names(query="united states of america") == ["USA"]
    assert names(query="côte") == ["Côte d'Ivoire"]
    assert names(query="ivory coast") == ["Côte d'Ivoire"]
    assert names(query="south") == ["South Korea"]
    assert names(query="zzzz") == []
    assert names(query="   ") == [
        "Côte d'Ivoire",
        "France",
        "Nauru",
        "North Korea",
        "South Korea",
        "United Arab Emirates",
        "USA",
    ]

    limited = store.countries(limit=2)
    assert limited["count"] == 2
    assert limited["matched"] == 7
    assert limited["truncated"] is True
    assert any("Showing 2 of 7" in note for note in limited["notes"])

    filtered = store.countries(query="korea", limit=1)
    assert filtered["query"] == "korea"
    assert filtered["limit"] == 1
    assert filtered["matched"] == 2
    assert filtered["count"] == 1
    assert filtered["truncated"] is True
    assert filtered["results"][0]["slug"] == "north-korea"

    full = store.countries(limit=200)
    assert full["count"] == 7 and full["truncated"] is False

    for kwargs in (
        {"limit": 0},
        {"limit": 201},
        {"limit": -1},
        {"limit": 2.5},
        {"limit": "x"},
        {"limit": True},
        {"query": "x" * 81},
        {"query": 5},
        {"query": "bad\x00query"},
    ):
        with pytest.raises(submodule("store").TravelSafeError) as info:
            store.countries(**kwargs)
        assert info.value.reason == "invalid_arguments", kwargs


def test_advice_slug_fast_path_and_html_conversion(tmp_path):
    store, calls = _store(
        tmp_path, [("/foreign-travel-advice/france", FRANCE_PAYLOAD)]
    )
    result = store.advice(country="France")

    # One direct content request; the index is not touched for slug-like input.
    assert len(calls) == 1
    assert calls[0]["url"] == country_url("france")

    assert result["ok"] is True
    assert result["source"] == "gov.uk-content-api"
    assert result["country"] == "France"
    assert result["country_slug"] == "france"
    assert result["title"] == "France travel advice"
    assert result["updated"] == "2026-12-18T16:35:32Z"
    assert result["reviewed_at"] == "2026-12-18T16:35:32Z"
    assert result["change_description"].startswith("Updated information about EES")
    assert result["alert_status"] == []
    assert result["warnings_hint"] is None
    assert result["source_url"] == "https://www.gov.uk/foreign-travel-advice/france"
    assert result["api_url"] == country_url("france")
    assert result["fetched_at"] == NOW_ISO
    assert result["section_count"] == 5
    assert [s["slug"] for s in result["sections"]] == [
        "warnings-and-insurance",
        "entry-requirements",
        "safety-and-security",
        "health",
        "getting-help",
    ]
    assert result["sections"][0]["title"] == "Warnings and insurance"
    assert result["sections"][0]["url"] == (
        "https://www.gov.uk/foreign-travel-advice/france/warnings-and-insurance"
    )

    expected_summary = (
        "Your travel insurance could be invalidated if you travel against advice from "
        "the FCDO.\n\n"
        "Demonstrations\n\n"
        "There is an increased likelihood of demonstrations in Paris & other cities. "
        "Stay alert & follow local advice.\n\n"
        "See the latest guidance."
    )
    assert result["summary_short"] == expected_summary
    assert result["sections"][0]["text_short"] == expected_summary
    assert result["sections"][0]["text_length"] == len(expected_summary)
    assert result["sections"][0]["text_truncated"] is False

    # Lists become separate paragraphs; script content is dropped.
    entry = result["sections"][1]["text_short"]
    assert (
        entry
        == "This information is for people travelling on a full ‘British citizen’ "
        "passport.\n\nPassport validity\n\nVisa rules"
    )
    assert "alert(" not in entry and "tracking" not in entry

    notes = " ".join(result["notes"])
    assert "UK nationals" in notes
    assert "2000 characters" in notes
    assert "plain-text converted from HTML" in notes

    assert "note" in result and "source_url" in result["note"]


def test_advice_missing_slug_resolves_name_and_synonyms(tmp_path):
    store_mod = submodule("store")
    routes = [
        ("/foreign-travel-advice/united-states", store_mod.TravelSafeError("missing", reason="not_found")),
        ("/foreign-travel-advice/usa", USA_PAYLOAD),
        ("/foreign-travel-advice/uae", store_mod.TravelSafeError("missing", reason="not_found")),
        ("/foreign-travel-advice/united-arab-emirates", UAE_PAYLOAD),
        ("/foreign-travel-advice/korea", store_mod.TravelSafeError("missing", reason="not_found")),
        ("/foreign-travel-advice/notacountry", store_mod.TravelSafeError("missing", reason="not_found")),
        ("/foreign-travel-advice/korea-dpr-north-korea", store_mod.TravelSafeError("missing", reason="not_found")),
        ("/foreign-travel-advice/north-korea", {
            "base_path": "/foreign-travel-advice/north-korea",
            "title": "Korea, DPR (North Korea) travel advice",
            "details": {
                "alert_status": [],
                "country": {"name": "North Korea", "slug": "north-korea", "synonyms": []},
                "parts": [
                    {"slug": "warnings-and-insurance", "title": "Warnings and insurance", "body": "<p>Entry is restricted.</p>"}
                ],
            },
        }),
        ("/api/content/foreign-travel-advice", INDEX_PAYLOAD),
    ]

    # Name with a space that slugifies to the real slug: direct fetch, one call.
    korea_store, korea_calls = _store(
        tmp_path, [("/foreign-travel-advice/south-korea", SOUTH_KOREA_PAYLOAD)]
    )
    south = korea_store.advice(country="South Korea")
    assert len(korea_calls) == 1
    assert korea_calls[0]["url"] == country_url("south-korea")
    assert south["country"] == "South Korea"

    # "United States" -> slug guess 404 -> index -> synonym -> USA page.
    store, calls = _store(tmp_path, routes)
    usa = store.advice(country="United States")
    assert [call["url"] for call in calls] == [
        country_url("united-states"),
        ADVICE_URL,
        country_url("usa"),
    ]
    assert usa["country"] == "USA"
    assert usa["country_slug"] == "usa"
    assert usa["updated"] == "2026-11-20T19:57:12Z"

    # Synonym "UAE" resolves to united-arab-emirates.
    store_uae, uae_calls = _store(tmp_path, routes)
    uae = store_uae.advice(country="UAE")
    assert [call["url"] for call in uae_calls] == [
        country_url("uae"),
        ADVICE_URL,
        country_url("united-arab-emirates"),
    ]
    assert uae["country"] == "United Arab Emirates"

    # FCDO title form resolves too ("Korea, DPR (North Korea)").
    store_title, _ = _store(tmp_path, routes)
    dpr = store_title.advice(country="Korea, DPR (North Korea)")
    assert dpr["country"] == "North Korea"
    assert dpr["country_slug"] == "north-korea"

    # Ambiguous partial name lists candidates and does not fetch a page.
    store_korea, korea_only_calls = _store(tmp_path, routes)
    with pytest.raises(store_mod.TravelSafeError) as info:
        store_korea.advice(country="korea")
    assert info.value.reason == "ambiguous"
    assert "North Korea (north-korea)" in str(info.value)
    assert "South Korea (south-korea)" in str(info.value)
    assert [call["url"] for call in korea_only_calls] == [
        country_url("korea"),
        ADVICE_URL,
    ]

    # Unknown country: direct 404 then index miss, no invented answer.
    store_missing, _ = _store(tmp_path, routes)
    with pytest.raises(store_mod.TravelSafeError) as info:
        store_missing.advice(country="notacountry")
    assert info.value.reason == "not_found"
    assert "travel_countries" in str(info.value)

    # Blank / overlong / non-text country names fail before any request.
    store_blank, blank_calls = _store(tmp_path, routes)
    for bad in ("  ", "", "x" * 81, 5, "bad\x00name"):
        with pytest.raises(store_mod.TravelSafeError) as info:
            store_blank.advice(country=bad)
        assert info.value.reason == "invalid_arguments", bad
    assert blank_calls == []


def test_advice_sections_cap_and_empty_parts(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(tmp_path, [("/foreign-travel-advice/longland", LONG_PAYLOAD)])
    result = store.advice(country="longland")
    warnings_sec, safety_sec = result["sections"]
    assert warnings_sec["text_truncated"] is False
    assert safety_sec["text_truncated"] is True
    assert len(safety_sec["text_short"]) <= 2000
    assert safety_sec["text_short"].endswith("…")
    assert safety_sec["text_length"] > 2000
    assert any("capped at 2000 characters" in note for note in result["notes"])
    assert result["summary_short"] == "FCDO advises against all travel to Longland."
    assert result["warnings_hint"] == "FCDO advises against all travel to Longland."
    assert result["alert_status"] == ["avoid_all_travel_to_whole_country"]

    # A valid page with no parts yields empty sections rather than crashing.
    empty_store, _ = _store(
        tmp_path,
        [
            (
                "/foreign-travel-advice/emptyland",
                {
                    "base_path": "/foreign-travel-advice/emptyland",
                    "title": "Emptlyand travel advice",
                    "details": {"country": {"name": "Emptyland", "slug": "emptyland"}, "parts": []},
                },
            )
        ],
    )
    empty = empty_store.advice(country="emptyland")
    assert empty["sections"] == []
    assert empty["section_count"] == 0
    assert empty["summary_short"] is None
    assert empty["warnings_hint"] is None
    assert empty["alert_status"] == []

    # Malformed country payloads are bad_upstream_response.
    for payload in (
        {"details": {}},
        {"details": {"parts": "nope"}},
        {"details": {"parts": None}},
        ["not", "a", "dict"],
    ):
        bad_store, _ = _store(tmp_path, [("/foreign-travel-advice/badland", payload)])
        with pytest.raises(store_mod.TravelSafeError) as info:
            bad_store.advice(country="badland")
        assert info.value.reason == "bad_upstream_response", payload


def test_warnings_russia_advisory_and_alert_status(tmp_path):
    store, calls = _store(tmp_path, [("/foreign-travel-advice/russia", RUSSIA_PAYLOAD)])
    result = store.warnings(country="russia")
    assert len(calls) == 1
    assert result["ok"] is True
    assert result["country"] == "Russia"
    assert result["country_slug"] == "russia"
    assert result["source_url"] == "https://www.gov.uk/foreign-travel-advice/russia"
    assert result["alert_status"] == ["avoid_all_travel_to_whole_country"]
    assert result["official_alert"] is True
    assert result["count"] == 5
    assert result["advisory_count"] == 3
    assert result["warning_count"] == 2
    assert result["excerpts_truncated"] is False
    assert result["fetched_at"] == NOW_ISO

    excerpts = result["excerpts"]
    assert [item["kind"] for item in excerpts] == [
        "advisory",
        "advisory",
        "advisory",
        "warning",
        "warning",
    ]
    for item in excerpts:
        assert set(item) == {
            "section",
            "section_slug",
            "url",
            "kind",
            "matched_terms",
            "text",
        }
    assert excerpts[0]["text"] == "FCDO advises against all travel to Russia"
    assert excerpts[0]["section"] == "Warnings and insurance"
    assert excerpts[0]["section_slug"] == "warnings-and-insurance"
    assert excerpts[0]["url"] == (
        "https://www.gov.uk/foreign-travel-advice/russia/warnings-and-insurance"
    )
    assert excerpts[0]["matched_terms"] == ["advise against"]
    assert excerpts[1]["text"] == (
        "FCDO advises against all travel to Russia due to the risks and threats from its "
        "continuing invasion of Ukraine, including:"
    )
    assert excerpts[2]["text"] == (
        "Security precautions do not make it safe to travel to areas where FCDO advises "
        "against travel."
    )
    assert excerpts[2]["section"] == "Safety and security"
    assert excerpts[3]["text"] == (
        "The situation remains unpredictable and could escalate without warning."
    )
    assert excerpts[3]["matched_terms"] == ["warning"]
    assert excerpts[4]["text"] == (
        "Photography is illegal at any military, secure or official sites. There may not "
        "be warning signs in locations where photography is banned."
    )
    assert "risk score" in result["note"]
    assert any("official" in note for note in result["notes"])


def test_warnings_warning_only_and_no_warnings_error(tmp_path):
    store_mod = submodule("store")

    store, _ = _store(tmp_path, [("/foreign-travel-advice/iceland", ICELAND_PAYLOAD)])
    result = store.warnings(country="iceland")
    assert result["alert_status"] == []
    assert result["official_alert"] is False
    assert result["advisory_count"] == 0
    assert result["warning_count"] == 1
    assert result["count"] == 1
    excerpt = result["excerpts"][0]
    assert excerpt["kind"] == "warning"
    assert excerpt["matched_terms"] == ["warning"]
    assert excerpt["text"] == (
        "Do not attempt to walk on newly solidified lava as the surface crust can break "
        "without warning."
    )
    assert excerpt["section"] == "Safety and security"
    assert result["notes"]

    quiet_store, _ = _store(
        tmp_path, [("/foreign-travel-advice/quietland", QUIET_PAYLOAD)]
    )
    with pytest.raises(store_mod.TravelSafeError) as info:
        quiet_store.warnings(country="quietland")
    assert info.value.reason == "no_warnings"
    assert "no official alert_status" in str(info.value)
    assert "https://www.gov.uk/foreign-travel-advice/quietland" in str(info.value)


def test_warnings_excerpt_cap_ordering_and_long_paragraph(tmp_path):
    store, _ = _store(
        tmp_path, [("/foreign-travel-advice/manyland", MANY_WARNINGS_PAYLOAD)]
    )
    result = store.warnings(country="manyland")
    assert result["advisory_count"] == 2
    assert result["warning_count"] == 12
    assert result["count"] == 12
    assert result["excerpts_truncated"] is True
    assert [item["kind"] for item in result["excerpts"][:2]] == ["advisory", "advisory"]
    assert all(item["kind"] == "warning" for item in result["excerpts"][2:])
    assert any("first 12 excerpts" in note for note in result["notes"])

    # Long paragraph: excerpt is windowed around the match with ellipses and is
    # still an exact substring of the source paragraph.
    long_store, _ = _store(tmp_path, [("/foreign-travel-advice/longland", LONG_PAYLOAD)])
    long_warnings = long_store.warnings(country="longland")
    assert long_warnings["count"] >= 2
    assert long_warnings["excerpts"][0]["text"] == "FCDO advises against all travel to Longland."
    safety_excerpts = [
        item for item in long_warnings["excerpts"] if item["section_slug"] == "safety-and-security"
    ]
    assert safety_excerpts
    text = safety_excerpts[0]["text"]
    assert "FCDO advises against all travel to Longland" in text
    assert text.startswith("…") and text.endswith("…")
    assert len(text) <= 602
    # Stripping the ellipses yields an exact substring of the plain-text section.
    advice = long_store.advice(country="longland")
    safety_text = advice["sections"][1]["text_short"]
    # The paragraph is longer than the 2000-char section cap, so check against the
    # full HTML-derived paragraph via the store's own converter.
    store_mod = submodule("store")
    paragraphs = store_mod.html_to_paragraphs(LONG_PAYLOAD["details"]["parts"][1]["body"])
    target_para = next(p for p in paragraphs if "advises against" in p)
    assert text.strip("…") in target_para
    assert len(target_para) > 600
    assert safety_text  # sanity: advice payload intact


def test_html_parser_and_helpers(tmp_path):
    store_mod = submodule("store")

    assert store_mod.html_to_paragraphs(None) == []
    assert store_mod.html_to_paragraphs("   ") == []
    assert store_mod.html_to_paragraphs("<p>One</p><p>Two</p>") == ["One", "Two"]
    assert store_mod.html_to_paragraphs(
        "<p>A <strong>bold</strong> and <em>italic</em> line<br/>next line</p>"
    ) == ["A bold and italic line", "next line"]
    assert store_mod.html_to_paragraphs(
        "<ul><li>First item</li><li>Second item</li></ul>"
    ) == ["First item", "Second item"]
    assert store_mod.html_to_paragraphs(
        "<p>Fish &amp; chips &#163;5 &nbsp; <abbr title='x'>FCDO</abbr></p>"
    ) == ["Fish & chips £5 FCDO"]
    assert store_mod.html_to_paragraphs(
        "<p>Keep</p><script>var x = '<p>bad</p>';</script><style>.x{color:red}</style>"
    ) == ["Keep"]
    assert store_mod.html_to_paragraphs("<div>a<div>b</div>c</div>") == ["a", "b", "c"]
    assert store_mod.html_to_paragraphs("<p>unclosed") == ["unclosed"]

    assert store_mod._fold("Côte d'Ivoire") == "cote d'ivoire"
    assert store_mod._fold("United-States") == "united states"
    assert store_mod._slugify("Côte d'Ivoire") == "cote-d-ivoire"
    assert store_mod._slugify("United States") == "united-states"
    assert store_mod._slugify("  -- ") == ""
    assert store_mod._title_country("Naoero travel advice ") == "Naoero"
    assert store_mod._title_country("France travel advice") == "France"
    assert store_mod._title_country(" plain ") == "plain"


def test_fetch_url_guards_and_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    store = store_mod.TravelSafeStore(_services(tmp_path))
    for url in (
        "http://www.gov.uk/api/content/foreign-travel-advice",
        "https://evil.example/api/content/foreign-travel-advice",
        "https://www.gov.uk/other",
        "https://www.gov.uk/api/content/foreign-travel-advice/",
        "https://www.gov.uk/api/content/foreign-travel-advice/France",
        "https://www.gov.uk/api/content/foreign-travel-advice/france?x=1",
        "https://www.gov.uk/api/content/foreign-travel-advice/france#frag",
        "https://www.gov.uk/api/content/foreign-travel-advice/a/b",
        "https://user@www.gov.uk/api/content/foreign-travel-advice/france",
        "https://www.gov.uk:8443/api/content/foreign-travel-advice/france",
        "https://www.gov.uk/api/content/foreign-travel-advice/../secret",
    ):
        with pytest.raises(store_mod.TravelSafeError) as info:
            store._fetch_json("test", url)
        assert info.value.reason == "invalid_arguments", url

    # Allowed shapes.
    allowed = store_mod.TravelSafeStore(
        _services(tmp_path), fetcher=lambda url, headers: {"ok": True}, clock=lambda: NOW
    )
    assert allowed._fetch_json("t", ADVICE_URL) == {"ok": True}
    assert allowed._fetch_json("t", country_url("france")) == {"ok": True}

    # HTTPError mappings and JSON detail extraction.
    def raising(status, body=b'{"error": "not found detail"}'):
        def fake(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, status, "err", {}, io.BytesIO(body)
            )

        return fake

    for status, expected_reason in (
        (404, "not_found"),
        (429, "rate_limited"),
        (403, "http"),
        (500, "http"),
        (400, "http"),
    ):
        monkeypatch.setattr(
            store_mod.urllib.request, "urlopen", raising(status)
        )
        with pytest.raises(store_mod.TravelSafeError) as info:
            store._fetch_json("GOV.UK", ADVICE_URL)
        assert info.value.reason == expected_reason, status
        assert info.value.status == status
        if status == 404:
            assert "not found detail" in str(info.value)

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: (_ for _ in ()).throw(
            urllib.error.URLError("down")
        ),
    )
    with pytest.raises(store_mod.TravelSafeError) as info:
        store._fetch_json("GOV.UK", ADVICE_URL)
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * (store_mod.MAX_BODY_BYTES + 1)),
    )
    with pytest.raises(store_mod.TravelSafeError) as info:
        store._fetch_json("GOV.UK", ADVICE_URL)
    assert info.value.reason == "too_large"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.TravelSafeError) as info:
        store._fetch_json("GOV.UK", ADVICE_URL)
    assert info.value.reason == "bad_upstream_response"

    # Injected fetcher failures are wrapped as network errors.
    def boom(url, headers):
        raise RuntimeError("boom")

    bad = store_mod.TravelSafeStore(_services(tmp_path), fetcher=boom)
    with pytest.raises(store_mod.TravelSafeError) as info:
        bad._fetch_json("GOV.UK", ADVICE_URL)
    assert info.value.reason == "network"


def test_urlopen_tools_cli_end_to_end(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")

    routes = [
        ("/foreign-travel-advice/france", FRANCE_PAYLOAD),
        ("/foreign-travel-advice/russia", RUSSIA_PAYLOAD),
        ("/foreign-travel-advice/quietland", QUIET_PAYLOAD),
        ("/foreign-travel-advice/usa", USA_PAYLOAD),
        ("/foreign-travel-advice/notacountry-xyz", _http_error(404)),
        ("/api/content/foreign-travel-advice", INDEX_PAYLOAD),
    ]
    fake_urlopen, calls = _fake_urlopen(routes)
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    fake_services = FakeServices(
        profile_home=tmp_path, settings={"request_timeout_seconds": 9}
    )
    with TestHost(module.plugin, services=fake_services, plugin_id="travel-safe") as host:
        status = host.call_tool("travel_status", {})
        assert status["timeout_seconds"] == 9
        assert status["settings"] == {"request_timeout_seconds": 9}

        countries = host.call_tool("travel_countries", {})
        assert countries["total"] == 7
        assert countries["results"][0]["slug"] == "cote-d-ivoire"
        korea = host.call_tool("travel_countries", {"query": "korea", "limit": 1})
        assert korea["matched"] == 2 and korea["count"] == 1
        assert korea["truncated"] is True

        advice = host.call_tool("travel_advice", {"country": "france"})
        assert advice["country"] == "France"
        assert advice["section_count"] == 5
        assert advice["warnings_hint"] is None

        warnings = host.call_tool("travel_warnings", {"country": "russia"})
        assert warnings["official_alert"] is True
        assert warnings["advisory_count"] == 3
        assert warnings["warning_count"] == 2

        # France has no 'advise against' wording, only generic warning mentions.
        france_warnings = host.call_tool("travel_warnings", {"country": "france"})
        assert france_warnings["official_alert"] is False
        assert france_warnings["advisory_count"] == 0
        assert france_warnings["warning_count"] == 2

        # Production transport headers/timeouts.
        assert len(calls) >= 5
        for call in calls:
            assert "EvaTravelSafe/0.1" in call["headers"]["User-Agent"]
            assert call["headers"]["Accept"] == "application/json"
            assert call["timeout"] == 9.0

        # ToolParams schema rejections (pydantic strict, bounds).
        for tool_name, payload in (
            ("travel_countries", {"limit": 0}),
            ("travel_countries", {"limit": 201}),
            ("travel_countries", {"query": "x" * 81}),
            ("travel_advice", {"country": ""}),
            ("travel_advice", {"country": "x" * 81}),
            ("travel_advice", {}),
            ("travel_warnings", {"country": ""}),
            ("travel_warnings", {}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool_name, payload)

        # Handler-level validation returns ToolError, never raises.
        for tool_name, payload, reason in (
            ("travel_advice", {"country": "   "}, "invalid_arguments"),
            ("travel_warnings", {"country": "   "}, "invalid_arguments"),
            ("travel_advice", {"country": "notacountry-xyz"}, "not_found"),
            ("travel_warnings", {"country": "quietland"}, "no_warnings"),
        ):
            error = host.call_tool(tool_name, payload)
            assert isinstance(error, ToolError), (tool_name, payload)
            assert error.details["reason"] == reason, (tool_name, payload)

        # CLI surfaces.
        root = host.run_command("travel", {})
        assert root.status == 0 and "Usage: eva travel" in root.text

        status_json = host.run_command("travel status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["timeout_seconds"] == 9

        countries_json = host.run_command(
            "travel countries", {"query": "korea", "limit": 1, "json": True}
        )
        assert countries_json.status == 0
        payload = json.loads(countries_json.text)
        assert payload["matched"] == 2 and payload["count"] == 1
        assert payload["results"][0]["name"] == "North Korea"

        countries_text = host.run_command("travel countries", {"query": "korea"})
        assert countries_text.status == 0
        assert "North Korea" in countries_text.text
        assert "South Korea" in countries_text.text

        advice_json = host.run_command("travel advice", {"country": "france", "json": True})
        assert advice_json.status == 0
        assert json.loads(advice_json.text)["country_slug"] == "france"

        advice_text = host.run_command("travel advice", {"country": "france"})
        assert advice_text.status == 0
        assert "France travel advice (france)" in advice_text.text
        assert "official alert_status: []" in advice_text.text
        assert "Warnings and insurance" in advice_text.text

        warnings_json = host.run_command(
            "travel warnings", {"country": "russia", "json": True}
        )
        assert warnings_json.status == 0
        warning_payload = json.loads(warnings_json.text)
        assert warning_payload["alert_status"] == ["avoid_all_travel_to_whole_country"]
        assert warning_payload["excerpts"][0]["kind"] == "advisory"

        warnings_text = host.run_command("travel warnings", {"country": "russia"})
        assert warnings_text.status == 0
        assert "FCDO advises against all travel to Russia" in warnings_text.text
        assert "[advisory]" in warnings_text.text
        assert "official alert_status: avoid_all_travel_to_whole_country" in warnings_text.text

        # CLI errors exit 1 with a leading ✗.
        missing = host.run_command("travel advice", {})
        assert missing.status == 1 and missing.text.startswith("✗")
        assert "country is required" in missing.text

        missing_w = host.run_command("travel warnings", {})
        assert missing_w.status == 1 and missing_w.text.startswith("✗")

        bad_advice = host.run_command("travel advice", {"country": "notacountry-xyz"})
        assert bad_advice.status == 1 and bad_advice.text.startswith("✗")
        assert "travel_countries" in bad_advice.text

        no_warnings = host.run_command("travel warnings", {"country": "quietland"})
        assert no_warnings.status == 1 and no_warnings.text.startswith("✗")
        assert "no official alert_status" in no_warnings.text

        bad_limit = host.run_command("travel countries", {"limit": 0})
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
        assert "limit" in bad_limit.text


def test_unexpected_exceptions_become_tool_errors(tmp_path):
    module = load_package()
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    cli_mod = submodule("cli")

    class Boom(dict):
        def get(self, *args, **kwargs):
            raise RuntimeError("kaboom")

    original = store_mod.TravelSafeStore

    class ExplodingStore(original):
        def __init__(self, services, **kwargs):
            super().__init__(
                services, fetcher=lambda url, headers: Boom(), clock=lambda: NOW
            )

    with TestHost(
        module.plugin,
        services=FakeServices(profile_home=tmp_path),
        plugin_id="travel-safe",
    ) as host:
        tools_mod.TravelSafeStore = ExplodingStore
        cli_mod.TravelSafeStore = ExplodingStore
        try:
            advice = host.call_tool("travel_advice", {"country": "france"})
            assert isinstance(advice, ToolError)
            assert advice.details["reason"] == "error"
            assert "Travel Safe advice failed" in advice.message

            warnings = host.call_tool("travel_warnings", {"country": "france"})
            assert isinstance(warnings, ToolError)
            assert warnings.details["reason"] == "error"

            countries = host.call_tool("travel_countries", {})
            assert isinstance(countries, ToolError)
            assert countries.details["reason"] == "error"

            cli_res = host.run_command("travel advice", {"country": "france"})
            assert cli_res.status == 1 and cli_res.text.startswith("✗")
        finally:
            tools_mod.TravelSafeStore = original
            cli_mod.TravelSafeStore = original


def test_cli_status_text_and_countries_alphabetical(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fake_urlopen, _ = _fake_urlopen(
        [("/api/content/foreign-travel-advice", INDEX_PAYLOAD)]
    )
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    ctx = CliContext(plugin_id="travel-safe", services=_services(tmp_path))

    status = _cli_handler(module, "travel status")(ctx, {})
    assert status.status == 0
    assert "Travel Safe" in status.text
    assert "UK FCDO" in status.text
    assert "US State Dept" in status.text
    assert "Canada" in status.text
    assert "timeout 15s" in status.text

    countries = _cli_handler(module, "travel countries")(ctx, {})
    assert countries.status == 0
    assert "7 total" in countries.text
    # Results are alphabetical; Côte d'Ivoire sorts before France.
    assert countries.text.index("Côte d'Ivoire") < countries.text.index("France")

    limited = _cli_handler(module, "travel countries")(
        ctx, {"query": "korea", "limit": 1}
    )
    assert limited.status == 0
    assert "showing 1 of 2 matched" in limited.text
    assert "North Korea" in limited.text
    assert "South Korea" not in limited.text

    # Unknown query text is escaped and simply yields no countries.
    none = _cli_handler(module, "travel countries")(ctx, {"query": "zzzz"})
    assert none.status == 0
    assert "No countries matched." in none.text
