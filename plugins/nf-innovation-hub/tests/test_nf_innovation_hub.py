"""Rankin Hub: manifest, MEC/contact/tour parsing, wp-json, cache, CLI (offline).

All fixtures are synthetic. Contact fixtures use invented example.org people;
no real staff names or emails appear anywhere in this file.
"""
from __future__ import annotations

import json
import json as _json_module
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, HttpError, HttpResponse, ToolError
from hermes_sdk.testing import FakeServices

from nf_innovation_hub_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()  # 2027-01-02 11:00 Toronto

EVENTS_HTML = """
<html><body>
<article class="mec-event-article mec-clear mec-toggle-202702-mec1">
  <div class="mec-event-image"><a href="https://tickets.example.org/feb"><img src="https://nfinnovationhub.ca/wp-content/uploads/feb.jpg" alt=""></a></div>
  <h3 class="mec-event-title"><a href="https://tickets.example.org/feb">February Workshop</a></h3>
  <div class="mec-event-description">A February hands-on session. <span>...</span></div>
  <span class="mec-start-date-label">3 February</span>
  <div class="mec-time-details"><span class="mec-start-time">2:00 PM</span></div>
  <div class="mec-venue-details"><address class="mec-event-address"><span>1 Example Way, Niagara Falls</span></address></div>
  <ul class="mec-organizers"><li class="mec-organizer-item"><span>Example Org</span></li></ul>
</article>
<article class="mec-event-article mec-clear mec-toggle-202701-mec1">
  <div class="mec-event-image"><a href="https://tickets.example.org/jan"><img src="https://nfinnovationhub.ca/wp-content/uploads/jan.jpg" alt=""></a></div>
  <h2 class="mec-event-title"><a href="https://tickets.example.org/jan">January Kickoff &amp; Networking</a></h2>
  <div class="mec-event-description">Start the year with founders. <span>...</span></div>
  <span class="mec-start-date-label">14 Jan</span>
  <div class="mec-time-details"><span class="mec-start-time">11:30 AM</span> - <span class="mec-end-time">1:00 PM</span></div>
  <div class="mec-venue-details"><span>Example Innovation Hub</span><address class="mec-event-address"><span>4551 Zimmerman Ave, ON L2E 3M5</span></address></div>
  <ul class="mec-organizers"><li class="mec-organizer-item"><a href="https://example.org">Example Studio</a></li></ul>
</article>
<article class="mec-event-article mec-clear mec-toggle-202701-mec1">
  <h2 class="mec-event-title"><a href="https://tickets.example.org/past">Past Holiday Social</a></h2>
  <div class="mec-event-description">Already happened.</div>
  <span class="mec-start-date-label">1 Jan</span>
  <div class="mec-time-details"><span class="mec-start-time">9:00 AM</span></div>
</article>
<article class="mec-event-article mec-clear">
  <h2 class="mec-event-title"><a href="https://tickets.example.org/tbd">Spring Showcase (date TBC)</a></h2>
  <span class="mec-start-date-label">TBD</span>
  <div class="mec-time-details">Time to be announced</div>
</article>
</body></html>
"""

