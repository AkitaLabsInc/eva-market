"""Shared offline fixtures and helpers for the launch-desk tests."""
from __future__ import annotations

import copy
import json

from hermes_sdk.testing import FakeServices

# 2027-01-15T08:00:00Z
NOW = 1_800_000_000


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


LAUNCH_ID_1 = "c277ebf9-3ce3-49d6-b212-2f350a2b89ee"
LAUNCH_ID_2 = "935c53f8-218c-425f-9644-6d083e9aa2fc"
LAUNCH_ID_3 = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"

UPCOMING_RESULT_1 = {
    "id": LAUNCH_ID_1,
    "url": f"https://ll.thespacedevs.com/2.3.0/launches/{LAUNCH_ID_1}/",
    "name": "Falcon 9 Block 5 | Amazon Leo (LF-05)",
    "slug": "falcon-9-block-5-amazon-leo-lf-05",
    "status": {
        "id": 1,
        "name": "Go for Launch",
        "abbrev": "Go",
        "description": "Current T-0 confirmed by official or reliable sources.",
    },
    "last_updated": "2026-12-31T18:03:25Z",
    "net": "2027-01-07T23:59:00Z",
    "net_precision": {"id": 1, "name": "Minute", "abbrev": "MIN"},
    "window_start": "2027-01-07T23:59:00Z",
    "window_end": "2027-01-08T04:10:00Z",
    "launch_service_provider": {
        "id": 121,
        "name": "SpaceX",
        "abbrev": "SpX",
        "type": {"name": "Commercial"},
        "country": [
            {
                "name": "United States of America",
                "alpha_2_code": "US",
                "alpha_3_code": "USA",
            }
        ],
    },
    "rocket": {
        "id": 9048,
        "configuration": {
            "id": 164,
            "name": "Falcon 9",
            "full_name": "Falcon 9 Block 5",
            "variant": "Block 5",
            "families": [{"name": "Falcon"}, {"name": "Falcon 9"}],
            "manufacturer": {"name": "SpaceX"},
        },
    },
    "pad": {
        "id": 80,
        "name": "Space Launch Complex 40",
        "latitude": 28.56194122,
        "longitude": -80.57735736,
        "country": {
            "name": "United States of America",
            "alpha_2_code": "US",
            "alpha_3_code": "USA",
        },
        "location": {"name": "Cape Canaveral SFS, FL, USA", "timezone_name": "America/New_York"},
    },
    "mission": {
        "id": 7643,
        "name": "Amazon Leo (LF-05)",
        "type": "Communications",
        "description": (
            "Amazon Leo, formerly known as Project Kuiper, is a mega constellation of "
            "satellites in Low Earth Orbit designed to offer broadband internet access. "
            "This launch will carry 24 satellites to orbit. "
            + ("Detailed mission background text. " * 8)
        ),
        "orbit": {"name": "Low Earth Orbit", "abbrev": "LEO"},
    },
    "image": {
        "image_url": "https://thespacedevs-prod.nyc3.digitaloceanspaces.com/media/images/falcon_9.jpg",
        "thumbnail_url": "https://thespacedevs-prod.nyc3.digitaloceanspaces.com/media/images/falcon_9_thumb.jpg",
    },
    "infographic": None,
    "webcast_live": False,
    "program": [{"id": 27, "name": "Amazon Leo"}],
}

UPCOMING_RESULT_2 = {
    "id": LAUNCH_ID_2,
    "name": "Vega-C | IRIDE 1",
    "net": "2027-01-10T09:00:00Z",
    "status": {"name": "Go for Launch", "abbrev": "Go", "description": "Go."},
    "launch_service_provider": {
        "name": "Arianespace",
        "abbrev": "Ariane",
        "country": [{"name": "France", "alpha_2_code": "FR", "alpha_3_code": "FRA"}],
    },
    "rocket": {"configuration": {"name": "Vega-C", "full_name": "Vega-C"}},
    "pad": {
        "name": "Ariane Launch Area 1 (ELV)",
        "country": {"name": "French Guiana", "alpha_2_code": "GF", "alpha_3_code": "GUF"},
        "location": {"name": "Guiana Space Centre, French Guiana"},
    },
    "mission": {
        "name": "IRIDE 1",
        "type": "Earth Science",
        "description": "First dedicated launch for the IRIDE constellation.",
        "orbit": {"name": "Low Earth Orbit"},
    },
    "vid_urls": [
        {"priority": 10, "source": "x.com", "url": "https://x.com/i/broadcasts/abc"},
        {
            "priority": 1,
            "source": "youtube.com",
            "url": "https://www.youtube.com/watch?v=abc123",
        },
    ],
    "webcast_live": True,
}

