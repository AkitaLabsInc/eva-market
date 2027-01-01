"""Generate the small synthetic GTFS-Realtime protobuf fixtures used by the tests.

No live STM or TransLink API key was available when this plugin was written, so the
protobuf fixtures are encoded here from the documented GTFS-Realtime field numbers
(https://github.com/google/transit/blob/master/gtfs-realtime/proto/gtfs-realtime.proto)
rather than captured from those agencies. The decoder is additionally exercised against
a real keyless capture: ``mbta_vehicle_positions.pb`` (MBTA ``VehiclePositions.pb``).

Run from this directory:  python3 generate_protobuf_fixtures.py
"""

from __future__ import annotations

import struct
from pathlib import Path

OUT = Path(__file__).resolve().parent


# ── protobuf encoding primitives ───────────────────────────────────────────────


def varint(value: int) -> bytes:
    out = bytearray()
    value &= 0xFFFFFFFFFFFFFFFF
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def key(number: int, wire: int) -> bytes:
    return varint((number << 3) | wire)


def f_varint(number: int, value: int) -> bytes:
    return key(number, 0) + varint(value)


def f_bytes(number: int, value: bytes) -> bytes:
    return key(number, 2) + varint(len(value)) + value


def f_string(number: int, text: str) -> bytes:
    return f_bytes(number, text.encode("utf-8"))


def f_float(number: int, value: float) -> bytes:
    return key(number, 5) + struct.pack("<f", value)


def f_double(number: int, value: float) -> bytes:
    return key(number, 1) + struct.pack("<d", value)


# ── GTFS-RT message encoders ───────────────────────────────────────────────────


def header(timestamp: int, version: str = "2.0") -> bytes:
    return f_string(1, version) + f_varint(2, 0) + f_varint(3, timestamp)


def trip_descriptor(trip_id: str, route_id: str, direction_id: int, relationship: int = 0) -> bytes:
    return (
        f_string(1, trip_id)
        + f_string(5, route_id)
        + f_varint(6, direction_id)
        + f_varint(4, relationship)
    )


def vehicle_descriptor(vehicle_id: str, label: str | None = None) -> bytes:
    out = f_string(1, vehicle_id)
    if label:
        out += f_string(2, label)
    return out


def position(lat: float, lon: float, bearing: float, speed: float) -> bytes:
    return (
        f_float(1, lat)
        + f_float(2, lon)
        + f_float(3, bearing)
        + f_float(5, speed)
    )


def vehicle_position(
    *,
    entity_id: str,
    trip: bytes | None,
    lat: float,
    lon: float,
    timestamp: int,
    vehicle: str,
    stop_id: str | None = None,
    stop_sequence: int | None = None,
    status: int = 2,
    occupancy: int | None = None,
) -> bytes:
    body = f_bytes(2, position(lat, lon, 90.0, 0.0))
    if trip is not None:
        body = f_bytes(1, trip) + body
    if stop_sequence is not None:
        body += f_varint(3, stop_sequence)
    body += f_varint(4, status)
    body += f_varint(5, timestamp)
    if stop_id is not None:
        body += f_string(7, stop_id)
    body += f_bytes(8, vehicle_descriptor(vehicle))
    if occupancy is not None:
        body += f_varint(9, occupancy)
    return f_string(1, entity_id) + f_bytes(4, body)


def stop_time_event(time: int | None, delay: int | None = None) -> bytes:
    out = b""
    if delay is not None:
        out += f_varint(1, delay)
    if time is not None:
        out += f_varint(2, time)
    return out


def stop_time_update(
    stop_sequence: int,
    stop_id: str,
    arrival_time: int | None,
    departure_time: int | None,
    relationship: int = 0,
) -> bytes:
    out = f_varint(1, stop_sequence) + f_string(4, stop_id)
    if arrival_time is not None:
        out += f_bytes(2, stop_time_event(arrival_time))
    if departure_time is not None:
        out += f_bytes(3, stop_time_event(departure_time))
    return out + f_varint(5, relationship)


def trip_update(
    entity_id: str,
    trip: bytes,
    vehicle: str,
    timestamp: int,
    stop_updates: list[bytes],
) -> bytes:
    body = f_bytes(1, trip)
    for item in stop_updates:
        body += f_bytes(2, item)
    body += f_bytes(3, vehicle_descriptor(vehicle))
    body += f_varint(4, timestamp)
    return f_string(1, entity_id) + f_bytes(3, body)


