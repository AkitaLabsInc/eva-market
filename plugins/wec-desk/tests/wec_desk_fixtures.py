"""Shared offline fixtures and helpers for the wec-desk tests."""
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


WEC_HOME_HTML = """<!doctype html>
<html><head><title>FIAWEC</title></head><body>
<nav class="main-nav">
  <div class="season-overview">
    <a class="season-selector" href="/en/season/2026">PREVIOUS SEASONS</a>
    <div class="season-content">
      <div><a href="/en/race/qatar-1812km-2027">
        <span class="flag:QA"></span>
        <span>QAT</span>
        <div><strong>27</strong><small>Mar</small></div>
      </a></div>
      <div><a href="https://www.fiawec.com/en/race/6-hours-of-imola-2027">
        <span class="flag:IT"></span>
        <span>ITA</span>
        <div><strong>11</strong><small>Apr</small></div>
      </a></div>
      <div><a href="/en/race/24-hours-of-le-mans-2027">
        <span class="flag:FR"></span>
        <span>FRA</span>
        <div><strong>12</strong><small>Jun</small></div>
      </a></div>
    </div>
  </div>
  <a href="/en/race/calendar/5043">Add to my calendar</a>
  <a href="/en/race/6-hours-of-silverstone-2027">Race info</a>
</nav>
<a href="/en/race/qatar-1812km-2027" class="next-race"><span>Qatar 1812km</span></a>
</body></html>
"""

WEC_NEWS_PAGE1_HTML = """<!doctype html>
<html><head><title>FIAWEC</title></head><body>
<main>
  <div class="block-news">
    <a href="https://www.fiawec.com/en/news/hypercar-season-review-toyota-returns-to-the-top/14003">
      <img src="x.jpg" alt="Hypercar Season Review"/>
    </a>
    <a href="https://www.fiawec.com/en/news/hypercar-season-review-toyota-returns-to-the-top/14003" class="d-block h3">
        Hypercar Season Review: Toyota returns to the top
    </a>
    <div class="card-news">
      <a href="/en/news/lmgt3-season-review-corvette-curtails-porsche-s-reign/14002"><img src="y.jpg"/></a>
      <a href="/en/news/?tags%5B%5D=LMGT3">LMGT3</a>
      <a href="https://www.fiawec.com/en/news/lmgt3-season-review-corvette-curtails-porsche-s-reign/14002">LMGT3 Season Review: Corvette curtails Porsche&#8217;s reign</a>
    </div>
    <div class="card-news">
      <a href="https://www.fiawec.com/en/news/team-wrt-rings-the-changes-with-new-look-84-bmw-line-up/14001">Team WRT rings the changes with new-look #84 BMW line-up</a>
      <a href="https://www.fiawec.com/en/news/team-wrt-rings-the-changes-with-new-look-84-bmw-line-up/14001"><img src="z.jpg"/></a>
    </div>
    <a href="/en/news/?page=2">See more</a>
  </div>
</main>
</body></html>
"""

WEC_NEWS_PAGE2_HTML = """<!doctype html>
<html><head><title>FIAWEC</title></head><body>
<main>
  <a href="https://www.fiawec.com/en/news/ford-unveils-gt41-as-america-s-race-team-vows-to-go-like-hell/13979">Ford unveils GT41 as America&#8217;s race team vows to go like hell</a>
  <a href="/en/news/ferrari-prolongs-pier-guidi-contract-as-prancing-horse-plots-fightback/13978">Ferrari prolongs Pier Guidi contract as Prancing Horse plots fightback</a>
  <a href="/en/news/?page=3">See more</a>
</main>
</body></html>
"""

WEC_RACE_HTML = """<!doctype html>
<html><head>
<title>Qatar 1812km 2027: Schedule, News &amp; Start List | FIA WEC</title>
<meta name="description" content="Qatar&#x20;1812km&#x20;2027&#x20;at&#x20;Lusail&#x20;International&#x20;Circuit,&#x20;March&#x20;23&#x2013;27.&#x20;Schedule,&#x20;entry&#x20;list,&#x20;news&#x20;and&#x20;how&#x20;to&#x20;watch&#x20;the&#x20;FIA&#x20;WEC.">
<meta property="og:description" content="Qatar 1812km 2027 at Lusail International Circuit, March 23-27.">
<script type="application/ld+json">{
  "@context": "https://schema.org",
  "@type": "BreadcrumbList",
  "itemListElement": []
}</script>
<script type="application/ld+json">{
  "@context": "https://schema.org",
  "@type": "SportsEvent",
  "@id": "https://www.fiawec.com/en/race/qatar-1812km-2027",
  "name": "WEC Qatar 1812km 2027",
  "startDate": "2027-03-23T12:00:00+01:00",
  "endDate": "2027-03-27T12:00:00+01:00",
  "location": {"@type": "City", "name": "Lusail International Circuit", "address": "Doha, QAT"},
  "subEvent": [
    {"@type": "SportsEvent", "name": "Free Practice 1 - Qatar 1812km", "startDate": "2027-03-25T00:00:00+01:00"},
    {"@type": "SportsEvent", "name": "Hyperpole - HYPERCAR - Qatar 1812km", "startDate": "2027-03-26T18:00:00+01:00"}
  ]
}</script>
<script>window.x = "not json";</script>
</head><body>
<main>
  <h1 class="ff-headings"><span class="d-block"></span><span class="d-block">Qatar 1812km</span></h1>
  <div class="text-uppercase fw-bold text-primary fs-7 fs-lg-5 mb-6">From 25 to 27 March 2027</div>
</main>
</body></html>
"""

