"""Offline tests for the UniFi Network plugin.

All responses come from the documented UniFi Network Integration API shapes
(``GET /proxy/network/integration/v1/...``: paginated ``{offset, limit, count, totalCount,
data}`` pages, the documented site/device/client/network objects, and the documented Error
Message object).  No network access: a strict in-memory HTTP stub fails on unexpected URLs,
methods or missing headers.
"""

from __future__ import annotations

import importlib
import importlib.util
import io
import json
import ssl
import sys
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from hermes_sdk import HttpError, HttpResponse, ToolError
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACKAGE = "eva_unifi_network_plugin"
PLUGIN_ID = "unifi-network"
API_KEY = "unifi-test-key-0123456789abcdef"

SITE_DEFAULT = "88f7af54-98f8-306a-a1c7-c9349722b1f6"
SITE_BRANCH = "a1b2c3d4-1111-4222-8333-444455556666"
PIXEL_ID = "f95a0eb4-ddf9-3f41-942c-1793ac30d4c9"
TV_ID = "f95a0eb4-ddf9-3f41-942c-1793ac30d4ca"
BRANCH_CLIENT_ID = "c1c1c1c1-2222-4333-8444-555566667777"


def _load_package():
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE]


def _sub(name: str):
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


@pytest.fixture(scope="session")
def pkg():
    return _load_package()


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text())


def _resp(status: int = 200, payload=None, *, headers=None, body=None) -> HttpResponse:
    if body is None:
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    elif isinstance(body, str):
        body = body.encode("utf-8")
    return HttpResponse(status=status, headers=dict(headers or {}), body=body)


def _page(data, *, offset=0, limit=200, total=None) -> dict:
    return {
        "offset": offset,
        "limit": limit,
        "count": len(data),
        "totalCount": len(data) if total is None else total,
        "data": data,
    }


def _raise(exc: BaseException):
    def hook(call):
        raise exc

    return hook


def _serve(pages, offset: int, label: str) -> HttpResponse:
    for page in pages:
        if page["offset"] == offset:
            return _resp(200, page)
    raise AssertionError(f"unexpected offset {offset} for {label} (pages at {[p['offset'] for p in pages]})")


def _list_offset(parsed) -> int:
    query = parse_qs(parsed.query)
    limit = int(query.get("limit", ["0"])[0])
    assert limit == 200, f"list requests must ask for limit=200, got {limit}"
    return int(query.get("offset", ["0"])[0])


