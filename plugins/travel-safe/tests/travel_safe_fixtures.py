"""Shared offline fixtures and helpers for the travel-safe tests."""
from __future__ import annotations

import copy

from hermes_sdk.testing import FakeServices

# 2027-01-02T18:00:00Z
NOW = 1_798_912_800
NOW_ISO = "2027-01-02T18:00:00Z"

ADVICE_URL = "https://www.gov.uk/api/content/foreign-travel-advice"


def country_url(slug: str) -> str:
    return f"{ADVICE_URL}/{slug}"


def _child(slug: str, title: str, name: str, synonyms=None, updated="2026-12-01T10:00:00Z"):
    return {
        "api_path": f"/api/content/foreign-travel-advice/{slug}",
        "api_url": country_url(slug),
        "base_path": f"/foreign-travel-advice/{slug}",
        "content_id": "00000000-0000-0000-0000-000000000000",
        "document_type": "travel_advice",
        "public_updated_at": updated,
        "title": title,
        "web_url": f"https://www.gov.uk/foreign-travel-advice/{slug}",
        "details": {
            "country": {"name": name, "slug": slug, "synonyms": list(synonyms or [])},
            "change_description": "Updated information.",
        },
    }


# Live GOV.UK index shape (links.children), trimmed to a representative set.
INDEX_PAYLOAD = {
    "base_path": "/foreign-travel-advice",
    "title": "Foreign travel advice",
    "description": "Get advice and warnings about travel abroad.",
    "document_type": "travel_advice_index",
    "links": {
        "children": [
            _child(
                "usa",
                "USA travel advice",
                "USA",
                ["United States", "America", "Florida"],
                "2026-11-20T19:57:12Z",
            ),
            _child("france", "France travel advice", "France", ["Paris"], "2026-12-18T16:35:32Z"),
            _child(
                "north-korea",
                "Korea, DPR (North Korea) travel advice ",
                "North Korea",
                [],
                "2025-12-10T13:22:30Z",
            ),
            _child("south-korea", "South Korea travel advice", "South Korea", [], "2026-12-09T10:33:38Z"),
            _child(
                "united-arab-emirates",
                "United Arab Emirates travel advice",
                "United Arab Emirates",
                ["UAE", "Dubai", "Abu Dhabi"],
                "2026-10-01T08:00:00Z",
            ),
            _child(
                "naoero",
                "Naoero travel advice ",
                "Nauru",
                [],
                "2026-09-01T08:00:00Z",
            ),
            _child(
                "cote-d-ivoire",
                "Côte d'Ivoire travel advice",
                "Côte d'Ivoire",
                ["Ivory Coast", "Cote d'Ivoire"],
                "2026-11-09T16:16:31Z",
            ),
            {"bad": "row without base_path or country"},
        ]
    },
}

FRANCE_PAYLOAD = {
    "base_path": "/foreign-travel-advice/france",
    "title": "France travel advice",
    "description": "FCDO travel advice for France.",
    "document_type": "travel_advice",
    "schema_name": "travel_advice",
    "public_updated_at": "2026-12-18T16:35:32+00:00",
    "details": {
        "alert_status": [],
        "change_description": "Updated information about EES EU-Schengen entry requirements ('Entry requirements' page).",
        "country": {"name": "France", "slug": "france", "synonyms": ["Paris", "Corsica"]},
        "reviewed_at": "2026-12-18T16:35:32Z",
        "updated_at": "2026-12-18T16:35:32Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": (
                    '<div role="note"><p>Your travel insurance could be invalidated if you '
                    'travel against advice from the <abbr title="Foreign, Commonwealth &amp; '
                    'Development Office">FCDO</abbr>.</p></div>\n'
                    "<h2>Demonstrations</h2>\n"
                    "<p>There is an increased likelihood of demonstrations in Paris &amp; "
                    "other cities. Stay alert &amp; follow local advice.</p>\n"
                    '<p>See <a href="https://example.test/latest">the latest guidance</a>.</p>'
                ),
            },
            {
                "slug": "entry-requirements",
                "title": "Entry requirements",
                "body": (
                    "<p>This information is for people travelling on a full ‘British citizen’ "
                    "passport.</p><ul><li>Passport validity</li><li>Visa rules</li></ul>"
                    "<script>alert('tracking')</script>"
                ),
            },
            {
                "slug": "safety-and-security",
                "title": "Safety and security",
                "body": (
                    "<h2>Terrorism</h2>"
                    "<p>Demonstrations can take place with little or no warning. Stay alert.</p>"
                    "<p>Local sea conditions can be dangerous. Most beaches have lifeguards and "
                    "flag warning systems. Follow local warnings.</p>"
                ),
            },
            {
                "slug": "health",
                "title": "Health",
                "body": "<p>Before you travel check that your destination can provide the healthcare you may need.</p>",
            },
            {
                "slug": "getting-help",
                "title": "Getting help",
                "body": "<p>The FCDO cannot provide tailored advice for individual trips.</p>",
            },
        ],
    },
}