UPCOMING_RESULT_3 = {
    "id": LAUNCH_ID_3,
    "name": "Long March 5B | Satellite",
    "net": "2027-01-12T05:30:00Z",
    "status": {"name": "To Be Confirmed", "abbrev": "TBC"},
    "launch_service_provider": {
        "name": "China Aerospace Science and Technology Corporation",
        "abbrev": "CASC",
        "country": [{"name": "China", "alpha_2_code": "CN", "alpha_3_code": "CHN"}],
    },
    "rocket": {"configuration": {"full_name": "Long March 5B"}},
    "pad": {
        "name": "101",
        "country": {"name": "China", "alpha_2_code": "CN", "alpha_3_code": "CHN"},
        "location": {"name": "Wenchang Space Launch Site, Hainan, China"},
    },
    "mission": {"name": "Satellite", "type": "Communications", "description": None},
}

UPCOMING_PAYLOAD = {
    "count": 495,
    "next": "https://ll.thespacedevs.com/2.3.0/launches/upcoming/?format=json&limit=10&offset=10",
    "previous": None,
    "results": [
        UPCOMING_RESULT_1,
        UPCOMING_RESULT_2,
        UPCOMING_RESULT_3,
        {"id": "", "name": "broken no id"},
        "junk",
    ],
}

DETAIL_PAYLOAD = copy.deepcopy(UPCOMING_RESULT_1)
DETAIL_PAYLOAD.update(
    {
        "vid_urls": [
            {
                "priority": 10,
                "source": "x.com",
                "publisher": "SpaceX",
                "title": "LF-05 Mission",
                "url": "https://x.com/i/broadcasts/2ReNZvEprgWVBZ",
            },
            {
                "priority": 1,
                "source": "youtube.com",
                "publisher": "The Space Devs",
                "title": "SpaceX Amazon Leo (LF-05)",
                "url": "https://www.youtube.com/watch?v=example01",
            },
        ],
        "info_urls": [
            {"priority": 10, "source": "spacex.com", "url": "https://www.spacex.com/launches/lf-05"}
        ],
        "infographic": None,
        "failreason": "",
        "probability": None,
        "weather_concerns": None,
        "launch_designator": None,
        "mission": {
            "name": "Amazon Leo (LF-05)",
            "type": "Communications",
            "description": (
                "Amazon Leo, formerly known as Project Kuiper, is a mega constellation.\r\n\r\n"
                "This launch will carry 24 satellites to orbit."
            ),
            "orbit": {"name": "Low Earth Orbit", "abbrev": "LEO"},
            "vid_urls": [],
        },
    }
)

PREVIOUS_PAYLOAD = {
    "count": 7722,
    "results": [
        {
            "id": "912a8aee-8fc2-47b4-81a5-040fa0e0a36f",
            "name": "Vega-C | IRIDE 1",
            "net": "2026-12-28T09:44:25Z",
            "status": {"name": "Launch Successful", "abbrev": "Success"},
            "launch_service_provider": {"name": "Avio S.p.A", "abbrev": "Avio"},
            "rocket": {"configuration": {"full_name": "Vega-C"}},
            "pad": {
                "name": "Ariane Launch Area 1 (ELV)",
                "country": {"name": "French Guiana", "alpha_2_code": "GF", "alpha_3_code": "GUF"},
                "location": {"name": "Guiana Space Centre, French Guiana"},
            },
            "mission": {"name": "IRIDE 1", "type": "Earth Science", "description": "IRIDE."},
            "last_updated": "2026-12-28T10:00:00Z",
        },
        {
            "id": "5aa3575e-f3ff-48ec-969f-e7e4c669f866",
            "name": "Electron | The Fast And The Curious",
            "net": "2026-12-27T13:56:00Z",
            "status": {"name": "Launch Successful", "abbrev": "Success"},
            "launch_service_provider": {
                "name": "Rocket Lab",
                "abbrev": "RL",
                "country": [{"name": "New Zealand", "alpha_2_code": "NZ", "alpha_3_code": "NZL"}],
            },
            "rocket": {"configuration": {"full_name": "Electron"}},
            "pad": {
                "name": "Rocket Lab LC-1B",
                "country": {"name": "New Zealand", "alpha_2_code": "NZ", "alpha_3_code": "NZL"},
                "location": {"name": "Mahia Peninsula, New Zealand"},
            },
            "mission": {"name": "The Fast And The Curious", "type": "Technology"},
        },
        {"name": "missing id"},
    ],
}