class FakeUnifi:
    """Strict in-memory stand-in for a local UniFi console's Integration API."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.hooks: list = []
        self.sites_pages = [fixture("sites.json")]
        self.device_pages = {
            SITE_DEFAULT: [fixture("devices_page_1.json"), fixture("devices_page_2.json")],
            SITE_BRANCH: [_page([])],
        }
        self.client_pages = {
            SITE_DEFAULT: [fixture("clients_page.json")],
            SITE_BRANCH: [fixture("clients_branch.json")],
        }
        self.network_pages = {
            SITE_DEFAULT: [fixture("networks_page.json")],
            SITE_BRANCH: [_page([])],
        }
        self.details: dict = {}

    def _client_overview(self, client_id: str):
        for pages in self.client_pages.values():
            for page in pages:
                for client in page.get("data", []):
                    if isinstance(client, dict) and client.get("id") == client_id:
                        return client
        return None

    def request(
        self,
        method,
        url,
        *,
        headers=None,
        json=None,
        content=None,
        auth=None,
        timeout=30.0,
    ):
        call = {
            "method": method,
            "url": url,
            "headers": dict(headers or {}),
            "timeout": timeout,
        }
        self.calls.append(call)
        for hook in self.hooks:
            response = hook(call)
            if response is not None:
                return response
        assert method == "GET", f"read-only plugin sent {method} {url}"
        parsed = urlsplit(url)
        assert parsed.scheme == "https" and parsed.netloc == "192.168.1.1", (
            f"unexpected target: {url}"
        )
        sent = {str(key).lower(): str(value) for key, value in (headers or {}).items()}
        assert sent.get("x-api-key") == API_KEY, "missing or wrong X-API-KEY header"
        assert sent.get("accept") == "application/json"
        prefix = "/proxy/network/integration/v1"
        assert parsed.path.startswith(prefix), f"unexpected path: {parsed.path}"
        path = parsed.path[len(prefix):]
        if path == "/sites":
            return _serve(self.sites_pages, _list_offset(parsed), "sites")
        segments = [part for part in path.split("/") if part]
        assert segments and segments[0] == "sites" and len(segments) >= 3, (
            f"unexpected API path: {path}"
        )
        site_id, kind = segments[1], segments[2]
        if kind == "devices" and len(segments) == 3:
            pages = self.device_pages.get(site_id)
            assert pages is not None, f"unknown site {site_id}"
            return _serve(pages, _list_offset(parsed), f"devices[{site_id}]")
        if kind == "clients" and len(segments) == 3:
            pages = self.client_pages.get(site_id)
            assert pages is not None, f"unknown site {site_id}"
            return _serve(pages, _list_offset(parsed), f"clients[{site_id}]")
        if kind == "clients" and len(segments) == 4:
            client_id = segments[3]
            if client_id in self.details:
                detail = self.details[client_id]
                if isinstance(detail, BaseException):
                    raise detail
                if isinstance(detail, HttpResponse):
                    return detail
                if detail is None:
                    return _resp(404, fixture("error_not_found.json"))
                return _resp(200, detail)
            overview = self._client_overview(client_id)
            if overview is not None:
                return _resp(200, overview)
            return _resp(404, fixture("error_not_found.json"))
        if kind == "networks" and len(segments) == 3:
            pages = self.network_pages.get(site_id)
            assert pages is not None, f"unknown site {site_id}"
            return _serve(pages, _list_offset(parsed), f"networks[{site_id}]")
        raise AssertionError(f"unexpected API path: {path}")


@pytest.fixture
def services(tmp_path):
    """Factory: ``services(http, settings=?, secrets=?, policy=?) -> Services``."""
    created: list[FakeServices] = []

    def _make(http, *, settings=None, secrets=None, policy=None):
        merged_settings = {"unifi_host": "192.168.1.1", "verify_tls": True}
        merged_settings.update(settings or {})
        merged_secrets = {"UNIFI_API_KEY": API_KEY}
        merged_secrets.update(secrets or {})
        fake = FakeServices(
            profile_home=tmp_path,
            settings=merged_settings,
            secrets=merged_secrets,
            http=http,
            policy=policy,
        )
        created.append(fake)
        return fake.to_services()

    yield _make
    for fake in created:
        fake.dispose()


@contextmanager
def _host(pkg, tmp_path, http, *, settings=None, secrets=None):
    merged_settings = {"unifi_host": "192.168.1.1", "verify_tls": True}
    merged_settings.update(settings or {})
    merged_secrets = {"UNIFI_API_KEY": API_KEY}
    merged_secrets.update(secrets or {})
    fake = FakeServices(
        profile_home=tmp_path,
        settings=merged_settings,
        secrets=merged_secrets,
        http=http,
    )
    with TestHost(pkg.plugin, services=fake, plugin_id=PLUGIN_ID) as host:
        yield host


# ── configuration & host normalization ───────────────────────────────────────


def test_api_base_for_accepts_host_variants():
    svc = _sub("unifi_service")
    base = "https://192.168.1.1/proxy/network/integration/v1"
    for value in (
        "192.168.1.1",
        "  192.168.1.1/  ",
        "https://192.168.1.1",
        "https://192.168.1.1/",
        "https://192.168.1.1/proxy/network/integration/v1",
        "https://192.168.1.1/proxy/network/integration/v1/",
        "https://192.168.1.1/proxy/network/integration",
        "https://192.168.1.1/proxy/network",
    ):
        assert svc._api_base_for(value) == (base, "192.168.1.1")
    assert svc._api_base_for("unifi.example.com:8443") == (
        "https://unifi.example.com:8443/proxy/network/integration/v1",
        "unifi.example.com:8443",
    )
    assert svc._api_base_for("https://[2001:db8::1]:8443") == (
        "https://[2001:db8::1]:8443/proxy/network/integration/v1",
        "[2001:db8::1]:8443",
    )


def test_api_base_for_rejects_bad_hosts():
    svc = _sub("unifi_service")
    for value in (
        "",
        "   ",
        "http://192.168.1.1",
        "ftp://192.168.1.1",
        "https://user:secret@192.168.1.1",
        "https://192.168.1.1/setup",
        "https://192.168.1.1?x=1",
        "https://",
        "https://192.168.1.1:99999",
    ):
        with pytest.raises(svc.UnifiError) as excinfo:
            svc._api_base_for(value)
        assert excinfo.value.reason == "config", value


def test_ssl_context_verifies_by_default_and_disables_when_asked():
    svc = _sub("unifi_service")
    verified = svc.ssl_context(True)
    assert verified.verify_mode == ssl.CERT_REQUIRED
    assert verified.check_hostname is True
    unverified = svc.ssl_context(False)
    assert unverified.verify_mode == ssl.CERT_NONE
    assert unverified.check_hostname is False
    assert unverified.minimum_version == ssl.TLSVersion.TLSv1_2


def test_missing_host_and_missing_key_are_config_errors(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    bad_host = services(http, settings={"unifi_host": ""})
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.read_config(bad_host)
    assert excinfo.value.reason == "config"
    assert "unifi_host" in str(excinfo.value)

    bad_key = services(http, secrets={"UNIFI_API_KEY": ""})
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.read_config(bad_key)
    assert excinfo.value.reason == "config"
    assert "UNIFI_API_KEY" in str(excinfo.value)
    assert not http.calls


# ── sites, pagination, headers ───────────────────────────────────────────────


def test_sites_lists_sites_and_sends_api_key_header(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.sites(services(http))
    assert result["count"] == 2
    assert result["totalCount"] == 2
    assert result["warnings"] == []
    assert result["sites"][0] == {
        "id": SITE_DEFAULT,
        "internalReference": "default",
        "name": "Default",
    }
    assert result["sites"][1]["internalReference"] == "branch"
    assert len(http.calls) == 1
    call = http.calls[0]
    assert call["method"] == "GET"
    parsed = urlsplit(call["url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "192.168.1.1"
    assert parsed.path == "/proxy/network/integration/v1/sites"
    assert parse_qs(parsed.query) == {"offset": ["0"], "limit": ["200"]}
    sent = {key.lower(): value for key, value in call["headers"].items()}
    assert sent["x-api-key"] == API_KEY
    assert sent["accept"] == "application/json"
    assert API_KEY not in json.dumps(result)


def test_sites_follows_pagination(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    http.sites_pages = [fixture("sites_page_1.json"), fixture("sites_page_2.json")]
    result = svc.sites(services(http))
    assert [site["internalReference"] for site in result["sites"]] == ["default", "branch"]
    assert result["count"] == 2
    assert result["totalCount"] == 2
    offsets = [parse_qs(urlsplit(call["url"]).query)["offset"][0] for call in http.calls]
    assert offsets == ["0", "1"]


def test_pagination_rejects_a_repeated_page(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    # totalCount claims 50 rows, but the console serves page 1 again for offset 2
    page = _page(fixture("sites.json")["data"], offset=0, total=50)
    http.sites_pages = [page]
    http.hooks.append(
        lambda call: _resp(200, {**page, "offset": _list_offset(urlsplit(call["url"]))})
    )
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert excinfo.value.reason == "bad_response"
    assert "pagination did not advance" in str(excinfo.value)
    assert len(http.calls) == 2


def test_pagination_has_a_page_cap(services, monkeypatch):
    svc = _sub("unifi_service")
    monkeypatch.setattr(svc, "MAX_PAGES", 2)
    http = FakeUnifi()

    def endless(call):
        offset = _list_offset(urlsplit(call["url"]))
        return _resp(
            200,
            _page(
                [{"id": f"site-{offset}", "internalReference": f"ref{offset}", "name": f"Site {offset}"}],
                offset=offset,
                total=100,
            ),
        )

    http.hooks.append(endless)
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert excinfo.value.reason == "bad_response"
    assert "2 pages" in str(excinfo.value)
    assert len(http.calls) == 2


# ── devices & site resolution ────────────────────────────────────────────────


@pytest.mark.parametrize("site_ref", [SITE_DEFAULT, "default", "Default"])
def test_devices_resolves_site_and_follows_pagination(services, site_ref):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.devices(services(http), site=site_ref)
    assert result["site"] == {
        "id": SITE_DEFAULT,
        "internalReference": "default",
        "name": "Default",
    }
    assert result["count"] == 3
    assert result["totalCount"] == 3
    assert [device["name"] for device in result["devices"]] == [
        "Office Gateway",
        "Living Room AP",
        "Garage Switch",
    ]
    gateway, ap, switch = result["devices"]
    assert gateway["state"] == "ONLINE" and gateway["online"] is True
    assert gateway["model"] == "UDR7"
    assert gateway["features"] == ["gateway", "accessPoint", "switching"]
    assert gateway["interfaces"] == ["ports", "radios"]
    assert gateway["firmwareVersion"] == "4.1.17"
    assert gateway["firmwareUpdatable"] is False
    assert gateway["supported"] is True
    assert ap["online"] is True and ap["firmwareUpdatable"] is True
    assert switch["state"] == "OFFLINE" and switch["online"] is False
    assert switch["features"] == ["switching"] and switch["interfaces"] == ["ports"]
    for device in result["devices"]:
        assert device["siteId"] == SITE_DEFAULT
        assert device["siteName"] == "Default"
    device_paths = [
        urlsplit(call["url"]).path
        for call in http.calls
        if urlsplit(call["url"]).path.endswith("/devices")
    ]
    assert device_paths == [f"/proxy/network/integration/v1/sites/{SITE_DEFAULT}/devices"] * 2


def test_devices_accepts_a_branch_site(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.devices(services(http), site="branch")
    assert result["site"]["id"] == SITE_BRANCH
    assert result["count"] == 0
    assert result["devices"] == []
    assert any(f"/sites/{SITE_BRANCH}/devices" in call["url"] for call in http.calls)


def test_site_defaults_when_the_console_has_one_site(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    http.sites_pages = [fixture("sites_single.json")]
    result = svc.devices(services(http))
    assert result["site"]["id"] == SITE_DEFAULT
    assert result["count"] == 3


def test_multiple_sites_require_an_explicit_site(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.clients(services(http))
    assert excinfo.value.reason == "invalid_arguments"
    assert "Default" in str(excinfo.value) and "Branch Office" in str(excinfo.value)
    assert "pass site=" in str(excinfo.value)


def test_unknown_site_lists_the_available_sites(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.networks(services(http), site="nowhere")
    assert excinfo.value.reason == "not_found"
    assert "nowhere" in str(excinfo.value)
    assert "Default" in str(excinfo.value)


# ── clients & networks ───────────────────────────────────────────────────────


def test_clients_lists_and_normalizes_documented_fields(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.clients(services(http), site="default")
    assert result["site"]["id"] == SITE_DEFAULT
    assert result["count"] == 2 and result["totalCount"] == 2
    pixel, tv = result["clients"]
    assert pixel["id"] == PIXEL_ID
    assert pixel["name"] == "Pixel 8"
    assert pixel["type"] == "WIRELESS"
    assert pixel["ipAddress"] == "192.168.1.50"
    assert pixel["macAddress"] == "aa:bb:cc:dd:ee:01"
    assert pixel["connectedAt"] == "2026-01-01T11:55:00Z"
    assert pixel["uplinkDeviceId"] == "71cb254a-b068-39f9-9138-0fbf8fe11cad"
    assert pixel["access"] == {"type": "DEFAULT"}
    assert pixel["siteId"] == SITE_DEFAULT and pixel["siteName"] == "Default"
    assert tv["type"] == "WIRED"
    assert tv["access"] == {"type": "GUEST", "authorized": True}


def test_networks_lists_overview_fields(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.networks(services(http), site="default")
    assert result["count"] == 2 and result["totalCount"] == 2
    gateway, iot = result["networks"]
    assert gateway == {
        "id": "4b1e8a2c-30f4-4d1e-9a51-6f5b1e2c9d10",
        "name": "Default Network",
        "enabled": True,
        "management": "GATEWAY",
        "vlanId": 10,
        "metadata": {"origin": "SYSTEM_DEFINED", "configurable": False},
        "origin": "SYSTEM_DEFINED",
        "siteId": SITE_DEFAULT,
        "siteName": "Default",
    }
    assert "deviceId" not in gateway
    assert iot["management"] == "SWITCH"
    assert iot["vlanId"] == 20
    assert iot["origin"] == "USER_DEFINED"
    assert iot["deviceId"] == "71cb254a-b068-39f9-9138-0fbf8fe11cae"
    # only the list endpoint was used (no per-network detail fan-out)
    assert all(call["url"].split("?")[0].endswith("/networks") for call in http.calls if "/networks" in call["url"])


# ── client lookup ────────────────────────────────────────────────────────────


def test_client_lookup_by_mac_ignores_case_and_separators(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.client_lookup(services(http), "AA-BB-CC-DD-EE-01", site="default")
    assert result["query"] == "AA-BB-CC-DD-EE-01"
    assert result["count"] == 1 and result["truncated"] is False
    match = result["matches"][0]
    assert match["id"] == PIXEL_ID
    assert match["matchedBy"] == "macAddress"
    assert match["siteId"] == SITE_DEFAULT
    assert any(
        urlsplit(call["url"]).path.endswith(f"/clients/{PIXEL_ID}") for call in http.calls
    )
    assert svc.normalize_mac("aabbccddee01") == "aa:bb:cc:dd:ee:01"
    assert svc.normalize_mac("not-a-mac") is None


def test_client_lookup_by_ip_id_and_name_substring(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    svc_services = services(http)

    by_ip = svc.client_lookup(svc_services, "192.168.1.60", site="default")
    assert by_ip["count"] == 1
    assert by_ip["matches"][0]["id"] == TV_ID
    assert by_ip["matches"][0]["matchedBy"] == "ipAddress"

    by_id = svc.client_lookup(svc_services, PIXEL_ID, site="default")
    assert by_id["count"] == 1
    assert by_id["matches"][0]["id"] == PIXEL_ID
    assert by_id["matches"][0]["matchedBy"] == "id"

    by_name = svc.client_lookup(svc_services, "living ROOM", site="default")
    assert by_name["count"] == 1
    assert by_name["matches"][0]["id"] == TV_ID
    assert by_name["matches"][0]["matchedBy"] == "name"

    assert svc.normalize_ip("2001:0db8::1") == "2001:db8::1"
    assert svc.normalize_ip("not-an-ip") is None


def test_client_lookup_searches_all_sites_when_site_is_omitted(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.client_lookup(services(http), "iphone")
    assert result["count"] == 1
    match = result["matches"][0]
    assert match["id"] == BRANCH_CLIENT_ID
    assert match["siteId"] == SITE_BRANCH
    assert match["siteName"] == "Branch Office"
    assert match["matchedBy"] == "name"
    paths = [urlsplit(call["url"]).path for call in http.calls]
    assert any(path.endswith(f"/sites/{SITE_DEFAULT}/clients") for path in paths)
    assert any(path.endswith(f"/sites/{SITE_BRANCH}/clients") for path in paths)


def test_client_lookup_with_site_only_searches_that_site(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.client_lookup(services(http), "iphone", site="default")
    assert result["count"] == 0
    assert result["matches"] == []
    assert all(SITE_BRANCH not in call["url"] for call in http.calls)


def test_client_lookup_no_match_is_an_empty_result(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    result = svc.client_lookup(services(http), "no-such-client", site="default")
    assert result == {
        "query": "no-such-client",
        "matches": [],
        "count": 0,
        "truncated": False,
        "warnings": [],
    }


def test_client_lookup_detail_404_falls_back_to_list_fields(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    http.details[PIXEL_ID] = None  # client disconnects between list and detail
    result = svc.client_lookup(services(http), "Pixel 8", site="default")
    assert result["count"] == 1
    match = result["matches"][0]
    assert match["id"] == PIXEL_ID
    assert match["detailUnavailable"] is True
    assert match["ipAddress"] == "192.168.1.50"
    assert any("disappeared before its details" in warning for warning in result["warnings"])


def test_client_lookup_truncates_many_matches(services, monkeypatch):
    svc = _sub("unifi_service")
    monkeypatch.setattr(svc, "MAX_LOOKUP_DETAILS", 2)
    http = FakeUnifi()
    many = [
        {
            "id": f"00000000-0000-4000-8000-{index:012d}",
            "name": f"Sensor {index}",
            "type": "WIRELESS",
            "ipAddress": f"192.168.1.{100 + index}",
            "macAddress": f"02:00:00:00:00:{index:02x}",
            "connectedAt": "2026-01-01T10:00:00Z",
            "uplinkDeviceId": "71cb254a-b068-39f9-9138-0fbf8fe11cad",
            "access": {"type": "DEFAULT"},
        }
        for index in range(1, 6)
    ]
    http.client_pages[SITE_DEFAULT] = [_page(many)]
    result = svc.client_lookup(services(http), "sensor", site="default")
    assert result["count"] == 2
    assert result["truncated"] is True
    assert [match["name"] for match in result["matches"]] == ["Sensor 1", "Sensor 2"]
    assert any("5 connected clients matched" in warning for warning in result["warnings"])
    detail_calls = [
        call
        for call in http.calls
        if "/clients/" in urlsplit(call["url"]).path
        and not urlsplit(call["url"]).path.endswith("/clients")
    ]
    assert len(detail_calls) == 2


def test_client_lookup_rejects_an_empty_query(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.client_lookup(services(http), "   ", site="default")
    assert excinfo.value.reason == "invalid_arguments"
    assert not http.calls


# ── API errors ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("status", "fixture_name", "reason", "expected"),
    [
        (401, "error_unauthorized.json", "auth", ["UNAUTHORIZED", "Missing credentials"]),
        (403, "error_forbidden.json", "forbidden", ["FORBIDDEN", "lacks permission"]),
        (404, "error_not_found.json", "not_found", ["NOT_FOUND", "Site not found", "unifi_host"]),
        (429, "error_rate_limited.json", "rate_limited", ["TOO_MANY_REQUESTS", "30 seconds"]),
        (500, "error_server.json", "server", ["INTERNAL_ERROR", "3fa85f64-5717-4562-b3fc-2c963f66afaa"]),
        (400, "error_bad_request.json", "bad_request", ["BAD_REQUEST", "Invalid filter expression"]),
    ],
)
def test_error_messages_map_to_honest_reasons(services, status, fixture_name, reason, expected):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    headers = {"Retry-After": "30"} if status == 429 else {}
    http.hooks.append(lambda call: _resp(status, fixture(fixture_name), headers=headers))
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    err = excinfo.value
    assert err.reason == reason
    assert err.status == status
    for needle in expected:
        assert needle in str(err), needle
    assert API_KEY not in str(err)


def test_api_key_is_scrubbed_from_server_error_text(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    error = {
        "statusCode": 500,
        "statusName": "INTERNAL_ERROR",
        "code": "api.internal.echo",
        "message": f"debug echo {API_KEY}",
        "requestId": "req-echo",
    }
    http.hooks.append(lambda call: _resp(500, error))
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert API_KEY not in str(excinfo.value)
    assert "[REDACTED]" in str(excinfo.value)


def test_non_json_error_body_and_redirects_are_reported_honestly(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    http.hooks.append(
        lambda call: HttpResponse(status=502, headers={}, body=b"<html>bad gateway</html>")
    )
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert excinfo.value.reason == "server"
    assert "HTTP 502" in str(excinfo.value)
    assert "bad gateway" in str(excinfo.value)

    http.hooks[:] = []
    http.hooks.append(
        lambda call: HttpResponse(status=302, headers={"Location": "https://elsewhere.example/"}, body=b"")
    )
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert excinfo.value.reason == "http_error"
    assert "redirect" in str(excinfo.value)
    assert "elsewhere.example" not in str(excinfo.value)


def test_invalid_json_and_undocumented_shapes_are_bad_responses(services):
    svc = _sub("unifi_service")

    http = FakeUnifi()
    http.hooks.append(lambda call: HttpResponse(status=200, headers={}, body=b"not json"))
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert excinfo.value.reason == "bad_response"
    assert "invalid JSON" in str(excinfo.value)

    http = FakeUnifi()
    http.hooks.append(lambda call: _resp(200, [1, 2, 3]))
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert excinfo.value.reason == "bad_response"

    http = FakeUnifi()
    http.hooks.append(lambda call: _resp(200, {"offset": 0, "limit": 200}))
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert excinfo.value.reason == "bad_response"
    assert "'data' list" in str(excinfo.value)


# ── TLS, policy & verification honesty ───────────────────────────────────────


def test_private_url_refusal_hint_names_the_setting():
    svc = _sub("unifi_service")
    err = svc._refused_error(
        "Blocked: URL is not public http(s), or resolves to a private or internal address"
    )
    assert err.reason == "refused"
    assert "security.allow_private_urls true" in str(err)


def test_sdk_policy_refusal_adds_the_private_url_hint(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    http.hooks.append(
        _raise(
            HttpError(
                "Blocked: URL is not public http(s), or resolves to a private or internal address",
                "refused",
            )
        )
    )
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    assert excinfo.value.reason == "refused"
    assert "security.allow_private_urls true" in str(excinfo.value)


def test_sdk_connect_error_mentions_the_self_signed_certificate_option(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    http.hooks.append(_raise(HttpError("The request failed (ConnectError)", "failed")))
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    err = excinfo.value
    assert err.reason == "network"
    assert "self-signed certificate" in str(err)
    assert "verify_tls false" in str(err)


def test_sdk_tls_error_gets_reason_tls(services):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    http.hooks.append(
        _raise(HttpError("The request failed (SSLCertVerificationError: certificate verify failed)", "failed"))
    )
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http))
    err = excinfo.value
    assert err.reason == "tls"
    assert "certificate verification failed" in str(err).lower()
    assert "verify_tls false" in str(err)


def test_verify_tls_false_uses_the_direct_path_and_warns(services, monkeypatch):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    calls = []

    def fake_direct(service_obj, cfg, url):
        calls.append((cfg, url))
        return fixture("sites.json")

    monkeypatch.setattr(svc, "_direct_request", fake_direct)
    result = svc.sites(services(http, settings={"verify_tls": False}))
    assert result["count"] == 2
    assert len(calls) == 1
    cfg, url = calls[0]
    assert cfg.verify_tls is False
    assert url == "https://192.168.1.1/proxy/network/integration/v1/sites?offset=0&limit=200"
    assert any("verify_tls=false" in warning for warning in result["warnings"])
    assert not http.calls, "services.http must not be used when verify_tls is false"


def test_direct_request_builds_an_unverified_context_and_sends_the_header(services, monkeypatch):
    svc = _sub("unifi_service")
    seen = {}

    class _UrlResponse:
        status = 200
        headers = {"Content-Type": "application/json"}

        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self, n=-1):
            return self._body[:n] if n is not None and n >= 0 else self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Opener:
        def open(self, request, timeout=None):
            seen["request"] = request
            seen["timeout"] = timeout
            return _UrlResponse(json.dumps(fixture("sites.json")).encode())

    def fake_build_opener(*handlers):
        seen["handlers"] = handlers
        return _Opener()

    monkeypatch.setattr(svc.urllib.request, "build_opener", fake_build_opener)
    http = FakeUnifi()
    result = svc.sites(services(http, settings={"verify_tls": False}))
    assert result["count"] == 2 and result["warnings"]
    assert not http.calls

    request = seen["request"]
    assert request.get_method() == "GET"
    assert request.full_url == "https://192.168.1.1/proxy/network/integration/v1/sites?offset=0&limit=200"
    sent = {key.lower(): value for key, value in request.header_items()}
    assert sent["x-api-key"] == API_KEY
    assert seen["timeout"] == 15.0

    https_handlers = [h for h in seen["handlers"] if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(https_handlers) == 1
    ctx = https_handlers[0]._context
    assert ctx.verify_mode == ssl.CERT_NONE
    assert ctx.check_hostname is False


def test_direct_request_respects_policy_and_reports_http_errors(services, monkeypatch):
    svc = _sub("unifi_service")
    http = FakeUnifi()
    policy = FakePolicy(blocked_hosts={"192.168.1.1"})
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http, settings={"verify_tls": False}, policy=policy))
    assert excinfo.value.reason == "refused"
    assert "Blocked host" in str(excinfo.value)
    assert not http.calls

    # A direct HTTP answer with the documented error body maps like the SDK path.
    class _ErrorOpener:
        def open(self, request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                {"Content-Type": "application/json"},
                io.BytesIO(json.dumps(fixture("error_unauthorized.json")).encode()),
            )

    monkeypatch.setattr(svc.urllib.request, "build_opener", lambda *handlers: _ErrorOpener())
    with pytest.raises(svc.UnifiError) as excinfo:
        svc.sites(services(http, settings={"verify_tls": False}))
    assert excinfo.value.reason == "auth"
    assert "Missing credentials" in str(excinfo.value)


# ── tools & CLI through TestHost ─────────────────────────────────────────────


def test_tools_are_declared_with_the_unifi_toolset(pkg):
    assert [tool.name for tool in pkg.plugin.tools] == [
        "unifi_sites",
        "unifi_devices",
        "unifi_clients",
        "unifi_networks",
        "unifi_client_lookup",
    ]
    assert {tool.toolset for tool in pkg.plugin.tools} == {"unifi"}


def test_tools_return_documented_shapes(pkg, tmp_path):
    http = FakeUnifi()
    with _host(pkg, tmp_path, http) as host:
        sites = host.call_tool("unifi_sites", {})
        assert sites["count"] == 2 and len(sites["sites"]) == 2
        devices = host.call_tool("unifi_devices", {"site": "default"})
        assert devices["count"] == 3 and devices["site"]["id"] == SITE_DEFAULT
        clients = host.call_tool("unifi_clients", {"site": "default"})
        assert clients["count"] == 2 and clients["clients"][0]["id"] == PIXEL_ID
        networks = host.call_tool("unifi_networks", {"site": "default"})
        assert networks["count"] == 2 and networks["networks"][1]["vlanId"] == 20
        lookup = host.call_tool("unifi_client_lookup", {"query": "pixel"})
        assert lookup["count"] == 1
        assert lookup["matches"][0]["id"] == PIXEL_ID
        assert lookup["matches"][0]["matchedBy"] == "name"


def test_tools_return_tool_errors_for_config_and_api_failures(pkg, tmp_path):
    http = FakeUnifi()
    with _host(pkg, tmp_path, http, secrets={"UNIFI_API_KEY": ""}) as host:
        result = host.call_tool("unifi_sites", {})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "config"
        assert "UNIFI_API_KEY" in result.message

    http = FakeUnifi()
    http.hooks.append(lambda call: _resp(401, fixture("error_unauthorized.json")))
    with _host(pkg, tmp_path, http) as host:
        result = host.call_tool("unifi_devices", {"site": "default"})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "auth"
        assert result.details["status"] == 401
        assert "Missing credentials" in result.message
        assert API_KEY not in result.message
        assert API_KEY not in json.dumps(dict(result.details))


def test_tools_validate_their_parameters(pkg, tmp_path):
    http = FakeUnifi()
    with _host(pkg, tmp_path, http) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("unifi_devices", {"site": "default", "bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("unifi_client_lookup", {"query": ""})
        with pytest.raises(ArgumentError):
            host.call_tool("unifi_sites", {"unexpected": 1})
    assert not http.calls


def test_cli_commands_end_to_end(pkg, tmp_path):
    http = FakeUnifi()
    with _host(pkg, tmp_path, http) as host:
        root = host.run_command("unifi", [])
        assert root.status == 0 and "eva unifi sites" in root.text

        sites = host.run_command("unifi sites", [])
        assert sites.status == 0 and "Sites (2)" in sites.text and "Branch Office" in sites.text

        devices = host.run_command("unifi devices", ["--site", "default"])
        assert devices.status == 0
        assert "Office Gateway" in devices.text and "Garage Switch" in devices.text

        clients = host.run_command("unifi clients", ["--site", "default", "--json"])
        assert clients.status == 0
        payload = json.loads(clients.text)
        assert payload["count"] == 2 and payload["clients"][0]["name"] == "Pixel 8"

        networks = host.run_command("unifi networks", ["--site", "default"])
        assert networks.status == 0 and "VLAN 20" in networks.text and "IoT" in networks.text

        lookup = host.run_command(
            "unifi lookup", ["aa-bb-cc-dd-ee-01", "--site", "default", "--json"]
        )
        assert lookup.status == 0
        found = json.loads(lookup.text)
        assert found["matches"][0]["matchedBy"] == "macAddress"
        assert found["matches"][0]["id"] == PIXEL_ID


def test_cli_reports_missing_config_and_lookup_misses(pkg, tmp_path):
    http = FakeUnifi()
    with _host(pkg, tmp_path, http, secrets={"UNIFI_API_KEY": ""}) as host:
        result = host.run_command("unifi sites", [])
        assert result.status == 1
        assert result.text.startswith("✗ ")
        assert "UNIFI_API_KEY" in result.text

    http = FakeUnifi()
    with _host(pkg, tmp_path, http) as host:
        miss = host.run_command("unifi lookup", ["does-not-exist", "--site", "default"])
        assert miss.status == 1
        assert "No connected client matches" in miss.text
