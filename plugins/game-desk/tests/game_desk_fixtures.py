"""Shared offline fixtures and helpers for the game-desk tests."""
from __future__ import annotations

import copy
import json

import pytest
from hermes_sdk.testing import FakeServices

# 2027-01-15T08:00:00Z
NOW = 1_800_000_000
SECRET = "steam-secret-key-value"
ENV_SECRET = "steam-env-secret-value"


@pytest.fixture(autouse=True)
def _clean_keys(monkeypatch):
    """Keep tests deterministic regardless of the host environment."""
    monkeypatch.delenv("STEAM_API_KEY", raising=False)


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    """Build an injected fetcher from ``[(url_fragment, payload_or_callable), ...]``."""
    calls = []

    def fetch(url, headers):
        calls.append({"url": url, "headers": headers})
        for fragment, payload in routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    return payload(url)
                return copy.deepcopy(payload)
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class FakeResponse:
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


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


STEAM_SEARCH_PAYLOAD = {
    "total": 12,
    "items": [
        {
            "type": "app",
            "name": "Portal 2",
            "id": 620,
            "price": {"currency": "CAD", "initial": 1249, "final": 249},
            "tiny_image": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/tiny.jpg",
            "metascore": "95",
            "platforms": {"windows": True, "mac": False, "linux": True},
        },
        {
            "type": "app",
            "name": "Dota 2",
            "id": 570,
            "tiny_image": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/570/tiny.jpg",
            "platforms": {"windows": True, "mac": True, "linux": True},
        },
        {
            "type": "package",
            "name": "Portal Bundle",
            "id": 12345,
            "price": {"currency": "CAD", "initial": 2999, "final": 2999},
        },
        {"type": "app", "name": "", "id": 999},
        {"type": "app", "name": "Bad id", "id": 0},
        "junk",
    ],
}

STEAM_DETAIL_PAID_PAYLOAD = {
    "620": {
        "success": True,
        "data": {
            "type": "game",
            "name": "Portal 2",
            "steam_appid": 620,
            "short_description": 'The &quot;Perpetual Testing Initiative&quot; expanded.',
            "developers": ["Valve"],
            "publishers": ["Valve"],
            "release_date": {"coming_soon": False, "date": "18 Apr, 2011"},
            "price_overview": {
                "currency": "CAD",
                "initial": 1249,
                "final": 249,
                "discount_percent": 80,
                "initial_formatted": "CDN$ 12.49",
                "final_formatted": "CDN$ 2.49",
            },
            "is_free": False,
            "genres": [
                {"id": "1", "description": "Action"},
                {"id": "25", "description": "Adventure"},
            ],
            "categories": [
                {"id": 2, "description": "Single-player"},
                {"id": 1, "description": "Multi-player"},
                {"id": 9, "description": "Co-op"},
            ],
            "metacritic": {
                "score": 95,
                "url": "https://www.metacritic.com/game/pc/portal-2",
            },
            "platforms": {"windows": True, "mac": False, "linux": True},
            "header_image": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/header.jpg",
            "website": "https://www.valvesoftware.com",
        },
    }
}

STEAM_DETAIL_FREE_PAYLOAD = {
    "570": {
        "success": True,
        "data": {
            "type": "game",
            "name": "Dota 2",
            "short_description": "Free to play.",
            "developers": ["Valve"],
            "publishers": ["Valve"],
            "release_date": {"coming_soon": False, "date": "9 Jul, 2013"},
            "is_free": True,
            "genres": [{"id": "1", "description": "Action"}],
            "categories": [{"id": 1, "description": "Multi-player"}],
            "platforms": {"windows": True, "mac": True, "linux": True},
            "header_image": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/570/header.jpg",
        },
    }
}

STEAM_DETAIL_NOPRICE_PAYLOAD = {
    "999": {
        "success": True,
        "data": {
            "type": "game",
            "name": "Region Locked Title",
            "short_description": "Not sold here.",
            "is_free": False,
            "platforms": {"windows": True, "mac": False, "linux": False},
        },
    }
}

STEAM_DETAIL_NOT_FOUND_PAYLOAD = {"999999999": {"success": False}}

STEAM_FEATURED_PAYLOAD = {
    "specials": {
        "id": 1086940,
        "name": "Specials",
        "items": [
            {
                "id": 1086940,
                "type": 0,
                "name": "Baldur's Gate 3",
                "discounted": True,
                "discount_percent": 35,
                "original_price": 7999,
                "final_price": 5199,
                "currency": "CAD",
                "discount_expiration": 1799085600,
                "header_image": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/1086940/header.jpg",
            },
            {
                "id": 730,
                "name": "Counter-Strike 2",
                "discounted": True,
                "discount_percent": 50,
                "original_price": 1999,
                "final_price": 999,
                "currency": "CAD",
            },
            {"id": 0, "name": "Broken"},
            "junk",
        ],
    },
    "top_sellers": {"items": []},
    "status": 1,
}

