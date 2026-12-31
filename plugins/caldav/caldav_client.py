"""Minimal CalDAV / CardDAV client — standard library only.

Speaks just enough WebDAV to discover the principal and collections, run
calendar-query / addressbook-query reports, and create (PUT) or delete resources.
Basic authentication over HTTPS; every URL is resolved against the server's
base URL.
"""

from __future__ import annotations

import base64
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

DAV = "DAV:"
CALDAV = "urn:ietf:params:xml:ns:caldav"
CARDDAV = "urn:ietf:params:xml:ns:carddav"
CS = "http://calendarserver.org/ns/"

USER_AGENT = "Eva-CalDAV/0.1 (Akita Labs)"
XML_TYPE = "application/xml; charset=utf-8"


class DavError(Exception):
    """A WebDAV/CalDAV failure with an optional HTTP status."""

    def __init__(self, message: str, status: int | None = None, detail: str = ""):
        super().__init__(message)
        self.status = status
        self.detail = detail


@dataclass
class DavResponse:
    status: int
    headers: dict[str, str]
    body: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


@dataclass
class Collection:
    href: str
    name: str
    kind: str  # "calendar" | "addressbook"
    color: str = ""
    writable: bool | None = None
    owner: str = ""
    shared: bool = False


@dataclass
class Connection:
    client: "DavClient"
    principal: str
    calendar_home: str = ""
    addressbook_home: str = ""
    calendars: list[Collection] = field(default_factory=list)
    addressbooks: list[Collection] = field(default_factory=list)


class DavClient:
    def __init__(self, base_url: str, username: str, password: str, *, timeout: float = 30.0):
        if not base_url.startswith(("http://", "https://")):
            raise DavError(f"not an http(s) URL: {base_url!r}")
        self.base_url = base_url.rstrip("/") + "/"
        parts = urllib.parse.urlsplit(self.base_url)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.username = username
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self._auth = f"Basic {token}"
        self.timeout = timeout

    def absolute(self, href: str) -> str:
        return urllib.parse.urljoin(self.base_url, href)

    def request(
        self,
        method: str,
        url: str,
        *,
        body: str | bytes | None = None,
        headers: dict[str, str] | None = None,
        depth: int | None = None,
    ) -> DavResponse:
        target = self.absolute(url)
        data = body.encode("utf-8") if isinstance(body, str) else body
        merged = {
            "Authorization": self._auth,
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
        }
        if headers:
            merged.update(headers)
        request = urllib.request.Request(target, data=data, headers=merged, method=method)
        if depth is not None:
            request.add_header("Depth", str(depth))
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                raw = resp.read()
                return DavResponse(
                    resp.status,
                    {k.lower(): v for k, v in resp.headers.items()},
                    raw.decode("utf-8", "replace"),
                )
        except urllib.error.HTTPError as exc:
            try:
                payload = exc.read().decode("utf-8", "replace")
            except Exception:
                payload = ""
            hdrs = {k.lower(): v for k, v in (exc.headers or {}).items()}
            return DavResponse(exc.code, hdrs, payload)
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise DavError(f"cannot reach {self.origin}: {reason}") from exc


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


@dataclass
class DavEntry:
    href: str
    props: dict[str, ET.Element] = field(default_factory=dict)
    status: str = ""

    def text(self, name: str) -> str:
        element = self.props.get(name)
        if element is None:
            return ""
        return (element.text or "").strip()


def parse_multistatus(xml_text: str) -> list[DavEntry]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise DavError(f"server returned invalid XML: {exc}", detail=xml_text[:300]) from exc
    entries: list[DavEntry] = []
    for response in root.iter(f"{{{DAV}}}response"):
        href = (response.findtext(f"{{{DAV}}}href") or "").strip()
        props: dict[str, ET.Element] = {}
        status = ""
        for propstat in response.findall(f"{{{DAV}}}propstat"):
            stat = (propstat.findtext(f"{{{DAV}}}status") or "").strip()
            prop = propstat.find(f"{{{DAV}}}prop")
            if prop is None:
                continue
            if " 200 " in f" {stat} " or stat.endswith("200 OK"):
                for child in prop:
                    props[_local(child.tag)] = child
            elif not status:
                status = stat
        entries.append(DavEntry(href=href, props=props, status=status))
    return entries


def _propfind_body(props: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
        'xmlns:a="urn:ietf:params:xml:ns:carddav" xmlns:cs="http://calendarserver.org/ns/">'
        f"<d:prop>{props}</d:prop></d:propfind>"
    )


def _expect(response: DavResponse, what: str, ok: tuple[int, ...] = (200, 207)) -> DavResponse:
    if response.status == 401:
        raise DavError(
            "authentication failed (401) — check the CalDAV username and password",
            status=401,
            detail=response.body[:200],
        )
    if response.status not in ok:
        hint = ""
        if response.status == 403:
            hint = " (forbidden — the account may lack access)"
        elif response.status == 404:
            hint = " (not found — is this the right server URL?)"
        raise DavError(
            f"{what} failed with HTTP {response.status}{hint}",
            status=response.status,
            detail=response.body[:300],
        )
    return response


