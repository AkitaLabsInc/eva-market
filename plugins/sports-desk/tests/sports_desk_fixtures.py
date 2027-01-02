"""Shared fixtures for the Sports Desk offline tests."""
from __future__ import annotations


def make_event(
    *,
    event_id: str = "401873160",
    date_str: str = "2027-01-02T21:30Z",
    state: str = "pre",
    completed: bool = False,
    description: str = "Scheduled",
    detail: str = "Sat, January 2nd at 4:30 PM EST",
    short_detail: str = "1/2 - 4:30 PM EST",
    home_score: int = 0,
    away_score: int = 0,
):
    status_block = {
        "clock": 0.0,
        "displayClock": "0:00",
        "period": 0,
        "type": {
            "id": "1",
            "name": "STATUS_SCHEDULED",
            "state": state,
            "completed": completed,
            "description": description,
            "detail": detail,
            "shortDetail": short_detail,
        },
    }
    return {
        "id": event_id,
        "date": date_str,
        "name": "Washington Commanders at Jacksonville Jaguars",
        "shortName": "WSH @ JAX",
        "status": status_block,
        "competitions": [
            {
                "id": event_id,
                "date": date_str,
                "venue": {"fullName": "EverBank Stadium", "address": {"city": "Jacksonville"}},
                "competitors": [
                    {
                        "id": "30",
                        "homeAway": "home",
                        "score": home_score,
                        "team": {
                            "id": "30",
                            "location": "Jacksonville",
                            "name": "Jaguars",
                            "abbreviation": "JAX",
                            "displayName": "Jacksonville Jaguars",
                        },
                    },
                    {
                        "id": "28",
                        "homeAway": "away",
                        "score": away_score,
                        "team": {
                            "id": "28",
                            "location": "Washington",
                            "name": "Commanders",
                            "abbreviation": "WSH",
                            "displayName": "Washington Commanders",
                        },
                    },
                ],
                "status": status_block,
            }
        ],
    }


NFL_EVENT = make_event()

NFL_STANDINGS = {
    "season": {"year": 2026, "displayName": "2026"},
    "children": [
        {
            "name": "American Football Conference",
            "abbreviation": "AFC",
            "isConference": True,
            "standings": {
                "id": "0",
                "name": "overall",
                "entries": [
                    {
                        "team": {"id": "2", "displayName": "Buffalo Bills", "abbreviation": "BUF"},
                        "stats": [
                            {"name": "wins", "displayValue": "13"},
                            {"name": "losses", "displayValue": "2"},
                            {"name": "playoffSeed", "displayValue": "1"},
                        ],
                    }
                ],
            },
        },
        {
            "name": "National Football Conference",
            "abbreviation": "NFC",
            "isConference": True,
            "standings": {
                "id": "0",
                "name": "overall",
                "entries": [
                    {
                        "team": {
                            "id": "24",
                            "displayName": "San Francisco 49ers",
                            "abbreviation": "SF",
                        },
                        "stats": [
                            {"name": "wins", "displayValue": "12"},
                            {"name": "losses", "displayValue": "3"},
                        ],
                    }
                ],
            },
        },
    ],
}

F1_STANDINGS = {
    "children": [
        {
            "name": "Driver Standings",
            "abbreviation": "Driver",
            "standings": {
                "entries": [
                    {
                        "athlete": {
                            "id": "5829",
                            "displayName": "Kimi Antonelli",
                            "abbreviation": "ANT",
                        },
                        "stats": [
                            {"name": "rank", "displayValue": "1"},
                            {"name": "championshipPts", "displayValue": "442"},
                        ],
                    }
                ]
            },
        },
        {
            "name": "Constructor Standings",
            "abbreviation": "constructor",
            "standings": {
                "entries": [
                    {
                        "team": {"id": "106893", "displayName": "Mercedes", "abbreviation": "LP"},
                        "stats": [
                            {"name": "rank", "displayValue": "1"},
                            {"name": "points", "displayValue": "736"},
                        ],
                    }
                ]
            },
        },
    ],
}

NFL_TEAMS = {
    "sports": [
        {
            "id": "20",
            "name": "Football",
            "slug": "football",
            "leagues": [
                {
                    "id": "28",
                    "name": "National Football League",
                    "abbreviation": "NFL",
                    "season": {"year": 2026},
                    "teams": [
                        {
                            "team": {
                                "id": "22",
                                "displayName": "Arizona Cardinals",
                                "abbreviation": "ARI",
                                "location": "Arizona",
                                "name": "Cardinals",
                                "nickname": "Cardinals",
                                "slug": "arizona-cardinals",
                            }
                        }
                    ],
                }
            ],
        }
    ]
}