def translated_string(text: str, language: str = "en") -> bytes:
    return f_bytes(1, f_string(1, text) + f_string(2, language))


def selector(**kwargs) -> bytes:
    out = b""
    if kwargs.get("agency_id"):
        out += f_string(1, kwargs["agency_id"])
    if kwargs.get("route_id"):
        out += f_string(2, kwargs["route_id"])
    if kwargs.get("route_type") is not None:
        out += f_varint(3, kwargs["route_type"])
    if kwargs.get("trip"):
        out += f_bytes(4, kwargs["trip"])
    if kwargs.get("stop_id"):
        out += f_string(5, kwargs["stop_id"])
    if kwargs.get("direction_id") is not None:
        out += f_varint(6, kwargs["direction_id"])
    return out


def alert(
    entity_id: str,
    start: int | None,
    end: int | None,
    selectors: list[bytes],
    cause: int | None,
    effect: int | None,
    header_text: str,
    description_text: str | None = None,
    severity: int | None = None,
) -> bytes:
    body = b""
    if start is not None or end is not None:
        period = b""
        if start is not None:
            period += f_varint(1, start)
        if end is not None:
            period += f_varint(2, end)
        body += f_bytes(1, period)
    for item in selectors:
        body += f_bytes(5, item)
    if cause is not None:
        body += f_varint(6, cause)
    if effect is not None:
        body += f_varint(7, effect)
    body += f_bytes(10, translated_string(header_text))
    if description_text:
        body += f_bytes(11, translated_string(description_text))
    if severity is not None:
        body += f_varint(14, severity)
    return f_string(1, entity_id) + f_bytes(5, body)


def feed(timestamp: int, entities: list[bytes]) -> bytes:
    out = f_bytes(1, header(timestamp))
    for entity in entities:
        out += f_bytes(2, entity)
    return out


def write(name: str, data: bytes) -> None:
    (OUT / name).write_bytes(data)
    print(f"wrote {name} ({len(data)} bytes)")


def main() -> None:
    # STM vehicle positions (protobuf, apiKey header)
    write(
        "stm_vehicles.pb",
        feed(
            1798845400,
            [
                vehicle_position(
                    entity_id="stm-v-1",
                    trip=trip_descriptor("stm-trip-1", "141", 1),
                    lat=45.5089,
                    lon=-73.5617,
                    timestamp=1798845390,
                    vehicle="31-101",
                    stop_id="52411",
                    stop_sequence=7,
                    status=1,
                    occupancy=2,
                ),
                vehicle_position(
                    entity_id="stm-v-2",
                    trip=None,
                    lat=45.5210,
                    lon=-73.5673,
                    timestamp=1798845385,
                    vehicle="31-102",
                    occupancy=0,
                ),
            ],
        ),
    )

    # STM trip updates
    write(
        "stm_trips.pb",
        feed(
            1798845400,
            [
                trip_update(
                    "stm-tu-1",
                    trip_descriptor("stm-trip-1", "141", 1),
                    "31-101",
                    1798845395,
                    [
                        stop_time_update(8, "52412", 1798845700, 1798845710),
                        stop_time_update(9, "52413", 1798845800, None, relationship=1),
                    ],
                )
            ],
        ),
    )

    # TransLink vehicle positions
    write(
        "translink_vehicles.pb",
        feed(
            1798845400,
            [
                vehicle_position(
                    entity_id="tl-v-1",
                    trip=trip_descriptor("tl-trip-1", "099", 0),
                    lat=49.2827,
                    lon=-123.1207,
                    timestamp=1798845390,
                    vehicle="V-2201",
                    stop_id="50001",
                    stop_sequence=3,
                    status=0,
                    occupancy=1,
                )
            ],
        ),
    )

    # TransLink alerts: one active period, one expired
    write(
        "translink_alerts.pb",
        feed(
            1798845400,
            [
                alert(
                    "tl-al-1",
                    1798800000,
                    1798900000,
                    [selector(route_id="099", stop_id="50001"), selector(route_id="099")],
                    8,  # WEATHER
                    3,  # SIGNIFICANT_DELAYS
                    "099 Broadway delays due to snow",
                    "Expect 20 minute delays.",
                    3,  # WARNING
                ),
                alert(
                    "tl-al-2",
                    1791000000,
                    1792000000,
                    [selector(route_id="010")],
                    1,  # UNKNOWN_CAUSE
                    1,  # NO_SERVICE
                    "Old alert",
                ),
            ],
        ),
    )


if __name__ == "__main__":
    main()
