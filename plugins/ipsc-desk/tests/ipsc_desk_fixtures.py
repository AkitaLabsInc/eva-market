"""Shared offline fixtures and helpers for the ipsc-desk tests."""
from __future__ import annotations

import copy
import json

import pytest
from hermes_sdk.testing import FakeServices

# 2027-01-15T08:00:00Z
NOW = 1_800_000_000


@pytest.fixture(autouse=True)
def _no_proxy_env(monkeypatch):
    """Keep tests deterministic regardless of host proxy settings."""
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)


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


WP_POSTS_PAYLOAD = [
    {
        "id": 6747,
        "date": "2027-01-01T08:00:28",
        "date_gmt": "2027-01-01T13:00:28",
        "link": "https://www.ipsc.org/2027-ipsc-anti-doping-rules-published/",
        "title": {"rendered": "2027 IPSC Anti-Doping Rules Published"},
        "excerpt": {
            "rendered": "<p><div class=\"et_pb_row et_pb_row_empty\">\n\n</div> "
            "IPSC Anti-Doping Rules (January 1, 2027 Version) are now available "
            "for distribution [&hellip;]</p>\n"
        },
    },
    {
        "id": 6697,
        "date": "2026-11-25T10:07:59",
        "date_gmt": "2026-11-25T15:07:59",
        "link": "https://www.ipsc.org/ipscstore-blackfriday-2026/",
        "title": {"rendered": "The IPSC Store BLACK FRIDAY has been officially begun!"},
        "excerpt": {"rendered": "<p>The&nbsp;IPSCStore&nbsp;BLACK&nbsp;FRIDAY&#8217;s deals.</p>"},
    },
    {"id": 1, "title": {"rendered": "Missing link post"}},
    "junk",
]
WP_POSTS_JSON = json.dumps(WP_POSTS_PAYLOAD)

WP_PAGES_PAYLOAD = [
    {
        "id": 342,
        "date": "2019-03-15T12:53:42",
        "link": "https://www.ipsc.org/ipsc-rules/rules-faqs/",
        "title": {"rendered": "Rules FAQs"},
        "excerpt": {
            "rendered": "<p>RULES FAQs Handgun Divisions Open Division &hellip; "
            "See Appendix D1 in the IPSC Handgun Rulebook.</p>"
        },
    },
    {
        "id": 1304,
        "date": "2019-08-28T21:49:06",
        "link": "https://www.ipsc.org/so-handgun/",
        "title": {"rendered": "S&#038;O: Handgun"},
        "excerpt": {"rendered": "<p>Safety and orientation for new shooters.</p>"},
    },
    {"id": 9, "title": {"rendered": "No link"}},
]
WP_PAGES_JSON = json.dumps(WP_PAGES_PAYLOAD)

LEGACY_RESULTS_2026_HTML = """<!doctype html>
<html><head><title>IPSC :: Match Results</title></head><body>
<div id="text">
  <p>Match results may be submitted by one of two methods.</p>
  <table border="0">
    <tr><th nowrap>Date</th><th>Level</th><th align="left">Match</th></tr>
    <tr><td nowrap>2026-12-19</td><td align="center">III</td>
        <td><a href="matchResult.php?ref=E01313725">6&deg;christmas Match,
        Italy</a></td></tr>
    <tr><td nowrap>2026-12-18</td><td align="center">III</td>
        <td><a href="matchResult.php?ref=E81211840">Ulmer M&uuml;nster Cup, Germany</a></td></tr>
    <tr><td nowrap>not-a-date</td><td align="center">III</td>
        <td><a href="matchResult.php?ref=E00000001">Skipped row</a></td></tr>
    <tr><td nowrap>2026-12-17</td><td align="center">III</td>
        <td><a href="https://evil.example/matchResult.php?ref=E999">Bad host</a></td></tr>
    <tr><td nowrap>2026-12-16</td><td align="center">III</td>
        <td><a href="matchResult.php?ref=bad ref!">Bad ref</a></td></tr>
  </table>
  <p>Match results are available for the following years:</p>
  <ul>
    <li><A HREF="indexnew.php?year=2027">2027</A>
    <li><A HREF="indexnew.php?year=2026">2026</A>
    <li><A HREF="indexnew.php?year=2025">2025</A>
  </ul>
</div>
</body></html>
"""

LEGACY_RESULTS_2027_EMPTY_HTML = """<!doctype html>
<html><head><title>IPSC :: Match Results</title></head><body>
<div id="text">
  <p>Match results may be submitted by one of two methods.</p>
  <br /><br />
  <center><b>No results have been posted yet.</b></center>
  <br /><br />
  <p>Match results are available for the following years:</p>
  <ul>
    <li><A HREF="indexnew.php?year=2027">2027</A>
    <li><A HREF="indexnew.php?year=2026">2026</A>
  </ul>
</div>
</body></html>
"""

LEGACY_RESULTS_CHANGED_HTML = """<!doctype html>
<html><head><title>IPSC :: Match Results</title></head><body>
<div id="text"><p>Something completely different.</p></div>
</body></html>
"""

