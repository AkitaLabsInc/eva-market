"""Offline tests for the CalDAV plugin: iCalendar/vCard parsing, DAV client and
service flows against a small fake CalDAV/CardDAV server, CLI and tools.

No network and no subprocesses: the fake server binds 127.0.0.1 on an ephemeral port.
"""

from __future__ import annotations

import base64
import importlib
import importlib.util
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

import pytest

from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "caldav"


def _plugin():
    name = "eva_caldav_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _sub(name: str):
    _plugin()
    return importlib.import_module(f"eva_caldav_plugin.{name}")


# ── fake CalDAV server ──────────────────────────────────────────────────────


class _Store:
    def __init__(self) -> None:
        self.calendars = {
            "Test Calendar": {"path": "/cals/test/cal/", "writable": True, "shared": False, "items": {}},
            "Team Calendar (shared)": {
                "path": "/cals/test/shared/",
                "writable": False,
                "shared": True,
                "items": {},
            },
        }
        self.books = {"Contacts": {"path": "/books/test/book/", "items": {}}}


def _etag(text: str) -> str:
    import hashlib

    return '"' + hashlib.sha1(text.encode()).hexdigest()[:12] + '"'


def _ms(xml_items: list[str]) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" '
        'xmlns:A="urn:ietf:params:xml:ns:carddav" xmlns:CS="http://calendarserver.org/ns/">'
        + "".join(xml_items)
        + "</D:multistatus>"
    )