def _first_href(element: ET.Element | None) -> str:
    if element is None:
        return ""
    href = element.findtext(f"{{{DAV}}}href")
    if href:
        return href.strip()
    nested = element.find(f".//{{{DAV}}}href")
    return (nested.text or "").strip() if nested is not None else ""


def _current_user_principal(client: DavClient) -> str:
    response = client.request(
        "PROPFIND",
        client.base_url,
        body=_propfind_body("<d:current-user-principal/>"),
        headers={"Content-Type": XML_TYPE},
        depth=0,
    )
    _expect(response, "PROPFIND current-user-principal")
    root = ET.fromstring(response.body)
    for element in root.iter(f"{{{DAV}}}current-user-principal"):
        href = _first_href(element)
        if href:
            return href
    raise DavError(
        "server did not return a CalDAV principal — is this a CalDAV server?",
        detail=response.body[:300],
    )


def _home_sets(client: DavClient, principal: str) -> tuple[str, str]:
    response = client.request(
        "PROPFIND",
        principal,
        body=_propfind_body("<c:calendar-home-set/><a:address-book-home-set/>"),
        headers={"Content-Type": XML_TYPE},
        depth=0,
    )
    _expect(response, "PROPFIND principal")
    root = ET.fromstring(response.body)
    calendar_home = ""
    addressbook_home = ""
    for element in root.iter(f"{{{CALDAV}}}calendar-home-set"):
        calendar_home = _first_href(element)
    for element in root.iter(f"{{{CARDDAV}}}address-book-home-set"):
        addressbook_home = _first_href(element)
    return calendar_home, addressbook_home


def _privileges(element: ET.Element | None) -> set[str]:
    if element is None:
        return set()
    out: set[str] = set()
    for privilege in element.iter(f"{{{DAV}}}privilege"):
        for child in privilege:
            out.add(_local(child.tag))
    return out


def home_collections(client: DavClient, home: str) -> list[Collection]:
    """List calendars and address books directly under a DAV home."""
    if not home:
        return []
    props = "<d:displayname/><d:resourcetype/><cs:calendar-color/><d:current-user-privilege-set/><d:owner/>"
    response = client.request(
        "PROPFIND", home, body=_propfind_body(props), headers={"Content-Type": XML_TYPE}, depth=1
    )
    _expect(response, f"PROPFIND {home}")
    home_path = urllib.parse.urlsplit(client.absolute(home)).path.rstrip("/") + "/"
    out: list[Collection] = []
    for entry in parse_multistatus(response.body):
        if not entry.href:
            continue
        entry_path = urllib.parse.urlsplit(client.absolute(entry.href)).path.rstrip("/") + "/"
        if entry_path == home_path:
            continue
        resourcetype = entry.props.get("resourcetype")
        kinds: set[str] = set()
        if resourcetype is not None:
            kinds = {_local(child.tag) for child in resourcetype}
        if "calendar" in kinds:
            kind = "calendar"
        elif "addressbook" in kinds:
            kind = "addressbook"
        else:
            continue
        name = entry.text("displayname")
        if not name:
            name = urllib.parse.unquote(entry_path.rstrip("/").rsplit("/", 1)[-1])
        privileges = _privileges(entry.props.get("current-user-privilege-set"))
        if privileges:
            writable: bool | None = any(p in privileges for p in ("write", "write-content", "bind", "all"))
        else:
            writable = None
        color_el = entry.props.get("calendar-color")
        color = (color_el.text or "").strip() if color_el is not None else ""
        shared = "shared-owner" in kinds
        owner = _first_href(entry.props.get("owner"))
        out.append(
            Collection(
                href=client.absolute(entry.href),
                name=name,
                kind=kind,
                color=color,
                writable=writable,
                owner=owner,
                shared=shared,
            )
        )
    out.sort(key=lambda c: c.name.lower())
    return out


def list_collections(client: DavClient, home: str, kind: str) -> list[Collection]:
    """List calendars (kind="calendar") or address books (kind="addressbook") under ``home``."""
    return [c for c in home_collections(client, home) if c.kind == kind]


def discover(base_url: str, username: str, password: str, *, timeout: float = 30.0) -> Connection:
    """Connect and discover the principal, homes and collections."""
    client = DavClient(base_url, username, password, timeout=timeout)
    principal = _current_user_principal(client)
    calendar_home, addressbook_home = _home_sets(client, principal)
    # Some servers (Radicale, for one) do not advertise an address-book-home-set and keep
    # address books under the same home as calendars — so enumerate every distinct home.
    calendars: list[Collection] = []
    addressbooks: list[Collection] = []
    seen_homes: list[str] = []
    for home in (calendar_home, addressbook_home):
        if home and home not in seen_homes:
            seen_homes.append(home)
    for home in seen_homes:
        for col in home_collections(client, home):
            if col.kind == "calendar":
                calendars.append(col)
            else:
                addressbooks.append(col)
    return Connection(
        client=client,
        principal=client.absolute(principal),
        calendar_home=client.absolute(calendar_home) if calendar_home else "",
        addressbook_home=client.absolute(addressbook_home) if addressbook_home else "",
        calendars=calendars,
        addressbooks=addressbooks,
    )