MLB_SCHEDULE = {
    "dates": [
        {
            "date": "2026-07-04",
            "totalGames": 1,
            "games": [
                {
                    "gamePk": 822716,
                    "gameDate": "2026-07-04T15:05:00Z",
                    "officialDate": "2026-07-04",
                    "status": {
                        "abstractGameState": "Final",
                        "detailedState": "Final",
                        "statusCode": "F",
                    },
                    "teams": {
                        "away": {
                            "team": {"id": 134, "name": "Pittsburgh Pirates", "abbreviation": "PIT"},
                            "score": 7,
                        },
                        "home": {
                            "team": {"id": 20, "name": "Washington Nationals", "abbreviation": "WSH"},
                            "score": 1,
                        },
                    },
                    "venue": {"id": 3309, "name": "Nationals Park"},
                }
            ],
        }
    ]
}

MLB_TEAMS = {
    "teams": [
        {
            "id": 133,
            "name": "Athletics",
            "abbreviation": "ATH",
            "locationName": "Sacramento",
            "teamName": "Athletics",
            "league": {"id": 103, "name": "American League"},
            "division": {"id": 200, "name": "American League West"},
            "active": True,
        }
    ]
}

MLB_STANDINGS = {
    "records": [
        {
            "division": {"id": 201, "name": "American League East", "abbreviation": "ALE"},
            "teamRecords": [
                {
                    "team": {"id": 139, "name": "Tampa Bay Rays", "abbreviation": "TB"},
                    "wins": 98,
                    "losses": 64,
                    "winningPercentage": ".605",
                    "gamesBack": "-",
                    "divisionRank": "1",
                    "leagueRank": "2",
                    "sportRank": "3",
                    "streak": {"streakCode": "L1"},
                    "runsScored": 760,
                    "runsAllowed": 620,
                    "runDifferential": 140,
                }
            ],
        }
    ]
}

NHL_SCOREBOARD = {
    "focusedDate": "2027-01-02",
    "gamesByDate": [
        {"date": "2026-12-30", "games": [{"id": 2026020601, "gameState": "FUT"}]},
        {
            "date": "2027-01-02",
            "games": [
                {
                    "id": 2026020656,
                    "gameDate": "2027-01-02",
                    "startTimeUTC": "2027-01-02T18:00:00Z",
                    "gameState": "FUT",
                    "gameScheduleState": "OK",
                    "awayTeam": {
                        "id": 8,
                        "abbrev": "MTL",
                        "commonName": {"default": "Canadiens"},
                        "name": {"default": "Montréal Canadiens"},
                    },
                    "homeTeam": {
                        "id": 13,
                        "abbrev": "FLA",
                        "commonName": {"default": "Panthers"},
                        "name": {"default": "Florida Panthers"},
                    },
                    "venue": {"default": "Amerant Bank Arena"},
                }
            ],
        },
    ],
}

NHL_STANDINGS = {
    "standingsDateTimeUtc": "2027-01-02T14:01:00Z",
    "standings": [
        {
            "conferenceAbbrev": "E",
            "divisionAbbrev": "M",
            "divisionName": {"default": "Metropolitan"},
            "teamAbbrev": {"default": "CAR"},
            "teamCommonName": {"default": "Hurricanes"},
            "teamName": {"default": "Carolina Hurricanes"},
            "points": 65,
            "wins": 31,
            "losses": 6,
            "otLosses": 3,
            "gamesPlayed": 40,
            "goalFor": 169,
            "goalAgainst": 88,
            "goalDifferential": 81,
            "divisionSequence": 1,
            "conferenceSequence": 1,
            "leagueSequence": 1,
            "wildcardSequence": 0,
            "streakCode": "W",
            "l10Wins": 8,
            "l10Losses": 2,
            "l10OtLosses": 0,
        }
    ],
}


class FakeFetcher:
    """Route fetches by URL fragment; raises on unexpected URLs."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, *, headers=None, body=None, timeout=20):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "body": body,
                "timeout": timeout,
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


def services_for(tmp_path, *, settings=None):
    from hermes_sdk.testing import FakeServices

    return FakeServices(profile_home=tmp_path, settings=settings or {}).to_services()