def _response(href: str, props: str) -> str:
    return (
        f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>{props}</D:prop>"
        "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
    )


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FakeDAV/0.1"

    def log_message(self, *args) -> None:  # silence test output
        pass

    @property
    def store(self) -> _Store:
        return self.server.store

    def _authorized(self) -> bool:
        return self.headers.get("Authorization") == "Basic " + base64.b64encode(b"test:secret").decode()

    def _reply(self, status: int, body: str = "", headers: dict | None = None) -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def _read_body(self) -> str:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length).decode("utf-8", "replace") if length else ""

    def _unauthorized(self) -> None:
        self._reply(401, "<html>Authorization Required</html>", {"WWW-Authenticate": 'Basic realm="DAV"'})

    # ── WebDAV methods ──────────────────────────────────────────────────

    def do_PROPFIND(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._unauthorized()
        body = self._read_body()
        path = unquote(urlsplit(self.path).path)
        depth = self.headers.get("Depth", "0")

        if path == "/" and "current-user-principal" in body:
            return self._reply(
                207,
                _ms([_response("/", "<D:current-user-principal><D:href>/principals/test/</D:href></D:current-user-principal>")]),
                {"Content-Type": "application/xml"},
            )
        if path == "/principals/test/":
            return self._reply(
                207,
                _ms(
                    [
                        _response(
                            path,
                            "<C:calendar-home-set><D:href>/cals/test/</D:href></C:calendar-home-set>"
                            "<A:address-book-home-set><D:href>/books/test/</D:href></A:address-book-home-set>",
                        )
                    ]
                ),
                {"Content-Type": "application/xml"},
            )
        if path == "/cals/test/" and depth == "1":
            items = []
            for name, cal in self.store.calendars.items():
                rt = "<D:collection/><C:calendar/>" + ("<CS:shared-owner/>" if cal["shared"] else "")
                priv = (
                    "<D:privilege><D:write/></D:privilege><D:privilege><D:bind/></D:privilege>"
                    if cal["writable"]
                    else "<D:privilege><D:read/></D:privilege>"
                )
                props = (
                    f"<D:displayname>{escape(name)}</D:displayname>"
                    f"<D:resourcetype>{rt}</D:resourcetype>"
                    f"<D:current-user-privilege-set>{priv}</D:current-user-privilege-set>"
                    "<D:owner><D:href>/principals/test/</D:href></D:owner>"
                )
                items.append(_response(cal["path"], props))
            return self._reply(207, _ms(items), {"Content-Type": "application/xml"})
        if path == "/books/test/" and depth == "1":
            items = []
            for name, book in self.store.books.items():
                props = (
                    f"<D:displayname>{escape(name)}</D:displayname>"
                    "<D:resourcetype><D:collection/><A:addressbook/></D:resourcetype>"
                    "<D:current-user-privilege-set><D:privilege><D:write/></D:privilege></D:current-user-privilege-set>"
                )
                items.append(_response(book["path"], props))
            return self._reply(207, _ms(items), {"Content-Type": "application/xml"})
        for cal in self.store.calendars.values():
            if path == cal["path"] and depth == "1":
                items = [
                    _response(
                        cal["path"] + quote_name(name),
                        f"<D:getetag>{escape(_etag(text))}</D:getetag><D:resourcetype/>",
                    )
                    for name, text in cal["items"].items()
                ]
                return self._reply(207, _ms(items), {"Content-Type": "application/xml"})
        self._reply(404, "not found")

    def do_REPORT(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._unauthorized()
        body = self._read_body()
        path = unquote(urlsplit(self.path).path)
        for cal in self.store.calendars.values():
            if path == cal["path"]:
                want_event = 'name="VEVENT"' in body
                want_todo = 'name="VTODO"' in body
                items = []
                for name, text in cal["items"].items():
                    if want_event and "BEGIN:VEVENT" not in text and "BEGIN:VTODO" in text:
                        continue
                    if want_todo and "BEGIN:VTODO" not in text and "BEGIN:VEVENT" in text:
                        continue
                    items.append(
                        _response(
                            cal["path"] + quote_name(name),
                            f"<D:getetag>{escape(_etag(text))}</D:getetag>"
                            f"<C:calendar-data>{escape(text)}</C:calendar-data>",
                        )
                    )
                return self._reply(207, _ms(items), {"Content-Type": "application/xml"})
        for book in self.store.books.values():
            if path == book["path"]:
                items = [
                    _response(
                        book["path"] + quote_name(name),
                        f"<D:getetag>{escape(_etag(text))}</D:getetag>"
                        f"<A:address-data>{escape(text)}</A:address-data>",
                    )
                    for name, text in book["items"].items()
                ]
                return self._reply(207, _ms(items), {"Content-Type": "application/xml"})
        self._reply(404, "not found")

    def do_PUT(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._unauthorized()
        body = self._read_body()
        path = unquote(urlsplit(self.path).path)
        for cal in self.store.calendars.values():
            if path.startswith(cal["path"]) and path.endswith(".ics"):
                if not cal["writable"]:
                    return self._reply(403, "read only calendar")
                name = path[len(cal["path"]) :]
                exists = name in cal["items"]
                if self.headers.get("If-None-Match") == "*" and exists:
                    return self._reply(412, "already exists")
                if_match = self.headers.get("If-Match")
                if if_match and exists and if_match.strip('"') != _etag(cal["items"][name]).strip('"'):
                    return self._reply(412, "etag mismatch")
                cal["items"][name] = body
                return self._reply(201 if not exists else 204, "", {"ETag": _etag(body)})
        self._reply(404, "not found")

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._unauthorized()
        path = unquote(urlsplit(self.path).path)
        for cal in self.store.calendars.values():
            if path.startswith(cal["path"]) and path.endswith(".ics"):
                name = path[len(cal["path"]) :]
                if name in cal["items"]:
                    del cal["items"][name]
                    return self._reply(204, "")
        self._reply(404, "not found")

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._unauthorized()
        path = unquote(urlsplit(self.path).path)
        for cal in self.store.calendars.values():
            if path.startswith(cal["path"]) and path.endswith(".ics"):
                name = path[len(cal["path"]) :]
                if name in cal["items"]:
                    return self._reply(200, cal["items"][name])
        for book in self.store.books.values():
            if path.startswith(book["path"]) and path.endswith(".vcf"):
                name = path[len(book["path"]) :]
                if name in book["items"]:
                    return self._reply(200, book["items"][name])
        self._reply(404, "not found")


def quote_name(name: str) -> str:
    from urllib.parse import quote

    return quote(name)


@pytest.fixture
def dav():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    store = _Store()
    server.store = store  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", store
    finally:
        server.shutdown()
        server.server_close()


def _services(base_url: str, tmp_path: Path, **overrides) -> FakeServices:
    settings = {
        "url": base_url,
        "username": "test",
        "calendar": True,
        "tasks": True,
        "contacts": True,
        "timezone": "America/Toronto",
        "lookahead_days": 30,
        "default_calendar": "Test Calendar",
    }
    settings.update(overrides)
    return FakeServices(
        settings=settings,
        secrets={"CALDAV_PASSWORD": "secret"},
        profile_home=tmp_path,
    )


SAMPLE_EVENT = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VEVENT\r\n"
    "UID:evt-1\r\nDTSTART;TZID=America/Toronto:20270105T160000\r\n"
    "DTEND;TZID=America/Toronto:20270105T170000\r\nSUMMARY:Team sync\r\n"
    "LOCATION:Room 1\r\nDESCRIPTION:Weekly catch-up\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)

SAMPLE_TODO = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VTODO\r\n"
    "UID:todo-1\r\nSUMMARY:Send report\r\nDUE:20270106T170000Z\r\nSTATUS:NEEDS-ACTION\r\n"
    "PRIORITY:3\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
)

SAMPLE_VCARD = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:card-1\r\nFN:Ada Lovelace\r\n"
    "EMAIL;TYPE=INTERNET:ada@example.com\r\nTEL;TYPE=CELL:+1-555-0100\r\n"
    "ORG:Analytical Engines\r\nEND:VCARD\r\n"
)


# ── iCalendar / vCard parsing ───────────────────────────────────────────────


def test_parse_event_with_tzid():
    ical = _sub("caldav_ical")
    items = ical.parse_calendar(SAMPLE_EVENT)
    assert len(items) == 1
    ev = items[0]
    assert ev.kind == "VEVENT" and ev.uid == "evt-1" and ev.summary == "Team sync"
    assert ev.location == "Room 1" and ev.description == "Weekly catch-up"
    assert ev.start.isoformat() == "2027-01-05T16:00:00-05:00"
    assert ev.end.isoformat() == "2027-01-05T17:00:00-05:00"


def test_parse_todo_and_utc_dates():
    ical = _sub("caldav_ical")
    todo = ical.parse_calendar(SAMPLE_TODO)[0]
    assert todo.kind == "VTODO" and todo.summary == "Send report"
    assert todo.due.isoformat() == "2027-01-06T17:00:00+00:00"
    assert todo.priority == 3 and todo.status == "NEEDS-ACTION"


def test_all_day_and_windows_tzid():
    ical = _sub("caldav_ical")
    text = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:ad\r\nSUMMARY:Off\r\n"
        "DTSTART;VALUE=DATE:20261231\r\nDTEND;VALUE=DATE:20270101\r\nEND:VEVENT\r\n"
        "BEGIN:VEVENT\r\nUID:win\r\nSUMMARY:Call\r\n"
        "DTSTART;TZID=Eastern Standard Time:20270102T090000\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    items = ical.parse_calendar(text)
    assert items[0].all_day is True
    assert items[0].start.strftime("%Y%m%d") == "20261231"
    assert items[1].start.isoformat() == "2027-01-02T09:00:00-05:00"


def test_set_component_properties_completes_todo():
    ical = _sub("caldav_ical")
    updated = ical.set_component_properties(
        SAMPLE_TODO, "todo-1", {"STATUS": "COMPLETED", "PERCENT-COMPLETE": "100"}
    )
    todo = ical.parse_calendar(updated)[0]
    assert todo.status == "COMPLETED" and todo.percent == 100
    assert updated.count("STATUS:") == 1


def test_recurrence_expansion():
    ical = _sub("caldav_ical")
    tz = ical.resolve_tzid("America/Toronto")
    yearly = ical.ICalItem(
        kind="VEVENT", uid="b", summary="Birthday",
        start=datetime(2020, 7, 27, tzinfo=tz), rrule="FREQ=YEARLY;INTERVAL=1",
    )
    window = (datetime(2028, 1, 1, tzinfo=tz), datetime(2029, 1, 1, tzinfo=tz))
    assert [d.strftime("%Y-%m-%d") for d in ical.occurrence_starts(yearly, *window, tz)] == ["2028-07-27"]
    weekly = ical.ICalItem(
        kind="VEVENT", uid="w", summary="Standup",
        start=datetime(2027, 1, 4, 9, 0, tzinfo=tz), rrule="FREQ=WEEKLY;BYDAY=MO,WE",
    )
    week = (datetime(2027, 1, 4, tzinfo=tz), datetime(2027, 1, 11, tzinfo=tz))
    got = [d.strftime("%a %H:%M") for d in ical.occurrence_starts(weekly, *week, tz)]
    assert got == ["Mon 09:00", "Wed 09:00"]


def test_vcard_parse():
    ical = _sub("caldav_ical")
    cards = ical.parse_vcards(SAMPLE_VCARD)
    assert cards[0]["name"] == "Ada Lovelace"
    assert cards[0]["emails"] == ["ada@example.com"]
    assert cards[0]["phones"] == ["+1-555-0100"]


def test_discover_candidates_from_srv(monkeypatch):
    discover_mod = _sub("caldav_discover")
    answers = {"_caldavs._tcp.example.com": [(0, 0, 8443, "dav.example.com")]}
    monkeypatch.setattr(discover_mod, "srv_lookup", lambda name, timeout=3.0: answers.get(name, []))
    urls = discover_mod.discover_candidates("eva@example.com")
    assert urls[0] == "https://dav.example.com:8443/"
    assert "https://example.com/.well-known/caldav/" in urls


# ── service against the fake server ─────────────────────────────────────────


def test_status_and_calendars(dav, tmp_path):
    base, store = dav
    store.calendars["Test Calendar"]["items"]["evt-1.ics"] = SAMPLE_EVENT
    svc_mod = _sub("caldav_service")
    services = _services(base, tmp_path)
    svc = svc_mod.CalDav(services)
    info = svc.status()
    assert info["reachable"] is True
    assert info["calendars"] == ["Team Calendar (shared)", "Test Calendar"]
    assert info["modules"] == {"calendar": True, "tasks": True, "contacts": True}
    rows = svc.calendars(counts=True)
    by_name = {r["name"]: r for r in rows}
    assert by_name["Test Calendar"]["count"] == 1
    assert by_name["Test Calendar"]["writable"] is True
    assert by_name["Team Calendar (shared)"]["writable"] is False
    assert by_name["Team Calendar (shared)"]["shared"] is True


def test_events_listing_and_add_and_delete(dav, tmp_path):
    base, store = dav
    store.calendars["Test Calendar"]["items"]["evt-1.ics"] = SAMPLE_EVENT
    svc_mod = _sub("caldav_service")
    svc = svc_mod.CalDav(_services(base, tmp_path))

    events = svc.events(start="2027-01-01", end="2027-02-01")
    assert [e["summary"] for e in events] == ["Team sync"]
    assert events[0]["start"] == "2027-01-05T16:00-05:00"

    created = svc.add_event(
        "Dentist", "2027-01-07 09:00", end="2027-01-07 09:30", location="Clinic"
    )
    assert created["calendar"] == "Test Calendar"
    assert any(v.startswith("BEGIN:VCALENDAR") and "Dentist" in v for v in store.calendars["Test Calendar"]["items"].values())
    assert len(svc.events(start="2027-01-01", end="2027-02-01")) == 2

    deleted = svc.delete_uid(created["uid"])
    assert deleted["deleted"] is True
    assert len(svc.events(start="2027-01-01", end="2027-02-01")) == 1


def test_tasks_add_complete(dav, tmp_path):
    base, store = dav
    store.calendars["Test Calendar"]["items"]["todo-1.ics"] = SAMPLE_TODO
    svc_mod = _sub("caldav_service")
    svc = svc_mod.CalDav(_services(base, tmp_path))

    tasks = svc.tasks()
    assert [t["summary"] for t in tasks] == ["Send report"]

    added = svc.add_task("Renew passport", due="2027-02-01", priority=2)
    assert added["calendar"] == "Test Calendar"
    assert [t["summary"] for t in svc.tasks()] == ["Send report", "Renew passport"]

    done = svc.complete_task(match="send report")
    assert done["completed"] is True
    assert [t["summary"] for t in svc.tasks()] == ["Renew passport"]
    assert [t["summary"] for t in svc.tasks(include_completed=True)] == ["Send report", "Renew passport"]
    again = svc.complete_task(uid="todo-1")
    assert again["already_completed"] is True


def test_contacts_search(dav, tmp_path):
    base, store = dav
    store.books["Contacts"]["items"]["card-1.vcf"] = SAMPLE_VCARD
    svc_mod = _sub("caldav_service")
    svc = svc_mod.CalDav(_services(base, tmp_path))
    rows = svc.contacts()
    assert len(rows) == 1 and rows[0]["name"] == "Ada Lovelace"
    assert svc.contacts("ada@example.com")[0]["name"] == "Ada Lovelace"
    assert svc.contacts("nobody") == []


def test_sync_writes_cache_and_state(dav, tmp_path):
    base, store = dav
    store.calendars["Test Calendar"]["items"]["evt-1.ics"] = SAMPLE_EVENT
    store.calendars["Test Calendar"]["items"]["todo-1.ics"] = SAMPLE_TODO
    store.books["Contacts"]["items"]["card-1.vcf"] = SAMPLE_VCARD
    svc_mod = _sub("caldav_service")
    services = _services(base, tmp_path)
    svc = svc_mod.CalDav(services)
    result = svc.sync()
    assert result["counts"] == {"calendar": 1, "tasks": 1, "contacts": 1}
    assert Path(result["path"]).is_file()
    assert services.state.get("last_sync")["counts"] == result["counts"]


def test_module_switches_gate_operations(dav, tmp_path):
    base, _store = dav
    svc_mod = _sub("caldav_service")
    svc = svc_mod.CalDav(_services(base, tmp_path, calendar=False, contacts=False))
    with pytest.raises(svc_mod.CalDavError):
        svc.events()
    with pytest.raises(svc_mod.CalDavError):
        svc.contacts()
    # tasks still work
    assert svc.tasks() == []


def test_read_only_calendar_refuses_put(dav, tmp_path):
    base, _store = dav
    svc_mod = _sub("caldav_service")
    client_mod = _sub("caldav_client")
    svc = svc_mod.CalDav(_services(base, tmp_path, default_calendar="Team Calendar"))
    with pytest.raises(client_mod.DavError) as excinfo:
        svc.add_event("Nope", "2027-01-07 09:00")
    assert excinfo.value.status == 403


# ── CLI and tools via TestHost ──────────────────────────────────────────────


def test_cli_status_events_and_json(dav, tmp_path):
    base, store = dav
    store.calendars["Test Calendar"]["items"]["evt-1.ics"] = SAMPLE_EVENT
    pkg = _plugin()
    services = _services(base, tmp_path)
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        result = host.run_command("caldav status")
        assert result.status == 0 and "Reachable:  yes" in result.text
        assert "Test Calendar" in result.text
        events = host.run_command("caldav events", ["--start", "2027-01-01", "--end", "2027-02-01"])
        assert events.status == 0 and "Team sync" in events.text
        raw = host.run_command(
            "caldav events", {"start": "2027-01-01", "end": "2027-02-01", "json": True}
        )
        import json

        payload = json.loads(raw.text)
        assert payload[0]["summary"] == "Team sync"


def test_tools_through_testhost(dav, tmp_path):
    base, store = dav
    store.calendars["Test Calendar"]["items"]["evt-1.ics"] = SAMPLE_EVENT
    pkg = _plugin()
    services = _services(base, tmp_path)
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        listed = host.call_tool("caldav_list_events", {"start": "2027-01-01", "end": "2027-02-01"})
        assert listed["count"] == 1 and listed["events"][0]["summary"] == "Team sync"
        created = host.call_tool("caldav_add_event", {"summary": "Lunch", "start": "2027-01-08 12:00"})
        assert created["summary"] == "Lunch"
        tasks = host.call_tool("caldav_list_tasks", {})
        assert tasks["count"] == 0
        added = host.call_tool("caldav_add_task", {"summary": "Buy milk", "due": "2027-01-09"})
        assert added["uid"]
        listed_tasks = host.call_tool("caldav_list_tasks", {})
        assert listed_tasks["tasks"][0]["summary"] == "Buy milk"
        done = host.call_tool("caldav_complete_task", {"uid": added["uid"]})
        assert done["completed"] is True
        status = host.call_tool("caldav_status", {})
        assert status["reachable"] is True