CONTACT_HTML = """
<html><body>
<div class="elementor-icon-box-wrapper">
  <h3 class="elementor-icon-box-title"><span>Hours of Operation</span></h3>
  <p class="elementor-icon-box-description">Monday to Friday <b>9:00am - 5:00pm</b><br>Saturday to Sunday <b>Closed</b></p>
</div>
<div class="elementor-icon-box-wrapper">
  <h3 class="elementor-icon-box-title"><span>Make A Call</span></h3>
  <p class="elementor-icon-box-description">(289) 555-0100</p>
</div>
<div class="elementor-icon-box-wrapper">
  <h3 class="elementor-icon-box-title"><span>Location</span></h3>
  <p class="elementor-icon-box-description">4551 Zimmerman Ave, Niagara Falls, ON L2E 3M5</p>
</div>
<h2>Department Contacts</h2>
<div class="elementor-image-box-wrapper">
  <h3 class="elementor-image-box-title">Alex Example</h3>
  <p class="elementor-image-box-description"><strong>Hub Director</strong><br><a href="mailto:alex@example.org">alex@example.org</a><br></p>
</div>
<div class="elementor-image-box-wrapper">
  <h3 class="elementor-image-box-title">Jamie Sample</h3>
  <p class="elementor-image-box-description"><strong>Office Manager</strong><br><a href="mailto:jamie@example.org?subject=Hello">jamie@example.org</a><br></p>
</div>
<div class="elementor-image-box-wrapper">
  <h3 class="elementor-image-box-title">Portfolio Company</h3>
  <p class="elementor-image-box-description">A member company with no public mailto.</p>
</div>
<a class="elementor-icon elementor-social-icon elementor-social-icon-facebook-f" href="https://www.facebook.com/examplehub" target="_blank"></a>
<a class="elementor-icon elementor-social-icon elementor-social-icon-linkedin-in" href="https://www.linkedin.com/company/examplehub/" target="_blank"></a>
<a class="elementor-icon elementor-social-icon elementor-social-icon-youtube" href="https://www.youtube.com/@examplehub" target="_blank"></a>
<form class="elementor-form" method="post" name="Contact Form">
  <input type="hidden" name="post_id" value="480">
  <div class="elementor-field-type-text elementor-field-group elementor-field-group-name elementor-field-required">
    <label for="form-field-name" class="elementor-field-label elementor-screen-only">Name</label>
    <input type="text" name="form_fields[name]" id="form-field-name" required="required">
  </div>
  <div class="elementor-field-type-select elementor-field-group elementor-field-group-help elementor-field-required">
    <label for="form-field-help" class="elementor-field-label elementor-screen-only">How can we help?</label>
    <select name="form_fields[help]" id="form-field-help" required="required">
      <option value="">How can we help? *</option>
      <option value="Book a Tour">Book a Tour</option>
      <option value="Host an Event">Host an Event</option>
      <option value="Membership Inquiry">Membership Inquiry</option>
      <option value="Program Inquiry">Program Inquiry</option>
      <option value="Media Inquiry">Media Inquiry</option>
      <option value="Submit a Question">Submit a Question</option>
    </select>
  </div>
</form>
</body></html>
"""

TOUR_HTML = """
<html><body>
<form class="elementor-form" method="post" name="Book a Tour">
  <input type="hidden" name="post_id" value="1899">
  <div class="elementor-field-type-text elementor-field-group elementor-field-group-name elementor-field-required">
    <label for="form-field-name" class="elementor-field-label">First Name</label>
    <input type="text" name="form_fields[name]" id="form-field-name" required="required">
  </div>
  <div class="elementor-field-type-email elementor-field-group elementor-field-group-email elementor-field-required">
    <label for="form-field-email" class="elementor-field-label">Email</label>
    <input type="email" name="form_fields[email]" id="form-field-email" required="required">
  </div>
  <div class="elementor-field-type-tel elementor-field-group elementor-field-group-phone">
    <label for="form-field-phone" class="elementor-field-label">Phone Number</label>
    <input type="tel" name="form_fields[field_phone]" id="form-field-phone">
  </div>
  <div class="elementor-field-type-date elementor-field-group elementor-field-group-tour_date elementor-field-required">
    <label for="form-field-tour_date" class="elementor-field-label">Preferred Date</label>
    <input type="date" name="form_fields[tour_date]" id="form-field-tour_date" required="required">
  </div>
  <div class="elementor-field-type-select elementor-field-group elementor-field-group-tour_time elementor-field-required">
    <label for="form-field-tour_time" class="elementor-field-label">Preferred Time of Day</label>
    <select name="form_fields[tour_time]" id="form-field-tour_time" required="required">
      <option value="">Select a time</option>
      <option value="Morning">Morning</option>
      <option value="Afternoon">Afternoon</option>
      <option value="I'm flexible">I'm flexible</option>
    </select>
  </div>
  <div class="elementor-field-type-checkbox elementor-field-group elementor-field-group-areas">
    <label for="form-field-areas" class="elementor-field-label">What would you like to see?</label>
    <span class="elementor-field-option"><input type="checkbox" value="Coworking" id="form-field-areas-0" name="form_fields[areas][]"> <label for="form-field-areas-0">Coworking</label></span>
    <span class="elementor-field-option"><input type="checkbox" value="Makerspace" id="form-field-areas-1" name="form_fields[areas][]"> <label for="form-field-areas-1">Makerspace</label></span>
    <span class="elementor-field-option"><input type="checkbox" value="Classroom" id="form-field-areas-2" name="form_fields[areas][]"> <label for="form-field-areas-2">Classroom</label></span>
  </div>
  <div class="elementor-field-type-textarea elementor-field-group elementor-field-group-note">
    <label for="form-field-note" class="elementor-field-label">Anything we should know before your visit? (optional)</label>
    <textarea name="form_fields[note]" id="form-field-note" rows="4"></textarea>
  </div>
  <div class="elementor-field-type-text">
    <input type="text" name="form_fields[honeypot]" id="form-field-honeypot" style="display:none !important;">
  </div>
</form>
</body></html>
"""