RUSSIA_PAYLOAD = {
    "base_path": "/foreign-travel-advice/russia",
    "title": "Russia travel advice",
    "public_updated_at": "2026-12-01T11:34:15Z",
    "document_type": "travel_advice",
    "details": {
        "alert_status": ["avoid_all_travel_to_whole_country"],
        "change_description": "Updated information on security and entry requirements.",
        "country": {"name": "Russia", "slug": "russia", "synonyms": []},
        "reviewed_at": "2026-12-01T11:34:15Z",
        "updated_at": "2026-12-01T11:34:15Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": (
                    '<div role="note" aria-label="Warning" class="application-notice help-notice">'
                    "<p>Your travel insurance could be invalidated if you travel against advice "
                    'from the <abbr title="Foreign, Commonwealth &amp; Development Office">FCDO</abbr>.</p>'
                    "</div>\n"
                    '<h2 id="fcdo-advises-against-all-travel-to-russia">'
                    '<abbr title="Foreign, Commonwealth &amp; Development Office">FCDO</abbr> '
                    "advises against all travel to Russia</h2>\n"
                    "<p><abbr title=\"Foreign, Commonwealth &amp; Development Office\">FCDO</abbr> "
                    "advises against all travel to Russia due to the risks and threats from its "
                    "continuing invasion of Ukraine, including:</p>\n"
                    "<ul><li>security incidents, such as drone attacks, and Russian air defence "
                    "activity</li><li>lack of flights to return to the UK</li></ul>\n"
                    "<p>There is an increased risk of British nationals being detained in Russia.</p>"
                ),
            },
            {
                "slug": "entry-requirements",
                "title": "Entry requirements",
                "body": "<p>Visas are required.</p>",
            },
            {
                "slug": "safety-and-security",
                "title": "Safety and security",
                "body": (
                    "<p>The situation remains unpredictable and could escalate without warning.</p>\n"
                    "<p>Photography is illegal at any military, secure or official sites. There "
                    "may not be warning signs in locations where photography is banned.</p>\n"
                    '<p>Security precautions do not make it safe to travel to areas where '
                    '<abbr title="Foreign, Commonwealth &amp; Development Office">FCDO</abbr> '
                    "advises against travel.</p>"
                ),
            },
            {"slug": "health", "title": "Health", "body": "<p>Check your travel insurance.</p>"},
            {
                "slug": "getting-help",
                "title": "Getting help",
                "body": "<p>Consular support is limited.</p>",
            },
        ],
    },
}

USA_PAYLOAD = {
    "base_path": "/foreign-travel-advice/usa",
    "title": "USA travel advice",
    "public_updated_at": "2026-11-20T19:57:12Z",
    "document_type": "travel_advice",
    "details": {
        "alert_status": [],
        "change_description": "Updated information on entry requirements.",
        "country": {"name": "USA", "slug": "usa", "synonyms": ["United States", "America"]},
        "reviewed_at": "2026-11-20T19:57:12Z",
        "updated_at": "2026-11-20T19:57:12Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": "<p>Take out comprehensive travel insurance before travelling to the USA.</p>",
            },
            {
                "slug": "safety-and-security",
                "title": "Safety and security",
                "body": "<p>Follow local advice during severe weather.</p>",
            },
        ],
    },
}

UAE_PAYLOAD = {
    "base_path": "/foreign-travel-advice/united-arab-emirates",
    "title": "United Arab Emirates travel advice",
    "details": {
        "alert_status": [],
        "country": {
            "name": "United Arab Emirates",
            "slug": "united-arab-emirates",
            "synonyms": ["UAE", "Dubai"],
        },
        "updated_at": "2026-10-01T08:00:00Z",
        "reviewed_at": "2026-10-01T08:00:00Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": "<p>Check your passport is valid for at least 6 months.</p>",
            },
            {
                "slug": "safety-and-security",
                "title": "Safety and security",
                "body": "<p>Respect local laws and customs.</p>",
            },
        ],
    },
}