EPIC_PAYLOAD = {
    "data": {
        "Catalog": {
            "searchStore": {
                "elements": [
                    {
                        "title": "Control Ultimate Edition",
                        "id": "epic-control-id",
                        "productSlug": "control-ultimate-edition",
                        "urlSlug": "control-ultimate-edition",
                        "offerType": "BASE_GAME",
                        "status": "ACTIVE",
                        "price": {
                            "totalPrice": {
                                "discountPrice": 0,
                                "originalPrice": 5999,
                                "currencyCode": "CAD",
                                "currencyInfo": {"decimals": 2},
                            }
                        },
                        "promotions": {
                            "promotionalOffers": [
                                {
                                    "promotionalOffers": [
                                        {
                                            "startDate": "2027-01-01T16:00:00.000Z",
                                            "endDate": "2027-01-20T16:00:00.000Z",
                                            "discountSetting": {
                                                "discountType": "PERCENTAGE",
                                                "discountPercentage": 0,
                                            },
                                        }
                                    ]
                                }
                            ],
                            "upcomingPromotionalOffers": [],
                        },
                    },
                    {
                        "title": "Next Week Mystery",
                        "id": "epic-next-id",
                        "productSlug": "next-week-mystery",
                        "price": {
                            "totalPrice": {
                                "discountPrice": 0,
                                "originalPrice": 2999,
                                "currencyCode": "CAD",
                            }
                        },
                        "promotions": {
                            "promotionalOffers": [],
                            "upcomingPromotionalOffers": [
                                {
                                    "promotionalOffers": [
                                        {
                                            "startDate": "2027-01-22T16:00:00.000Z",
                                            "endDate": "2027-02-01T16:00:00.000Z",
                                            "discountSetting": {"discountPercentage": 0},
                                        }
                                    ]
                                }
                            ],
                        },
                    },
                    {
                        "title": "Half Off Game",
                        "id": "epic-half-id",
                        "productSlug": "half-off-game",
                        "price": {
                            "totalPrice": {
                                "discountPrice": 1999,
                                "originalPrice": 3999,
                                "currencyCode": "CAD",
                            }
                        },
                        "promotions": {
                            "promotionalOffers": [
                                {
                                    "promotionalOffers": [
                                        {
                                            "startDate": "2027-01-01T16:00:00.000Z",
                                            "endDate": "2027-01-20T16:00:00.000Z",
                                            "discountSetting": {"discountPercentage": 50},
                                        }
                                    ]
                                }
                            ]
                        },
                    },
                    {
                        "title": "Expired Freebie",
                        "id": "epic-old-id",
                        "productSlug": "expired-freebie",
                        "price": {
                            "totalPrice": {
                                "discountPrice": 0,
                                "originalPrice": 999,
                                "currencyCode": "CAD",
                            }
                        },
                        "promotions": {
                            "promotionalOffers": [
                                {
                                    "promotionalOffers": [
                                        {
                                            "startDate": "2026-12-01T16:00:00.000Z",
                                            "endDate": "2026-12-25T16:00:00.000Z",
                                            "discountSetting": {"discountPercentage": 0},
                                        }
                                    ]
                                }
                            ]
                        },
                    },
                    "junk",
                ]
            }
        }
    }
}

STEAM_NEWS_PAYLOAD = {
    "appnews": {
        "appid": 620,
        "count": 803,
        "newsitems": [
            {
                "gid": "1851095567592641",
                "title": "Portal 2 matchmaking update",
                "url": "https://steamstore-a.akamaihd.net/news/externalpost/PC Gamer/1851095567592641",
                "contents": (
                    "<p>Valve disabled &quot;Find a Friend&quot; matchmaking.</p>"
                    " <a href=\"https://example.invalid/more\">Read more.</a>"
                ),
                "feedlabel": "PC Gamer",
                "date": 1796755024,
                "appid": 620,
            },
            {"gid": "2", "title": "", "contents": "missing title"},
            "junk",
        ],
    }
}

STEAM_NEWS_EMPTY_PAYLOAD = {}

STEAM_PLAYERS_PAYLOAD = {"response": {"player_count": 4028, "result": 1}}
STEAM_PLAYERS_NONE_PAYLOAD = {"response": {"result": 42}}
