"""Transports for the meshtastic plugin: local simulator, optional serial/TCP radio.

The simulator is always available and is the default. Real radios use the optional
``meshtastic`` Python package; nothing is imported, opened or dialled until a tool or CLI
call actually sends or listens with transport set to serial/tcp.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable


class TransportError(RuntimeError):
    """A radio transport could not send or receive."""


class SimTransport:
    name = "sim"

    def available(self) -> bool:
        return True

    def send(self, record: dict[str, Any]) -> dict[str, Any]:
        # The simulator has no radio: a message is "sent" immediately; want_ack earns an ack.
        return {"ok": True, "status": "sent", "ack": bool(record.get("want_ack"))}

    def close(self) -> None:
        return None


def library_available() -> bool:
    try:
        import meshtastic  # noqa: F401
    except Exception:
        return False
    return True


class LibraryTransport:
    """Send through a real Meshtastic radio via the optional ``meshtastic`` package."""

    def __init__(self, settings: dict[str, Any], *, on_error: Callable[[str], None] | None = None) -> None:
        self.settings = settings
        self.name = str(settings.get("transport") or "sim")
        self._on_error = on_error
        self._interface: Any = None

    def available(self) -> bool:
        if not library_available():
            return False
        if self.name == "serial":
            return bool(str(self.settings.get("serial_port") or "").strip())
        return bool(str(self.settings.get("tcp_host") or "").strip())

    def _connect(self) -> Any:
        if self._interface is not None:
            return self._interface
        if not library_available():
            raise TransportError(
                "the optional 'meshtastic' Python package is not installed; keep transport=sim or install it")
        try:
            if self.name == "serial":
                port = str(self.settings.get("serial_port") or "").strip()
                if not port:
                    raise TransportError("transport=serial needs serial_port configured")
                from meshtastic.serial_interface import SerialInterface
                self._interface = SerialInterface(devPath=port)
            elif self.name == "tcp":
                host = str(self.settings.get("tcp_host") or "").strip()
                if not host:
                    raise TransportError("transport=tcp needs tcp_host configured")
                from meshtastic.tcp_interface import TCPInterface
                self._interface = TCPInterface(hostname=host, portNumber=int(self.settings.get("tcp_port") or 4403))
            else:
                raise TransportError(f"unknown transport {self.name!r}")
        except TransportError:
            raise
        except Exception as exc:  # noqa: BLE001 - third-party library boundary
            raise TransportError(f"could not open Meshtastic radio ({type(exc).__name__}): {exc}") from exc
        return self._interface

    def send(self, record: dict[str, Any]) -> dict[str, Any]:
        interface = self._connect()
        try:
            kwargs: dict[str, Any] = {"wantAck": bool(record.get("want_ack"))}
            if self.name == "serial" or self.name == "tcp":
                kwargs["channelIndex"] = int(self.settings.get("listen_channel_index") or 0)
            interface.sendText(text=record["body"], destinationId=record["to"], **kwargs)
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"Meshtastic send failed ({type(exc).__name__}): {exc}") from exc
        return {"ok": True, "status": "sent", "ack": False}

    def close(self) -> None:
        if self._interface is not None:
            try:
                self._interface.close()
            except Exception:
                pass
            self._interface = None


def make_transport(settings: dict[str, Any]) -> Any:
    name = str(settings.get("transport") or "sim").strip().lower()
    if name == "sim":
        return SimTransport()
    if name in ("serial", "tcp"):
        return LibraryTransport(settings)
    raise TransportError(f"unknown transport {name!r}: use sim, serial or tcp")


def _packet_to_record(packet: dict[str, Any], settings: dict[str, Any], now: int | None = None) -> dict[str, Any]:
    """Translate a meshtastic.receive packet dict into our incoming record shape."""
    decoded = packet.get("decoded") or {}
    portnum = str(decoded.get("portnum") or "")
    text = decoded.get("text")
    if text is None and decoded.get("payload") is not None:
        raw = decoded.get("payload")
        if isinstance(raw, (bytes, bytearray)):
            text = raw.decode("utf-8", errors="replace")
        else:
            text = str(raw)
    sender = str(packet.get("fromId") or packet.get("from") or "")
    recipient = str(packet.get("toId") or packet.get("to") or "^all")
    record: dict[str, Any] = {
        "from": sender, "to": recipient, "body": str(text or ""), "channel": str(packet.get("channel") or ""),
        "uid": str(packet.get("id") or ""), "at": int(packet.get("rxTime") or (now or time.time())),
        "snr": packet.get("rxSnr"), "rssi": packet.get("rxRssi"),
    }
    if portnum == "POSITION_APP":
        record["kind"] = "position"
        pos = decoded.get("position") or {}
        record["payload"] = {"lat": pos.get("latitudeI", 0) / 1e7 if pos.get("latitudeI") else pos.get("latitude"),
                             "lon": pos.get("longitudeI", 0) / 1e7 if pos.get("longitudeI") else pos.get("longitude"),
                             "alt": pos.get("altitude")}
    elif portnum == "TELEMETRY_APP":
        record["kind"] = "telemetry"
        record["payload"] = decoded.get("telemetry") or {}
    else:
        record["kind"] = "text"
    return record


def listen(service: Any, seconds: float = 30.0) -> dict[str, Any]:
    """Block listening for incoming packets with the optional library, storing them locally."""
    settings = service.settings_snapshot()
    transport = LibraryTransport(settings)
    if not library_available():
        raise TransportError("the optional 'meshtastic' Python package is not installed")
    interface = transport._connect()
    received: list[dict[str, Any]] = []

    def _on_receive(packet: dict[str, Any], interface: Any = None) -> None:  # noqa: ANN001
        try:
            record = _packet_to_record(packet, settings)
            stored = service.ingest_incoming(record)
            received.append(stored)
        except Exception:
            pass

    try:
        from pubsub import pub
        pub.subscribe(_on_receive, "meshtastic.receive")
    except Exception:
        pass
    try:
        deadline = time.time() + max(1.0, float(seconds))
        while time.time() < deadline:
            time.sleep(0.25)
    finally:
        try:
            from pubsub import pub
            pub.unsubscribe(_on_receive, "meshtastic.receive")
        except Exception:
            pass
        transport.close()
    return {"ok": True, "seconds": seconds, "received": len(received), "messages": received}
