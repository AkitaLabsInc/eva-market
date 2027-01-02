"""Art Desk tests: manifest, status, search, detail, HTTP and CLI (offline)."""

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

from art_desk_test_support import ROOT, load_package, submodule

MET_SEARCH_RESPONSE = {"total": 100, "objectIDs": [437980, 437981]}


def _met_object(object_id: int) -> dict:
    return {
        "objectID": object_id,
        "isPublicDomain": True,
        "title": "Cypresses" if object_id == 437980 else f"Work {object_id}",
        "artistDisplayName": "Vincent van Gogh",
        "artistDisplayBio": "Dutch, Zundert 1853–1890 Auvers-sur-Oise",
        "objectDate": "1889",
        "medium": "Oil on canvas",
        "department": "European Paintings",
        "classification": "Paintings",
        "primaryImage": "https://images.metmuseum.org/CRDImages/ep/original/DP130999.jpg",
        "primaryImageSmall": "https://images.metmuseum.org/CRDImages/ep/web-large/DP130999.jpg",
        "objectURL": f"https://www.metmuseum.org/art/collection/search/{object_id}",
        "creditLine": "Rogers Fund, 1949",
        "dimensions": "36 3/4 x 29 1/8 in. (93.4 x 74 cm)",
        "accessionNumber": "49.30",
    }


AIC_SEARCH_RESPONSE = {
    "pagination": {"total": 42, "limit": 2, "current_page": 1, "total_pages": 21},
    "data": [
        {
            "id": 16568,
            "title": "Water Lilies",
            "image_id": "abc123",
            "artist_display": "Claude Monet\nFrench, 1840–1926",
            "date_display": "1906",
            "department_title": "Painting and Sculpture of Europe",
            "is_public_domain": True,
            "medium_display": "Oil on canvas",
        },
        {
            "id": 27992,
            "title": "A Sunday on La Grande Jatte",
            "image_id": "def456",
            "artist_display": "Georges Seurat\nFrench, 1859–1891",
            "date_display": "1884–86",
            "department_title": "Painting and Sculpture of Europe",
            "is_public_domain": True,
            "medium_display": "Oil on canvas",
        },
    ],
    "config": {
        "iiif_url": "https://www.artic.edu/iiif/2",
        "website_url": "https://www.artic.edu",
    },
}

AIC_DETAIL_RESPONSE = {
    "data": {
        "id": 16568,
        "title": "Water Lilies",
        "image_id": "abc123",
        "artist_display": "Claude Monet\nFrench, 1840–1926",
        "date_display": "1906",
        "department_title": "Painting and Sculpture of Europe",
        "is_public_domain": True,
        "medium_display": "Oil on canvas",
        "credit_line": "Mr. and Mrs. Martin A. Ryerson Collection",
        "dimensions": "89.9 × 94.6 cm (35 3/8 × 37 1/4 in.)",
        "classification_title": "Painting",
        "main_reference_number": "1933.1157",
        "place_of_origin": "France",
    },
    "config": {
        "iiif_url": "https://www.artic.edu/iiif/2",
        "website_url": "https://www.artic.edu",
    },
}

CLEVELAND_RECORD = {
    "id": 135382,
    "accession_number": "1958.39",
    "share_license_status": "CC0",
    "title": "The Red Kerchief",
    "creation_date": "c. 1868–73",
    "creators": [{"description": "Claude Monet (French, 1840–1926)"}],
    "technique": "oil on fabric",
    "department": "Modern European Painting and Sculpture",
    "type": "Painting",
    "creditline": "Bequest of Leonard C. Hanna Jr.",
    "measurements": "Framed: 128.3 x 105.7 cm; Unframed: 99 x 79.8 cm",
    "url": "https://clevelandart.org/art/1958.39",
    "images": {
        "web": {"url": "https://openaccess-cdn.clevelandart.org/1958.39/1958.39_web.jpg"}
    },
}

CLEVELAND_SEARCH_RESPONSE = {
    "info": {"total": 18, "parameters": {"q": "Monet", "limit": 2}},
    "data": [CLEVELAND_RECORD],
}