PAGES_PAYLOAD = [
    {"id": 100, "slug": "programs", "parent": 0, "title": {"rendered": "Programs"},
     "link": "https://nfinnovationhub.ca/programs/", "excerpt": {"rendered": "<p>All programs</p>"}},
    {"id": 101, "slug": "ignite", "parent": 100, "title": {"rendered": "Ignite &#8211; About"},
     "link": "https://nfinnovationhub.ca/programs/ignite/",
     "excerpt": {"rendered": "<p>Early-stage founders cohort.</p>"}},
    {"id": 102, "slug": "apply", "parent": 101, "title": {"rendered": "Ignite &#8211; Apply"},
     "link": "https://nfinnovationhub.ca/programs/ignite/apply/", "excerpt": {"rendered": ""}},
    {"id": 103, "slug": "elevate", "parent": 100, "title": {"rendered": "Elevate &#8211; About"},
     "link": "https://nfinnovationhub.ca/programs/elevate/",
     "excerpt": {"rendered": "<p>Commercialization and scale.</p>"}},
    {"id": 104, "slug": "mwm", "parent": 100, "title": {"rendered": "Bloom by MWM"},
     "link": "https://nfinnovationhub.ca/programs/mwm/",
     "excerpt": {"rendered": "<p>Women&#8217;s boutique and cafe program.</p>"}},
    {"id": 108, "slug": "apply", "parent": 104, "title": {"rendered": "MWM &#8211; Apply"},
     "link": "https://nfinnovationhub.ca/programs/mwm/apply/", "excerpt": {"rendered": ""}},
    {"id": 105, "slug": "esteam", "parent": 0, "title": {"rendered": "E=STEAM"},
     "link": "https://nfinnovationhub.ca/esteam/",
     "excerpt": {"rendered": "<p>Field trips for students.</p>"}},
    {"id": 109, "slug": "esteam-apply", "parent": 105, "title": {"rendered": "E=Steam Apply"},
     "link": "https://nfinnovationhub.ca/esteam/esteam-apply/", "excerpt": {"rendered": ""}},
    {"id": 106, "slug": "blueoceanangels", "parent": 0, "title": {"rendered": "Blue Ocean Angels"},
     "link": "https://nfinnovationhub.ca/blueoceanangels/",
     "excerpt": {"rendered": "<p>Angel investor network.</p>"}},
    {"id": 107, "slug": "blue-ocean-angels-apply", "parent": 106, "title": {"rendered": "Blue Ocean Angels Apply"},
     "link": "https://nfinnovationhub.ca/blueoceanangels/blue-ocean-angels-apply/", "excerpt": {"rendered": ""}},
    {"id": 200, "slug": "about", "parent": 0, "title": {"rendered": "About"},
     "link": "https://nfinnovationhub.ca/about/", "excerpt": {"rendered": "<p>Not a program.</p>"}},
]

NEWS_PAYLOAD = [
    {"date": "2027-01-02T09:00:00", "slug": "hub-news-one",
     "link": "https://nfinnovationhub.ca/media-article/hub-news-one/",
     "title": {"rendered": "Hub <b>News</b> One &amp; More"},
     "excerpt": {"rendered": "<p>First &amp; newest.</p>"}},
    {"date": "2026-12-01T09:00:00", "slug": "hub-news-two",
     "link": "https://nfinnovationhub.ca/media-article/hub-news-two/",
     "title": {"rendered": "Older Story"},
     "excerpt": {"rendered": "<p>Second.</p>"}},
    {"date": "2026-11-01T09:00:00", "slug": "bad-link",
     "link": "javascript:alert(1)",
     "title": {"rendered": "Bad link story"},
     "excerpt": {"rendered": "<p>Skipped.</p>"}},
]

SEARCH_PAYLOAD = [
    {"id": 101, "title": "Ignite &#8211; About", "url": "https://nfinnovationhub.ca/programs/ignite/",
     "type": "post", "subtype": "page"},
    {"id": 999, "title": "Bad", "url": "javascript:alert(1)", "type": "post", "subtype": "page"},
]


class FakeHttp:
    """Stub services.http: canned (status, body) per URL fragment (longest match)."""

    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.requests.append((method, url, dict(headers or {}), timeout))
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                status, body = payload
                if isinstance(body, str):
                    body = body.encode()
                elif isinstance(body, (dict, list)):
                    body = _json_module.dumps(body).encode()
                return HttpResponse(status=status, headers={"content-type": "text/html"}, body=body)
        raise AssertionError(f"unexpected HTTP request: {method} {url}")


