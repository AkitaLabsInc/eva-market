"""Auto-discovery for CalDAV servers: DNS SRV records and well-known URLs.

``_caldavs._tcp.<domain>`` and ``_caldav._tcp.<domain>`` SRV records are looked up
with a tiny stub resolver speaking DNS over UDP (no third-party packages), then
``https://<domain>/.well-known/caldav`` is offered as a fallback.
"""

from __future__ import annotations

import random
import socket
import struct

_SRV_TYPE = 33


def _resolvers() -> list[str]:
    """Nameservers from /etc/resolv.conf (NetBSD, Linux and FreeBSD all use it)."""
    servers: list[str] = []
    try:
        with open("/etc/resolv.conf", "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if line.startswith("nameserver"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1] not in servers:
                        servers.append(parts[1])
    except OSError:
        pass
    return servers


def _encode_name(name: str) -> bytes:
    out = b""
    for label in name.rstrip(".").split("."):
        raw = label.encode("idna")
        if not 0 < len(raw) < 64:
            return b"\x00"
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def _read_name(data: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    end_offset = offset
    jumped = False
    hops = 0
    while offset < len(data):
        length = data[offset]
        if length == 0:
            offset += 1
            if not jumped:
                end_offset = offset
            break
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(data):
                break
            pointer = ((length & 0x3F) << 8) | data[offset + 1]
            if not jumped:
                end_offset = offset + 2
            offset = pointer
            jumped = True
            hops += 1
            if hops > 20:
                break
            continue
        offset += 1
        labels.append(data[offset : offset + length].decode("ascii", "replace"))
        offset += length
        if not jumped:
            end_offset = offset
    return ".".join(labels), end_offset


def _parse_srv_response(data: bytes) -> list[tuple[int, int, int, str]]:
    if len(data) < 12:
        return []
    qdcount, ancount = struct.unpack(">HH", data[4:8])
    offset = 12
    for _ in range(qdcount):
        _name, offset = _read_name(data, offset)
        offset += 4
    out: list[tuple[int, int, int, str]] = []
    for _ in range(ancount):
        if offset >= len(data):
            break
        _name, offset = _read_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, _rclass, _ttl, rdlen = struct.unpack(">HHIH", data[offset : offset + 10])
        offset += 10
        rdata_offset = offset
        if rtype == _SRV_TYPE and rdlen >= 7:
            priority, weight, port = struct.unpack(">HHH", data[offset : offset + 6])
            target, _ = _read_name(data, offset + 6)
            out.append((priority, weight, port, target.rstrip(".")))
        offset = rdata_offset + rdlen
        if offset > len(data):
            break
    out.sort(key=lambda row: (row[0], -row[1]))
    return out


def srv_lookup(name: str, timeout: float = 3.0) -> list[tuple[int, int, int, str]]:
    """Look up SRV records for ``name`` using the system resolver (UDP, stdlib only)."""
    query_id = random.randrange(0, 0xFFFF)
    packet = (
        struct.pack(">HHHHHH", query_id, 0x0100, 1, 0, 0, 0)
        + _encode_name(name)
        + struct.pack(">HH", _SRV_TYPE, 1)
    )
    servers = _resolvers()
    if not servers:
        return []
    for server in servers:
        family = socket.AF_INET6 if ":" in server else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_DGRAM)
        try:
            sock.settimeout(timeout)
            sock.sendto(packet, (server, 53))
            data, _ = sock.recvfrom(4096)
        except OSError:
            continue
        finally:
            sock.close()
        if len(data) >= 12 and struct.unpack(">H", data[:2])[0] == query_id:
            return _parse_srv_response(data)
    return []


def discover_candidates(identifier: str) -> list[str]:
    """Candidate base URLs for a CalDAV account (``user@domain`` or a bare domain)."""
    text = (identifier or "").strip().lower()
    domain = text.rsplit("@", 1)[-1] if "@" in text else text
    urls: list[str] = []

    def add(url: str) -> None:
        url = url.rstrip("/") + "/"
        if url not in urls:
            urls.append(url)

    if domain:
        for service, scheme in (("_caldavs._tcp." + domain, "https"), ("_caldav._tcp." + domain, "http")):
            for _priority, _weight, port, target in srv_lookup(service):
                if not target or target == ".":
                    continue
                default_port = 443 if scheme == "https" else 80
                netloc = target if port == default_port else f"{target}:{port}"
                add(f"{scheme}://{netloc}/")
        add(f"https://{domain}/.well-known/caldav")
    return urls