def _services(tmp_path, *, settings=None):
    return FakeServices(
        profile_home=tmp_path, settings=settings or {}
    ).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, *, timeout=15, headers=None, api_name="Art API"):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "timeout": timeout,
                "headers": dict(headers or {}),
                "api_name": api_name,
            }
        )
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {method} {url}")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _art_error(store, status: int, message: str, reason: str | None = None):
    if reason is None:
        reason = (
            "not_found"
            if status == 404
            else ("rate_limited" if status == 429 else "http_error")
        )
    return store.ArtError(
        f"Test API request failed (HTTP {status}): {message}",
        reason=reason,
        status=status,
    )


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
    assert names == ["art_detail", "art_search", "art_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "art-desk"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: art-desk" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {"art", "art status", "art search", "art detail"} <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_lists_sources_limits_and_licensing(tmp_path):
    store = submodule("store")
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert set(result["sources"]) == {"met", "aic", "cleveland"}
    assert store.MET_SEARCH_URL.endswith("/public/collection/v1.1/search")
    assert "v1.1" in result["sources"]["met"]["search_endpoint"]
    assert result["sources"]["met"]["limits"]["plugin_detail_fetch_cap"] == 8
    assert "retired" in result["sources"]["met"]["verification"]
    assert "Cloudflare" in result["sources"]["aic"]["verification"]
    assert "CC0" in result["sources"]["cleveland"]["licensing"]
    assert result["limits"] == {
        "default_limit": 10,
        "max_limit": 25,
        "met_detail_fetch_cap": 8,
        "max_query_chars": 200,
    }
    assert result["timeout_seconds"] == 15
    assert any("CC0" in note for note in result["licensing_notes"])
    assert any("object_url" in note for note in result["licensing_notes"])
    assert any("v1.1" in note for note in result["notes"])


def test_timeout_setting_is_clamped(tmp_path):
    store = submodule("store")
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": 3})) == 5
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": 999})) == 60
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": "nope"})) == 15


# ── Met search ────────────────────────────────────────────────────────────────


def test_met_search_uses_v11_and_caps_detail_fetches(tmp_path, monkeypatch):
    store = submodule("store")
    ids = list(range(1000, 1030))
    routes = [("v1.1/search", {"total": 250, "objectIDs": ids})]
    routes += [(f"/objects/{oid}", _met_object(oid)) for oid in ids]
    fake = FakeFetcher(routes)
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.search(_services(tmp_path), "  Monet  ", source="met", limit=25)

    assert result["ok"] is True
    assert result["query"] == "Monet"
    assert result["count"] == 8
    assert result["partial"] is True
    assert result["sources"]["met"] == {
        "status": "ok",
        "total": 250,
        "ids_returned": 25,
        "returned": 8,
        "skipped": 0,
        "capped": True,
    }
    assert any("top 8" in note for note in result["notes"])
    search_url = fake.calls[0]["url"]
    assert search_url.startswith(
        "https://collectionapi.metmuseum.org/public/collection/v1.1/search?"
    )
    assert _query(search_url) == {
        "q": ["Monet"],
        "hasImages": ["true"],
        "offset": ["0"],
        "limit": ["25"],
    }
    detail_urls = [c["url"] for c in fake.calls if "/objects/" in c["url"]]
    assert len(detail_urls) == 8
    first = result["results"][0]
    assert first["source"] == "met"
    assert first["id"] == "1000"
    assert first["title"] == "Work 1000"
    assert first["artist"] == "Vincent van Gogh"
    assert first["date"] == "1889"
    assert first["medium"] == "Oil on canvas"
    assert first["department"] == "European Paintings"
    assert first["classification"] == "Paintings"
    assert first["public_domain"] is True
    assert first["image_url"] == (
        "https://images.metmuseum.org/CRDImages/ep/web-large/DP130999.jpg"
    )
    assert first["object_url"] == (
        "https://www.metmuseum.org/art/collection/search/1000"
    )
    assert all("v1/search" not in call["url"] for call in fake.calls)


def test_met_search_limit_below_cap_fetches_only_requested(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("v1.1/search", MET_SEARCH_RESPONSE),
            ("/objects/437980", _met_object(437980)),
            ("/objects/437981", _met_object(437981)),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "Monet", source="met", limit=2)
    assert result["count"] == 2
    assert result["partial"] is False
    assert result["sources"]["met"]["capped"] is False
    assert _query(fake.calls[0]["url"])["limit"] == ["2"]


def test_met_search_handles_empty_object_ids(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("v1.1/search", {"total": 0, "objectIDs": None})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "zzzznotreal", source="met", limit=5)
    assert result["count"] == 0
    assert result["results"] == []
    assert result["partial"] is False
    assert result["sources"]["met"]["total"] == 0


def test_met_search_skips_404_details_with_partial_note(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("v1.1/search", {"total": 2, "objectIDs": [1, 2]}),
            ("/objects/1", _art_error(store, 404, "ObjectID not found")),
            ("/objects/2", _met_object(2)),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "Monet", source="met", limit=2)
    assert result["count"] == 1
    assert result["results"][0]["id"] == "2"
    assert result["partial"] is True
    assert result["errors"] == []
    assert result["sources"]["met"]["skipped"] == 1
    assert any("skipped 1" in note for note in result["notes"])


def test_met_search_records_non_404_detail_errors(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("v1.1/search", {"total": 2, "objectIDs": [1, 2]}),
            ("/objects/1", _art_error(store, 503, "busy")),
            ("/objects/2", _met_object(2)),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "Monet", source="met", limit=2)
    assert result["count"] == 1
    assert result["partial"] is True
    assert len(result["errors"]) == 1
    assert result["errors"][0]["source"] == "met"
    assert result["errors"][0]["id"] == "1"
    assert result["errors"][0]["status"] == 503
    assert result["errors"][0]["reason"] == "http_error"


def test_met_search_malformed_response_is_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("v1.1/search", {"total": 5, "objectIDs": "nope"})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_search(
        _services(tmp_path), tools.SearchParams(query="Monet", source="met")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"


# ── AIC search / detail ───────────────────────────────────────────────────────


def test_aic_search_normalizes_and_builds_iiif_url(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("api.artic.edu/api/v1/artworks/search", AIC_SEARCH_RESPONSE)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "Monet", source="aic", limit=2)
    assert result["count"] == 2
    assert result["partial"] is False
    assert result["sources"]["aic"] == {"status": "ok", "total": 42, "returned": 2}
    params = _query(fake.calls[0]["url"])
    assert params["q"] == ["Monet"]
    assert params["limit"] == ["2"]
    assert params["page"] == ["1"]
    assert params["fields"] == [
        "id,title,image_id,artist_display,date_display,department_title,"
        "is_public_domain,medium_display"
    ]
    first = result["results"][0]
    assert first == {
        "source": "aic",
        "id": "16568",
        "title": "Water Lilies",
        "artist": "Claude Monet",
        "date": "1906",
        "medium": "Oil on canvas",
        "department": "Painting and Sculpture of Europe",
        "classification": None,
        "public_domain": True,
        "image_url": "https://www.artic.edu/iiif/2/abc123/full/400,/0/default.jpg",
        "object_url": "https://www.artic.edu/artworks/16568",
    }
    assert result["results"][1]["artist"] == "Georges Seurat"


def test_aic_search_defaults_iiif_url_when_config_missing(tmp_path, monkeypatch):
    store = submodule("store")
    fixture = {"data": AIC_SEARCH_RESPONSE["data"][:1], "pagination": {"total": 1}}
    fake = FakeFetcher([("artworks/search", fixture)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "Monet", source="aic", limit=1)
    assert result["results"][0]["image_url"] == (
        "https://www.artic.edu/iiif/2/abc123/full/400,/0/default.jpg"
    )
    assert result["results"][0]["object_url"] == "https://www.artic.edu/artworks/16568"
    assert any("config.iiif_url" in note for note in result["notes"])


def test_aic_detail_normalizes_fields(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("api.artic.edu/api/v1/artworks/16568", AIC_DETAIL_RESPONSE)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detail(_services(tmp_path), "aic", "16568")
    assert result["ok"] is True
    assert result["source"] == "aic"
    assert result["id"] == "16568"
    assert result["title"] == "Water Lilies"
    assert result["artist"] == "Claude Monet"
    assert result["artist_display"] == "Claude Monet French, 1840–1926"
    assert result["date"] == "1906"
    assert result["medium"] == "Oil on canvas"
    assert result["department"] == "Painting and Sculpture of Europe"
    assert result["classification"] == "Painting"
    assert result["public_domain"] is True
    assert result["credit_line"] == "Mr. and Mrs. Martin A. Ryerson Collection"
    assert result["dimensions"] == "89.9 × 94.6 cm (35 3/8 × 37 1/4 in.)"
    assert result["main_reference_number"] == "1933.1157"
    assert result["place_of_origin"] == "France"
    assert result["license_note"].startswith("AIC public domain")
    assert result["image_url"] == (
        "https://www.artic.edu/iiif/2/abc123/full/400,/0/default.jpg"
    )
    assert result["object_url"] == "https://www.artic.edu/artworks/16568"
    params = _query(fake.calls[0]["url"])
    assert "credit_line" in params["fields"][0]
    assert "classification_title" in params["fields"][0]


# ── Cleveland search / detail ─────────────────────────────────────────────────


def test_cleveland_search_normalizes_record(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("openaccess-api.clevelandart.org/api/artworks/?", CLEVELAND_SEARCH_RESPONSE)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "Monet", source="cleveland", limit=2)
    assert result["count"] == 1
    assert result["partial"] is False
    assert result["sources"]["cleveland"] == {
        "status": "ok",
        "total": 18,
        "returned": 1,
    }
    params = _query(fake.calls[0]["url"])
    assert params == {"q": ["Monet"], "limit": ["2"], "has_image": ["1"]}
    item = result["results"][0]
    assert item == {
        "source": "cleveland",
        "id": "135382",
        "title": "The Red Kerchief",
        "artist": "Claude Monet (French, 1840–1926)",
        "date": "c. 1868–73",
        "medium": "oil on fabric",
        "department": "Modern European Painting and Sculpture",
        "classification": "Painting",
        "public_domain": True,
        "image_url": "https://openaccess-cdn.clevelandart.org/1958.39/1958.39_web.jpg",
        "object_url": "https://clevelandart.org/art/1958.39",
    }


def test_cleveland_detail_normalizes_fields(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("openaccess-api.clevelandart.org/api/artworks/135382", {"data": CLEVELAND_RECORD})]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detail(_services(tmp_path), "cleveland", "135382")
    assert result["ok"] is True
    assert result["source"] == "cleveland"
    assert result["id"] == "135382"
    assert result["title"] == "The Red Kerchief"
    assert result["artist"] == "Claude Monet (French, 1840–1926)"
    assert result["creators"] == ["Claude Monet (French, 1840–1926)"]
    assert result["classification"] == "Painting"
    assert result["share_license_status"] == "CC0"
    assert result["public_domain"] is True
    assert result["accession_number"] == "1958.39"
    assert result["credit_line"] == "Bequest of Leonard C. Hanna Jr."
    assert result["dimensions"].startswith("Framed: 128.3")
    assert result["license_note"].startswith("Cleveland Museum of Art Open Access")
    assert result["image_url"] == (
        "https://openaccess-cdn.clevelandart.org/1958.39/1958.39_web.jpg"
    )
    assert result["object_url"] == "https://clevelandart.org/art/1958.39"


def test_cleveland_non_cc0_is_not_public_domain(tmp_path, monkeypatch):
    store = submodule("store")
    record = dict(CLEVELAND_RECORD, share_license_status="Copyrighted")
    fake = FakeFetcher(
        [("openaccess-api.clevelandart.org/api/artworks/135382", {"data": record})]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detail(_services(tmp_path), "cleveland", "135382")
    assert result["public_domain"] is False
    assert "not CC0" in result["license_note"]
    assert "Copyrighted" in result["license_note"]


# ── Met detail ────────────────────────────────────────────────────────────────


def test_met_detail_normalizes_fields(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("/objects/437980", _met_object(437980))]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detail(_services(tmp_path), "met", "437980")
    assert result["ok"] is True
    assert result["source"] == "met"
    assert result["id"] == "437980"
    assert result["title"] == "Cypresses"
    assert result["artist"] == "Vincent van Gogh"
    assert result["artist_bio"] == "Dutch, Zundert 1853–1890 Auvers-sur-Oise"
    assert result["date"] == "1889"
    assert result["medium"] == "Oil on canvas"
    assert result["department"] == "European Paintings"
    assert result["classification"] == "Paintings"
    assert result["public_domain"] is True
    assert result["credit_line"] == "Rogers Fund, 1949"
    assert result["dimensions"] == "36 3/4 x 29 1/8 in. (93.4 x 74 cm)"
    assert result["accession_number"] == "49.30"
    assert result["image_url"].endswith("web-large/DP130999.jpg")
    assert result["image_url_full"].endswith("original/DP130999.jpg")
    assert result["object_url"].endswith("/search/437980")
    assert result["license_note"].startswith("Met Open Access")
    assert fake.calls[0]["url"] == (
        "https://collectionapi.metmuseum.org/public/collection/v1/objects/437980"
    )


def test_met_detail_not_public_domain_note(tmp_path, monkeypatch):
    store = submodule("store")
    record = dict(_met_object(7), isPublicDomain=False)
    fake = FakeFetcher([("/objects/7", record)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detail(_services(tmp_path), "met", "7")
    assert result["public_domain"] is False
    assert "Not flagged public domain" in result["license_note"]


# ── partial results across sources / validation ───────────────────────────────


def test_search_all_merges_round_robin_and_keeps_partial_results(tmp_path, monkeypatch):
    store = submodule("store")
    aic_error = _art_error(
        store, 403, "Just a moment... (Cloudflare bot challenge)"
    )
    fake = FakeFetcher(
        [
            ("v1.1/search", {"total": 2, "objectIDs": [437980, 437981]}),
            ("/objects/437980", _met_object(437980)),
            ("/objects/437981", _met_object(437981)),
            ("api.artic.edu/api/v1/artworks/search", aic_error),
            ("openaccess-api.clevelandart.org/api/artworks/?", CLEVELAND_SEARCH_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "Monet", source="all", limit=3)
    assert result["source"] == "all"
    assert result["count"] == 3
    assert result["partial"] is True
    assert [item["source"] for item in result["results"]] == [
        "met",
        "cleveland",
        "met",
    ]
    assert result["sources"]["met"]["status"] == "ok"
    assert result["sources"]["aic"]["status"] == "error"
    assert result["sources"]["aic"]["http_status"] == 403
    assert result["sources"]["cleveland"]["status"] == "ok"
    assert len(result["errors"]) == 1
    assert result["errors"][0]["source"] == "aic"
    assert result["errors"][0]["status"] == 403
    assert result["errors"][0]["reason"] == "http_error"
    assert any("aic" in note for note in result["notes"])


def test_search_all_failing_sources_returns_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    blocking = _art_error(store, 403, "Just a moment...")
    fake = FakeFetcher(
        [
            ("v1.1/search", blocking),
            ("api.artic.edu/api/v1/artworks/search", blocking),
            ("openaccess-api.clevelandart.org/api/artworks/?", blocking),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.ArtError) as info:
        store.search(_services(tmp_path), "Monet")
    assert info.value.reason == "all_sources_failed"
    result = tools.handle_search(_services(tmp_path), tools.SearchParams(query="Monet"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "all_sources_failed"
    assert "all" in result.message.lower()


def test_single_source_failure_surfaces_source_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    blocking = _art_error(store, 403, "Just a moment... (Cloudflare challenge)")
    fake = FakeFetcher([("api.artic.edu/api/v1/artworks/search", blocking)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_search(
        _services(tmp_path), tools.SearchParams(query="Monet", source="aic")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "http_error"
    assert result.details["status"] == 403
    assert "Just a moment..." in result.message


def test_query_and_limit_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([]))
    for query in ("", "   ", "x" * 201):
        result = tools.handle_search(services, tools.SearchParams(query=query))
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "invalid_query"
    for limit in (0, 26, -1):
        result = tools.handle_search(
            services, tools.SearchParams(query="Monet", limit=limit)
        )
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "invalid_limit"


def test_detail_validation_and_not_found(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher([("/objects/999", _art_error(store, 404, "ObjectID not found"))])
    monkeypatch.setattr(store, "fetch_json", fake)
    for bad_id in ("", "abc", "../1", "0", "-5", "1234567890123"):
        result = tools.handle_detail(
            services, tools.DetailParams(source="met", id=bad_id)
        )
        assert isinstance(result, ToolError), bad_id
        assert result.details["reason"] == "invalid_id", bad_id
    missing = tools.handle_detail(
        services, tools.DetailParams(source="met", id="999")
    )
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"
    assert missing.details["status"] == 404
    assert "Met" in missing.message or "Metropolitan" in missing.message
    with pytest.raises(store.ArtError) as info:
        store.detail(services, "nga", "1")
    assert info.value.reason == "invalid_source"


def test_detail_malformed_record_is_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("openaccess-api.clevelandart.org/api/artworks/1", {"data": []})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_detail(
        _services(tmp_path), tools.DetailParams(source="cleveland", id="1")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"


# ── HTTP layer ────────────────────────────────────────────────────────────────


def test_fetch_json_refuses_non_https():
    store = submodule("store")
    with pytest.raises(store.ArtError) as info:
        store.fetch_json("GET", "http://collectionapi.metmuseum.org/public/collection/v1/objects/1")
    assert info.value.reason == "invalid_url"


def test_fetch_json_error_mapping_and_headers(monkeypatch):
    store = submodule("store")
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["ua"] = request.get_header("User-agent")
        seen["accept"] = request.get_header("Accept")
        seen["timeout"] = timeout
        body = json.dumps({"message": "ObjectID not found"}).encode()
        raise urllib.error.HTTPError(
            request.full_url, 404, "Not Found", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.ArtError) as info:
        store.fetch_json(
            "GET",
            "https://collectionapi.metmuseum.org/public/collection/v1/objects/999",
            timeout=12,
            api_name="Met Collection API",
        )
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "ObjectID not found" in str(info.value)
    assert str(info.value).startswith("Met Collection API request failed (HTTP 404)")
    assert seen["ua"].startswith("Eva Art Desk/0.1")
    assert "eva-market" in seen["ua"]
    assert seen["accept"] == "application/json"
    assert seen["timeout"] == 12


def test_fetch_json_403_html_challenge(monkeypatch):
    store = submodule("store")

    def fake_urlopen(request, timeout=0):
        body = b"<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>x</body></html>"
        raise urllib.error.HTTPError(
            request.full_url, 403, "Forbidden", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.ArtError) as info:
        store.fetch_json(
            "GET",
            "https://api.artic.edu/api/v1/artworks/search?q=Monet",
            api_name="Art Institute of Chicago API",
        )
    assert info.value.reason == "http_error"
    assert info.value.status == 403
    assert "Just a moment..." in str(info.value)


def test_fetch_json_met_410_retired(monkeypatch):
    store = submodule("store")

    def fake_urlopen(request, timeout=0):
        body = json.dumps(
            {
                "message": "search was retired on 2026-10-01.",
                "replacement": "/public/collection/v1.1/search",
            }
        ).encode()
        raise urllib.error.HTTPError(
            request.full_url, 410, "Gone", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.ArtError) as info:
        store.fetch_json("GET", "https://collectionapi.metmuseum.org/public/collection/v1/search?q=Monet")
    assert info.value.reason == "http_error"
    assert info.value.status == 410
    assert "retired on 2026-10-01" in str(info.value)


def test_fetch_json_network_invalid_json_too_large_and_success(monkeypatch):
    store = submodule("store")

    def dns_fail(request, timeout=0):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(urllib.request, "urlopen", dns_fail)
    with pytest.raises(store.ArtError) as info:
        store.fetch_json("GET", "https://api.artic.edu/api/v1/artworks/search")
    assert info.value.reason == "network_error"
    assert "name resolution failed" in str(info.value)

    def timeout_fail(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", timeout_fail)
    with pytest.raises(store.ArtError) as info:
        store.fetch_json("GET", "https://api.artic.edu/api/v1/artworks/search")
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout=0: _FakeUrlResponse(b"not-json")
    )
    with pytest.raises(store.ArtError) as info:
        store.fetch_json("GET", "https://api.artic.edu/api/v1/artworks/search")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b'{"title": "too big"}'),
    )
    with pytest.raises(store.ArtError) as info:
        store.fetch_json("GET", "https://api.artic.edu/api/v1/artworks/search")
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 4 * 1024 * 1024)
    captured = {}

    def ok_urlopen(request, timeout=0):
        captured["timeout"] = timeout
        return _FakeUrlResponse(b'{"data": []}')

    monkeypatch.setattr(urllib.request, "urlopen", ok_urlopen)
    assert store.fetch_json(
        "GET", "https://api.artic.edu/api/v1/artworks/search", timeout=9
    ) == {"data": []}
    assert captured["timeout"] == 9


# ── tools / CLI through TestHost ──────────────────────────────────────────────


def _route_set():
    return [
        ("v1.1/search", MET_SEARCH_RESPONSE),
        ("/objects/437980", _met_object(437980)),
        ("/objects/437981", _met_object(437981)),
        ("api.artic.edu/api/v1/artworks/search", AIC_SEARCH_RESPONSE),
        ("api.artic.edu/api/v1/artworks/16568", AIC_DETAIL_RESPONSE),
        ("openaccess-api.clevelandart.org/api/artworks/?", CLEVELAND_SEARCH_RESPONSE),
        ("openaccess-api.clevelandart.org/api/artworks/135382", {"data": CLEVELAND_RECORD}),
    ]


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_route_set()))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="art-desk") as host:
        status = host.call_tool("art_status", {})
        assert set(status["sources"]) == {"met", "aic", "cleveland"}
        assert status["limits"]["max_limit"] == 25
        search = host.call_tool(
            "art_search", {"query": "Monet", "source": "met", "limit": 2}
        )
        assert search["count"] == 2
        assert search["results"][0]["title"] == "Cypresses"
        detail = host.call_tool("art_detail", {"source": "met", "id": "437980"})
        assert detail["title"] == "Cypresses"
        assert detail["credit_line"] == "Rogers Fund, 1949"
        aic_detail = host.call_tool("art_detail", {"source": "aic", "id": "16568"})
        assert aic_detail["classification"] == "Painting"
        with pytest.raises(ArgumentError):
            host.call_tool("art_search", {"query": "Monet", "source": "nga"})
        with pytest.raises(ArgumentError):
            host.call_tool("art_detail", {"source": "nga", "id": "1"})
        with pytest.raises(ArgumentError):
            host.call_tool("art_search", {"query": "Monet", "limit": "three"})
        with pytest.raises(ArgumentError):
            host.call_tool("art_search", {})
        missing = host.call_tool("art_detail", {"source": "met", "id": ""})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "invalid_id"


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_route_set()))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="art-desk") as host:
        root = host.run_command("art", {})
        assert root.status == 0 and "Usage:" in root.text
        status_json = host.run_command("art status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["verified_on"] == "2027-01-02"
        status_text = host.run_command("art status", {})
        assert "Art desk" in status_text.text
        search_json = host.run_command(
            "art search",
            {"query": "Monet", "source": "met", "limit": 2, "json": True},
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["count"] == 2
        search_text = host.run_command(
            "art search", {"query": "Monet", "source": "met", "limit": 2}
        )
        assert "Art search" in search_text.text
        assert "Cypresses" in search_text.text
        assert "https://www.metmuseum.org/" in search_text.text
        detail_json = host.run_command(
            "art detail", {"source": "met", "id": "437980", "json": True}
        )
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["credit_line"] == "Rogers Fund, 1949"
        detail_text = host.run_command(
            "art detail", {"source": "met", "id": "437980"}
        )
        assert "Cypresses" in detail_text.text
        assert "CC0" in detail_text.text
        failed_id = host.run_command("art detail", {"source": "met", "id": "abc"})
        assert failed_id.status == 1 and failed_id.text.startswith("✗")
        failed_source = host.run_command(
            "art search", {"query": "Monet", "source": "nga"}
        )
        assert failed_source.status == 1 and failed_source.text.startswith("✗")
        failed_query = host.run_command("art search", {"query": "   "})
        assert failed_query.status == 1 and failed_query.text.startswith("✗")