def _list_resources(client: DavClient, collection_href: str) -> list[tuple[str, str, str]]:
    """Fallback: PROPFIND depth 1 for etags, then GET each .ics/.vcf resource."""
    response = client.request(
        "PROPFIND",
        collection_href,
        body=_propfind_body("<d:getetag/><d:resourcetype/>"),
        headers={"Content-Type": XML_TYPE},
        depth=1,
    )
    _expect(response, f"PROPFIND {collection_href}")
    out: list[tuple[str, str, str]] = []
    for entry in parse_multistatus(response.body):
        href = entry.href
        if not href or not href.lower().endswith((".ics", ".vcf")):
            continue
        fetched = client.request("GET", href)
        if fetched.ok:
            out.append((client.absolute(href), entry.text("getetag"), fetched.body))
    return out


def _query(client: DavClient, href: str, body: str) -> list[tuple[str, str, str]]:
    response = client.request("REPORT", href, body=body, headers={"Content-Type": XML_TYPE}, depth=1)
    if response.status in (405, 501):
        # Server does not implement REPORT: fall back to listing + GET, bounded.
        return _list_resources(client, href)
    _expect(response, f"REPORT {href}")
    out: list[tuple[str, str, str]] = []
    for entry in parse_multistatus(response.body):
        if entry.status and "404" in entry.status:
            continue
        etag = entry.text("getetag")
        data = entry.props.get("calendar-data")
        if data is None:
            data = entry.props.get("address-data")
        if data is None or not (data.text or "").strip():
            continue
        out.append((client.absolute(entry.href), etag, data.text or ""))
    return out


def calendar_query(client: DavClient, href: str, comp: str = "VEVENT") -> list[tuple[str, str, str]]:
    """Run a calendar-query REPORT. Returns (resource_href, etag, ics_text) tuples."""
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        "<d:prop><d:getetag/><c:calendar-data/></d:prop>"
        f'<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="{comp}"/></c:comp-filter></c:filter>'
        "</c:calendar-query>"
    )
    return _query(client, href, body)


def addressbook_query(client: DavClient, href: str) -> list[tuple[str, str, str]]:
    """Run an addressbook-query REPORT. Returns (resource_href, etag, vcf_text) tuples."""
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<a:addressbook-query xmlns:d="DAV:" xmlns:a="urn:ietf:params:xml:ns:carddav">'
        "<d:prop><d:getetag/><a:address-data/></d:prop>"
        "</a:addressbook-query>"
    )
    return _query(client, href, body)


def count_resources(client: DavClient, collection_href: str, suffix: str = ".ics") -> int:
    """Count resources with ``suffix`` directly under a collection (PROPFIND depth 1)."""
    response = client.request(
        "PROPFIND",
        collection_href,
        body=_propfind_body("<d:getetag/>"),
        headers={"Content-Type": XML_TYPE},
        depth=1,
    )
    _expect(response, f"PROPFIND {collection_href}")
    count = 0
    base_path = urllib.parse.urlsplit(client.absolute(collection_href)).path.rstrip("/") + "/"
    for entry in parse_multistatus(response.body):
        path = urllib.parse.urlsplit(client.absolute(entry.href)).path
        if path.startswith(base_path) and path.endswith(suffix) and "/" not in path[len(base_path) :]:
            count += 1
    return count


def put_resource(
    client: DavClient,
    collection_href: str,
    filename: str,
    text: str,
    *,
    href: str | None = None,
    if_none_match: bool = False,
    if_match: str | None = None,
    content_type: str = "text/calendar; charset=utf-8",
) -> tuple[str, str]:
    """PUT a resource into a collection (or at an explicit href). Returns (href, ETag)."""
    target = href if href else collection_href.rstrip("/") + "/" + urllib.parse.quote(filename)
    headers = {"Content-Type": content_type}
    if if_none_match:
        headers["If-None-Match"] = "*"
    if if_match:
        value = if_match.strip()
        if not (value.startswith('"') or value.startswith("W/")):
            value = f'"{value}"'
        headers["If-Match"] = value
    response = client.request("PUT", target, body=text, headers=headers)
    if response.status not in (200, 201, 204):
        raise DavError(
            f"PUT {filename} failed with HTTP {response.status}",
            status=response.status,
            detail=response.body[:300],
        )
    return client.absolute(target), response.headers.get("etag", "")


def delete_resource(client: DavClient, href: str, etag: str | None = None) -> None:
    headers: dict[str, str] = {}
    if etag:
        value = etag.strip()
        if not (value.startswith('"') or value.startswith("W/")):
            value = f'"{value}"'
        headers["If-Match"] = value
    response = client.request("DELETE", href, headers=headers)
    if response.status not in (200, 202, 204, 404):
        raise DavError(
            f"DELETE failed with HTTP {response.status}", status=response.status, detail=response.body[:300]
        )
