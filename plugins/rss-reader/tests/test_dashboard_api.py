"""Dashboard backend routes: storage, feed hardening, Reddit OAuth and router wiring."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from hermes_sdk import OAuthError, OAuthResponse, OAuthStatus
from hermes_sdk.testing import FakeOAuth, FakePolicy, FakeServices

REDDIT_SECRETS = {
    "RSS_READER_REDDIT_CLIENT_ID": "client-id",
    "RSS_READER_REDDIT_CLIENT_SECRET": "client-secret",
}

LISTING = {
    "data": {
        "children": [
            {
                "kind": "t3",
                "data": {
                    "name": "t3_abc",
                    "id": "abc",
                    "title": "A & B <news>",
                    "permalink": "/r/python/comments/abc/a/",
                    "author": "alice",
                    "created_utc": 1700000000,
                    "link_flair_text": "News",
                    "selftext": "",
                    "url": "https://example.com/x",
                },
            }
        ]
    }
}


def _json_response(payload: object, status: int = 200) -> OAuthResponse:
    return OAuthResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload).encode(),
    )


def _responder(*, listing=None, me=None, error: Exception | None = None):
    def responder(client, method, url, json=None, content=None, headers=None, timeout=30.0):
        if error is not None:
            raise error
        if "/api/v1/me" in url:
            return _json_response(me if me is not None else {"name": "snoo"})
        return _json_response(listing if listing is not None else LISTING)

    return responder


def _response(body: bytes, encoding: str | None = None):
    class _Headers(dict):
        def get_content_charset(self):
            return "utf-8"

    class _Response:
        status = 200

        def __init__(self):
            self.headers = _Headers({"Content-Encoding": encoding} if encoding else {})

        def read(self, _size=-1):
            return body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    return _Response()


# ── URL / response hardening ──────────────────────────────────────────────────


def test_validate_url_accepts_public_and_rejects_unsafe(dashboard_api):
    assert dashboard_api._validate_url("https://example.com/feed.xml") == "https://example.com/feed.xml"
    for bad in (
        "ftp://example.com/feed",
        "https://user:pass@example.com/feed",
        "https://example.com:8443/feed",
        "https://localhost/feed",
        "https://printer.local/feed",
        "https://service.internal/feed",
        "https://example/feed",
        "http://127.0.0.1/feed",
    ):
        with pytest.raises(ValueError):
            dashboard_api._validate_url(bad)


def test_public_addresses_blocks_private_and_allows_public_ipv4(dashboard_api):
    with pytest.raises(ValueError, match="public IPv4"):
        dashboard_api._public_addresses("127.0.0.1")
    assert dashboard_api._public_addresses("8.8.8.8") is None


def test_youtube_cookie_text_rejects_file_paths(dashboard_api):
    assert dashboard_api._cookie_header("/tmp/cookies=secret.txt") == ""
    assert dashboard_api._cookie_header("C:/Users/Apo/cookies=secret.txt") == ""
    assert dashboard_api._cookie_header("Cookie: SID=abc; HSID=def") == "SID=abc; HSID=def"
    netscape = "# Netscape HTTP Cookie File" + "\n" + "\t".join(
        [".youtube.com", "TRUE", "/", "TRUE", "0", "SID", "secret"]
    )
    assert dashboard_api._cookie_header(netscape) == "SID=secret"


def test_identity_body_is_returned_unchanged(dashboard_api):
    payload = b'<?xml version="1.0"?><rss version="2.0"></rss>'
    assert dashboard_api._read_response(_response(payload)) == payload


def test_gzip_body_is_decompressed(dashboard_api):
    payload = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<rss version="2.0"><channel><item>ok</item></channel></rss>'
    )
    assert (
        dashboard_api._read_response(_response(gzip.compress(payload), "gzip")) == payload
    )


def test_gzip_over_limit_is_rejected(dashboard_api):
    payload = b"x" * (dashboard_api._MAX_BYTES + 1)
    with pytest.raises(ValueError, match="exceeds 2 MB"):
        dashboard_api._read_response(_response(gzip.compress(payload), "gzip"))


def test_invalid_gzip_is_rejected(dashboard_api):
    with pytest.raises(ValueError, match="gzip"):
        dashboard_api._read_response(_response(b"not gzip data", "gzip"))


def test_download_decodes_gzip_feed_to_text(dashboard_api, tmp_path, monkeypatch):
    payload = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"><channel><title>Company Blog</title>'
        "<item><title>One</title></item></channel></rss>"
    ).encode("utf-8")
    response = _response(gzip.compress(payload), "gzip")
    opener = type("Opener", (), {"open": lambda _self, _req, timeout=None: response})()
    monkeypatch.setattr(dashboard_api, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(dashboard_api, "_public_addresses", lambda *a, **k: None)
    monkeypatch.delenv(dashboard_api._FAKEIP_ENV, raising=False)
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        result = dashboard_api._download(
            services,
            "https://example.com/blog/feed.xml",
            {"Accept-Encoding": "identity"},
        )
    assert result["status"] == 200
    assert "<title>Company Blog</title>" in result["text"]
    assert "\ufffd" not in result["text"]


def test_download_reports_http_redirect_targets(dashboard_api, tmp_path, monkeypatch):
    from urllib.error import HTTPError

    def fail_open(_req, timeout=None):
        raise HTTPError(
            "https://example.com/feed",
            302,
            "Found",
            {"Location": "http://127.0.0.1/evil"},
            None,
        )

    opener = type("Opener", (), {"open": fail_open})()
    monkeypatch.setattr(dashboard_api, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(dashboard_api, "_public_addresses", lambda *a, **k: None)
    monkeypatch.delenv(dashboard_api._FAKEIP_ENV, raising=False)
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        with pytest.raises(HTTPException) as exc:
            dashboard_api._download(services, "https://example.com/feed", {})
    assert exc.value.status_code == 400
    assert "public HTTP(S) feed URL without credentials" in exc.value.detail


# ── Reddit sign-in bridge ─────────────────────────────────────────────────────


def test_reddit_subreddit_forms(dashboard_api):
    assert dashboard_api._reddit_subreddit("r/python") == "python"
    assert dashboard_api._reddit_subreddit("https://www.reddit.com/r/python/") == "python"
    assert dashboard_api._reddit_subreddit("https://old.reddit.com/r/python/new/") == "python"
    assert dashboard_api._reddit_subreddit("https://www.reddit.com/r/python/.rss") == "python"
    assert dashboard_api._reddit_subreddit("https://example.com/r/python") is None
    assert dashboard_api._reddit_subreddit("https://user@reddit.com/r/python") is None


def test_reddit_listing_to_atom_escapes_values(dashboard_api):
    atom = dashboard_api._reddit_listing_to_atom("python", LISTING)
    assert '<feed xmlns="http://www.w3.org/2005/Atom">' in atom
    assert "<title>r/python</title>" in atom
    assert "<title>A &amp; B &lt;news&gt;</title>" in atom
    assert 'href="https://www.reddit.com/r/python/comments/abc/a/"' in atom
    assert "<name>alice</name>" in atom
    assert 'term="News"' in atom


def test_fetch_reddit_uses_oauth_service(dashboard_api, tmp_path):
    oauth = FakeOAuth(
        {"reddit": OAuthStatus(client="reddit", state="signed_in")},
        responder=_responder(),
    )
    with FakeServices(profile_home=tmp_path, oauth=oauth, secrets=REDDIT_SECRETS) as fakes:
        services = fakes.to_services()
        result = dashboard_api.fetch_reddit(
            services, dashboard_api.FeedRequest(url="https://www.reddit.com/r/python")
        )
        request = oauth.requests[0]
    assert result["status"] == 200
    assert result["url"] == "https://oauth.reddit.com/r/python/new"
    assert "<title>r/python</title>" in result["text"]
    assert request["client"] == "reddit"
    assert request["method"] == "GET"
    assert request["url"] == "https://oauth.reddit.com/r/python/new?limit=25"
    assert request["timeout"] == 20.0


def test_fetch_reddit_maps_sign_in_required(dashboard_api, tmp_path):
    oauth = FakeOAuth(
        {},
        responder=_responder(error=OAuthError("Reddit is not signed in", reason="sign_in_required")),
    )
    with FakeServices(profile_home=tmp_path, oauth=oauth, secrets=REDDIT_SECRETS) as fakes:
        services = fakes.to_services()
        with pytest.raises(HTTPException) as exc:
            dashboard_api.fetch_reddit(
                services, dashboard_api.FeedRequest(url="https://www.reddit.com/r/python")
            )
    assert exc.value.status_code == 502
    assert exc.value.detail == dashboard_api._REDDIT_DETAILS["signin"]
    assert "eva auth add rss-reader:reddit" in exc.value.detail


def test_fetch_reddit_maps_missing_client_config(dashboard_api, tmp_path):
    oauth = FakeOAuth(
        {},
        responder=_responder(error=OAuthError("oauth_client_id_missing", reason="failed")),
    )
    with FakeServices(profile_home=tmp_path, oauth=oauth, secrets={}) as fakes:
        services = fakes.to_services()
        with pytest.raises(HTTPException) as exc:
            dashboard_api.fetch_reddit(
                services, dashboard_api.FeedRequest(url="https://www.reddit.com/r/python")
            )
    assert exc.value.status_code == 502
    assert exc.value.detail == dashboard_api._REDDIT_DETAILS["config"]
    assert "RSS_READER_REDDIT_CLIENT_ID" in exc.value.detail


def test_reddit_service_status_states(dashboard_api, tmp_path):
    signed_in = FakeOAuth(
        {"reddit": OAuthStatus(client="reddit", state="signed_in")},
        responder=_responder(me={"name": "snoo"}),
    )
    with FakeServices(profile_home=tmp_path, oauth=signed_in, secrets=REDDIT_SECRETS) as fakes:
        status = dashboard_api.reddit_service_status(fakes.to_services())
    assert status["configured"] is True
    assert status["logged_in"] is True
    assert status["username"] == "snoo"
    assert status["badge"] == "Account connected"

    signed_out = FakeOAuth({}, responder=_responder())
    with FakeServices(profile_home=tmp_path, oauth=signed_out, secrets=REDDIT_SECRETS) as fakes:
        status = dashboard_api.reddit_service_status(fakes.to_services())
        assert signed_out.requests == []
    assert status["configured"] is True
    assert status["logged_in"] is False
    assert status["badge"] == "Not signed in"

    with FakeServices(profile_home=tmp_path, oauth=FakeOAuth({}), secrets={}) as fakes:
        status = dashboard_api.reddit_service_status(fakes.to_services())
    assert status["configured"] is False
    assert status["badge"] == "Not configured"


def test_reddit_service_check_success_and_failure(dashboard_api, tmp_path):
    ok = FakeOAuth({}, responder=_responder())
    with FakeServices(profile_home=tmp_path, oauth=ok, secrets=REDDIT_SECRETS) as fakes:
        result = dashboard_api.reddit_service_check(fakes.to_services())
    assert result == {
        "state": "success",
        "message": dashboard_api._REDDIT_SERVICE_MESSAGES["success"],
    }

    bad = FakeOAuth(
        {}, responder=_responder(error=OAuthError("boom", reason="failed"))
    )
    with FakeServices(profile_home=tmp_path, oauth=bad, secrets=REDDIT_SECRETS) as fakes:
        result = dashboard_api.reddit_service_check(fakes.to_services())
    assert result["state"] == "failure"


# ── storage, skill and event routes ──────────────────────────────────────────


def test_tools_enabled_roundtrip_uses_data_dir(dashboard_api, tmp_path):
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        assert dashboard_api.read_tools_enabled(services) == {"enabled": False}
        assert dashboard_api.write_tools_enabled(
            services, dashboard_api.ToolsEnabledRequest(enabled=True)
        ) == {"enabled": True}
        assert dashboard_api.read_tools_enabled(services) == {"enabled": True}
        path = Path(services.data_dir) / "tools-enabled.json"
        assert path.is_file()
        assert json.loads(path.read_text(encoding="utf-8")) == {"enabled": True}


def test_command_result_sanitizes_and_writes_under_data_dir(dashboard_api, tmp_path):
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        result = dashboard_api.write_command_result(
            services,
            dashboard_api.CommandResultRequest(
                id="cmd-1/../x", ok=True, result={"articles": []}
            ),
        )
        path = Path(result["path"])
        assert path == Path(services.data_dir) / "results" / "cmd-1x.json"
        assert json.loads(path.read_text(encoding="utf-8"))["ok"] is True
        with pytest.raises(HTTPException) as exc:
            dashboard_api.write_command_result(
                services, dashboard_api.CommandResultRequest(id="!!!")
            )
    assert exc.value.status_code == 400


def test_preference_file_is_bounded_and_under_data_dir(dashboard_api, tmp_path):
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        with pytest.raises(HTTPException) as exc:
            dashboard_api.write_preference_file(
                services,
                dashboard_api.PreferenceFileRequest(filename="other.txt", content="x"),
            )
        assert exc.value.status_code == 400
        with pytest.raises(HTTPException) as exc:
            dashboard_api.write_preference_file(
                services,
                dashboard_api.PreferenceFileRequest(
                    filename="saved.json", content="x" * 2_000_001
                ),
            )
        assert exc.value.status_code == 413
        result = dashboard_api.write_preference_file(
            services,
            dashboard_api.PreferenceFileRequest(filename="saved.json", content="{}"),
        )
        path = Path(result["path"])
        assert path == Path(services.data_dir) / "saved.json"
        assert path.read_text(encoding="utf-8") == "{}"


def test_grading_skill_read_write_and_validation(dashboard_api, tmp_path):
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        assert dashboard_api.read_grading_skill(services, "rss-reader-plugin") == {
            "content": ""
        }
        with pytest.raises(HTTPException) as exc:
            dashboard_api.write_grading_skill(
                services,
                dashboard_api.GradingSkillRequest(
                    name="rss-reader-plugin", content="rubric", create_if_missing=False
                ),
            )
        assert exc.value.status_code == 404
        assert dashboard_api.write_grading_skill(
            services,
            dashboard_api.GradingSkillRequest(
                name="rss-reader-plugin", content="rubric", create_if_missing=True
            ),
        ) == {"status": "created"}
        path = tmp_path / "skills" / "rss-reader-plugin" / "SKILL.md"
        assert path.read_text(encoding="utf-8") == "rubric"
        assert dashboard_api.read_grading_skill(services, "RSS-READER-PLUGIN") == {
            "content": "rubric"
        }
        assert dashboard_api.write_grading_skill(
            services,
            dashboard_api.GradingSkillRequest(name="rss-reader-plugin", content="other"),
        ) == {"status": "present"}
        with pytest.raises(HTTPException) as exc:
            dashboard_api.read_grading_skill(services, "../evil")
        assert exc.value.status_code == 400


def test_preview_emits_sdk_event(dashboard_api, tmp_path):
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        assert dashboard_api.open_in_preview(
            services,
            dashboard_api.PreviewRequest(url="https://example.com/a", label="A"),
        ) == {"opened": "https://example.com/a"}
        assert services.events.emitted == [
            ("preview", {"url": "https://example.com/a", "label": "A"})
        ]
        with pytest.raises(HTTPException) as exc:
            dashboard_api.open_in_preview(
                services, dashboard_api.PreviewRequest(url="https://localhost/a")
            )
        assert exc.value.status_code == 400


def test_legacy_state_files_are_copied_once(dashboard_api, tmp_path):
    legacy = tmp_path / "rss-reader"
    (legacy / "results").mkdir(parents=True)
    (legacy / "tools-enabled.json").write_text('{"enabled": true}', encoding="utf-8")
    (legacy / "saved.json").write_text("{}", encoding="utf-8")
    (legacy / "results" / "old.json").write_text('{"id": "old"}', encoding="utf-8")
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        data = dashboard_api._state_dir(services)
        assert (data / "tools-enabled.json").read_text(encoding="utf-8") == '{"enabled": true}'
        assert (data / "saved.json").read_text(encoding="utf-8") == "{}"
        assert (data / "results" / "old.json").read_text(encoding="utf-8") == '{"id": "old"}'
        assert legacy.is_dir()  # migration copies, never moves


def test_policy_denied_write_refuses(dashboard_api, tmp_path):
    with FakeServices(
        profile_home=tmp_path,
        secrets={},
        policy=FakePolicy(denied_writes={str(tmp_path / "skills" / "rss-reader-plugin" / "SKILL.md")}),
    ) as fakes:
        services = fakes.to_services()
        with pytest.raises(HTTPException) as exc:
            dashboard_api.write_grading_skill(
                services,
                dashboard_api.GradingSkillRequest(
                    name="rss-reader-plugin", content="x", create_if_missing=True
                ),
            )
    assert exc.value.status_code == 403


def test_discover_targets_and_feedsearch_results(dashboard_api, monkeypatch):
    assert dashboard_api._discover_targets("https://example.com/blog") == (
        "https://example.com/blog",
        ["https://example.com/blog"],
    )
    query, targets = dashboard_api._discover_targets("nasa")
    assert query == "nasa"
    assert len(targets) == len(dashboard_api._DISCOVERY_TLDS)
    assert targets[0] == "https://nasa.com"
    with pytest.raises(ValueError):
        dashboard_api._discover_targets("")
    with pytest.raises(ValueError):
        dashboard_api._discover_targets("bad site name")

    monkeypatch.setattr(
        dashboard_api, "_feedsearch_lookup", lambda q: [{"url": q, "title": "Example"}]
    )
    result = dashboard_api.discover_feeds(
        dashboard_api.FeedRequest(url="https://example.com")
    )
    assert result == {
        "feeds": [{"url": "https://example.com", "title": "Example"}],
        "query": "https://example.com",
        "targets": 1,
    }


def test_dashboard_backend_router_wiring(dashboard_api, tmp_path):
    with FakeServices(profile_home=tmp_path, secrets={}) as fakes:
        services = fakes.to_services()
        app = FastAPI()
        app.include_router(
            dashboard_api.dashboard_backend.build_router(
                SimpleNamespace(services=services)
            )
        )
        client = TestClient(app)
        assert client.get("/tools-enabled").json() == {"enabled": False}
        assert client.post("/tools-enabled", json={"enabled": True}).json() == {
            "enabled": True
        }
        assert client.get("/tools-enabled").json() == {"enabled": True}
        written = client.post(
            "/command-result", json={"id": "r1", "ok": True, "result": {"a": 1}}
        )
        assert written.status_code == 200
        assert Path(written.json()["path"]).is_file()
        assert client.post(
            "/grading-skill",
            json={"name": "rss-reader-plugin", "content": "x", "create_if_missing": True},
        ).json() == {"status": "created"}
        assert client.get("/grading-skill", params={"name": "rss-reader-plugin"}).json() == {
            "content": "x"
        }
        assert client.post(
            "/preview", json={"url": "https://example.com/a", "label": "A"}
        ).json() == {"opened": "https://example.com/a"}
        assert services.events.emitted[-1][0] == "preview"
        assert client.post("/preview", json={"url": "https://localhost/a"}).status_code == 400