CALENDAR_CARD_A = """<a class="match-card" href="/match/smedjans-gk-jan-2027" style="--disc: #2563EB">
  <div class="mc-date" aria-hidden="true">
    <span class="mc-day">3</span>
    <span class="mc-mon">Jan</span>
  </div>
  <div class="mc-body">
    <div class="mc-badges">
      <span class="badge badge-level lvl-1">Level I</span>
      <span class="badge badge-disc" style="--disc: #2563EB">Handgun</span>
      <span class="chip chip-open"><span class="dot"></span>Registration open</span>
    </div>
    <h3 class="mc-title">Smedjans GK JAN</h3>
    <p class="mc-loc"><span class="mc-where"><span class="flag-svg" role="img" aria-label="SE"></span>
      <span class="mc-place">Eskilstuna, Sweden</span></span></p>
    <p class="mc-meta">min 28 rds</p>
    <p class="mc-deadline is-urgent">Registration closes tomorrow</p>
  </div>
</a>"""

CALENDAR_CARD_B = """<a class="match-card" href="/match/prospectors-2027" style="--disc: #2563EB">
  <div class="mc-date" aria-hidden="true">
    <span class="mc-day is-range">5&ndash;6</span>
    <span class="mc-mon">Jun</span>
  </div>
  <div class="mc-body">
    <div class="mc-badges">
      <span class="badge badge-level lvl-3">Level III</span>
      <span class="badge badge-disc">PCC</span>
      <span class="badge badge-disc">Handgun</span>
    </div>
    <h3 class="mc-title">The Prospectors Payday</h3>
    <p class="mc-loc"><span class="mc-where"><span class="flag-svg" role="img" aria-label="CA"></span>
      <span class="mc-place">Cherryville, Canada</span></span></p>
    <p class="mc-meta">14 stages &middot; min 272 rds</p>
  </div>
</a>"""

CALENDAR_CARD_C = """<a class="match-card" href="https://ipsc-calendar.com/match/midwestern-shotgun-2027" style="--disc: #D97706">
  <div class="mc-date" aria-hidden="true">
    <span class="mc-day">29</span>
    <span class="mc-mon">Jul</span>
    <span class="mc-year">&ndash; 1 Aug</span>
  </div>
  <div class="mc-body">
    <div class="mc-badges">
      <span class="badge badge-level lvl-3">Level III</span>
      <span class="badge badge-disc">Shotgun</span>
    </div>
    <h3 class="mc-title">2027 Midwestern USA IPSC Shotgun Championship</h3>
    <p class="mc-loc"><span class="mc-place">Forest Lake, United States</span></p>
  </div>
</a>"""

CALENDAR_CARD_D = """<a class="match-card" href="/match/winter-postal-2026">
  <div class="mc-date" aria-hidden="true">
    <span class="mc-day">1</span>
    <span class="mc-mon">Oct</span>
    <span class="mc-year">&ndash; 28 Feb</span>
  </div>
  <div class="mc-body">
    <div class="mc-badges">
      <span class="badge badge-level lvl-1">Level I</span>
      <span class="badge badge-disc">Shotgun</span>
      <span class="chip chip-closed">Registration closed</span>
    </div>
    <h3 class="mc-title">NTSA TBT Shorts Winter Postal League</h3>
    <p class="mc-loc"><span class="mc-place">UK, United Kingdom</span></p>
  </div>
</a>"""

CALENDAR_PAGE1_HTML = (
    """<!doctype html>
<html><head><title>IPSC Matches in Canada 2027 &mdash; Upcoming Schedule | IPSC Calendar</title></head><body>
<main id="main"><div class="container">
  <div class="page-title-row">
    <h1>IPSC Matches 2027 &mdash; Upcoming Schedule</h1>
    <p class="result-count"><strong>30</strong> upcoming matches in Canada</p>
  </div>"""
    + CALENDAR_CARD_A
    + CALENDAR_CARD_B
    + """  <nav class="pagination" aria-label="Pages">
    <span class="page-btn is-current" aria-current="page">1</span>
    <a class="page-btn" href="?country=CA&amp;page=2">2</a>
    <a class="page-btn" href="?country=CA&amp;page=2" rel="next" aria-label="Next page">→</a>
  </nav>
</div></main></body></html>"""
)

CALENDAR_PAGE2_HTML = (
    """<!doctype html>
<html><head><title>IPSC Matches in Canada 2027 &mdash; Page 2 | IPSC Calendar</title></head><body>
<main id="main"><div class="container">
  <p class="result-count"><strong>30</strong> upcoming matches in Canada</p>"""
    + CALENDAR_CARD_C
    + CALENDAR_CARD_D
    + """  <nav class="pagination" aria-label="Pages">
    <span class="page-btn is-current" aria-current="page">2</span>
  </nav>
</div></main></body></html>"""
)

CALENDAR_EMPTY_HTML = """<!doctype html>
<html><head><title>Search: zzzz — IPSC Matches 2027 — Upcoming Schedule | IPSC Calendar</title></head><body>
<main id="main"><div class="container">
  <p class="result-count"><strong>0</strong> upcoming matches in Canada</p>
  <div class="empty-state">
    <h3>No matches found</h3>
    <p>Nothing matches these filters.</p>
  </div>
</div></main></body></html>
"""

CALENDAR_CHANGED_HTML = """<!doctype html>
<html><head><title>IPSC Calendar</title></head><body><main><p>New layout.</p></main></body></html>
"""