NORTH_KOREA_PAYLOAD = {
    "base_path": "/foreign-travel-advice/north-korea",
    "title": "Korea, DPR (North Korea) travel advice",
    "details": {
        "alert_status": [],
        "country": {"name": "North Korea", "slug": "north-korea", "synonyms": []},
        "updated_at": "2025-12-10T13:22:30Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": "<p>Entry is restricted for most travellers.</p>",
            }
        ],
    },
}

SOUTH_KOREA_PAYLOAD = {
    "base_path": "/foreign-travel-advice/south-korea",
    "title": "South Korea travel advice",
    "details": {
        "alert_status": [],
        "country": {"name": "South Korea", "slug": "south-korea", "synonyms": []},
        "updated_at": "2026-12-09T10:33:38Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": "<p>Check entry requirements before travel.</p>",
            }
        ],
    },
}

ICELAND_PAYLOAD = {
    "base_path": "/foreign-travel-advice/iceland",
    "title": "Iceland travel advice",
    "details": {
        "alert_status": [],
        "country": {"name": "Iceland", "slug": "iceland", "synonyms": []},
        "updated_at": "2026-11-01T09:00:00Z",
        "reviewed_at": "2026-11-01T09:00:00Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": "<p>Take out comprehensive travel insurance.</p>",
            },
            {
                "slug": "safety-and-security",
                "title": "Safety and security",
                "body": (
                    "<p>Do not attempt to walk on newly solidified lava as the surface crust can "
                    "break without warning.</p>"
                    "<p>Check the Icelandic Met Office for alerts.</p>"
                ),
            },
            {"slug": "health", "title": "Health", "body": "<p>Healthcare is good.</p>"},
        ],
    },
}

QUIET_PAYLOAD = {
    "base_path": "/foreign-travel-advice/quietland",
    "title": "Quietland travel advice",
    "details": {
        "alert_status": [],
        "country": {"name": "Quietland", "slug": "quietland", "synonyms": []},
        "updated_at": "2026-08-01T12:00:00Z",
        "reviewed_at": "2026-08-01T12:00:00Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": "<p>Take out comprehensive travel insurance and carry a copy of your passport.</p>",
            },
            {
                "slug": "safety-and-security",
                "title": "Safety and security",
                "body": "<p>Petty crime can occur in busy areas. Keep valuables out of sight.</p>",
            },
            {
                "slug": "entry-requirements",
                "title": "Entry requirements",
                "body": "<p>A passport is required.</p>",
            },
        ],
    },
}

_LONG_BODY = (
    "<p>" + ("Background information about the region. " * 20) + "</p>"
    "<p>"
    + ("context " * 70)
    + "FCDO advises against all travel to Longland because of active conflict. "
    + ("further details " * 60)
    + "</p>"
)

LONG_PAYLOAD = {
    "base_path": "/foreign-travel-advice/longland",
    "title": "Longland travel advice",
    "details": {
        "alert_status": ["avoid_all_travel_to_whole_country"],
        "country": {"name": "Longland", "slug": "longland", "synonyms": []},
        "updated_at": "2026-12-20T10:00:00Z",
        "parts": [
            {
                "slug": "warnings-and-insurance",
                "title": "Warnings and insurance",
                "body": "<p>FCDO advises against all travel to Longland.</p>",
            },
            {
                "slug": "safety-and-security",
                "title": "Safety and security",
                "body": _LONG_BODY,
            },
        ],
    },
}


def _many_warnings_payload() -> dict:
    safety_paragraphs = "".join(
        f"<p>Incident {index} can happen without warning in the region.</p>"
        for index in range(1, 13)
    )
    return {
        "base_path": "/foreign-travel-advice/manyland",
        "title": "Manyland travel advice",
        "details": {
            "alert_status": [],
            "country": {"name": "Manyland", "slug": "manyland", "synonyms": []},
            "updated_at": "2026-12-20T10:00:00Z",
            "parts": [
                {
                    "slug": "warnings-and-insurance",
                    "title": "Warnings and insurance",
                    "body": (
                        "<p>FCDO advises against all travel to Manyland.</p>"
                        "<p>FCDO advises against all but essential travel to the coast.</p>"
                    ),
                },
                {
                    "slug": "safety-and-security",
                    "title": "Safety and security",
                    "body": safety_paragraphs,
                },
            ],
        },
    }


MANY_WARNINGS_PAYLOAD = _many_warnings_payload()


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
            import json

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
