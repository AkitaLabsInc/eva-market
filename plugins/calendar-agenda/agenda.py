"""Core agenda logic: fetch today's events and record what happened to them.

Transport is deliberately thin. Every Calendar v3 call is handed to Eva's
OAuth service under the ``google`` client declared in ``plugin.yaml``; this
module stores nothing, refreshes nothing and never sees a bearer token.

What happened to an event is kept on the event itself, in private extended
properties, under Eva-first keys (``evaAgenda*``). Values written under the
older ``hermesAgenda*`` key names are still understood when reading, and are
migrated to the new keys the next time the event's state is written, so
recorded outcomes and a saved original end survive the rename. The event's
visible summary and its Calendar status are never used as storage.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, time, timedelta
from typing import Any, Callable
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from hermes_sdk import OAuthError, Services

logger = logging.getLogger(__name__)

# The agenda day always runs midnight-to-midnight in this zone, and only the
# signed-in account's primary calendar is consulted.
TZ_NAME = "Asia/Tokyo"
TZ = ZoneInfo(TZ_NAME)
PRIMARY_CALENDAR = "primary"

# Eva-side OAuth client id (see the oauth: block in plugin.yaml).
CLIENT = "google"
API_ROOT = "https://www.googleapis.com/calendar/v3"
EVENTS_SEGMENT = "/calendars/{calendar_id}/events"
TIMEOUT_SECONDS = 20.0

OUTCOMES = frozenset({"done", "interrupted", "cancelled", "skipped"})

# Private extended-property keys this implementation writes.
KEY_OUTCOME = "evaAgendaOutcome"
KEY_KEEP_SLOT = "evaAgendaKeepSlot"
KEY_UPDATED_AT = "evaAgendaUpdatedAt"
KEY_ORIGINAL_END = "evaAgendaOriginalEnd"

# Key names used by the predecessor storage format. Read for migration only;
# never written any more.
LEGACY_KEYS = {
    "outcome": "hermesAgendaOutcome",
    "keep_slot": "hermesAgendaKeepSlot",
    "updated_at": "hermesAgendaUpdatedAt",
    "original_end": "hermesAgendaOriginalEnd",
}
_LEGACY_VALUES = frozenset(LEGACY_KEYS.values())

SIGN_IN_TEXT = (
    "Calendar Agenda is not signed in to Google Calendar for this profile. "
    "Run `eva calendar-agenda login` or `eva auth add calendar-agenda:google`."
)

# A read that fails transiently is attempted twice in total; anything that
# is not transient (sign-in, upstream HTTP errors) surfaces immediately.
READ_ATTEMPTS = 2


class UpstreamError(RuntimeError):
    """Google Calendar answered with an HTTP error status."""

    def __init__(self, status: int, detail: str) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"Google Calendar returned HTTP {status}: {detail}")


class NeedsSignIn(RuntimeError):
    """This profile has no usable Google sign-in for the agenda grant."""


def _body_snippet(response: Any) -> str:
    flattened = " ".join(str(getattr(response, "text", "") or "").split())
    return flattened[:300] if flattened else "(no body)"


class CalendarGateway:
    """Calendar v3 calls routed through Eva's OAuth service.

    ``sender`` may be supplied by tests as a stand-in with the shape
    ``sender(client, method, url, json=..., headers=..., timeout=...)``;
    production code leaves it unset and the OAuth service does the sending.
    """

    def __init__(
        self,
        services: Services | None = None,
        *,
        sender: Callable[..., Any] | None = None,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        if services is None and sender is None:
            raise ValueError("CalendarGateway needs services or a sender")
        self._services = services
        self._sender = sender
        self.timeout = timeout

    # -- plumbing --------------------------------------------------------
    def _collection_path(self) -> str:
        return EVENTS_SEGMENT.format(calendar_id=quote(PRIMARY_CALENDAR, safe=""))

    def _item_path(self, event_id: str) -> str:
        return f"{self._collection_path()}/{quote(str(event_id), safe='')}"

    def _full_url(self, path: str, params: dict[str, Any] | None) -> str:
        kept = {k: v for k, v in (params or {}).items() if v is not None}
        base = f"{API_ROOT}{path}"
        return f"{base}?{urlencode(kept)}" if kept else base

    def _dispatch(
        self,
        method: str,
        url: str,
        *,
        payload: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        if self._sender is not None:
            return self._sender(
                CLIENT, method, url, json=payload, headers=headers, timeout=self.timeout
            )
        assert self._services is not None
        try:
            return self._services.oauth.request(
                CLIENT, method, url, json=payload, headers=headers, timeout=self.timeout
            )
        except OAuthError as exc:
            if getattr(exc, "reason", "") == "sign_in_required":
                raise NeedsSignIn(SIGN_IN_TEXT) from exc
            raise

    def _invoke(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        response = self._dispatch(
            method, self._full_url(path, params), payload=payload, headers=headers
        )
        if getattr(response, "status", 0) >= 400:
            raise UpstreamError(int(response.status), _body_snippet(response))
        return response

    # -- Calendar v3 operations -------------------------------------------
    def fetch_page(
        self, *, time_min: str, time_max: str, page_token: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "timeMin": time_min,
            "timeMax": time_max,
            "maxResults": 2500,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxAttendees": 200,
        }
        if page_token:
            params["pageToken"] = page_token
        return self._invoke("GET", self._collection_path(), params=params).json()

    def fetch(self, event_id: str) -> dict[str, Any]:
        return self._invoke("GET", self._item_path(event_id)).json()

    def apply_patch(
        self,
        event_id: str,
        body: dict[str, Any],
        *,
        etag: str | None = None,
    ) -> dict[str, Any]:
        """PATCH one event without notifying anyone, guarded by its etag."""
        headers = {"Content-Type": "application/json"}
        if etag:
            headers["If-Match"] = etag
        return self._invoke(
            "PATCH",
            self._item_path(event_id),
            params={"sendUpdates": "none"},
            payload=body,
            headers=headers,
        ).json()


# ---------------------------------------------------------------------------
# Reading one event: times, guests, recorded state
# ---------------------------------------------------------------------------


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _moment_of(slot: dict[str, Any]) -> datetime | None:
    """Parse a Calendar ``{dateTime, timeZone?}`` slot; all-day slots give None."""
    raw = slot.get("dateTime")
    if not raw:
        return None
    parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(slot.get("timeZone") or TZ_NAME))
    return parsed


def _slot_text(slot: dict[str, Any]) -> str:
    return slot.get("dateTime") or slot.get("date") or ""


def _private_map(event: dict[str, Any]) -> dict[str, str]:
    props = event.get("extendedProperties") or {}
    private = props.get("private") or {}
    return dict(private) if isinstance(private, dict) else {}


def _record_of(event: dict[str, Any]) -> dict[str, Any]:
    """Decode the stored outcome/slot record, honouring legacy key names."""
    private = _private_map(event)

    def pick(new_key: str, legacy_key: str) -> str | None:
        value = private.get(new_key)
        if value is None:
            value = private.get(legacy_key)
        return value

    keep_raw = pick(KEY_KEEP_SLOT, LEGACY_KEYS["keep_slot"])
    return {
        "result": pick(KEY_OUTCOME, LEGACY_KEYS["outcome"]) or None,
        "keepSlot": None if keep_raw is None else str(keep_raw).lower() == "true",
        "updatedAt": pick(KEY_UPDATED_AT, LEGACY_KEYS["updated_at"]) or None,
        "originalEndRaw": pick(KEY_ORIGINAL_END, LEGACY_KEYS["original_end"]),
    }


def _has_other_guests(event: dict[str, Any]) -> bool:
    if event.get("attendeesOmitted"):
        return True
    for person in event.get("attendees") or []:
        if not person.get("self") and not person.get("organizer"):
            return True
    return False


def _retiming_permitted(event: dict[str, Any]) -> bool:
    """Only an event clearly owned by the user, with nobody else on it, may move."""
    organizer = event.get("organizer") or {}
    return (
        not event.get("attendeesOmitted")
        and not _has_other_guests(event)
        and organizer.get("self") is True
    )


def _display_row(event: dict[str, Any]) -> dict[str, Any]:
    start = event.get("start") or {}
    record = _record_of(event)
    return {
        "id": event.get("id", ""),
        "summary": event.get("summary") or "(タイトルなし)",
        "start": _slot_text(start),
        "end": _slot_text(event.get("end") or {}),
        "allDay": bool(start.get("date") and not start.get("dateTime")),
        "state": {
            "result": record["result"],
            "keepSlot": record["keepSlot"],
            "updatedAt": record["updatedAt"],
        },
        "hasAttendees": _has_other_guests(event),
        "timeChangeAllowed": _retiming_permitted(event),
    }


# ---------------------------------------------------------------------------
# Today's agenda
# ---------------------------------------------------------------------------


def _collect_day(gateway: Any, day, window_start: datetime, window_end: datetime) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        page = gateway.fetch_page(
            time_min=_stamp(window_start), time_max=_stamp(window_end), page_token=token
        )
        rows.extend(
            _display_row(event)
            for event in page.get("items", [])
            if event.get("status") != "cancelled"
        )
        token = page.get("nextPageToken")
        if not token:
            break
    return {"date": day.isoformat(), "timeZone": TZ_NAME, "events": rows}


def _gateway_for(services: Services | None) -> CalendarGateway:
    if services is None:
        raise RuntimeError("Calendar Agenda needs the profile's services to reach Google Calendar")
    return CalendarGateway(services=services)


def _transient(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    return isinstance(exc, OAuthError) and getattr(exc, "reason", "") == "failed"


def load_agenda(
    *,
    services: Services | None = None,
    now: datetime | None = None,
    gateway: Any = None,
) -> dict[str, Any]:
    """Return today's primary-calendar agenda for the Asia/Tokyo day.

    A supplied ``gateway`` is used as-is. Otherwise a gateway is built from
    the profile services and one transient failure (timeout, or a failed
    OAuth transport call) is retried once with a fresh gateway.
    """
    current = now or datetime.now(TZ)
    if current.tzinfo is None:
        raise ValueError("now must include a timezone")
    today = current.astimezone(TZ).date()
    window_start = datetime.combine(today, time.min, tzinfo=TZ)
    window_end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=TZ)

    if gateway is not None:
        return _collect_day(gateway, today, window_start, window_end)

    for attempt in range(READ_ATTEMPTS):
        try:
            return _collect_day(_gateway_for(services), today, window_start, window_end)
        except (TimeoutError, OAuthError) as exc:
            if not _transient(exc) or attempt + 1 >= READ_ATTEMPTS:
                raise
            logger.warning(
                "Calendar Agenda read hit a transient failure (%s); retrying once",
                type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# Recording an outcome (and, where safe, adjusting the end)
# ---------------------------------------------------------------------------


def _parse_actual_end(value: str | None, fallback: datetime) -> datetime:
    if not value:
        return fallback
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("actual_end must be an ISO 8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError("actual_end must include a timezone offset")
    return parsed


def _saved_original_end(raw: str | None) -> dict[str, Any]:
    try:
        decoded = json.loads(raw)  # type: ignore[arg-type]
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(
            "Saved original event end is invalid; refusing to overwrite the event"
        ) from exc
    if not isinstance(decoded, dict) or not decoded.get("dateTime"):
        raise ValueError(
            "Saved original event end is not a timed event; refusing to overwrite it"
        )
    return decoded


def write_state(
    event_id: str,
    outcome: str,
    keep_slot: bool,
    *,
    actual_end: str | None = None,
    now: datetime | None = None,
    services: Services | None = None,
    gateway: Any = None,
) -> dict[str, Any]:
    """Store the outcome/slot record on one event and verify the write.

    Releasing the slot (``keep_slot=False``) shortens a permitted event's end
    to ``actual_end`` when that moment falls inside the event; the previous
    end is saved first and a later ``keep_slot=True`` restores it exactly.
    Events that are not clearly the user's own solo events keep their times
    untouched — only their stored record changes.
    """
    if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 255:
        raise ValueError("event_id must be a non-empty Google Calendar event ID")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of: {', '.join(sorted(OUTCOMES))}")
    if type(keep_slot) is not bool:
        raise ValueError("keep_slot must be a boolean")

    gw = gateway if gateway is not None else _gateway_for(services)
    event = gw.fetch(event_id)
    if event.get("status") == "cancelled":
        raise ValueError("Cancelled Google Calendar events cannot receive agenda state")

    current = now or datetime.now(TZ)
    if current.tzinfo is None:
        raise ValueError("now must include a timezone")
    finished_at = _parse_actual_end(actual_end, current)

    record = _record_of(event)
    original_raw: str | None = record["originalEndRaw"]
    old_end = event.get("end") or {}
    permitted = _retiming_permitted(event)
    new_end: dict[str, Any] | None = None
    reason: str | None = None

    if keep_slot:
        if original_raw:
            saved_end = _saved_original_end(original_raw)
            if permitted and old_end != saved_end:
                new_end = saved_end
            elif not permitted:
                reason = "shared_or_not_owned"
        else:
            reason = "slot_retained"
    elif not permitted:
        reason = "shared_or_not_owned"
    else:
        start_slot = event.get("start") or {}
        if start_slot.get("date") and not start_slot.get("dateTime"):
            reason = "all_day_event"
        else:
            begins = _moment_of(start_slot)
            ends = _moment_of(old_end)
            if begins is None or ends is None:
                reason = "event_has_no_timed_interval"
            elif begins < finished_at < ends:
                if not original_raw:
                    original_raw = json.dumps(
                        old_end, ensure_ascii=False, separators=(",", ":")
                    )
                zone_name = old_end.get("timeZone") or TZ_NAME
                new_end = {"dateTime": _stamp(finished_at.astimezone(ZoneInfo(zone_name)))}
                if old_end.get("timeZone"):
                    new_end["timeZone"] = old_end["timeZone"]
            else:
                reason = "actual_end_outside_remaining_event_time"

    # Rebuild the private map under the current key names: drop legacy keys,
    # carry over every unrelated entry, then stamp the new record.
    private = {k: v for k, v in _private_map(event).items() if k not in _LEGACY_VALUES}
    if original_raw:
        private[KEY_ORIGINAL_END] = original_raw
    private[KEY_OUTCOME] = outcome
    private[KEY_KEEP_SLOT] = "true" if keep_slot else "false"
    private[KEY_UPDATED_AT] = _stamp(current.astimezone(TZ))

    extended = dict(event.get("extendedProperties") or {})
    extended["private"] = private
    body: dict[str, Any] = {"extendedProperties": extended}
    if new_end is not None:
        body["end"] = new_end

    gw.apply_patch(event_id, body, etag=event.get("etag"))

    verified = gw.fetch(event_id)
    verified_record = _record_of(verified)
    if (
        verified_record["result"] != outcome
        or verified_record["keepSlot"] is not keep_slot
    ):
        raise RuntimeError("Calendar state update could not be verified")
    if new_end is not None and (verified.get("end") or {}) != new_end:
        raise RuntimeError("Calendar end-time update could not be verified")

    verified_end = verified.get("end") or {}
    return {
        "eventId": event_id,
        "summary": verified.get("summary") or "(タイトルなし)",
        "start": _slot_text(verified.get("start") or {}),
        "outcome": outcome,
        "keepSlot": keep_slot,
        "calendarEndChanged": new_end is not None,
        "calendarEnd": _slot_text(verified_end),
        "originalEndSaved": bool(verified_record["originalEndRaw"]),
        "timeChangeReason": reason,
        "verified": True,
    }