def _services(tmp_path, fake_http=None, **settings):
    return FakeServices(
        profile_home=tmp_path, settings=settings, http=fake_http
    ).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


def _all_routes(**overrides):
    routes = {
        "/events/": (200, EVENTS_HTML),
        "/wp/v2/pages": (200, PAGES_PAYLOAD),
        "/wp/v2/media-article": (200, NEWS_PAYLOAD),
        "/contact/": (200, CONTACT_HTML),
        "/book-a-tour/": (200, TOUR_HTML),
        "/wp/v2/search": (200, SEARCH_PAYLOAD),
    }
    routes.update(overrides)
    return list(routes.items())


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "hub_contact", "hub_events", "hub_news", "hub_programs",
        "hub_search", "hub_status", "hub_tour", "hub_updates",
    ]
    assert all(tool.toolset == "nf-innovation-hub" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: nf-innovation-hub" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  cache_ttl_seconds:" in text and "default: 300" in text
    assert "  request_timeout_seconds:" in text and "default: 20" in text
    assert "nfinnovationhub.ca" in text
    assert "mec/v1" in text  # documented as deliberately unused
    assert (ROOT / "pyproject.toml").read_text(encoding="utf-8").count("eva-nf-innovation-hub") == 1
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    cli_names = sorted(
        item.name for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "nf-innovation-hub", "nf-innovation-hub contact", "nf-innovation-hub events", "nf-innovation-hub news",
        "nf-innovation-hub programs", "nf-innovation-hub search", "nf-innovation-hub status",
        "nf-innovation-hub tour", "nf-innovation-hub updates",
    ]


def test_no_hardcoded_staff_in_plugin_sources():
    # Privacy rule: no real staff names/emails in code/tests/docs. Fixtures use
    # example.org only; assert the synthetic people are the only contacts and
    # that no nfinnovationhub.ca mailto address is baked into the sources.
    import re

    offenders = []
    for path in sorted(ROOT.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".yaml", ".toml", ".md"}:
            if "tests" in path.parts and path.name == "test_rankin_hub.py":
                continue  # checked via CONTACT_HTML assertions below instead
            content = path.read_text(encoding="utf-8")
            if re.search(r"mailto:[A-Za-z0-9._%+-]+@nfinnovationhub\.ca", content):
                offenders.append(str(path))
    assert offenders == []


def test_events_parsing_sorting_and_upcoming_filter(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/events/": EVENTS_HTML})
    store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.events()
    assert result["ok"] is True
    assert result["fetched_at"] == "2027-01-02T16:00:00Z"
    assert result["upcoming_only"] is True
    assert result["limit"] == 10
    assert result["total_on_page"] == 4
    assert result["unparseable_dates"] == 1
    assert result["cached"] is False
    titles = [e["title"] for e in result["events"]]
    assert titles == [
        "January Kickoff & Networking",
        "February Workshop",
        "Spring Showcase (date TBC)",
    ]

    jan = result["events"][0]
    assert set(jan) == {
        "title", "url", "date_label", "starts_at", "time_label",
        "venue", "excerpt", "organizer", "image_url",
    }
    assert jan["url"] == "https://tickets.example.org/jan"
    assert jan["date_label"] == "14 Jan"
    assert jan["starts_at"] == "2027-01-14T11:30:00-05:00"
    assert jan["time_label"] == "11:30 AM - 1:00 PM"
    assert jan["venue"] == "Example Innovation Hub, 4551 Zimmerman Ave, ON L2E 3M5"
    assert jan["excerpt"] == "Start the year with founders."
    assert jan["organizer"] == "Example Studio"
    assert jan["image_url"] == "https://nfinnovationhub.ca/wp-content/uploads/jan.jpg"

    feb = result["events"][1]
    assert feb["starts_at"] == "2027-02-03T14:00:00-05:00"
    assert feb["time_label"] == "2:00 PM"
    assert feb["venue"] == "1 Example Way, Niagara Falls"
    assert feb["organizer"] == "Example Org"

    tbd = result["events"][2]
    assert tbd["starts_at"] is None
    assert tbd["date_label"] == "TBD"

    # upcoming_only=False keeps the past event, still date-sorted.
    everything = store.events(upcoming_only=False, limit=50)
    assert [e["title"] for e in everything["events"]] == [
        "Past Holiday Social",
        "January Kickoff & Networking",
        "February Workshop",
        "Spring Showcase (date TBC)",
    ]
    assert everything["events"][0]["starts_at"] == "2027-01-01T09:00:00-05:00"

    limited = store.events(limit=2)
    assert limited["count"] == 2
    assert limited["limit"] == 2
    assert store.events(limit=999)["limit"] == 50  # local cap, mirrors gdelt-desk

    assert calls and calls[0][0] == "https://nfinnovationhub.ca/events/"
    assert calls[0][1]["User-Agent"].startswith("EvaRankinHub/0.1")


def test_events_empty_page_is_empty_not_invented(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"/events/": "<html><body>No events</body></html>"})
    store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.events()
    assert result["count"] == 0
    assert result["events"] == []
    assert result["total_on_page"] == 0
    assert "never invented" in result["note"]


def test_parse_starts_at_helpers():
    store_mod = submodule("store")
    parse = store_mod._parse_starts_at
    assert parse("14 Jan", "11:30 AM", "202701", NOW).isoformat(timespec="seconds") == "2027-01-14T11:30:00-05:00"
    assert parse("January 14, 2027", "11:30AM", None, NOW).isoformat(timespec="seconds") == "2027-01-14T11:30:00-05:00"
    assert parse("2027-01-14", "23:30", None, NOW).isoformat(timespec="seconds") == "2027-01-14T23:30:00-05:00"
    assert parse("Thu 14 Jan", None, "202701", NOW).isoformat(timespec="seconds") == "2027-01-14T00:00:00-05:00"
    assert parse("TBD", "9:00 AM", None, NOW) is None
    assert parse(None, None, None, NOW) is None
    assert parse("31 Feb", None, None, NOW) is None
    # Explicit year beats the toggle class; toggle beats inferred current year.
    assert parse("14 Jan 2028", None, "202701", NOW).year == 2028
    dec_now = datetime(2027, 12, 20, tzinfo=UTC).timestamp()
    assert parse("14 Jan", None, None, dec_now).year == 2028  # >183d past -> rolls forward
    assert parse("1 Jan", None, "202701", NOW).year == 2027


def test_programs_from_pages(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/wp/v2/pages": PAGES_PAYLOAD})
    store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.programs()
    assert result["ok"] is True
    assert result["count"] == 5
    by_slug = {p["slug"]: p for p in result["programs"]}
    assert set(by_slug) == {"ignite", "elevate", "mwm", "esteam", "blueoceanangels"}
    ignite = by_slug["ignite"]
    assert ignite["name"] == "Ignite"
    assert ignite["tagline"] == ignite["excerpt"] == "Early-stage founders cohort."
    assert ignite["url"] == "https://nfinnovationhub.ca/programs/ignite/"
    assert ignite["apply_url"] == "https://nfinnovationhub.ca/programs/ignite/apply/"
    assert by_slug["elevate"]["apply_url"] is None
    assert by_slug["mwm"]["name"] == "Bloom by MWM"
    assert by_slug["mwm"]["apply_url"] == "https://nfinnovationhub.ca/programs/mwm/apply/"
    assert by_slug["esteam"]["apply_url"] == "https://nfinnovationhub.ca/esteam/esteam-apply/"
    assert by_slug["blueoceanangels"]["apply_url"] == (
        "https://nfinnovationhub.ca/blueoceanangels/blue-ocean-angels-apply/"
    )
    assert "/wp/v2/pages?per_page=100" in calls[0][0]

    with pytest.raises(store_mod.RankinError) as info:
        store_mod.parse_programs({"not": "a list"})
    assert info.value.reason == "bad_upstream_response"


def test_contact_parsing_live_departments(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"/contact/": CONTACT_HTML})
    store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.contact()
    assert result["source"] == "https://nfinnovationhub.ca/contact/"
    assert result["hours"] == "Monday to Friday 9:00am - 5:00pm; Saturday to Sunday Closed"
    assert result["phone"] == "(289) 555-0100"
    assert result["address"] == "4551 Zimmerman Ave, Niagara Falls, ON L2E 3M5"
    assert result["departments"] == [
        {"name": "Alex Example", "role": "Hub Director", "email": "alex@example.org"},
        {"name": "Jamie Sample", "role": "Office Manager", "email": "jamie@example.org"},
    ]
    assert result["form_categories"] == [
        "Book a Tour", "Host an Event", "Membership Inquiry",
        "Program Inquiry", "Media Inquiry", "Submit a Question",
    ]
    assert result["socials"] == [
        {"network": "facebook", "url": "https://www.facebook.com/examplehub"},
        {"network": "linkedin", "url": "https://www.linkedin.com/company/examplehub/"},
        {"network": "youtube", "url": "https://www.youtube.com/@examplehub"},
    ]


def test_tour_parsing_fields_spaces_and_times(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"/book-a-tour/": TOUR_HTML})
    store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.tour()
    assert result["booking_url"] == "https://nfinnovationhub.ca/book-a-tour/"
    assert result["spaces"] == ["Coworking", "Makerspace", "Classroom"]
    assert result["preferred_time_options"] == ["Morning", "Afternoon", "I'm flexible"]
    names = [f["name"] for f in result["form_fields"]]
    assert names == [
        "form_fields[name]", "form_fields[email]", "form_fields[field_phone]",
        "form_fields[tour_date]", "form_fields[tour_time]",
        "form_fields[areas][]", "form_fields[note]",
    ]
    by_name = {f["name"]: f for f in result["form_fields"]}
    assert by_name["form_fields[name]"] == {
        "name": "form_fields[name]", "label": "First Name", "type": "text", "required": True,
    }
    assert by_name["form_fields[tour_time]"]["label"] == "Preferred Time of Day"
    assert by_name["form_fields[tour_time]"]["required"] is True
    assert by_name["form_fields[tour_time]"]["options"] == ["Morning", "Afternoon", "I'm flexible"]
    assert by_name["form_fields[areas][]"]["options"] == ["Coworking", "Makerspace", "Classroom"]
    assert "never submits" in result["note"]