WEC_RACE_MINIMAL_HTML = """<!doctype html>
<html><head><title>Mystery Race 2027 | FIA WEC</title></head><body>
<main><h1>Mystery Race</h1></main>
</body></html>
"""

WEC_STANDINGS_HTML = """<!doctype html>
<html><head><title>2026 standings</title></head><body>
<main>
  <h2>Manufacturers' standings</h2>
  <button data-bs-target="#results-65">FIA Hypercar World Endurance Manufacturers&#8217; Championship</button>
  <div id="results-65"><table class="table table-sm table-standing table-striped">
    <thead><tr>
      <th>Pos.</th><th>Manufacturer</th>
      <th><a href="/en/race/6-hours-of-imola-2026"><span class="flag:IT"></span></a></th>
      <th><a href="/en/race/24-hours-of-le-mans-2026">Race pts</a></th>
      <th>Total points</th>
    </tr></thead>
    <tbody>
      <tr><td>1</td><td>TOYOTA</td><td>40</td><td>80</td><td>215</td></tr>
      <tr><td>2</td><td>BMW</td><td>16</td><td>36 +1</td><td>172</td></tr>
    </tbody>
  </table></div>
  <button data-bs-target="#results-55">FIA Hypercar World Endurance Drivers Championship</button>
  <div id="results-55"><table class="table table-sm table-standing">
    <thead><tr>
      <th>Pos.</th><th>Man.</th><th>N°</th><th>Drivers</th>
      <th><a href="/en/race/6-hours-of-imola-2026"></a></th>
      <th><a href="/en/race/24-hours-of-le-mans-2026">Race pts</a></th>
      <th>Total points</th>
    </tr></thead>
    <tbody>
      <tr><td>1</td><td></td><td>#8</td><td>Brendon HARTLEY , Ryō HIRAKAWA</td><td>25</td><td>50</td><td>115</td></tr>
      <tr><td>2</td><td></td><td>#7</td><td>Kamui KOBAYASHI</td><td>15</td><td>10</td><td>97</td></tr>
    </tbody>
  </table></div>
  <table class="table layout-other"><tr><td>x</td></tr></table>
</main>
</body></html>
"""

WEC_STANDINGS_EMPTY_HTML = """<!doctype html>
<html><head><title>2026 standings</title></head><body><main><p>Nothing here.</p></main></body></html>
"""

WEC_RESULTS_HTML = """<!doctype html>
<html><head><title>Results</title></head><body>
<main>
  <div class="complete-results-filter">
    <select data-live-action-param="changeSeason" data-model="seasonId">
      <option value="4175" selected>2026</option>
      <option value="4172">2025</option>
    </select>
    <select data-live-action-param="changeRace" data-model="raceId">
      <option value="4948">BELGIUM</option>
      <option value="5066" selected>ITALY</option>
    </select>
    <select data-live-action-param="sessionChanged" data-model="sessionId">
      <option value="8292" selected>RACE</option>
      <option value="8291">HYPERPOLE - HYPERCAR</option>
    </select>
    <select data-live-action-param="changeCategory" data-model="categoryId">
      <option value="4167" selected>HYPERCAR</option>
      <option value="4183">LMGT3</option>
    </select>
  </div>
  <div class="border border-primary p-4">
    <div class="ff-normal text-uppercase fs-7 fs-lg-5 fw-bold mb-lg-2"> Hypercar - Final </div>
    <table class="table table-sm table-standing table-striped">
      <thead><tr>
        <th>Pos.</th>
        <th>Competitors</th>
        <td>N°</td>
        <th>Team</th>
        <th>Laps</th>
        <th>Total time</th>
        <th>Gap</th>
        <th>Interval</th>
        <th>Avg. (km/h)</th>
        <th>Best lap</th>
        <th>On</th>
      </tr></thead>
      <tbody>
        <tr>
          <td>1</td><td><img src="logo.png"/></td><td>#38</td><td>CADILLAC HERTZ TEAM JOTA</td>
          <td>191</td><td>6:01:33.199</td><td>-</td><td>-</td><td>199.48</td><td>1:34.874</td><td>155</td>
        </tr>
        <tr>
          <td>2</td><td><img src="logo2.png"/></td><td>#36</td><td>ALPINE ENDURANCE TEAM</td>
          <td>191</td><td>6:01:38.806</td><td>5.607</td><td>5.607</td><td>199.22</td><td>1:34.699</td><td>155</td>
        </tr>
      </tbody>
    </table>
  </div>
</main>
</body></html>
"""

WEC_RESULTS_EMPTY_HTML = """<!doctype html>
<html><head><title>Results</title></head><body><main><p>No results.</p></main></body></html>
"""
