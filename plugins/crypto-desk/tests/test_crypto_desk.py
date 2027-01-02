"""Crypto Desk tests: manifest, status, price, markets, detail (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from crypto_desk_test_support import ROOT, load_package, submodule

PRICE_BTC = {
    "cad": 63196,
    "cad_market_cap": 1271013918353.19,
    "cad_24h_change": -11.011379,
    "usd": 47329,
    "usd_market_cap": 951888529421.86,
    "usd_24h_change": -3.697578,
}
PRICE_ETH = {
    "cad": 2018.92,
    "cad_market_cap": 246755118061.3,
    "cad_24h_change": -13.622647,
    "usd": 1512.01,
    "usd_market_cap": 184799995552.39,
    "usd_24h_change": -6.523461,
}
SEARCH_BTC = {
    "coins": [
        {
            "id": "bitcoin-cash",
            "name": "Bitcoin Cash",
            "api_symbol": "bitcoin-cash",
            "symbol": "BCH",
            "market_cap_rank": 23,
            "thumb": "https://example.invalid/bch.png",
            "large": "https://example.invalid/bch-large.png",
        },
        {
            "id": "bitcoin",
            "name": "Bitcoin",
            "api_symbol": "bitcoin",
            "symbol": "BTC",
            "market_cap_rank": 1,
            "thumb": "https://example.invalid/btc.png",
            "large": "https://example.invalid/btc-large.png",
        },
        {
            "id": "wrapped-bitcoin",
            "name": "Wrapped Bitcoin",
            "api_symbol": "wrapped-bitcoin",
            "symbol": "WBTC",
            "market_cap_rank": 15,
            "thumb": "https://example.invalid/wbtc.png",
            "large": "https://example.invalid/wbtc-large.png",
        },
    ],
    "rwas": [],
    "exchanges": [],
    "icos": [],
    "categories": [],
    "nfts": [],
}
MARKETS_ROWS = [
    {
        "id": "bitcoin",
        "symbol": "btc",
        "name": "Bitcoin",
        "image": "https://coin-images.coingecko.com/coins/images/1/large/bitcoin.png?1696501400",
        "current_price": 63196,
        "market_cap": 1271013918353,
        "market_cap_rank": 1,
        "total_volume": 31072801538,
        "price_change_percentage_24h": -11.01138,
        "last_updated": "2027-01-02T18:06:54.000Z",
    },
    {
        "id": "ethereum",
        "symbol": "eth",
        "name": "Ethereum",
        "image": "https://coin-images.coingecko.com/coins/images/279/large/ethereum.png",
        "current_price": 2018.92,
        "market_cap": 246755118061,
        "market_cap_rank": 2,
        "total_volume": 8123456789,
        "price_change_percentage_24h": -13.622647,
        "last_updated": "2027-01-02T18:06:51.000Z",
    },
    {"id": "solana", "symbol": "sol", "name": "Solana", "current_price": 100.5},
]
COIN_BTC = {
    "id": "bitcoin",
    "symbol": "btc",
    "name": "Bitcoin",
    "description": {
        "en": (
            '<p>Bitcoin is the first decentralized <a href="https://bitcoin.org">'
            "cryptocurrency</a>.</p>"
        )
    },
    "categories": [
        "Smart Contract Platform",
        "Proof of Work (PoW)",
        "Bitcoin Ecosystem",
    ],
    "market_cap_rank": 1,
    "links": {
        "homepage": ["", "https://www.bitcoin.org"],
        "whitepaper": "https://bitcoin.org/bitcoin.pdf",
    },
    "last_updated": "2027-01-02T18:05:56.000Z",
    "market_data": {
        "current_price": {"cad": 63085, "usd": 47246},
        "market_cap": {"cad": 1270000000000, "usd": 951000000000},
        "market_cap_rank": 1,
        "circulating_supply": 20124390.625,
        "total_supply": 20124390.625,
        "ath": {"cad": 175909, "usd": 130000},
        "atl": {"cad": 69.81, "usd": 51.3},
        "last_updated": "2027-01-02T18:05:56.000Z",
    },
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("COINGECKO_API_KEY", raising=False)


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="crypto-desk",
    )


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20, api_key=None):
        self.calls.append({"url": url, "timeout": timeout, "api_key": api_key})
        for fragment, payload in self.routes:
            if fragment in url:
                if callable(payload):
                    payload = payload(url, api_key)
                if isinstance(payload, BaseException):
                    raise payload
                return payload
        raise AssertionError(f"unexpected request: {url}")


class FakeResponse:
    def __init__(self, body, status=200):
        self._body = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.status = status

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(monkeypatch, store, responder):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(
            {
                "url": request.full_url,
                "method": request.get_method(),
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        result = responder(request, timeout)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    return calls


def _http_error(url, status, body=b"", headers=None):
    return urllib.error.HTTPError(url, status, "error", headers or {}, io.BytesIO(body))


def _price_router(url, api_key=None):
    query = _query(url)
    ids = query.get("ids", [""])[0].split(",")
    out = {}
    if "bitcoin" in ids:
        out["bitcoin"] = PRICE_BTC
    if "ethereum" in ids:
        out["ethereum"] = PRICE_ETH
    if "bitcoin-cash" in ids:
        out["bitcoin-cash"] = {
            "cad": 450.0,
            "cad_market_cap": 9000000000,
            "cad_24h_change": 1.2,
        }
    if "uni" in ids:
        out["uni"] = {"cad": 2.5, "cad_market_cap": 100, "cad_24h_change": 0.5}
    return out


def _all_router(url, timeout=20, api_key=None):
    query = _query(url)
    if "/simple/price" in url:
        return _price_router(url, api_key)
    if "/search" in url:
        term = query.get("query", [""])[0]
        if term in ("btc", "bitcoin"):
            return SEARCH_BTC
        if term == "bitcoin cash":
            return {
                "coins": [
                    {
                        "id": "bitcoin-cash",
                        "name": "Bitcoin Cash",
                        "symbol": "BCH",
                        "market_cap_rank": 23,
                    }
                ],
                "rwas": [],
                "exchanges": [],
                "icos": [],
                "categories": [],
                "nfts": [],
            }
        if term == "uni":
            return {
                "coins": [
                    {"id": "universe", "name": "Universe", "symbol": "UNI", "market_cap_rank": 3},
                    {"id": "uni", "name": "Uni", "symbol": "UNIX", "market_cap_rank": 900},
                ],
                "rwas": [],
                "exchanges": [],
                "icos": [],
                "categories": [],
                "nfts": [],
            }
        return {"coins": [], "rwas": [], "exchanges": [], "icos": [], "categories": [], "nfts": []}
    if "/coins/markets" in url:
        return MARKETS_ROWS
    if "/coins/bitcoin" in url:
        return COIN_BTC
    if "/ping" in url:
        return {"gecko_says": "(V3) To the Moon!"}
    raise AssertionError(f"unexpected request: {url}")


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["crypto_detail", "crypto_markets", "crypto_price", "crypto_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "crypto"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: crypto-desk" in text
    assert "label: Crypto Desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/crypto-desk" in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "default_vs_currency:" in text and 'default: "cad"' in text
    assert "coingecko_api_key:" in text
    assert "request_timeout_seconds:" in text
    assert "api.coingecko.com/api/v3" in text
    assert "2027-01-02" in text
    assert "no telemetry" in text.lower()
    assert "not financial advice" in text.lower()
    assert "tags:" in text

    cli_names = {
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    }
    assert cli_names == {
        "crypto",
        "crypto status",
        "crypto price",
        "crypto markets",
        "crypto detail",
    }
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / ".gitignore").is_file()


# ── status ────────────────────────────────────────────────────────────────────


def test_status_source_modes_limits_and_caveats(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)

    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "crypto-desk"
    assert result["keyless"] is True
    assert result["api_key_configured"] is False
    assert result["api_key_source"] is None
    assert result["mode"] == "keyless"
    assert "CoinGecko" in result["source"]
    assert result["api_base"] == "https://api.coingecko.com/api/v3"
    assert result["docs_url"] == "https://docs.coingecko.com/"
    assert result["default_vs_currency"] == "cad"
    assert result["supported_vs_currencies"] == ["cad", "usd", "eur", "gbp"]
    assert result["timeout_seconds"] == 20
    assert result["limits"]["max_coins_per_price"] == 10
    assert result["limits"]["max_markets_limit"] == 25
    assert "5 calls/min" in result["rate_limits"]["keyless"]
    assert "shared" in result["rate_limits"]["keyless"].lower()
    assert "Retry-After" in result["rate_limits"]["keyless"]
    assert "x-cg-demo-api-key" in result["rate_limits"]["demo_key"]
    assert "coingecko.com" in result["attribution"]
    assert "not financial advice" in result["disclaimer"].lower()
    caveats = " ".join(result["caveats"]).lower()
    assert "not financial advice" in caveats
    assert "volatile" in caveats
    assert "delayed" in caveats
    assert "attribution" in caveats
    assert "5 calls/min" in caveats
    assert result["verified"] == "2027-01-02"
    notes = " ".join(result["verified_notes"])
    assert "/ping" in notes and "simple/price" in notes
    assert "coins/markets" in notes and "/search" in notes and "/coins/bitcoin" in notes
    assert "429" in notes and "retry-after: 60" in notes
    assert "coin not found" in notes
    assert any("urllib" in note for note in result["notes"])

    # Custom settings: currency, timeout clamps, demo key from settings.
    custom = store.status(
        _services(
            tmp_path,
            default_vs_currency="USD",
            coingecko_api_key="demo-secret-key-123",
            request_timeout_seconds=45,
        )
    )
    assert custom["default_vs_currency"] == "usd"
    assert custom["api_key_configured"] is True
    assert custom["api_key_source"] == "settings"
    assert custom["mode"] == "demo_key"
    assert custom["timeout_seconds"] == 45
    assert "demo-secret-key-123" not in json.dumps(custom)

    assert store.status(_services(tmp_path, request_timeout_seconds=999))["timeout_seconds"] == 120
    assert store.status(_services(tmp_path, request_timeout_seconds=1))["timeout_seconds"] == 5
    assert store.status(_services(tmp_path, request_timeout_seconds="bad"))["timeout_seconds"] == 20

    # Demo key from environment when settings are empty; settings win when both set.
    monkeypatch.setenv("COINGECKO_API_KEY", "env-demo-key")
    env_result = store.status(_services(tmp_path))
    assert env_result["api_key_configured"] is True
    assert env_result["api_key_source"] == "env"
    assert env_result["mode"] == "demo_key"
    assert "env-demo-key" not in json.dumps(env_result)
    both = store.status(_services(tmp_path, coingecko_api_key="setting-key"))
    assert both["api_key_source"] == "settings"

    with pytest.raises(store.CryptoError) as info:
        store.status(_services(tmp_path, default_vs_currency="jpy"))
    assert info.value.reason == "invalid_currency"


# ── transport ─────────────────────────────────────────────────────────────────


def test_fetch_json_request_headers_and_parsing(monkeypatch):
    store = submodule("store")
    calls = _patch_urlopen(
        monkeypatch,
        store,
        lambda request, timeout: FakeResponse('{"gecko_says":"(V3) To the Moon!"}'),
    )
    data = store.fetch_json("https://api.coingecko.com/api/v3/ping", 12)
    assert data == {"gecko_says": "(V3) To the Moon!"}
    call = calls[0]
    assert call["url"] == "https://api.coingecko.com/api/v3/ping"
    assert call["method"] == "GET"
    assert call["timeout"] == 12.0
    assert call["headers"]["user-agent"] == store.USER_AGENT
    assert call["headers"]["accept"] == "application/json"
    assert "x-cg-demo-api-key" not in call["headers"]

    # Demo key is sent only when supplied; blank keys are ignored.
    store.fetch_json("https://api.coingecko.com/api/v3/ping", api_key="demo-key")
    assert calls[1]["headers"]["x-cg-demo-api-key"] == "demo-key"
    store.fetch_json("https://api.coingecko.com/api/v3/ping", api_key="   ")
    assert "x-cg-demo-api-key" not in calls[2]["headers"]

    for bad in (
        "http://api.coingecko.com/api/v3/ping",
        "https://evil.example/api/v3/ping",
        "https://api.coingecko.com/api/v2/ping",
        "https://api.coingecko.com/api/v3",
        "https://user:pass@api.coingecko.com/api/v3/ping",
        "https://api.coingecko.com:444/api/v3/ping",
        "https://api.coingecko.com/api/v3/ping#frag",
        "not a url",
        "",
    ):
        with pytest.raises(store.CryptoError) as info:
            store.fetch_json(bad)
        assert info.value.reason == "invalid_url"
    assert len(calls) == 3


def test_fetch_json_http_errors(monkeypatch):
    store = submodule("store")
    url = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin"

    # 429 with Retry-After and CoinGecko's nested error shape (keyless).
    body = json.dumps(
        {"status": {"error_code": 429, "error_message": "You've exceeded the Rate Limit."}}
    ).encode()
    _patch_urlopen(
        monkeypatch,
        store,
        lambda request, timeout: _http_error(url, 429, body, {"Retry-After": "60"}),
    )
    with pytest.raises(store.CryptoError) as info:
        store.fetch_json(url)
    err = info.value
    assert err.reason == "rate_limited" and err.status == 429 and err.retry_after == 60
    assert "429" in str(err) and "60s" in str(err)
    assert "keyless" in str(err).lower() and "coingecko_api_key" in str(err)
    assert "You've exceeded the Rate Limit." in str(err)

    # 429 with demo key mentions the configured key quota and never echoes it.
    with pytest.raises(store.CryptoError) as info:
        store.fetch_json(url, api_key="demo-key")
    assert info.value.reason == "rate_limited"
    assert "Demo API key" in str(info.value)
    assert "demo-key" not in str(info.value)

    # 401/403 with key: unauthorized and actionable; key never leaked.
    _patch_urlopen(
        monkeypatch,
        store,
        lambda request, timeout: _http_error(
            url, 401, b'{"status":{"error_code":10010,"error_message":"key invalid"}}'
        ),
    )
    with pytest.raises(store.CryptoError) as info:
        store.fetch_json(url, api_key="super-secret")
    assert info.value.reason == "unauthorized" and info.value.status == 401
    assert "coingecko_api_key" in str(info.value)
    assert "super-secret" not in str(info.value)

    # 404, 400, 500 and body-less error map to expected reasons.
    cases = [
        (404, b'{"error":"coin not found"}', "not_found", "coin not found"),
        (400, b"", "invalid_request", "HTTP 400"),
        (500, b"gateway blew up", "http_error", "gateway blew up"),
    ]
    for status, raw, reason, needle in cases:
        _patch_urlopen(
            monkeypatch,
            store,
            lambda request, timeout, s=status, raw=raw: _http_error(url, s, raw),
        )
        with pytest.raises(store.CryptoError) as info:
            store.fetch_json(url)
        assert info.value.reason == reason and info.value.status == status
        assert needle in str(info.value)


def test_fetch_json_network_size_and_json_errors(monkeypatch):
    store = submodule("store")
    url = "https://api.coingecko.com/api/v3/ping"

    _patch_urlopen(
        monkeypatch,
        store,
        lambda request, timeout: urllib.error.URLError("dns failure"),
    )
    with pytest.raises(store.CryptoError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error" and "dns failure" in str(info.value)

    _patch_urlopen(monkeypatch, store, lambda request, timeout: TimeoutError("timed out"))
    with pytest.raises(store.CryptoError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    _patch_urlopen(monkeypatch, store, lambda request, timeout: FakeResponse(b"{not json"))
    with pytest.raises(store.CryptoError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"

    _patch_urlopen(monkeypatch, store, lambda request, timeout: FakeResponse(b"\xff\xfe"))
    with pytest.raises(store.CryptoError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"

    # Oversize response cap.
    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    _patch_urlopen(monkeypatch, store, lambda request, timeout: FakeResponse(b"0123456789"))
    with pytest.raises(store.CryptoError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"


def test_error_message_shapes():
    store = submodule("store")
    assert store._error_message(b"") == ""
    assert store._error_message(b"plain failure") == "plain failure"
    assert store._error_message(b'{"error":"coin not found"}') == "coin not found"
    assert (
        store._error_message(
            b'{"status":{"error_code":429,"error_message":"slow down"}}'
        )
        == "slow down"
    )
    assert store._error_message(b'{"detail":{"message":"nested"}}') == "nested"
    assert store._retry_after(None) is None
    assert store._retry_after("60") == 60
    assert store._retry_after("Wed, 21 Oct 2015 07:28:00 GMT") is None


# ── price ─────────────────────────────────────────────────────────────────────


def test_price_by_ids_normalizes_and_request(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("simple/price", lambda url, key: {"bitcoin": PRICE_BTC, "ethereum": PRICE_ETH})]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.price(_services(tmp_path), "bitcoin, ethereum, BITCOIN")
    assert result["ok"] is True and result["service"] == "price"
    assert result["currency"] == "cad" and result["count"] == 2
    assert [row["id"] for row in result["prices"]] == ["bitcoin", "ethereum"]
    assert result["prices"][0] == {
        "id": "bitcoin",
        "price": 63196,
        "currency": "cad",
        "change_24h_pct": -11.011379,
        "market_cap": 1271013918353.19,
    }
    assert "symbol" not in result["prices"][0] and "name" not in result["prices"][0]
    assert "last_updated" not in result["prices"][0]
    assert result["request_urls"] == [fake.calls[0]["url"]]
    assert "coingecko.com" in result["attribution"]
    assert "not financial advice" in result["disclaimer"].lower()

    call = fake.calls[0]
    query = _query(call["url"])
    assert call["url"].startswith("https://api.coingecko.com/api/v3/simple/price?")
    assert query["ids"] == ["bitcoin,ethereum"]
    assert query["vs_currencies"] == ["cad"]
    assert query["include_24hr_change"] == ["true"]
    assert query["include_market_cap"] == ["true"]
    assert call["timeout"] == 20 and call["api_key"] is None

    # Configured default currency and explicit override (list input accepted).
    usd = store.price(
        _services(tmp_path, default_vs_currency="USD", request_timeout_seconds=40),
        ["bitcoin"],
    )
    assert usd["currency"] == "usd"
    assert usd["prices"][0]["price"] == 47329
    assert usd["prices"][0]["change_24h_pct"] == -3.697578
    assert usd["prices"][0]["market_cap"] == 951888529421.86
    assert _query(fake.calls[-1]["url"])["vs_currencies"] == ["usd"]
    assert fake.calls[-1]["timeout"] == 40

    def eur_route(url, key):
        return {"bitcoin": {"eur": 44787, "eur_market_cap": 1000, "eur_24h_change": 2.0}}

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("simple/price", eur_route)]))
    eur = store.price(_services(tmp_path), "bitcoin", vs_currency="EUR")
    assert eur["currency"] == "eur"
    assert eur["prices"][0] == {
        "id": "bitcoin",
        "price": 44787,
        "currency": "eur",
        "change_24h_pct": 2.0,
        "market_cap": 1000,
    }

    # Missing optional fields are omitted, not fabricated.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("simple/price", lambda url, key: {"bitcoin": {"cad": 5}})],
        ),
    )
    sparse = store.price(_services(tmp_path), "bitcoin")
    assert sparse["prices"] == [{"id": "bitcoin", "price": 5, "currency": "cad"}]


def test_price_resolves_symbols_and_names_via_search(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("search", _all_router),
            ("simple/price", _all_router),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    # Symbol resolution: btc -> bitcoin (rank beats wrapped-bitcoin; exact symbol).
    result = store.price(_services(tmp_path), "btc")
    assert result["count"] == 1
    assert result["prices"][0] == {
        "id": "bitcoin",
        "symbol": "BTC",
        "name": "Bitcoin",
        "price": 63196,
        "currency": "cad",
        "change_24h_pct": -11.011379,
        "market_cap": 1271013918353.19,
    }
    assert len(fake.calls) == 3
    assert _query(fake.calls[0]["url"])["ids"] == ["btc"]
    assert _query(fake.calls[1]["url"])["query"] == ["btc"]
    assert fake.calls[1]["url"].startswith("https://api.coingecko.com/api/v3/search?")
    assert _query(fake.calls[2]["url"])["ids"] == ["bitcoin"]
    assert result["request_urls"] == [fake.calls[0]["url"], fake.calls[2]["url"]]

    # Multi-word name resolution: "Bitcoin Cash" -> bitcoin-cash.
    named = store.price(_services(tmp_path), "Bitcoin Cash")
    assert named["prices"][0] == {
        "id": "bitcoin-cash",
        "symbol": "BCH",
        "name": "Bitcoin Cash",
        "price": 450.0,
        "currency": "cad",
        "change_24h_pct": 1.2,
        "market_cap": 9000000000,
    }
    assert _query(fake.calls[3]["url"])["ids"] == ["bitcoin cash"]
    assert _query(fake.calls[4]["url"])["query"] == ["bitcoin cash"]
    assert _query(fake.calls[5]["url"])["ids"] == ["bitcoin-cash"]

    # Exact id match beats a better-ranked symbol match.
    state = {"price_calls": 0}

    def exact_route(url, key):
        if "/simple/price" in url:
            state["price_calls"] += 1
            if state["price_calls"] == 1:
                return {}
            return {"uni": {"cad": 2.5, "cad_market_cap": 100, "cad_24h_change": 0.5}}
        if "/search" in url:
            return {
                "coins": [
                    {"id": "universe", "name": "Universe", "symbol": "UNI", "market_cap_rank": 3},
                    {"id": "uni", "name": "Uni", "symbol": "UNIX", "market_cap_rank": 900},
                ],
                "rwas": [],
                "exchanges": [],
                "icos": [],
                "categories": [],
                "nfts": [],
            }
        raise AssertionError(url)

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("search", exact_route), ("simple/price", exact_route)]),
    )
    exact = store.price(_services(tmp_path), "uni")
    assert exact["prices"][0]["id"] == "uni"
    assert exact["prices"][0]["symbol"] == "UNIX"

    # Multiple symbols in one call are resolved then quoted in one extra request.
    multi = FakeFetcher(
        [
            ("search", _all_router),
            ("simple/price", _all_router),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", multi)
    both = store.price(_services(tmp_path), ["btc", "bitcoin cash"])
    assert [row["id"] for row in both["prices"]] == ["bitcoin", "bitcoin-cash"]
    assert _query(multi.calls[-1]["url"])["ids"] == ["bitcoin,bitcoin-cash"]
    assert len(multi.calls) == 4  # price, search btc, search cash, price both


def test_price_partial_unresolved_and_not_found(tmp_path, monkeypatch):
    store = submodule("store")

    def no_exact(url, key):
        if "/search" in url:
            return {
                "coins": [{"id": "not-it", "name": "Not It", "symbol": "NIT", "market_cap_rank": 99}],
                "rwas": [],
                "exchanges": [],
                "icos": [],
                "categories": [],
                "nfts": [],
            }
        return _price_router(url, key)

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("search", no_exact), ("simple/price", no_exact)]),
    )
    partial = store.price(_services(tmp_path), "bitcoin,nosuchcoin")
    assert partial["ok"] is True and partial["count"] == 1
    assert [row["id"] for row in partial["prices"]] == ["bitcoin"]
    assert partial["unresolved"] == ["nosuchcoin"]
    assert "nosuchcoin" in partial["note"]

    # All tokens unresolved -> not_found with unresolved detail.
    with pytest.raises(store.CryptoError) as info:
        store.price(_services(tmp_path), "zzzznotacoin")
    assert info.value.reason == "not_found"
    assert info.value.context.get("unresolved") == "zzzznotacoin"

    # Close search matches are surfaced as candidates when nothing matches exactly.
    def close_only(url, key):
        if "/search" in url:
            return SEARCH_BTC
        return {}

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("search", close_only), ("simple/price", close_only)]),
    )
    with pytest.raises(store.CryptoError) as info:
        store.price(_services(tmp_path), "bitcoins")
    assert info.value.reason == "not_found"
    assert info.value.context.get("unresolved") == "bitcoins"
    assert "bitcoin (BTC)" in info.value.context.get("candidates", "")
    assert "Closest matches" in str(info.value)

    # Search payload with the wrong shape is an invalid_response.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("search", lambda url, key: {"coins": "nope"}), ("simple/price", lambda url, key: {})]),
    )
    with pytest.raises(store.CryptoError) as info:
        store.price(_services(tmp_path), "btc")
    assert info.value.reason == "invalid_response"


def test_price_validation_and_payload_errors(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    bad_coins = [
        "",
        " , ",
        [],
        ["bitcoin", 5],
        5,
        None,
        "bad/coin",
        "bad\ncoin",
        ",".join(f"coin{i}" for i in range(11)),
        "x" * 81,
    ]
    for coins in bad_coins:
        with pytest.raises(store.CryptoError) as info:
            store.price(services, coins)
        assert info.value.reason == "invalid_coins", coins

    for currency in ("jpy", "cadx", 123, ""):
        with pytest.raises(store.CryptoError) as info:
            store.price(services, "bitcoin", vs_currency=currency)
        assert info.value.reason == "invalid_currency"

    with pytest.raises(store.CryptoError) as info:
        store.price(_services(tmp_path, default_vs_currency="nope"), "bitcoin")
    assert info.value.reason == "invalid_currency"

    bad_payloads = [
        [],
        "text",
        None,
        {"bitcoin": []},
        {"bitcoin": {"usd": 1}},
        {"bitcoin": {"cad": True, "cad_24h_change": 1}},
        {"bitcoin": {"cad": "63196"}},
        {"": {"cad": 1}},
    ]
    for payload in bad_payloads:
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("simple/price", lambda url, key, p=payload: p)]))
        with pytest.raises(store.CryptoError) as info:
            store.price(services, "bitcoin")
        assert info.value.reason == "invalid_response", payload

    # Non-numeric change/market cap are omitted while price stays valid.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (
                    "simple/price",
                    lambda url, key: {
                        "bitcoin": {"cad": 10, "cad_24h_change": "x", "cad_market_cap": None}
                    },
                )
            ]
        ),
    )
    sparse = store.price(services, "bitcoin")
    assert sparse["prices"] == [{"id": "bitcoin", "price": 10, "currency": "cad"}]


# ── markets ───────────────────────────────────────────────────────────────────


def test_markets_normalizes_and_parameters(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("coins/markets", lambda url, key: MARKETS_ROWS)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.markets(_services(tmp_path), limit=2)
    assert result["ok"] is True and result["service"] == "markets"
    assert result["currency"] == "cad" and result["count"] == 2
    assert result["markets"][0] == {
        "id": "bitcoin",
        "symbol": "BTC",
        "name": "Bitcoin",
        "price": 63196,
        "market_cap": 1271013918353,
        "rank": 1,
        "change_24h_pct": -11.01138,
        "volume_24h": 31072801538,
        "image": "https://coin-images.coingecko.com/coins/images/1/large/bitcoin.png?1696501400",
    }
    call = fake.calls[0]
    query = _query(call["url"])
    assert call["url"].startswith("https://api.coingecko.com/api/v3/coins/markets?")
    assert query["vs_currency"] == ["cad"]
    assert query["order"] == ["market_cap_desc"]
    assert query["per_page"] == ["2"]
    assert query["page"] == ["1"]
    assert query["price_change_percentage"] == ["24h"]
    assert call["timeout"] == 20 and call["api_key"] is None
    assert "coingecko.com" in result["attribution"]
    assert "not financial advice" in result["disclaimer"].lower()

    # Optional fields are omitted when the upstream row lacks them.
    full = store.markets(_services(tmp_path), vs_currency="USD", limit=3, page=2)
    assert full["currency"] == "usd" and full["count"] == 3
    assert full["markets"][2] == {
        "id": "solana",
        "symbol": "SOL",
        "name": "Solana",
        "price": 100.5,
    }
    q = _query(fake.calls[-1]["url"])
    assert q["vs_currency"] == ["usd"] and q["page"] == ["2"] and q["per_page"] == ["3"]

    # Default limit, configured currency, and max limit.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("coins/markets", lambda url, key: [])]),
    )
    empty = store.markets(_services(tmp_path, default_vs_currency="eur"))
    assert empty["count"] == 0 and empty["markets"] == [] and empty["currency"] == "eur"
    maxed = store.markets(_services(tmp_path), limit=25)
    assert maxed["count"] == 0  # payload empty; limit accepted
    # Verify per_page=25 even though the fake payload is empty.
    fake2 = FakeFetcher([("coins/markets", lambda url, key: [])])
    monkeypatch.setattr(store, "fetch_json", fake2)
    store.markets(_services(tmp_path), limit=25)
    assert _query(fake2.calls[0]["url"])["per_page"] == ["25"]


def test_markets_validation_and_payload_errors(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    for bad in (0, 26, -1, True, "10", 10.5):
        with pytest.raises(store.CryptoError) as info:
            store.markets(services, limit=bad)
        assert info.value.reason == "invalid_limit", bad
    for bad in (0, 11, -1, True, "1", 1.5):
        with pytest.raises(store.CryptoError) as info:
            store.markets(services, page=bad)
        assert info.value.reason == "invalid_page", bad
    with pytest.raises(store.CryptoError) as info:
        store.markets(services, vs_currency="jpy")
    assert info.value.reason == "invalid_currency"

    for payload in ({"error": "nope"}, None, [5], [{"id": "", "current_price": 1}], [{"id": "x", "current_price": True}], [{"id": "x"}]):
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("coins/markets", lambda url, key, p=payload: p)]))
        with pytest.raises(store.CryptoError) as info:
            store.markets(services)
        assert info.value.reason == "invalid_response", payload


# ── detail ────────────────────────────────────────────────────────────────────


def test_detail_normalizes_and_request(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("coins/bitcoin", lambda url, key: COIN_BTC)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.detail(_services(tmp_path), "Bitcoin", vs_currency="USD")
    assert result["ok"] is True and result["service"] == "detail"
    assert result["id"] == "bitcoin" and result["symbol"] == "BTC" and result["name"] == "Bitcoin"
    assert result["description_short"] == "Bitcoin is the first decentralized cryptocurrency."
    assert result["categories"] == [
        "Smart Contract Platform",
        "Proof of Work (PoW)",
        "Bitcoin Ecosystem",
    ]
    assert result["current_price"] == 47246 and result["currency"] == "usd"
    assert result["market_cap"] == 951000000000
    assert result["rank"] == 1
    assert result["circulating_supply"] == 20124390.625
    assert result["ath"] == 130000 and result["atl"] == 51.3
    assert result["homepage"] == "https://www.bitcoin.org"
    assert result["whitepaper"] == "https://bitcoin.org/bitcoin.pdf"
    assert result["last_updated"] == "2027-01-02T18:05:56.000Z"
    assert "coingecko.com" in result["attribution"]
    assert "not financial advice" in result["disclaimer"].lower()

    call = fake.calls[0]
    query = _query(call["url"])
    assert call["url"].startswith("https://api.coingecko.com/api/v3/coins/bitcoin?")
    assert query == {
        "localization": ["false"],
        "tickers": ["false"],
        "market_data": ["true"],
        "community_data": ["false"],
        "developer_data": ["false"],
    }

    # Default currency cad and uppercase id normalization.
    cad = store.detail(_services(tmp_path), "BITCOIN")
    assert cad["currency"] == "cad"
    assert cad["current_price"] == 63085 and cad["market_cap"] == 1270000000000
    assert cad["ath"] == 175909 and cad["atl"] == 69.81
    assert _query(fake.calls[-1]["url"]) == query

    # Minimal payload: optional fields omitted, currency still reported.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("coins/minimal", lambda url, key: {"id": "minimal", "symbol": "min", "name": "Minimal"})]),
    )
    minimal = store.detail(_services(tmp_path), "minimal")
    for key in (
        "description_short",
        "categories",
        "current_price",
        "market_cap",
        "rank",
        "circulating_supply",
        "ath",
        "atl",
        "homepage",
        "whitepaper",
        "last_updated",
    ):
        assert key not in minimal, key
    assert minimal["id"] == "minimal" and minimal["symbol"] == "MIN" and minimal["currency"] == "cad"

    # Long HTML description is stripped and clipped; >20 categories are capped.
    long_desc = "<p>" + ("word &amp; " * 120) + "</p>"
    many_cats = [f"Category {i}" for i in range(25)]
    payload = {
        "id": "long",
        "symbol": "lng",
        "name": "Long",
        "description": {"en": long_desc},
        "categories": many_cats,
        "links": {"homepage": [], "whitepaper": ""},
        "market_data": {"market_cap_rank": 7, "circulating_supply": 0},
    }
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("coins/long", lambda url, key: payload)]))
    long_result = store.detail(_services(tmp_path), "long")
    assert len(long_result["description_short"]) <= 400
    assert long_result["description_short"].endswith("…")
    assert "<" not in long_result["description_short"] and "&amp;" not in long_result["description_short"]
    assert long_result["description_short"].startswith("word & word")
    assert len(long_result["categories"]) == 20
    assert long_result["rank"] == 7
    assert long_result["circulating_supply"] == 0
    assert "homepage" not in long_result and "whitepaper" not in long_result


def test_detail_validation_and_payload_errors(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)
    for bad in ("", "   ", "bit coin", "bit/coin", "-bitcoin", "a" * 101, 5, None):
        with pytest.raises(store.CryptoError) as info:
            store.detail(services, bad)
        assert info.value.reason == "invalid_coin_id", bad

    for bad_currency in ("jpy", 1, ""):
        with pytest.raises(store.CryptoError) as info:
            store.detail(services, "bitcoin", vs_currency=bad_currency)
        assert info.value.reason == "invalid_currency"

    for payload in ([], "x", None, {"symbol": "btc", "name": "No id"}):
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("coins/bitcoin", lambda url, key, p=payload: p)]))
        with pytest.raises(store.CryptoError) as info:
            store.detail(services, "bitcoin")
        assert info.value.reason == "invalid_response", payload

    # Upstream 404 propagates as not_found.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (
                    "coins/missing",
                    store.CryptoError("CoinGecko request failed (HTTP 404): coin not found", reason="not_found", status=404),
                )
            ]
        ),
    )
    with pytest.raises(store.CryptoError) as info:
        store.detail(services, "missing")
    assert info.value.reason == "not_found" and info.value.status == 404


# ── tools through TestHost ────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", _all_router)

    with _host(tmp_path) as host:
        status = host.call_tool("crypto_status", {})
        assert status["plugin"] == "crypto-desk" and status["mode"] == "keyless"

        prices = host.call_tool("crypto_price", {"coins": "bitcoin"})
        assert prices["count"] == 1 and prices["prices"][0]["price"] == 63196

        resolved = host.call_tool("crypto_price", {"coins": "btc", "vs_currency": "usd"})
        assert resolved["prices"][0]["id"] == "bitcoin"
        assert resolved["prices"][0]["symbol"] == "BTC"
        assert resolved["prices"][0]["price"] == 47329

        markets = host.call_tool("crypto_markets", {"limit": 2})
        assert markets["count"] == 2 and markets["markets"][0]["symbol"] == "BTC"

        detail = host.call_tool("crypto_detail", {"coin": "bitcoin"})
        assert detail["current_price"] == 63085 and detail["homepage"] == "https://www.bitcoin.org"

        bad_currency = host.call_tool("crypto_price", {"coins": "bitcoin", "vs_currency": "jpy"})
        assert isinstance(bad_currency, ToolError)
        assert bad_currency.details == {"reason": "invalid_currency"}

        bad_coins = host.call_tool("crypto_price", {"coins": ""})
        assert isinstance(bad_coins, ToolError) and bad_coins.details["reason"] == "invalid_coins"

        bad_limit = host.call_tool("crypto_markets", {"limit": 26})
        assert isinstance(bad_limit, ToolError) and bad_limit.details["reason"] == "invalid_limit"

        bad_page = host.call_tool("crypto_markets", {"page": 11})
        assert isinstance(bad_page, ToolError) and bad_page.details["reason"] == "invalid_page"

        bad_detail = host.call_tool("crypto_detail", {"coin": "not a coin"})
        assert isinstance(bad_detail, ToolError) and bad_detail.details["reason"] == "invalid_coin_id"

        missing = host.call_tool("crypto_price", {"coins": "zzzznotacoin"})
        assert isinstance(missing, ToolError) and missing.details["reason"] == "not_found"
        assert missing.details["unresolved"] == "zzzznotacoin"

        # Rate-limit errors carry retry_after into ToolError details.
        def limited(url, timeout=20, api_key=None):
            raise store.CryptoError(
                "CoinGecko keyless rate limit reached (HTTP 429; retry after 60s)",
                reason="rate_limited",
                status=429,
                retry_after=60,
            )

        monkeypatch.setattr(store, "fetch_json", limited)
        limited_result = host.call_tool("crypto_price", {"coins": "bitcoin"})
        assert isinstance(limited_result, ToolError)
        assert limited_result.details == {
            "reason": "rate_limited",
            "status": 429,
            "retry_after": 60,
        }
        assert "60s" in limited_result.message

        # Argument validation is handled by the host before the handler runs.
        with pytest.raises(ArgumentError):
            host.call_tool("crypto_price", {})
        with pytest.raises(ArgumentError):
            host.call_tool("crypto_price", {"coins": 5})
        with pytest.raises(ArgumentError):
            host.call_tool("crypto_markets", {"limit": "10"})
        with pytest.raises(ArgumentError):
            host.call_tool("crypto_detail", {"coin": "bitcoin", "bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("crypto_status", {"bogus": True})


def test_tool_handlers_return_toolerror_for_errors(tmp_path, monkeypatch):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)

    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            store.CryptoError("slow down", reason="rate_limited", status=429, retry_after=30)
        ),
    )
    error = tools.handle_price(services, tools.PriceParams(coins="bitcoin"))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "rate_limited", "status": 429, "retry_after": 30}
    mk = tools.handle_markets(services, tools.MarketsParams())
    assert isinstance(mk, ToolError) and mk.details["reason"] == "rate_limited"
    dt = tools.handle_detail(services, tools.DetailParams(coin="bitcoin"))
    assert isinstance(dt, ToolError) and dt.details["reason"] == "rate_limited"

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_price(services, tools.PriceParams(coins="bitcoin")),
        tools.handle_markets(services, tools.MarketsParams()),
        tools.handle_detail(services, tools.DetailParams(coin="bitcoin")),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    invalid_currency = tools.handle_status(_services(tmp_path, default_vs_currency="jpy"))
    assert isinstance(invalid_currency, ToolError)
    assert invalid_currency.details["reason"] == "invalid_currency"

    monkeypatch.setattr(tools, "_status", boom)
    status_error = tools.handle_status(services)
    assert isinstance(status_error, ToolError)
    assert status_error.details["reason"] == "internal_error"


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_failures(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("simple/price", _all_router), ("search", _all_router),
                        ("coins/markets", _all_router), ("coins/bitcoin", _all_router)])
    monkeypatch.setattr(store, "fetch_json", fake)

    with _host(tmp_path) as host:
        root = host.run_command("crypto")
        assert root.status == 0
        assert "eva crypto status" in root.text
        assert "not financial advice" in root.text.lower()

        status_text = host.run_command("crypto status")
        assert status_text.status == 0
        assert "Crypto Desk 0.1.0" in status_text.text
        assert "keyless" in status_text.text.lower()
        assert "CoinGecko" in status_text.text

        status_json = host.run_command("crypto status", ["--json"])
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "crypto-desk" and payload["mode"] == "keyless"

        price_text = host.run_command("crypto price", ["bitcoin"])
        assert price_text.status == 0
        assert "bitcoin: 63,196 CAD" in price_text.text
        assert "24h -11.01%" in price_text.text
        assert "CoinGecko" in price_text.text

        price_json = host.run_command("crypto price", ["bitcoin", "--currency", "USD", "--json"])
        assert json.loads(price_json.text)["prices"][0]["price"] == 47329

        resolved_text = host.run_command("crypto price", ["btc"])
        assert "bitcoin (BTC / Bitcoin): 63,196 CAD" in resolved_text.text

        markets_text = host.run_command("crypto markets", ["--limit", "2"])
        assert markets_text.status == 0
        assert "#1" in markets_text.text and "bitcoin (BTC)" in markets_text.text
        assert "24h -11.01%" in markets_text.text

        markets_json = host.run_command("crypto markets", ["--currency", "usd", "--limit", "2", "--json"])
        assert json.loads(markets_json.text)["currency"] == "usd"

        detail_text = host.run_command("crypto detail", ["bitcoin"])
        assert detail_text.status == 0
        assert "Bitcoin (BTC) — id bitcoin" in detail_text.text
        assert "Price: 63,085 CAD" in detail_text.text
        assert "Homepage: https://www.bitcoin.org" in detail_text.text
        assert "Description: Bitcoin is the first decentralized cryptocurrency." in detail_text.text

        detail_json = host.run_command("crypto detail", ["bitcoin", "--currency", "usd", "--json"])
        assert json.loads(detail_json.text)["current_price"] == 47246

        # Failures exit 1 with a leading ✗.
        bad_detail = host.run_command("crypto detail", ["not a coin"])
        assert bad_detail.status == 1 and bad_detail.text.startswith("✗")
        bad_markets = host.run_command("crypto markets", ["--limit", "99"])
        assert bad_markets.status == 1 and bad_markets.text.startswith("✗")
        bad_price = host.run_command("crypto price", ["bad/coin"])
        assert bad_price.status == 1 and bad_price.text.startswith("✗")

        # Unexpected exceptions stay inside the CLI boundary.
        cli_module = submodule("cli")
        monkeypatch.setattr(
            cli_module,
            "price",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("kaboom")),
        )
        unexpected = host.run_command("crypto price", ["bitcoin"])
        assert unexpected.status == 1
        assert unexpected.text.startswith("✗ unexpected price error (RuntimeError): kaboom")


def test_cli_demo_key_configuration(tmp_path, monkeypatch):
    load_package()
    store = submodule("store")
    keyed = FakeFetcher([("api/v3", _all_router)])
    monkeypatch.setattr(store, "fetch_json", keyed)
    with _host(tmp_path, coingecko_api_key="demo-secret-key") as host:
        status_json = host.run_command("crypto status", ["--json"])
        assert json.loads(status_json.text)["mode"] == "demo_key"
        assert "demo-secret-key" not in status_json.text

        price_json = host.run_command("crypto price", ["bitcoin", "--json"])
        assert json.loads(price_json.text)["count"] == 1
        assert all(call["api_key"] == "demo-secret-key" for call in keyed.calls)