def test_news_and_search(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({
        "/wp/v2/media-article": NEWS_PAYLOAD,
        "/wp/v2/search": SEARCH_PAYLOAD,
    })
    store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    news = store.news(limit=5)
    assert news["count"] == 2  # javascript: link skipped
    assert news["news"][0] == {
        "title": "Hub News One & More",
        "date": "2027-01-02T09:00:00",
        "link": "https://nfinnovationhub.ca/media-article/hub-news-one/",
        "excerpt": "First & newest.",
    }
    assert "orderby=date" in calls[0][0] and "per_page=50" in calls[0][0]

    search = store.search("Ignite", limit=5)
    assert search["count"] == 1
    assert search["results"][0] == {
        "id": 101, "title": "Ignite – About",
        "url": "https://nfinnovationhub.ca/programs/ignite/",
        "type": "post", "subtype": "page",
    }
    assert "search=Ignite" in calls[-1][0]
    assert search["cached"] is False

    for bad in (None, "", "   ", "line\nbreak"):
        with pytest.raises(store_mod.RankinError) as info:
            store.search(bad)
        assert info.value.reason == "invalid_query"
    with pytest.raises(store_mod.RankinError) as info:
        store.search("x" * 301)
    assert info.value.reason == "invalid_query"


def test_status_and_updates(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({
        "/events/": EVENTS_HTML,
        "/wp/v2/pages": PAGES_PAYLOAD,
        "/wp/v2/media-article": NEWS_PAYLOAD,
    })
    store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True and status["reachable"] is True
    assert status["plugin"] == "nf-innovation-hub"
    assert status["allowed_hosts"] == ["nfinnovationhub.ca"]
    assert status["upcoming_events"] == 3  # Jan + Feb + TBD-kept; past excluded
    assert status["programs"] == 5
    assert status["latest_news_date"] == "2027-01-02T09:00:00"
    assert status["errors"] == {}
    assert status["settings"] == {"cache_ttl_seconds": 300, "request_timeout_seconds": 20}

    updates = store.updates()
    assert updates["partial"] is False
    assert [e["title"] for e in updates["next_events"]] == [
        "January Kickoff & Networking", "February Workshop", "Spring Showcase (date TBC)",
    ]
    assert len(updates["latest_news"]) == 2


def test_status_unreachable_and_updates_partial(tmp_path):
    store_mod = submodule("store")

    def down(url, headers):
        raise RuntimeError("down")

    store = store_mod.RankinStore(_services(tmp_path), fetcher=down, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is False and status["reachable"] is False
    assert status["upcoming_events"] is None
    assert status["programs"] is None
    assert status["latest_news_date"] is None
    assert set(status["errors"]) == {"events", "programs", "news"}
    with pytest.raises(store_mod.RankinError) as info:
        store.updates()
    assert info.value.reason == "network"

    fetch, _ = _fetcher({
        "/events/": RuntimeError("events down"),
        "/wp/v2/media-article": NEWS_PAYLOAD,
    })
    store2 = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    updates = store2.updates()
    assert updates["partial"] is True
    assert updates["next_events"] == []
    assert len(updates["latest_news"]) == 2
    assert "events" in updates["errors"]


def test_cache_hit_stale_and_ttl_zero(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/events/": EVENTS_HTML})
    services = _services(tmp_path, cache_ttl_seconds=300)
    store = store_mod.RankinStore(services, fetcher=fetch, clock=lambda: NOW)
    first = store.events()
    assert first["cached"] is False and len(calls) == 1

    def explode(url, headers):
        raise AssertionError("cache hit must not fetch")

    store2 = store_mod.RankinStore(services, fetcher=explode, clock=lambda: NOW + 60)
    second = store2.events()
    assert second["cached"] is True and second["stale"] is False
    assert second["fetched_at"] == first["fetched_at"]
    assert second["cache_age_seconds"] == 60
    assert second["count"] == first["count"]

    def down(url, headers):
        raise RuntimeError("down")

    store3 = store_mod.RankinStore(services, fetcher=down, clock=lambda: NOW + 900)
    stale = store3.events()
    assert stale["stale"] is True and stale["cached"] is True
    assert "request failed (RuntimeError)" in stale["cache_error"]
    assert stale["count"] == first["count"]

    services0 = _services(tmp_path, cache_ttl_seconds=0)
    store4 = store_mod.RankinStore(services0, fetcher=down, clock=lambda: NOW)
    with pytest.raises(store_mod.RankinError) as info:
        store4.events()
    assert info.value.reason == "network"


def test_sdk_http_path_and_error_mapping(tmp_path):
    store_mod = submodule("store")
    fake = FakeHttp(_all_routes())
    services = _services(tmp_path, fake, request_timeout_seconds=9)
    store = store_mod.RankinStore(services, clock=lambda: NOW)
    result = store.events()
    assert result["count"] == 3
    method, url, headers, timeout = fake.requests[0]
    assert method == "GET" and url == "https://nfinnovationhub.ca/events/"
    assert timeout == 9.0
    assert headers["User-Agent"].startswith("EvaRankinHub/0.1")

    for payload, reason in (
        ((429, b"slow down"), "rate_limited"),
        ((404, b"nope"), "not_found"),
        ((500, b"<b>boom</b>"), "http"),
    ):
        fake2 = FakeHttp([("/events/", payload)])
        store2 = store_mod.RankinStore(_services(tmp_path, fake2), clock=lambda: NOW)
        with pytest.raises(store_mod.RankinError) as info:
            store2.events()
        assert info.value.reason == reason
    assert "boom" in str(info.value)

    fake3 = FakeHttp([("/events/", HttpError("blocked by policy", reason="refused"))])
    store3 = store_mod.RankinStore(_services(tmp_path, fake3), clock=lambda: NOW)
    with pytest.raises(store_mod.RankinError) as info:
        store3.events()
    assert info.value.reason == "refused"


def test_allowed_hosts_enforced_before_fetch(tmp_path):
    store_mod = submodule("store")
    fake = FakeHttp(_all_routes())
    store = store_mod.RankinStore(_services(tmp_path, fake), clock=lambda: NOW)
    for bad_url in (
        "https://evil.example.org/events/",
        "http://nfinnovationhub.ca/events/",
        "https://nfinnovationhub.ca:8443/events/",
        "https://user:pw@nfinnovationhub.ca/events/",
        "https://sub.nfinnovationhub.ca/events/",
    ):
        with pytest.raises(store_mod.RankinError) as info:
            store._fetch_text("Events page", bad_url)
        assert info.value.reason == "refused"
    assert fake.requests == []  # nothing was fetched


def test_urllib_fallback_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    class FakeResponse:
        def read(self, size=-1):
            return EVENTS_HTML.encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class FakeOpener:
        def open(self, request, timeout=None):
            captured["url"] = request.full_url
            captured["timeout"] = timeout
            return FakeResponse()

    monkeypatch.setattr(
        store_mod.urllib.request, "build_opener", lambda handler: FakeOpener()
    )
    store = store_mod.RankinStore(None, clock=lambda: NOW)
    result = store.events()
    assert result["count"] == 3
    assert captured["url"] == "https://nfinnovationhub.ca/events/"


def test_bad_upstream_responses(tmp_path):
    store_mod = submodule("store")
    for payload, reason in (
        (b"<html>not json</html>", "bad_upstream_response"),
        ({"wrong": []}, "bad_upstream_response"),
        (b"", "bad_upstream_response"),
    ):
        fetch, _ = _fetcher({"/wp/v2/media-article": payload})
        store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
        with pytest.raises(store_mod.RankinError) as info:
            store.news()
        assert info.value.reason == reason

    fetch, _ = _fetcher({"/wp/v2/media-article": RuntimeError("boom")})
    store = store_mod.RankinStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.RankinError) as info:
        store.news()
    assert info.value.reason == "network"


def test_tool_handlers_toolerror_and_params(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def limited(self, *args, **kwargs):
        raise store_mod.RankinError("Hub: rate limited (HTTP 429).", reason="rate_limited")

    monkeypatch.setattr(store_mod.RankinStore, "events", limited)
    result = tools_mod.events(services, tools_mod.EventsParams())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.RankinStore, "events", kaboom)
    generic = tools_mod.events(services, tools_mod.EventsParams())
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    for method_name, handler in (
        ("status", tools_mod.status),
        ("programs", tools_mod.programs),
        ("contact", tools_mod.contact),
        ("tour", tools_mod.tour),
        ("updates", tools_mod.updates),
    ):
        monkeypatch.setattr(store_mod.RankinStore, method_name, kaboom)
        out = handler(services)
        assert isinstance(out, ToolError) and out.details["reason"] == "error"

    from pydantic import ValidationError

    defaults = tools_mod.EventsParams()
    assert defaults.upcoming_only is True and defaults.limit == 10
    assert tools_mod.NewsParams().limit == 5
    assert tools_mod.SearchParams(query="x").limit == 10
    with pytest.raises(ValidationError):
        tools_mod.EventsParams(limit=0)
    with pytest.raises(ValidationError):
        tools_mod.EventsParams(limit=51)
    with pytest.raises(ValidationError):
        tools_mod.NewsParams(limit=51)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="")
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x" * 301)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(limit=101, query="x")


def test_cli_commands_and_json_everywhere(tmp_path):
    module = load_package()
    fake = FakeHttp(_all_routes())
    services = _services(tmp_path, fake)
    ctx = CliContext(plugin_id="nf-innovation-hub", services=services)

    root = _cli_handler(module, "nf-innovation-hub")(ctx, {})
    assert root.status == 0
    for name in ("status", "events", "programs", "contact", "tour", "news", "updates", "search"):
        assert f"nf-innovation-hub {name}" in root.text

    checks = {
        "nf-innovation-hub status": ({}, "Rankin Hub: reachable", ["upcoming_events", "programs"]),
        "nf-innovation-hub events": ({"limit": 2, "upcoming_only": None}, "Hub events: 2 shown", ["events"]),
        "nf-innovation-hub programs": ({}, "Hub programs: 5", ["programs"]),
        "nf-innovation-hub contact": ({}, "Hub contact", ["departments", "form_categories"]),
        "nf-innovation-hub tour": ({}, "Book a tour:", ["spaces", "preferred_time_options", "form_fields"]),
        "nf-innovation-hub news": ({"limit": 2}, "Hub news: 2", ["news"]),
        "nf-innovation-hub updates": ({}, "Hub updates", ["next_events", "latest_news"]),
        "nf-innovation-hub search": ({"query": "Ignite", "limit": 5}, "Hub search 'Ignite': 1 result", ["results"]),
    }
    for command_name, (args, needle, json_keys) in checks.items():
        cmd = _cli_handler(module, command_name)
        human = cmd(ctx, dict(args))
        assert human.status == 0, (command_name, human.text)
        assert needle in human.text, (command_name, human.text)
        as_json = cmd(ctx, {**args, "json": True})
        assert as_json.status == 0, (command_name, as_json.text)
        parsed = json.loads(as_json.text)
        for key in json_keys:
            assert key in parsed, (command_name, key)

    events_cmd = _cli_handler(module, "nf-innovation-hub events")
    past = events_cmd(ctx, {"limit": 10, "upcoming_only": False, "json": True})
    assert json.loads(past.text)["count"] == 4
    bad_limit = events_cmd(ctx, {"limit": 999})
    assert bad_limit.status == 1 and bad_limit.text.startswith("✗")

    search_cmd = _cli_handler(module, "nf-innovation-hub search")
    missing = search_cmd(ctx, {"query": None})
    assert missing.status == 1 and missing.text.startswith("✗") and "query" in missing.text

    contact_text = _cli_handler(module, "nf-innovation-hub contact")(ctx, {}).text
    assert "alex@example.org" in contact_text  # parsed live from the fixture page
    assert "never submits" in _cli_handler(module, "nf-innovation-hub tour")(ctx, {}).text


def test_cli_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path, FakeHttp(_all_routes()))
    ctx = CliContext(plugin_id="nf-innovation-hub", services=services)

    def boom(self, *args, **kwargs):
        raise store_mod.RankinError("Events page: network error.", reason="network")

    monkeypatch.setattr(store_mod.RankinStore, "events", boom)
    failed = _cli_handler(module, "nf-innovation-hub events")(ctx, {"limit": 5})
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "network" in failed.text
