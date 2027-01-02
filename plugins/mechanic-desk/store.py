"""Mechanic Desk — VIN, recalls, complaints, safety, fuel economy and OBD triage.

Public, keyless sources verified live on 2027-01-02 from this host:

- NHTSA vPIC VIN decode:
  ``https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{VIN}?format=json``
  (sample 1HGCM82633A004352 returned HTTP 200, 2003 Honda Accord EX-V6).
- NHTSA recalls:
  ``https://api.nhtsa.gov/recalls/recallsByVehicle?make=&model=&modelYear=``
  (2020 Honda Civic returned Count 5; parameter is ``modelYear``, not ``year``).
  ``recallsByVin`` returned HTTP 403 ``Missing Authentication Token`` and is
  deliberately not used.
- NHTSA complaints:
  ``https://api.nhtsa.gov/complaints/complaintsByVehicle?make=&model=&modelYear=``
  (2020 Honda Civic returned count 245, ~270 KB).
- NHTSA SafetyRatings:
  ``https://api.nhtsa.gov/SafetyRatings/modelyear/{year}/make/{make}/model/{model}``
  and ``https://api.nhtsa.gov/SafetyRatings/VehicleId/{id}?format=json``
  (2020 Honda Civic returned 2 variants: VehicleId 14819 and 14483).
- EPA fueleconomy.gov REST:
  ``/ws/rest/vehicle/menu/make?year=&format=json``,
  ``/ws/rest/vehicle/menu/model?year=&make=&format=json``,
  ``/ws/rest/vehicle/menu/options?year=&make=&model=&format=json`` and
  ``/ws/rest/vehicle/{id}?format=json`` (2020 Honda Civic 4Dr returned 6 options;
  option 42149 is 30/38/33 MPG, Regular Gasoline, $1,550/year).
- Canadian recalls: Transport Canada's Vehicle Recalls Database is discoverable
  through open.canada.ca CKAN (``package_search?q=motor vehicle safety recalls``
  returned 39 packages on 2027-01-02), but its CSV/API hosts
  (``opendatatc.tc.canada.ca``, ``data.tc.gc.ca``) timed out from this host and
  the 60-day CSV is ~11.75 MB while the full monthly CSV is unbounded. Canadian
  recall records are therefore returned as an honest link-only note to
  ``recalls-rappels.canada.ca`` — no HTML scraping and no huge XLSX/CSV fetch.
- OBD-II data: a curated common-code subset is embedded for offline/high-value
  lookups; uncurated generic codes consult ``anetesa/obd2-fault-codes`` (CC BY
  4.0, 298 codes, JSON) and then ``Wal33D/dtc-database`` generic SAE files (MIT,
  full generic P/B/C/U text lists). All three are verified live on 2027-01-02.

Production transport is stdlib ``urllib`` only: HTTPS, per-request timeout
(default 20 s), descriptive User-Agent, ``urlencode`` and a 2 MiB response cap.
Tests inject a ``fetcher(method, url, headers, data)`` returning
:class:`HttpResult`, or monkeypatch ``urllib.request.urlopen``.
"""
from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
VERIFIED_DATE = "2027-01-02"
USER_AGENT = "Eva Mechanic Desk/0.1 (contact@example.invalid)"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60
MAX_JSON_BYTES = 2 * 1024 * 1024
DEFAULT_COMPLAINT_LIMIT = 10
MAX_COMPLAINT_LIMIT = 20
SUMMARY_SHORT_CHARS = 300
DEFAULT_FUEL_MAX_VARIANTS = 24
MIN_FUEL_MAX_VARIANTS = 1
MAX_FUEL_MAX_VARIANTS = 60
MAX_FUEL_MODELS = 4
MAX_SAFETY_VARIANTS = 12
MIN_VEHICLE_YEAR = 1900
MAX_VEHICLE_YEAR = 2100
EPA_MIN_YEAR = 1984
EPA_MAX_YEAR = 2035
EPA_VERIFIED_MAX_YEAR = 2027

VPIC_VIN_URL = (
    "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{vin}?format=json"
)
NHTSA_RECALLS_URL = "https://api.nhtsa.gov/recalls/recallsByVehicle"
NHTSA_COMPLAINTS_URL = "https://api.nhtsa.gov/complaints/complaintsByVehicle"
NHTSA_SAFETY_LIST_URL = (
    "https://api.nhtsa.gov/SafetyRatings/modelyear/{year}/make/{make}/model/{model}"
)
NHTSA_SAFETY_DETAIL_URL = (
    "https://api.nhtsa.gov/SafetyRatings/VehicleId/{vehicle_id}?format=json"
)
EPA_BASE_URL = "https://www.fueleconomy.gov/ws/rest"
EPA_MAKE_MENU_URL = EPA_BASE_URL + "/vehicle/menu/make"
EPA_MODEL_MENU_URL = EPA_BASE_URL + "/vehicle/menu/model"
EPA_OPTIONS_MENU_URL = EPA_BASE_URL + "/vehicle/menu/options"
EPA_VEHICLE_URL = EPA_BASE_URL + "/vehicle/{vehicle_id}"

CANADA_RECALLS_PORTAL = "https://recalls-rappels.canada.ca/en"
CANADA_CKAN_DATASET_URL = (
    "https://open.canada.ca/data/en/dataset/1ec92326-47ef-4110-b7ca-959fab03f96d"
)
CANADA_CKAN_SEARCH_URL = (
    "https://open.canada.ca/data/api/3/action/package_search"
    "?q=motor%20vehicle%20safety%20recalls"
)
NHTSA_RECALLS_PAGE = "https://www.nhtsa.gov/recalls"

OBD_ANETESA_URL = (
    "https://raw.githubusercontent.com/anetesa/obd2-fault-codes/main/data/codes.json"
)
OBD_ANETESA_REPO = "https://github.com/anetesa/obd2-fault-codes"
OBD_ANETESA_CODES_URL = "https://aielm.online/en/codes"
OBD_ANETESA_LICENSE_URL = "https://github.com/anetesa/obd2-fault-codes/blob/main/LICENSE"
OBD_ANETESA_ATTRIBUTION = "Fault code names: AI ELM (aielm.online), CC BY 4.0"
OBD_WAL33D_BASE_URL = (
    "https://raw.githubusercontent.com/Wal33D/dtc-database/main/data/source-data"
)
OBD_WAL33D_REPO = "https://github.com/Wal33D/dtc-database"
OBD_WAL33D_LICENSE_URL = "https://github.com/Wal33D/dtc-database/blob/main/LICENSE"
OBD_WAL33D_ATTRIBUTION = (
    "Wal33D/dtc-database (MIT License, Copyright (c) 2024 Wal33D (Waleed Judah))"
)
OBD_FAMILY_FILES = {"P": "p_codes.txt", "B": "b_codes.txt", "C": "c_codes.txt", "U": "u_codes.txt"}
OBD_FAMILY_LABELS = {
    "P": "Powertrain",
    "B": "Body",
    "C": "Chassis",
    "U": "Network / communication",
}

VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
VIN_ALLOWED = set("ABCDEFGHJKLMNPRSTUVWXYZ0123456789")
DTC_RE = re.compile(r"^[PBCU][0-3][0-9A-F]{3}$")

VIN_MISSING_NOTE = (
    "Empty or null values mean NHTSA vPIC has no data for that field; absence is "
    "not evidence that the feature is unavailable or not fitted."
)
RECALL_VIN_NOTE = (
    "NHTSA's recallsByVin endpoint returns HTTP 403 'Missing Authentication Token' "
    "(verified live 2027-01-02), so recalls are looked up by make/model/year only."
)
CANADA_LINK_ONLY_NOTE = (
    "Canadian recall records are link-only: Transport Canada's Vehicle Recalls Database "
    "is listed on open.canada.ca CKAN (package_search q='motor vehicle safety recalls' "
    "returned 39 packages; dataset 1ec92326-47ef-4110-b7ca-959fab03f96d has a full monthly "
    "CSV, an ~11.75 MB 60-day CSV and an old JSON API), but the opendatatc.tc.canada.ca and "
    "data.tc.gc.ca hosts timed out from this host and the files are too large for a live "
    "lookup. Check the official portal at " + CANADA_RECALLS_PORTAL + "."
)
DISCLAIMER = (
    "General information only — not a diagnosis and not a substitute for an in-person "
    "inspection by a qualified technician. Safety first: when in doubt, stop driving and "
    "seek professional help."
)
DIAGNOSE_CAVEATS = [
    "OBD-II trouble codes identify a circuit or system, not a proven failed part. Test "
    "before replacing parts.",
    "Symptom triage is a general guide for common issues and can miss vehicle-specific "
    "causes. Have the vehicle inspected in person when unsure.",
    "Stop driving and get professional help for smoke, fire, a strong burning smell, "
    "overheating, a flashing check-engine light, brake or steering trouble, or a fluid leak.",
    "Airbags, high-voltage systems, fuel systems and A/C refrigerant circuits require "
    "training and proper equipment; do not probe or open them yourself.",
]

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    "fuel_max_variants": DEFAULT_FUEL_MAX_VARIANTS,
}

URGENCY_RANK = {"ok to drive": 0, "soon": 1, "stop driving now": 2}


class MechanicError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class HttpResult:
    """Decoded transport result returned by an injected fetcher."""

    status: int
    headers: Mapping[str, str]
    body: bytes


Fetcher = Callable[[str, str, dict[str, str], bytes | None], HttpResult]


# -- generic helpers -----------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_value(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _float_value(value: Any) -> float | None:
    number = _num(value)
    if number is None:
        return None
    return float(number)


def _positive_int(value: Any) -> int | None:
    number = _int_value(value)
    if number is None or number <= 0:
        return None
    return number


def _bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().casefold() in ("1", "true", "yes", "y", "t")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _date_iso(value: Any, fmt: str) -> str | None:
    text = _clean(value)
    if not text:
        return None
    try:
        return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
    except ValueError:
        return text


def _truncate(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rstrip()
    if " " in cut and cut.rfind(" ") > limit // 2:
        cut = cut[: cut.rfind(" ")].rstrip()
    return cut + "…"


def _require_text(value: Any, field: str, *, reason: str, max_len: int = 80) -> str:
    text = _clean(value)
    if not text:
        raise MechanicError(f"{field} is required.", reason=reason)
    if len(text) > max_len:
        raise MechanicError(
            f"{field} is too long (max {max_len} characters).", reason=reason
        )
    if any(ord(ch) < 32 for ch in text):
        raise MechanicError(f"{field} contains control characters.", reason=reason)
    return text


def _year_value(
    value: Any,
    *,
    min_year: int = MIN_VEHICLE_YEAR,
    max_year: int = MAX_VEHICLE_YEAR,
    reason: str = "invalid_year",
) -> int:
    if isinstance(value, bool) or value is None:
        raise MechanicError(
            f"year must be an integer between {min_year} and {max_year}.", reason=reason
        )
    if isinstance(value, str):
        text = value.strip()
        if not text or not text.isdigit():
            raise MechanicError(
                f"year must be an integer between {min_year} and {max_year}.", reason=reason
            )
        number = int(text)
    else:
        parsed = _int_value(value)
        if parsed is None:
            raise MechanicError(
                f"year must be an integer between {min_year} and {max_year}.", reason=reason
            )
        number = parsed
    if number < min_year or number > max_year:
        raise MechanicError(
            f"year must be between {min_year} and {max_year} (got {number}).", reason=reason
        )
    return number


def _country_value(value: Any) -> str:
    text = (_clean(value) or "both").casefold()
    if text not in ("us", "canada", "both"):
        raise MechanicError(
            f"country must be us, canada or both (got {value!r}).", reason="invalid_country"
        )
    return text


def _limit_value(value: Any) -> tuple[int, bool]:
    if value is None:
        return DEFAULT_COMPLAINT_LIMIT, False
    if isinstance(value, bool):
        raise MechanicError(
            f"limit must be an integer between 1 and {MAX_COMPLAINT_LIMIT}.",
            reason="invalid_limit",
        )
    number = _int_value(value)
    if number is None or number < 1:
        raise MechanicError(
            f"limit must be between 1 and {MAX_COMPLAINT_LIMIT}.", reason="invalid_limit"
        )
    if number > MAX_COMPLAINT_LIMIT:
        return MAX_COMPLAINT_LIMIT, True
    return number, False


def _split_components(raw: str | None) -> list[str]:
    """Split NHTSA's comma-joined component string without breaking known names."""
    if not raw:
        return []
    text = re.sub(
        r"\b(FUEL SYSTEM),\s*(GASOLINE|DIESEL)\b",
        lambda m: f"{m.group(1)}@@{m.group(2)}",
        raw,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(SERVICE BRAKES),\s*(HYDRAULIC)\b",
        lambda m: f"{m.group(1)}@@{m.group(2)}",
        text,
        flags=re.IGNORECASE,
    )
    out: list[str] = []
    for part in text.split(","):
        cleaned = " ".join(part.replace("@@", ", ").split()).upper()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def _star(value: Any) -> int | None:
    number = _int_value(value)
    if number is None or number < 1 or number > 5:
        return None
    return number


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


def _max_urgency(values: list[str]) -> str:
    best = "ok to drive"
    for value in values:
        if URGENCY_RANK.get(value, 0) > URGENCY_RANK.get(best, 0):
            best = value
    return best


# -- OBD-II embedded data ------------------------------------------------------


def _build_curated_codes() -> dict[str, dict[str, Any]]:
    codes: dict[str, dict[str, Any]] = {}

    codes["P0101"] = {
        "meaning": "Mass air flow (MAF) sensor A circuit range/performance",
        "system": "fuel and air metering",
        "severity": "medium",
        "likely_causes": [
            "Dirty or failing MAF sensor",
            "Unmetered air leak after the MAF (cracked intake boot or loose clamp)",
            "Dirty or restricted air filter",
            "Wiring or connector problem at the MAF sensor",
        ],
        "checks": [
            "Inspect the intake boot and vacuum hoses for cracks or loose clamps",
            "Check the air filter and the MAF sensor connector",
            "Compare MAF live data with scan-tool reference values; clean only with MAF cleaner",
            "Check for lean codes or fuel-trim problems before replacing the sensor",
        ],
        "urgency": "soon",
    }
    codes["P0106"] = {
        "meaning": "Manifold absolute pressure (MAP) / barometric pressure circuit range/performance",
        "system": "fuel and air metering",
        "severity": "medium",
        "likely_causes": [
            "Leaking or disconnected vacuum hose to the MAP sensor",
            "Faulty MAP sensor",
            "Restricted intake or exhaust affecting manifold pressure",
            "Wiring or connector fault",
        ],
        "checks": [
            "Inspect MAP sensor vacuum hose and intake ducting",
            "Compare MAP and barometric readings with key on, engine off",
            "Check the sensor connector and wiring for damage or corrosion",
            "Verify engine mechanical condition if readings stay implausible",
        ],
        "urgency": "soon",
    }
    codes["P0113"] = {
        "meaning": "Intake air temperature (IAT) sensor 1 circuit high input",
        "system": "fuel and air metering",
        "severity": "low",
        "likely_causes": [
            "IAT sensor unplugged or open circuit",
            "Damaged sensor harness or connector",
            "Faulty IAT sensor",
        ],
        "checks": [
            "Confirm the IAT sensor is plugged in and the connector pins are clean",
            "Inspect wiring for an open or rubbed-through insulation",
            "Compare IAT reading with actual ambient temperature after a cold soak",
        ],
        "urgency": "ok to drive",
    }
    codes["P0117"] = {
        "meaning": "Engine coolant temperature (ECT) sensor 1 circuit low input",
        "system": "fuel and air metering",
        "severity": "medium",
        "likely_causes": [
            "Shorted ECT sensor or wiring to ground",
            "Faulty ECT sensor",
            "Connector corrosion or water intrusion",
        ],
        "checks": [
            "Check coolant level and the ECT sensor connector",
            "Inspect the sensor harness for chafing or shorting",
            "Compare ECT scan data with actual engine temperature",
        ],
        "urgency": "soon",
    }
    codes["P0128"] = {
        "meaning": "Coolant thermostat below regulating temperature",
        "system": "fuel and air metering",
        "severity": "low",
        "likely_causes": [
            "Thermostat stuck open",
            "Low coolant level or trapped air",
            "Faulty ECT sensor giving a false cold reading",
        ],
        "checks": [
            "Check coolant level when the engine is cold",
            "Watch ECT readings from start-up; it should reach operating temperature normally",
            "Verify the cooling fan is not stuck on",
            "Replace the thermostat with the specified temperature rating if it stays cold",
        ],
        "urgency": "ok to drive",
    }
    codes["P0133"] = {
        "meaning": "Oxygen sensor circuit slow response (bank 1, sensor 1)",
        "system": "fuel and air metering",
        "severity": "low",
        "likely_causes": [
            "Aged or contaminated upstream oxygen sensor",
            "Exhaust leak ahead of the sensor",
            "Vacuum leak or fuel-trim problem affecting sensor response",
        ],
        "checks": [
            "Inspect the exhaust for leaks near the upstream sensor",
            "Check for lean/rich codes and abnormal fuel trims",
            "Observe upstream O2 sensor switching with a scan tool",
        ],
        "urgency": "ok to drive",
    }
    codes["P0135"] = {
        "meaning": "Oxygen sensor heater circuit malfunction (bank 1, sensor 1)",
        "system": "fuel and air metering",
        "severity": "low",
        "likely_causes": [
            "Failed oxygen sensor heater element",
            "Blown fuse or faulty relay",
            "Damaged heater wiring or connector",
        ],
        "checks": [
            "Check the oxygen-sensor heater fuse and relay",
            "Inspect the sensor connector and wiring",
            "Measure heater resistance against the service manual specification",
        ],
        "urgency": "ok to drive",
    }
    codes["P0141"] = {
        "meaning": "Oxygen sensor heater circuit malfunction (bank 1, sensor 2)",
        "system": "fuel and air metering",
        "severity": "low",
        "likely_causes": [
            "Failed downstream oxygen sensor heater element",
            "Blown fuse or faulty relay",
            "Damaged heater wiring or connector",
        ],
        "checks": [
            "Check the oxygen-sensor heater fuse and relay",
            "Inspect the downstream sensor connector and wiring",
            "Measure heater resistance against the service manual specification",
        ],
        "urgency": "ok to drive",
    }
    codes["P0171"] = {
        "meaning": "Fuel system too lean (bank 1)",
        "system": "fuel and air metering",
        "severity": "medium",
        "likely_causes": [
            "Vacuum leak (intake gasket, PCV hose, brake booster, intake boot)",
            "Dirty or under-reporting MAF sensor",
            "Weak fuel pump or low fuel pressure",
            "Clogged or dirty fuel injectors",
            "Exhaust leak before the upstream oxygen sensor",
        ],
        "checks": [
            "Smoke-test the intake for vacuum leaks",
            "Read long- and short-term fuel trims and MAF airflow",
            "Check fuel pressure and inspect PCV/vacuum hoses",
            "Look for exhaust leaks ahead of the upstream oxygen sensor",
        ],
        "urgency": "soon",
    }
    codes["P0172"] = {
        "meaning": "Fuel system too rich (bank 1)",
        "system": "fuel and air metering",
        "severity": "medium",
        "likely_causes": [
            "Leaking or stuck-open fuel injector",
            "High fuel pressure (faulty regulator)",
            "Stuck-open EVAP purge valve",
            "Dirty or over-reporting MAF sensor",
            "Coolant temperature sensor reading too cold",
        ],
        "checks": [
            "Read fuel trims and MAF airflow with a scan tool",
            "Check fuel pressure and EVAP purge valve operation",
            "Compare ECT and IAT readings with actual temperatures",
            "Check for a strong fuel smell or leaking injector",
        ],
        "urgency": "soon",
    }
    bank2 = {
        "P0174": ("P0171", "Fuel system too lean (bank 2)"),
        "P0175": ("P0172", "Fuel system too rich (bank 2)"),
        "P0430": ("P0420", "Catalyst system efficiency below threshold (bank 2)"),
    }
    codes["P0299"] = {
        "meaning": "Turbocharger / supercharger underboost",
        "system": "fuel and air metering",
        "severity": "medium",
        "likely_causes": [
            "Boost leak from a charge-pipe hose, intercooler or clamp",
            "Faulty wastegate or boost-control solenoid",
            "Restricted air intake or clogged filter",
            "Worn turbocharger",
        ],
        "checks": [
            "Inspect boost hoses, clamps and the intercooler for leaks or splits",
            "Compare commanded and actual boost pressure with a scan tool",
            "Check wastegate/actuator movement and vacuum lines",
            "Avoid heavy acceleration until the fault is repaired",
        ],
        "urgency": "soon",
    }
    codes["P0300"] = {
        "meaning": "Random or multiple cylinder misfire detected",
        "system": "ignition and misfire",
        "severity": "high",
        "likely_causes": [
            "Worn spark plugs or failing ignition coils",
            "Vacuum leak or intake gasket leak",
            "Low fuel pressure or dirty injectors",
            "Low compression or head-gasket problem",
            "Faulty MAF sensor or wiring",
        ],
        "checks": [
            "Read misfire counters and freeze-frame data with a scan tool",
            "Inspect spark plugs and coils; look for a consistent misfire pattern",
            "Check fuel pressure, intake leaks and battery voltage",
            "If the engine shakes or the light flashes, stop driving and get it towed",
        ],
        "urgency": "soon",
    }
    for number in range(1, 7):
        codes[f"P030{number}"] = {
            "meaning": f"Cylinder {number} misfire detected",
            "system": "ignition and misfire",
            "severity": "high",
            "likely_causes": [
                f"Worn, fouled or mis-gapped spark plug in cylinder {number}",
                "Failing ignition coil or plug boot",
                f"Faulty or clogged fuel injector on cylinder {number}",
                f"Vacuum or intake-gasket leak near cylinder {number}",
                "Low compression (valves, rings or head gasket)",
            ],
            "checks": [
                "Read misfire counters and freeze-frame data with a scan tool",
                "Inspect the spark plug and swap the coil with another cylinder to see whether the misfire follows",
                "Check injector operation, connector and wiring",
                "Perform a compression or cylinder leak-down test if the misfire persists",
                "If the check-engine light is flashing or the engine shakes violently, stop driving now",
            ],
            "urgency": "soon",
        }
    codes["P0325"] = {
        "meaning": "Knock sensor 1 circuit malfunction (bank 1)",
        "system": "ignition and misfire",
        "severity": "medium",
        "likely_causes": [
            "Faulty knock sensor",
            "Damaged or shielded wiring / poor connector contact",
            "Loose sensor mounting or engine noise mistaken for knock",
        ],
        "checks": [
            "Inspect the knock sensor connector and harness",
            "Check that the sensor is mounted correctly and not damaged",
            "Fix any other engine codes or mechanical noises first",
        ],
        "urgency": "soon",
    }
    codes["P0335"] = {
        "meaning": "Crankshaft position sensor A circuit malfunction",
        "system": "ignition and misfire",
        "severity": "medium",
        "likely_causes": [
            "Failed crankshaft position sensor",
            "Damaged reluctor ring, wiring or connector",
            "Debris or metallic particles on the sensor tip",
        ],
        "checks": [
            "Check whether the engine cranks and whether scan data shows RPM while cranking",
            "Inspect the sensor, reluctor ring and wiring",
            "Check for a no-start condition; do not keep cranking if the engine will not run",
        ],
        "urgency": "soon",
    }
    codes["P0340"] = {
        "meaning": "Camshaft position sensor A circuit malfunction (bank 1)",
        "system": "ignition and misfire",
        "severity": "medium",
        "likely_causes": [
            "Failed camshaft position sensor",
            "Wiring or connector damage",
            "Timing, phaser or reluctor wheel problem",
        ],
        "checks": [
            "Inspect the sensor connector and wiring",
            "Compare cam and crank sync signals with a scan tool",
            "Check for related variable-valve-timing codes",
        ],
        "urgency": "soon",
    }
    codes["P0401"] = {
        "meaning": "Exhaust gas recirculation (EGR) flow insufficient",
        "system": "emission controls",
        "severity": "low",
        "likely_causes": [
            "Clogged EGR passages or stuck EGR valve",
            "Carbon buildup in the intake",
            "Faulty DPFE / EGR pressure sensor or vacuum control",
        ],
        "checks": [
            "Inspect the EGR valve and passages for carbon blockage",
            "Check vacuum hoses and electrical connector at the EGR valve",
            "Verify DPFE / differential-pressure sensor readings",
        ],
        "urgency": "ok to drive",
    }
    codes["P0420"] = {
        "meaning": "Catalyst system efficiency below threshold (bank 1)",
        "system": "emission controls",
        "severity": "low",
        "likely_causes": [
            "Aging or failing catalytic converter",
            "Exhaust leak near the downstream oxygen sensor",
            "Faulty downstream oxygen sensor",
            "Engine misfire, rich or lean condition damaging the catalyst",
        ],
        "checks": [
            "Check for misfire, fuel-trim, MAF and O2 heater codes first",
            "Inspect the exhaust for leaks around the converter and sensors",
            "Watch upstream and downstream O2 sensor behavior with a scan tool",
            "Repair the root cause before replacing the catalytic converter",
        ],
        "urgency": "ok to drive",
    }
    codes["P0442"] = {
        "meaning": "Evaporative emission (EVAP) system small leak detected",
        "system": "emission controls",
        "severity": "low",
        "likely_causes": [
            "Loose, missing or defective fuel filler cap",
            "Cracked or loose EVAP hose",
            "Faulty purge or vent valve",
        ],
        "checks": [
            "Tighten or replace the fuel filler cap",
            "Inspect EVAP hoses and the purge/vent valve under the hood",
            "Have an EVAP smoke test performed if the code returns",
        ],
        "urgency": "ok to drive",
    }
    codes["P0455"] = {
        "meaning": "Evaporative emission (EVAP) system large leak detected",
        "system": "emission controls",
        "severity": "low",
        "likely_causes": [
            "Missing, loose or damaged fuel filler cap",
            "Disconnected or cracked EVAP hose",
            "Stuck-open purge or vent valve",
        ],
        "checks": [
            "Check the fuel filler cap first",
            "Inspect EVAP hoses and lines for disconnection or cracks",
            "If there is a strong fuel smell, do not drive and have it checked promptly",
        ],
        "urgency": "ok to drive",
    }
    codes["P0500"] = {
        "meaning": "Vehicle speed sensor malfunction",
        "system": "speed and idle control",
        "severity": "medium",
        "likely_causes": [
            "Faulty vehicle speed sensor",
            "Damaged tone ring, wiring or connector",
            "Related ABS or transmission sensor fault",
        ],
        "checks": [
            "Check whether the speedometer works and scan all modules for ABS/transmission codes",
            "Inspect the speed sensor connector and wiring",
            "Check for tire-size or transmission gear-ratio mismatch",
        ],
        "urgency": "soon",
    }
    codes["P0507"] = {
        "meaning": "Idle control system RPM higher than expected",
        "system": "speed and idle control",
        "severity": "medium",
        "likely_causes": [
            "Vacuum leak after the throttle body",
            "Dirty throttle body or idle air control valve",
            "PCV or intake gasket leak",
            "Throttle linkage or idle relearn issue",
        ],
        "checks": [
            "Inspect intake hoses and throttle-body gaskets for leaks",
            "Clean the throttle body and perform the specified idle relearn",
            "Check PCV valve/hoses and the idle air control circuit",
        ],
        "urgency": "soon",
    }
    codes["P0562"] = {
        "meaning": "System voltage low",
        "system": "speed and idle control",
        "severity": "medium",
        "likely_causes": [
            "Weak or aged battery",
            "Loose or corroded battery terminals",
            "Failing alternator or slipping serpentine belt",
            "Poor ground connection or excessive parasitic draw",
        ],
        "checks": [
            "Measure battery voltage at rest (about 12.6 V) and running (about 13.5–14.5 V)",
            "Check battery terminals, ground straps and belt condition",
            "Have the charging system tested; do not drive if the battery light is on or the car stalls",
        ],
        "urgency": "soon",
    }
    codes["P0700"] = {
        "meaning": "Transmission control system malfunction (TCM stored a fault)",
        "system": "transmission",
        "severity": "medium",
        "likely_causes": [
            "Transmission control module detected a fault (read the TCM-specific codes)",
            "Low or dirty transmission fluid",
            "Solenoid, sensor or internal harness problem",
            "Low battery voltage or poor grounds",
        ],
        "checks": [
            "Scan the transmission control module with a capable scan tool",
            "Check transmission fluid level and condition per the manufacturer's procedure",
            "Check battery voltage and grounds",
            "Avoid hard acceleration; stop if the transmission slips badly or loses engagement",
        ],
        "urgency": "soon",
    }
    codes["P0715"] = {
        "meaning": "Input / turbine speed sensor circuit malfunction",
        "system": "transmission",
        "severity": "medium",
        "likely_causes": [
            "Faulty input/turbine speed sensor",
            "Wiring or connector damage",
            "Contaminated fluid or transmission internal issue",
        ],
        "checks": [
            "Scan the transmission control module for related codes",
            "Inspect the sensor connector and wiring",
            "Check fluid level and condition",
        ],
        "urgency": "soon",
    }
    codes["P0741"] = {
        "meaning": "Torque converter clutch circuit performance or stuck off",
        "system": "transmission",
        "severity": "medium",
        "likely_causes": [
            "Worn or failing torque converter clutch solenoid",
            "Valve-body wear or low/dirty fluid",
            "Wiring or connector problem",
        ],
        "checks": [
            "Check fluid level and condition",
            "Scan transmission codes and watch torque-converter clutch data during a steady cruise",
            "Have the transmission diagnosed before extended driving if the clutch will not lock",
        ],
        "urgency": "soon",
    }
    codes["U0100"] = {
        "meaning": "Lost communication with ECM/PCM A",
        "system": "network communication",
        "severity": "medium",
        "likely_causes": [
            "Low battery voltage or bad ground",
            "Loose or corroded CAN-bus wiring/connector",
            "Failed ECM/PCM or another module pulling the bus down",
        ],
        "checks": [
            "Test battery and charging voltage",
            "Check grounds, fuses and module connectors",
            "Scan all modules for communication codes and inspect for water/corrosion",
            "If the engine will not start or stalls, stop driving and get help",
        ],
        "urgency": "soon",
    }
    codes["C0035"] = {
        "meaning": "Right front wheel speed sensor supply",
        "system": "chassis / ABS",
        "severity": "medium",
        "likely_causes": [
            "Damaged or dirty right-front wheel speed sensor",
            "Wiring or connector problem at the wheel",
            "Hub/bearing tone ring damage",
        ],
        "checks": [
            "Scan ABS codes and inspect the right-front wheel speed sensor and connector",
            "Check the sensor wiring for rub-through or corrosion",
            "Check wheel-bearing play and tone-ring condition",
            "ABS may be disabled — drive cautiously and have the brake system inspected",
        ],
        "urgency": "soon",
    }

    for code, (base_code, meaning) in bank2.items():
        base = codes[base_code]
        entry = {
            "meaning": meaning,
            "system": base["system"],
            "severity": base["severity"],
            "likely_causes": [c.replace("bank 1", "bank 2").replace("Bank 1", "Bank 2") for c in base["likely_causes"]],
            "checks": [c.replace("bank 1", "bank 2").replace("Bank 1", "Bank 2") for c in base["checks"]],
            "urgency": base["urgency"],
        }
        codes[code] = entry
    return codes


CURATED_CODES = _build_curated_codes()


SYMPTOMS: dict[str, dict[str, Any]] = {
    "no_start_battery": {
        "title": "No-start / battery",
        "aliases": [
            "no start",
            "no-start",
            "not starting",
            "wont start",
            "won't start",
            "will not start",
            "dead battery",
            "battery",
            "battery dead",
            "clicking when starting",
            "cranks but wont start",
            "cranks but won't start",
            "engine wont turn over",
            "engine won't turn over",
        ],
        "likely_causes": [
            "Discharged or aged battery",
            "Loose, dirty or corroded battery terminals",
            "Failing starter motor or solenoid",
            "Failing alternator (battery not charging)",
            "Ignition switch, immobilizer, fuel pump or fuse problem",
        ],
        "checks": [
            "Note whether the lights are bright and whether you hear a click, a slow crank or nothing",
            "Measure battery voltage at rest; about 12.6 V is charged, below 12.0 V is weak",
            "Check that battery terminals are tight and free of corrosion (ignition off)",
            "Only use jumper cables with the correct polarity and follow the vehicle manual",
            "If it cranks strongly but will not start, check fuel pump priming, fuses and scan codes",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "A jump start is a temporary rescue, not a repair — have the battery and charging system tested",
            "Do not drive if the battery/charging warning light stays on or the engine stalls",
            "Stop immediately for smoke, a burning smell or a hot battery",
        ],
        "stop_driving_now_if": [
            "You see smoke, sparks or smell burning from the battery or wiring",
            "The battery/charging light is on while driving or the engine keeps stalling",
        ],
    },
    "overheating": {
        "title": "Overheating",
        "aliases": [
            "overheating",
            "overheat",
            "engine overheating",
            "running hot",
            "temperature gauge high",
            "temp gauge high",
            "hot engine",
            "steam from hood",
        ],
        "likely_causes": [
            "Low coolant from a leak",
            "Failed thermostat",
            "Failed water pump or serpentine belt",
            "Broken or inoperative cooling fan",
            "Blocked radiator or failing radiator cap",
            "Head-gasket failure",
        ],
        "checks": [
            "Pull over safely, shift to park/neutral and shut the engine off",
            "Do not open the radiator cap or touch hot components while the engine is hot",
            "Wait for it to cool, then check the coolant reservoir level and look for leaks",
            "Check the serpentine belt and whether the cooling fan turns with the engine cool",
            "Call for assistance or have it towed if it overheated severely or steam is coming out",
        ],
        "urgency": "stop driving now",
        "see_a_professional": [
            "Overheating can warp a cylinder head or destroy a head gasket very quickly",
            "A cooling-system pressure test is needed to find leaks",
            "Do not add cold water to a hot engine — a cracked block or head can result",
        ],
        "stop_driving_now_if": [
            "The temperature gauge is in the red, or steam/smoke is coming from the hood",
            "The coolant warning light is on or the engine is losing power",
        ],
    },
    "brake_squeal_grinding": {
        "title": "Brake squeal / grinding",
        "aliases": [
            "brake squeal",
            "brakes squeal",
            "squealing brakes",
            "brake grinding",
            "brakes grinding",
            "grinding brakes",
            "brake noise",
            "brakes",
            "brake",
            "squeal",
            "grinding",
        ],
        "likely_causes": [
            "Worn brake pads (wear indicator squeal or metal-on-metal grinding)",
            "Worn or scored brake rotors/discs",
            "Stuck brake caliper or seized slide pins",
            "Worn wheel bearings or loose hardware",
            "Debris or rust between pad and rotor",
        ],
        "checks": [
            "Note whether the noise appears while braking, turning or driving at constant speed",
            "Look through the wheel spokes (if safe) to estimate pad thickness",
            "Check for pedal pulsation, pulling to one side or a soft/spongy pedal",
            "Have the brakes inspected as soon as possible; grinding usually means pads are worn through",
            "Do not spray lubricant on friction surfaces or brake components",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "Brake work is safety-critical; have a qualified technician inspect pads, rotors, calipers and lines",
            "Grinding, metal-on-metal noise or a brake warning light means stop driving now",
            "If the pedal sinks to the floor or the car pulls hard while braking, stop driving immediately",
        ],
        "stop_driving_now_if": [
            "Grinding or metal-on-metal noise while braking or driving",
            "The brake warning light is on, the pedal feels soft/spongy, or the car pulls hard",
            "Braking distance has increased noticeably",
        ],
    },
    "check_engine_light": {
        "title": "Check-engine light (steady or flashing)",
        "aliases": [
            "check engine light",
            "check engine",
            "check-engine light",
            "check-engine",
            "cel",
            "mil",
            "malfunction indicator lamp",
            "engine light",
        ],
        "likely_causes": [
            "Loose or faulty fuel filler cap (EVAP leak)",
            "Oxygen sensor, MAF or temperature-sensor fault",
            "Misfire from worn plugs, coils or injectors",
            "Catalytic converter or EVAP system fault",
            "Low fluid, battery/charging issue or wiring fault",
        ],
        "checks": [
            "Note whether the light is steady or flashing; flashing means stop driving now",
            "Scan all stored and pending codes and write them down",
            "Check the fuel filler cap and tighten it",
            "Watch the temperature gauge, oil-pressure light and engine behaviour",
            "Do not disconnect the battery to erase codes; monitors reset and readiness is lost",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "A steady light means a fault is stored — get codes read and diagnosed soon",
            "A flashing check-engine light indicates a misfire that can destroy the catalytic converter; stop driving now",
            "Multiple codes, rough running or an overheating engine need prompt professional attention",
        ],
        "stop_driving_now_if": [
            "The check-engine light is flashing",
            "The engine is shaking violently, losing power, overheating or making a knocking noise",
        ],
    },
    "misfire_rough_idle": {
        "title": "Misfire / rough idle",
        "aliases": [
            "misfire",
            "misfiring",
            "rough idle",
            "rough running",
            "engine shaking",
            "shaking at idle",
            "idle shakes",
            "bad idle",
            "running rough",
        ],
        "likely_causes": [
            "Worn spark plugs or failing ignition coils",
            "Vacuum or intake leak",
            "Dirty or clogged fuel injectors / low fuel pressure",
            "Faulty MAF sensor or wiring",
            "Low compression or head-gasket problem",
        ],
        "checks": [
            "Scan misfire counters and freeze-frame data",
            "Inspect spark plugs and coil boots; look for oil/carbon fouling",
            "Check vacuum hoses and intake boots for leaks",
            "Check battery and charging voltage",
            "Do not keep driving if the check-engine light flashes or the engine shakes violently",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "Persistent misfire can damage the catalytic converter and is hard on the engine",
            "A compression or leak-down test may be needed if ignition and fuel checks pass",
            "Flashing check-engine light = stop driving now and have it towed",
        ],
        "stop_driving_now_if": [
            "The check-engine light flashes",
            "The engine shakes violently, loses power or overheats",
        ],
    },
    "oil_leak_burning_smell": {
        "title": "Oil leak / burning smell",
        "aliases": [
            "oil leak",
            "leaking oil",
            "oil dripping",
            "burning smell",
            "burning oil smell",
            "smell of burning oil",
            "oil burning smell",
            "burning odor",
        ],
        "likely_causes": [
            "Valve-cover gasket, oil-pan drain plug or filter leak",
            "Front/rear crankshaft seal or camshaft seal leak",
            "PCV system or oil-cooler/filter-housing leak",
            "Spilled oil burning off the exhaust after a service",
            "Electrical burning smell (not oil) from wiring or a failing component",
        ],
        "checks": [
            "With the engine off and cool, check the oil dipstick level on level ground",
            "Look for fresh oil drips under the engine and around the valve cover, drain plug and filter",
            "Note whether the smell appears only after driving (oil on hot exhaust) or at ignition",
            "If the smell is sharp/electrical or you see smoke, stop driving and turn the engine off",
            "Do not over-tighten the oil drain plug or filler cap; use the specified seal/washer",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "A leaking valve-cover or oil-pan gasket is common but should be verified before repair",
            "Oil on a hot exhaust can ignite — fix active leaks quickly",
            "Low oil pressure light means stop the engine immediately and check oil level",
        ],
        "stop_driving_now_if": [
            "You see smoke, flames, or a strong burning smell",
            "The oil-pressure warning light is on",
            "The oil level is below the minimum mark",
        ],
    },
    "coolant_leak": {
        "title": "Coolant leak",
        "aliases": [
            "coolant leak",
            "leaking coolant",
            "coolant dripping",
            "sweet smell",
            "radiator leak",
            "coolant loss",
            "low coolant",
        ],
        "likely_causes": [
            "Split or loose radiator/heater hose or hose clamp",
            "Failed water pump or thermostat housing",
            "Cracked radiator or reservoir",
            "Leaking heater core",
            "Head-gasket or intake-gasket leak",
        ],
        "checks": [
            "Only when the engine is cold, check the coolant reservoir level and look for puddles/white residue",
            "Look for wet hoses, clamps or crusted coolant around the water pump and radiator",
            "Check the carpet under the dashboard for a sweet smell/wet heater core",
            "Have a cooling-system pressure test done to locate the leak",
            "Never open the radiator cap or pressurize a warm system",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "Coolant loss can lead to overheating and head-gasket damage",
            "A sweet smell in the cabin can indicate a leaking heater core",
            "Stop driving if it overheats, the heater stops working, or the coolant warning light comes on",
        ],
        "stop_driving_now_if": [
            "The temperature gauge is rising or the engine is overheating",
            "Coolant is pouring out or steam is visible",
            "The low-coolant warning light is on with rising temperature",
        ],
    },
    "ac_not_cold": {
        "title": "A/C not cold",
        "aliases": [
            "ac not cold",
            "ac not cooling",
            "a/c not cold",
            "a c not cold",
            "a c not cooling",
            "air conditioning not cold",
            "ac blowing warm",
            "a c blowing warm",
            "air conditioning warm",
            "ac warm",
            "a c warm",
            "aircon not cold",
            "aircon blowing warm",
        ],
        "likely_causes": [
            "Low refrigerant due to a leak",
            "Faulty A/C compressor or clutch",
            "Condenser fan or relay failure",
            "Cabin air filter clogged or blend-door issue",
            "Blown fuse or low refrigerant-control sensor",
        ],
        "checks": [
            "Confirm the blower fan works on all speeds and the A/C button/indicator comes on",
            "Listen/feel whether the compressor clutch engages when A/C is on",
            "Check the cabin air filter and inspect the condenser for debris/obstruction",
            "Look for clean, tight service-valve caps and check the A/C fuse",
            "Do not release refrigerant to atmosphere; recovery requires certified equipment",
        ],
        "urgency": "ok to drive",
        "see_a_professional": [
            "A/C refrigerant work is regulated and requires a certified shop with leak detection and recovery equipment",
            "Do not keep adding refrigerant without finding the leak",
            "If the A/C is not cooling at all in very hot weather, have it checked for your health and safety",
        ],
        "stop_driving_now_if": [
            "You see smoke from the compressor/clutch area or smell burning",
            "The engine overheats while the A/C is running",
        ],
    },
    "transmission_slipping": {
        "title": "Transmission slipping",
        "aliases": [
            "transmission slipping",
            "transmission slip",
            "slipping transmission",
            "gears slipping",
            "trans slipping",
            "transmission",
            "slipping",
        ],
        "likely_causes": [
            "Low or burnt transmission fluid",
            "Worn clutches, bands or torque converter",
            "Faulty solenoid pack or valve body",
            "Transmission control module / sensor or wiring fault",
            "Engine misfire or low battery voltage mimicking a transmission fault",
        ],
        "checks": [
            "Check the transmission fluid level and condition using the manufacturer's procedure",
            "Look for fluid leaks under the transmission",
            "Scan the transmission control module for codes",
            "Check battery voltage and engine for misfire codes",
            "Drive gently; avoid towing or hard acceleration until checked",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "Slipping causes heat and can quickly destroy a transmission",
            "A fluid/filter service is not a cure for worn clutches — have it diagnosed first",
            "If the car will not move or slips severely, stop driving and call for a tow",
        ],
        "stop_driving_now_if": [
            "The transmission clunks, slips severely or loses engagement",
            "You see a large transmission-fluid leak or smell burnt fluid",
            "The transmission warning light is on with no drive",
        ],
    },
    "vibration": {
        "title": "Vibration / shaking",
        "aliases": [
            "vibration",
            "vibrating",
            "shaking",
            "shudder",
            "shuddering",
            "wobble",
            "wobbling",
            "steering wheel shakes",
        ],
        "likely_causes": [
            "Unbalanced or bent wheel",
            "Tire wear, bulge or low pressure",
            "Worn wheel bearing, ball joint or tie-rod end",
            "Warped brake rotor (vibration while braking)",
            "CV axle or engine/transmission mount problem",
            "Misfire or drivetrain vibration",
        ],
        "checks": [
            "Note when it happens: at what speed, while braking, accelerating, turning, or at idle",
            "Check tire pressures and inspect each tire for bulges, nails or uneven wear",
            "With the vehicle parked and brake engaged on flat ground, check lug-nut tightness",
            "Check for whining or play in wheel bearings (or have a shop check the front end)",
            "If vibration started after hitting a curb/pothole, inspect the wheel and tire immediately",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "Severe steering-wheel shake, a hot wheel/hub or a wheel wobble needs immediate professional attention",
            "Wheel bearings, ball joints and tie rods are safety-critical",
            "Vibration at idle can be an engine misfire — have codes scanned",
        ],
        "stop_driving_now_if": [
            "A wheel is visibly loose, wobbling or a lug nut is missing",
            "The steering wheel shakes violently or you feel a wheel/hub dragging or very hot",
            "You hear a loud grinding/clunking from a wheel or steering",
        ],
    },
    "exhaust_smoke": {
        "title": "Exhaust smoke",
        "aliases": [
            "exhaust smoke",
            "smoke from exhaust",
            "smoking exhaust",
            "exhaust smoking",
            "white smoke",
            "blue smoke",
            "black smoke",
            "tailpipe smoke",
            "smoke out tailpipe",
        ],
        "likely_causes": [
            "White smoke: coolant entering combustion (head gasket, cracked head, intake gasket)",
            "Blue/grey smoke: engine oil burning (rings, valve seals, turbo seals)",
            "Black smoke: too much fuel (leaking injector, rich mixture, MAF sensor)",
            "Thin white vapour on a cold start: normal condensation",
        ],
        "checks": [
            "Note the colour and when it appears: cold start, idle, acceleration or after sitting",
            "Check coolant and oil levels on a cold engine",
            "Watch the temperature gauge and look for a sweet coolant smell or oily residue",
            "Scan engine codes and check fuel trims/MAF if black smoke",
            "Do not drive if the engine overheats or thick white smoke persists",
        ],
        "urgency": "soon",
        "see_a_professional": [
            "Coolant smoke or overheating can indicate a head-gasket failure and should be checked promptly",
            "Blue smoke may be worn rings/valve seals; a cylinder leak-down test can confirm",
            "Black smoke with poor running means an over-rich mixture; avoid driving if it overheats or the light flashes",
        ],
        "stop_driving_now_if": [
            "Thick white smoke with overheating or coolant loss",
            "Black smoke with strong fuel smell, fire risk or a flashing check-engine light",
            "Any smoke accompanied by a burning smell or visible flames",
        ],
    },
}

SYMPTOM_KEYS = list(SYMPTOMS)


def _normalize_phrase(value: str) -> str:
    return " ".join(re.sub(r"[^0-9a-z]+", " ", value.casefold()).split())


def _build_symptom_aliases() -> None:
    for key, entry in SYMPTOMS.items():
        aliases = [key.replace("_", " "), entry["title"]] + list(entry.get("aliases") or [])
        norms: list[str] = []
        for alias in aliases:
            norm = _normalize_phrase(alias)
            if norm and norm not in norms:
                norms.append(norm)
        entry["_aliases_norm"] = norms


_build_symptom_aliases()


def _match_symptom(query: str) -> str | None:
    q = _normalize_phrase(query)
    if not q:
        return None
    padded_q = f" {q} "
    best_key: str | None = None
    best_score = 0
    for key, entry in SYMPTOMS.items():
        for alias in entry["_aliases_norm"]:
            padded_alias = f" {alias} "
            if q == alias:
                score = 100 + len(alias)
            elif padded_alias in padded_q:
                score = 60 + len(alias)
            elif len(q) >= 4 and padded_q in padded_alias:
                score = 40 + len(q)
            else:
                continue
            if score > best_score:
                best_score = score
                best_key = key
    return best_key


def _normalize_dtc(value: Any) -> str:
    code = (_clean(value) or "").upper().replace(" ", "")
    if not DTC_RE.match(code):
        raise MechanicError(
            f"Invalid OBD-II code {value!r}. Expected 5 characters like P0301, B1234 or C0035 "
            "(first letter P/B/C/U, second digit 0-3, then three hex characters).",
            reason="invalid_code",
        )
    return code


def _dtc_scope(code: str) -> str:
    family, second = code[0], code[1]
    if family == "P":
        if second in ("0", "2", "3"):
            return "generic/standardized"
        return "manufacturer-specific"
    if second == "0":
        return "generic"
    return "manufacturer-specific/reserved"


def _urgency_from_severity(severity: str | None) -> str:
    value = (severity or "").casefold()
    if value == "high":
        return "stop driving now"
    if value == "medium":
        return "soon"
    return "ok to drive"


def _guidance_for_system(system: str | None) -> tuple[list[str], list[str], str]:
    lowered = (system or "").casefold()
    if "ignition" in lowered or "misfire" in lowered:
        return (
            [
                "Worn spark plugs or failing ignition coils",
                "Clogged or faulty fuel injector",
                "Vacuum leak or low compression",
                "Fuel pressure or MAF sensor issue",
            ],
            [
                "Read misfire counters and freeze-frame data with a scan tool",
                "Inspect spark plugs and coils; see whether the misfire follows a swapped coil",
                "Check intake vacuum leaks and fuel pressure",
                "Stop driving if the check-engine light is flashing or the engine shakes violently",
            ],
            "soon",
        )
    if "emission" in lowered:
        return (
            [
                "Oxygen sensor, catalyst or EVAP component fault",
                "Exhaust leak or vacuum leak",
                "Engine misfire or fuel-trim problem affecting the emissions system",
            ],
            [
                "Check for other stored codes (misfire, fuel trims, O2 heater) first",
                "Inspect exhaust and EVAP hoses for leaks or loose connections",
                "Do not replace a catalytic converter until the root cause is verified",
            ],
            "ok to drive",
        )
    if "fuel" in lowered or "air" in lowered:
        return (
            [
                "Vacuum or intake leak",
                "MAF/MAP or oxygen sensor fault",
                "Low fuel pressure or dirty injectors",
                "Wiring or connector problem",
            ],
            [
                "Read fuel trims and sensor live data with a scan tool",
                "Inspect intake hoses and vacuum lines for leaks",
                "Check fuel pressure and sensor connectors",
            ],
            "soon",
        )
    if "transmission" in lowered:
        return (
            [
                "Low or dirty transmission fluid",
                "Solenoid, sensor or internal transmission fault",
                "Transmission control module or wiring problem",
                "Low battery voltage or poor ground",
            ],
            [
                "Scan the transmission control module for specific codes",
                "Check fluid level and condition per the manufacturer's procedure",
                "Avoid hard acceleration; stop if the transmission slips badly or loses engagement",
            ],
            "soon",
        )
    if "network" in lowered or "communication" in lowered:
        return (
            [
                "Low battery voltage or bad ground",
                "CAN-bus wiring or connector damage/corrosion",
                "Failed module or module power/ground problem",
            ],
            [
                "Test battery and charging voltage",
                "Scan all modules for communication codes",
                "Inspect module connectors, grounds and wiring for damage or water intrusion",
            ],
            "soon",
        )
    if "speed" in lowered or "idle" in lowered:
        return (
            [
                "Vacuum leak or dirty throttle body",
                "Idle air control or speed sensor fault",
                "Battery/charging voltage problem",
                "Wiring or connector issue",
            ],
            [
                "Inspect intake hoses and throttle body for leaks/carbon",
                "Check battery voltage and charging output",
                "Scan live data for the affected sensor and check its connector",
            ],
            "soon",
        )
    return (
        [
            "Sensor, actuator or wiring fault in the affected circuit",
            "Mechanical or vacuum/air-fuel issue contributing to the code",
            "Low battery voltage or poor connection",
        ],
        [
            "Scan all stored and pending codes with a capable OBD-II tool",
            "Inspect related wiring and connectors for damage or corrosion",
            "Follow the vehicle's factory service information and pinpoint tests for this code",
        ],
        "soon",
    )


def _family_guidance(family: str) -> tuple[list[str], list[str], str]:
    if family == "B":
        return (
            [
                "Body control module, sensor or wiring fault",
                "Low battery voltage or poor ground connection",
                "Comfort/accessory system component failure",
                "For airbag/SRS codes, a fault in the restraint system",
            ],
            [
                "Scan body-control-module codes with a capable scan tool",
                "Check battery voltage, grounds and fuses",
                "For SRS/airbag codes, do not probe squibs or connectors with an ordinary multimeter — airbag circuits require a trained technician",
                "Follow the factory service information for pinpoint tests",
            ],
            "soon",
        )
    if family == "C":
        return (
            [
                "Wheel-speed/ABS sensor or tone-ring issue",
                "Chassis wiring or connector damage",
                "Brake, steering or chassis module/mechanical fault",
            ],
            [
                "Scan ABS/chassis codes with a capable scan tool",
                "Inspect wheel-speed sensors, tone rings and wiring at each wheel",
                "Check brake fluid level; have braking or steering faults inspected promptly",
            ],
            "soon",
        )
    if family == "U":
        return (
            [
                "Low battery voltage or bad ground",
                "CAN-bus wiring or connector damage/corrosion",
                "Module power/ground or internal module failure",
            ],
            [
                "Test battery and charging voltage",
                "Check grounds and connectors at modules; scan all modules for communication codes",
                "Inspect CAN-bus wiring for damage, water intrusion or corrosion",
            ],
            "soon",
        )
    return (
        [
            "Fault in the powertrain control system related to this code",
            "Wiring/connector, sensor or actuator issue",
            "Mechanical or vacuum/air-fuel problem contributing to the fault",
        ],
        [
            "Scan all stored and pending codes with a capable OBD-II tool",
            "Record freeze-frame data and inspect related wiring/connectors",
            "Follow the vehicle's factory service information and pinpoint tests for this code",
        ],
        "soon",
    )


def _parse_anetesa(payload: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, list):
        raise MechanicError(
            "anetesa OBD dataset: response was not a JSON list.", reason="bad_upstream_response"
        )
    index: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        code = _clean(item.get("code"))
        if not code:
            continue
        code = code.upper()
        names = item.get("names")
        meaning = None
        if isinstance(names, Mapping):
            meaning = _clean(names.get("en"))
        index[code] = {
            "meaning": meaning,
            "system": _clean(item.get("system")),
            "severity": _clean(item.get("severity")),
            "url": _clean(item.get("url")),
        }
    return index


def _parse_wal33d(text: str) -> dict[str, str]:
    index: dict[str, str] = {}
    for line in text.splitlines():
        if " - " not in line:
            continue
        code, _, description = line.partition(" - ")
        code = code.strip().upper()
        meaning = _clean(description)
        if code and meaning and DTC_RE.match(code):
            index[code] = meaning
    return index


# -- transport -----------------------------------------------------------------


def _message_from_body(body: bytes) -> str | None:
    if not body:
        return None
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        return _clean(body[:200].decode("utf-8", "replace"))
    if isinstance(payload, Mapping):
        for key in ("message", "Message", "error", "detail"):
            value = payload.get(key)
            if isinstance(value, Mapping):
                for inner in ("message", "Message", "detail"):
                    text = _clean(value.get(inner))
                    if text:
                        return text
            text = _clean(value)
            if text:
                return text
    return _clean(payload) if isinstance(payload, str) else None


def _upstream_error(source: str, status: int, body: bytes) -> MechanicError:
    message = _message_from_body(body)
    if status == 400:
        reason = "bad_request"
    elif status in (401, 403):
        reason = "forbidden"
    elif status == 404:
        reason = "not_found"
    elif status == 429:
        reason = "rate_limited"
    elif status >= 500:
        reason = "http"
    else:
        reason = "http"
    text = f"{source}: HTTP {status}"
    if message:
        text += f" — {message}"
    if status == 400 and source.startswith("NHTSA"):
        text += " (check make/model/year spelling; NHTSA rejects unknown vehicle queries)"
    return MechanicError(text, reason=reason, status=status)


class MechanicStore:
    """Keyless automotive lookups with an injectable transport."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings --------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _int_value(self._settings.get(key))
        if raw is None:
            return default
        return max(low, min(high, raw))

    def _timeout(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds",
                DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS,
                MAX_TIMEOUT_SECONDS,
            )
        )

    def _fuel_max_variants(self) -> int:
        return self._int_setting(
            "fuel_max_variants",
            DEFAULT_FUEL_MAX_VARIANTS,
            MIN_FUEL_MAX_VARIANTS,
            MAX_FUEL_MAX_VARIANTS,
        )

    # -- HTTP ------------------------------------------------------------------

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        source: str = "Mechanic Desk",
    ) -> HttpResult:
        merged: dict[str, str] = {"User-Agent": USER_AGENT}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items() if v is not None})

        if self._fetcher is not None:
            try:
                result = self._fetcher(method, url, dict(merged), None)
            except MechanicError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise MechanicError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            status = int(getattr(result, "status", 200) or 0)
            body = bytes(getattr(result, "body", b"") or b"")
            resp_headers = {
                str(k).lower(): str(v)
                for k, v in dict(getattr(result, "headers", {}) or {}).items()
            }
            if status >= 400:
                raise _upstream_error(source, status, body)
            if len(body) > max_bytes:
                raise MechanicError(f"{source}: response too large.", reason="too_large")
            return HttpResult(status=status, headers=resp_headers, body=body)

        request = urllib.request.Request(url, headers=merged, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise MechanicError(f"{source}: response too large.", reason="too_large")
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = {
                    str(k).lower(): str(v)
                    for k, v in dict(getattr(response, "headers", {}) or {}).items()
                }
                if status >= 400:
                    raise _upstream_error(source, status, body)
                return HttpResult(status=status, headers=resp_headers, body=body)
        except MechanicError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            body = b""
            try:
                body = exc.read(4096) or b""
            except Exception:  # noqa: BLE001 - best effort body read
                body = b""
            try:
                exc.close()
            except Exception:  # noqa: BLE001 - best effort close
                pass
            raise _upstream_error(source, code, body) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise MechanicError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc

    def _decode_json(self, source: str, body: bytes) -> Any:
        if body[:2] == b"\x1f\x8b":
            try:
                body = gzip.decompress(body)
            except OSError as exc:
                raise MechanicError(
                    f"{source}: unreadable gzip response.", reason="bad_upstream_response"
                ) from exc
        if len(body) > MAX_JSON_BYTES:
            raise MechanicError(f"{source}: response too large.", reason="too_large")
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise MechanicError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    def _get_json(
        self,
        url: str,
        *,
        source: str,
        params: Mapping[str, Any] | None = None,
    ) -> Any:
        if params:
            query = urllib.parse.urlencode(
                [(str(k), str(v)) for k, v in params.items() if v is not None]
            )
            url = url + ("&" if "?" in url else "?") + query
        result = self._fetch(
            "GET",
            url,
            headers={"Accept": "application/json"},
            max_bytes=MAX_JSON_BYTES,
            source=source,
        )
        return self._decode_json(source, result.body)

    def _get_text(self, url: str, *, source: str) -> str:
        result = self._fetch(
            "GET",
            url,
            headers={"Accept": "text/plain"},
            max_bytes=MAX_JSON_BYTES,
            source=source,
        )
        return result.body.decode("utf-8", "replace")

    # -- status ----------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "mechanic-desk",
            "version": VERSION,
            "keyless": True,
            "verified_date": VERIFIED_DATE,
            "coverage": (
                "All-makes VIN decode, US recall lookup (NHTSA), US complaint counts and "
                "recent complaints (NHTSA), safety ratings (NHTSA), EPA fuel-economy options, "
                "and OBD-II code lookup + symptom triage. Canadian recalls are link-only."
            ),
            "sources": {
                "vin": {
                    "name": "NHTSA vPIC DecodeVinValuesExtended",
                    "endpoint": VPIC_VIN_URL,
                    "auth": "keyless",
                    "status": "live_verified",
                    "verified_note": (
                        "Sample VIN 1HGCM82633A004352 returned HTTP 200 (2003 Honda Accord "
                        "EX-V6, 3.0 L V6); missing fields are returned as null."
                    ),
                },
                "recalls": {
                    "us": {
                        "name": "NHTSA recallsByVehicle",
                        "endpoint": NHTSA_RECALLS_URL,
                        "params": "make, model, modelYear",
                        "auth": "keyless",
                        "status": "live_verified",
                        "verified_note": (
                            "2020 Honda Civic returned Count 5. recallsByVin returns HTTP 403 "
                            "'Missing Authentication Token' (verified 2027-01-02) and is not used."
                        ),
                    },
                    "canada": {
                        "name": "Transport Canada Vehicle Recalls Database via open.canada.ca CKAN",
                        "auth": "keyless",
                        "status": "link_only",
                        "ckan_search": CANADA_CKAN_SEARCH_URL,
                        "ckan_search_packages": 39,
                        "dataset_url": CANADA_CKAN_DATASET_URL,
                        "portal": CANADA_RECALLS_PORTAL,
                        "note": CANADA_LINK_ONLY_NOTE,
                    },
                },
                "complaints": {
                    "name": "NHTSA complaintsByVehicle",
                    "endpoint": NHTSA_COMPLAINTS_URL,
                    "params": "make, model, modelYear",
                    "auth": "keyless",
                    "status": "live_verified",
                    "verified_note": (
                        "2020 Honda Civic returned count 245 (about 270 KB); component counts "
                        "are derived from the comma-separated components field."
                    ),
                },
                "safety": {
                    "name": "NHTSA SafetyRatings",
                    "endpoint": NHTSA_SAFETY_LIST_URL,
                    "detail_endpoint": NHTSA_SAFETY_DETAIL_URL,
                    "auth": "keyless",
                    "status": "live_verified",
                    "verified_note": (
                        "2020 Honda Civic returned 2 variants (VehicleId 14819 2 DR FWD and "
                        "14483 4 DR FWD), each with 5-star overall/front/side/rollover detail."
                    ),
                },
                "fuel": {
                    "name": "fueleconomy.gov (U.S. DOE/EPA) REST API",
                    "make_menu": EPA_MAKE_MENU_URL,
                    "model_menu": EPA_MODEL_MENU_URL,
                    "options_menu": EPA_OPTIONS_MENU_URL,
                    "vehicle_detail": EPA_VEHICLE_URL,
                    "auth": "keyless",
                    "status": "live_verified",
                    "verified_note": (
                        "2020 Honda Civic 4Dr options menu returned 6 vehicle ids; detail 42149 "
                        "returned 30 city / 38 highway / 33 combined MPG, Regular Gasoline, "
                        "$1,550 annual fuel cost. Menus return JSON; a single menuItem may be "
                        "an object instead of a list."
                    ),
                },
                "obd": {
                    "curated_subset": {
                        "name": "Eva Mechanic Desk curated common-code subset",
                        "codes": len(CURATED_CODES),
                        "status": "embedded",
                        "note": (
                            "Common generic P codes plus C0035 and U0100 with likely causes, "
                            "checks and urgency. Coverage is deliberately limited; live "
                            "datasets are consulted for uncurated valid codes."
                        ),
                    },
                    "anetesa": {
                        "name": "anetesa/obd2-fault-codes",
                        "url": OBD_ANETESA_URL,
                        "repo": OBD_ANETESA_REPO,
                        "license": "CC BY 4.0",
                        "attribution": OBD_ANETESA_ATTRIBUTION,
                        "codes": 298,
                        "status": "live_verified",
                        "verified_note": (
                            "HTTP 200 JSON list of 298 codes (290 P, 8 U; no B/C codes); "
                            "includes system and severity (low/medium/high)."
                        ),
                    },
                    "wal33d": {
                        "name": "Wal33D/dtc-database generic SAE J2012 files",
                        "base_url": OBD_WAL33D_BASE_URL,
                        "repo": OBD_WAL33D_REPO,
                        "license": "MIT",
                        "attribution": OBD_WAL33D_ATTRIBUTION,
                        "status": "live_verified",
                        "verified_note": (
                            "Generic source files verified HTTP 200: p_codes.txt 419,026 B, "
                            "b_codes.txt 16,092 B, c_codes.txt 24,425 B, u_codes.txt 74,418 B. "
                            "Each line is 'CODE - Description'."
                        ),
                    },
                },
                "symptoms": {
                    "name": "Eva Mechanic Desk symptom triage rules",
                    "status": "embedded",
                    "count": len(SYMPTOMS),
                    "keys": list(SYMPTOMS),
                },
            },
            "links": {
                "vin": "https://vpic.nhtsa.dot.gov/api/",
                "recalls_us": NHTSA_RECALLS_PAGE,
                "recalls_canada": CANADA_RECALLS_PORTAL,
                "complaints": "https://api.nhtsa.gov/complaints/complaintsByVehicle",
                "safety": "https://www.nhtsa.gov/ratings",
                "fuel": "https://www.fueleconomy.gov/ws/rest/",
                "obd_anetesa": OBD_ANETESA_REPO,
                "obd_wal33d": OBD_WAL33D_REPO,
            },
            "limits": {
                "complaint_limit_default": DEFAULT_COMPLAINT_LIMIT,
                "complaint_limit_max": MAX_COMPLAINT_LIMIT,
                "summary_short_chars": SUMMARY_SHORT_CHARS,
                "fuel_max_variants_default": DEFAULT_FUEL_MAX_VARIANTS,
                "fuel_max_variants_max": MAX_FUEL_MAX_VARIANTS,
                "safety_max_variants": MAX_SAFETY_VARIANTS,
                "vehicle_year_range": [MIN_VEHICLE_YEAR, MAX_VEHICLE_YEAR],
                "fuel_year_range": [EPA_MIN_YEAR, EPA_MAX_YEAR],
                "fuel_verified_year_range": [EPA_MIN_YEAR, EPA_VERIFIED_MAX_YEAR],
            },
            "config": {
                "request_timeout_seconds": self._timeout(),
                "fuel_max_variants": self._fuel_max_variants(),
                "timeout_clamp": [MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS],
            },
            "caveats": [
                "NHTSA complaints are self-reported and unverified; counts reflect what owners "
                "reported, not a defect rate.",
                "NHTSA SafetyRatings cover crashworthiness and rollover only; a missing or "
                "'Not Rated' value is not a zero-star result, and star ratings do not cover "
                "all driver-assistance or reliability aspects.",
                "Recalls returned by make/model/year include campaigns announced for that "
                "model year; always check the official NHTSA or Transport Canada recall page "
                "with the VIN before assuming a vehicle is covered.",
                "Canadian recall records are link-only — the Transport Canada open-data CSV "
                "and API hosts timed out from this host and the 60-day CSV is ~11.75 MB; no "
                "HTML scraping or large spreadsheet fetch is attempted.",
                "EPA fuel-economy figures are laboratory test estimates for comparison, not "
                "a guarantee of real-world MPG; annual fuel cost uses EPA assumptions.",
                "OBD-II meanings and symptom triage are general information, not an "
                "in-person diagnosis; codes do not prove a part has failed.",
            ],
            "notes": [
                "All endpoints are keyless public APIs; no keys, telemetry, subprocesses, "
                "local cache or extra dependencies.",
                "Timeout default 20 s (clamped 5-60 s); stdlib urllib only; responses capped "
                "at 2 MiB.",
                RECALL_VIN_NOTE,
            ],
        }

    # -- VIN -------------------------------------------------------------------

    def vin(self, vin: Any) -> dict[str, Any]:
        cleaned = _clean(vin) or ""
        candidate = cleaned.upper()
        if not candidate:
            raise MechanicError("VIN is required.", reason="invalid_vin")
        if len(candidate) != 17:
            raise MechanicError(
                f"VIN must be exactly 17 characters (got {len(candidate)}).", reason="invalid_vin"
            )
        if not VIN_RE.match(candidate):
            bad = sorted({ch for ch in candidate if ch not in VIN_ALLOWED})
            if any(ch in "IOQ" for ch in bad):
                raise MechanicError(
                    "VIN contains invalid characters: I, O and Q are never used in a VIN.",
                    reason="invalid_vin",
                )
            raise MechanicError(
                "VIN must contain only letters and digits (17 characters, no I, O or Q).",
                reason="invalid_vin",
            )

        url = VPIC_VIN_URL.format(vin=urllib.parse.quote(candidate, safe=""))
        payload = self._get_json(url, source="NHTSA vPIC")
        if not isinstance(payload, Mapping):
            raise MechanicError(
                "NHTSA vPIC: response was not a JSON object.", reason="bad_upstream_response"
            )
        results = payload.get("Results")
        if not isinstance(results, list) or not results:
            raise MechanicError(
                f"NHTSA vPIC returned no decode result for VIN {candidate}.",
                reason="not_found",
            )
        raw = results[0]
        if not isinstance(raw, Mapping):
            raise MechanicError(
                "NHTSA vPIC: decode result was malformed.", reason="bad_upstream_response"
            )

        def field(name: str) -> str | None:
            return _clean(raw.get(name))

        displacement = _num(raw.get("DisplacementL"))
        if displacement is not None:
            displacement = round(float(displacement), 3)
        hp = _num(raw.get("EngineHP"))
        if isinstance(hp, float) and hp.is_integer():
            hp = int(hp)

        vehicle: dict[str, Any] = {
            "make": field("Make"),
            "model": field("Model"),
            "model_year": _int_value(raw.get("ModelYear")),
            "trim": field("Trim"),
            "body_class": field("BodyClass"),
            "vehicle_type": field("VehicleType"),
            "engine_cylinders": _int_value(raw.get("EngineCylinders")),
            "displacement_l": displacement,
            "engine_hp": hp,
            "engine_model": field("EngineModel"),
            "engine_configuration": field("EngineConfiguration"),
            "fuel_type_primary": field("FuelTypePrimary"),
            "transmission_style": field("TransmissionStyle"),
            "transmission_speeds": field("TransmissionSpeeds"),
            "drive_type": field("DriveType"),
            "plant_country": field("PlantCountry"),
            "plant_city": field("PlantCity"),
            "plant_state": field("PlantState"),
            "manufacturer": field("Manufacturer"),
            "gvwr": field("GVWR"),
            "series": field("Series"),
            "doors": _int_value(raw.get("Doors")),
        }
        core_fields = [
            "make",
            "model",
            "model_year",
            "trim",
            "body_class",
            "engine_cylinders",
            "displacement_l",
            "engine_hp",
            "fuel_type_primary",
            "transmission_style",
            "drive_type",
            "plant_country",
            "manufacturer",
            "gvwr",
        ]
        missing = [name for name in core_fields if vehicle.get(name) is None]
        warnings: list[str] = []
        error_code = field("ErrorCode")
        error_text = field("ErrorText")
        additional_error = field("AdditionalErrorText")
        if error_code and not all(part.strip() == "0" for part in error_code.split(",")):
            detail = error_text or f"NHTSA vPIC error code {error_code}"
            warnings.append(f"NHTSA vPIC VIN warning: {detail}")
            if additional_error and additional_error not in detail:
                warnings.append(f"NHTSA vPIC additional warning: {additional_error}")
        elif additional_error:
            warnings.append(f"NHTSA vPIC additional warning: {additional_error}")
        if vehicle["make"] is None or vehicle["model"] is None or vehicle["model_year"] is None:
            warnings.append(
                "NHTSA vPIC did not decode make, model and model year for this VIN; it may be "
                "outside US-market coverage or the VIN may be invalid."
            )

        result: dict[str, Any] = {"ok": True, "vin": candidate}
        result.update(vehicle)
        result.update(
            {
                "missing_fields": missing,
                "warnings": warnings,
                "note": VIN_MISSING_NOTE,
                "source": {
                    "name": "NHTSA vPIC DecodeVinValuesExtended",
                    "url": "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/",
                    "verified_date": VERIFIED_DATE,
                },
                "retrieved_at": _now_iso(),
            }
        )
        return result

    # -- recalls ---------------------------------------------------------------

    def _canada_recalls_block(self) -> dict[str, Any]:
        return {
            "status": "link_only",
            "complete": False,
            "count": None,
            "recalls": [],
            "source": "Transport Canada Vehicle Recalls Database via open.canada.ca CKAN",
            "links": [CANADA_RECALLS_PORTAL, CANADA_CKAN_DATASET_URL, CANADA_CKAN_SEARCH_URL],
            "note": CANADA_LINK_ONLY_NOTE,
        }

    def _not_requested_recalls_block(self, country_name: str) -> dict[str, Any]:
        return {
            "status": "not_requested",
            "complete": False,
            "count": None,
            "recalls": [],
            "note": f"{country_name} recalls were not requested (country={country_name}).",
        }

    def _normalize_recall(self, item: Mapping[str, Any], make: str, model: str, year: int) -> dict[str, Any]:
        return {
            "country": "US",
            "campaign_number": _clean(item.get("NHTSACampaignNumber")),
            "manufacturer": _clean(item.get("Manufacturer")),
            "component": _clean(item.get("Component")),
            "summary": _clean(item.get("Summary")),
            "consequence": _clean(item.get("Consequence")),
            "remedy": _clean(item.get("Remedy")),
            "notes": _clean(item.get("Notes")),
            "report_received_date": _date_iso(item.get("ReportReceivedDate"), "%d/%m/%Y"),
            "park_it": _bool_value(item.get("parkIt")),
            "park_outside": _bool_value(item.get("parkOutSide")),
            "over_the_air_update": _bool_value(item.get("overTheAirUpdate")),
            "make": _clean(item.get("Make")) or make.upper(),
            "model": _clean(item.get("Model")) or model.upper(),
            "model_year": _int_value(item.get("ModelYear")) or year,
        }

    def recalls(
        self,
        make: Any,
        model: Any,
        year: Any,
        country: Any = "both",
    ) -> dict[str, Any]:
        make_text = _require_text(make, "make", reason="invalid_make")
        model_text = _require_text(model, "model", reason="invalid_model")
        year_value = _year_value(year)
        country_key = _country_value(country)
        query = {"make": make_text, "model": model_text, "year": year_value}

        us_block: dict[str, Any]
        canada_block: dict[str, Any]
        warnings: list[str] = []
        links = [CANADA_RECALLS_PORTAL, CANADA_CKAN_DATASET_URL, NHTSA_RECALLS_PAGE]
        us_recalls: list[dict[str, Any]] = []

        if country_key in ("us", "both"):
            payload = self._get_json(
                NHTSA_RECALLS_URL,
                source="NHTSA recalls",
                params={"make": make_text, "model": model_text, "modelYear": year_value},
            )
            if not isinstance(payload, Mapping):
                raise MechanicError(
                    "NHTSA recalls: response was not a JSON object.",
                    reason="bad_upstream_response",
                )
            raw_results = payload.get("results")
            if raw_results is None:
                raw_results = []
            if not isinstance(raw_results, list):
                raise MechanicError(
                    "NHTSA recalls: response did not include a results list.",
                    reason="bad_upstream_response",
                )
            for item in raw_results:
                if isinstance(item, Mapping):
                    us_recalls.append(
                        self._normalize_recall(item, make_text, model_text, year_value)
                    )
            reported = _int_value(payload.get("Count"))
            us_block = {
                "status": "ok",
                "complete": True,
                "count": len(us_recalls),
                "reported_count": reported if reported is not None else len(us_recalls),
                "recalls": us_recalls,
                "source": "NHTSA recallsByVehicle (US)",
                "endpoint": NHTSA_RECALLS_URL,
            }
        else:
            us_block = self._not_requested_recalls_block("US")

        if country_key in ("canada", "both"):
            canada_block = self._canada_recalls_block()
            if country_key == "canada":
                warnings.append(
                    "Canadian recall records were not fetched; this response is link-only. "
                    "Use " + CANADA_RECALLS_PORTAL + " to check recalls for a specific vehicle."
                )
            else:
                warnings.append(
                    "US NHTSA recalls were retrieved; Canadian recall records were not fetched "
                    "(link-only). Use " + CANADA_RECALLS_PORTAL + " for Canadian recalls."
                )
        else:
            canada_block = self._not_requested_recalls_block("Canadian")

        combined = list(us_recalls)
        if country_key == "us":
            status = "ok"
            complete = True
        elif country_key == "canada":
            status = "link_only"
            complete = False
        else:
            status = "partial"
            complete = False

        return {
            "ok": True,
            "query": query,
            "country": country_key,
            "status": status,
            "complete": complete,
            "count": len(combined),
            "recalls": combined,
            "us": us_block,
            "canada": canada_block,
            "warnings": warnings,
            "links": links,
            "notes": [RECALL_VIN_NOTE],
            "retrieved_at": _now_iso(),
        }

    # -- complaints ------------------------------------------------------------

    def complaints(
        self,
        make: Any,
        model: Any,
        year: Any,
        limit: Any = None,
    ) -> dict[str, Any]:
        make_text = _require_text(make, "make", reason="invalid_make")
        model_text = _require_text(model, "model", reason="invalid_model")
        year_value = _year_value(year)
        limit_value, limit_capped = _limit_value(limit)
        query = {"make": make_text, "model": model_text, "year": year_value}

        payload = self._get_json(
            NHTSA_COMPLAINTS_URL,
            source="NHTSA complaints",
            params={"make": make_text, "model": model_text, "modelYear": year_value},
        )
        if not isinstance(payload, Mapping):
            raise MechanicError(
                "NHTSA complaints: response was not a JSON object.",
                reason="bad_upstream_response",
            )
        raw_results = payload.get("results")
        if raw_results is None:
            raw_results = []
        if not isinstance(raw_results, list):
            raise MechanicError(
                "NHTSA complaints: response did not include a results list.",
                reason="bad_upstream_response",
            )
        reported = _int_value(payload.get("count"))
        if reported is None:
            reported = _int_value(payload.get("Count"))
        if reported is None:
            reported = len(raw_results)

        records: list[dict[str, Any]] = []
        for item in raw_results:
            if not isinstance(item, Mapping):
                continue
            raw_components = _clean(item.get("components"))
            summary = _clean(item.get("summary"))
            records.append(
                {
                    "odi_number": _int_value(item.get("odiNumber")),
                    "date_of_incident": _date_iso(item.get("dateOfIncident"), "%m/%d/%Y"),
                    "date_complaint_filed": _date_iso(item.get("dateComplaintFiled"), "%m/%d/%Y"),
                    "components": _split_components(raw_components),
                    "components_raw": raw_components,
                    "summary_short": _truncate(summary, SUMMARY_SHORT_CHARS),
                    "crash": _bool_value(item.get("crash")),
                    "fire": _bool_value(item.get("fire")),
                    "injuries": _int_value(item.get("numberOfInjuries")) or 0,
                    "deaths": _int_value(item.get("numberOfDeaths")) or 0,
                    "manufacturer": _clean(item.get("manufacturer")),
                }
            )

        counts: dict[str, int] = {}
        for record in records:
            for component in record["components"]:
                counts[component] = counts.get(component, 0) + 1
        component_counts = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))

        records.sort(
            key=lambda rec: (rec.get("date_complaint_filed") or "", rec.get("odi_number") or 0),
            reverse=True,
        )
        returned = records[:limit_value]
        warnings: list[str] = []
        if limit_capped:
            warnings.append(
                f"limit was capped at {MAX_COMPLAINT_LIMIT} (requested more than the maximum)."
            )
        if not records:
            note = "NHTSA returned no complaints for this make/model/year."
        else:
            note = (
                "NHTSA complaints are owner-reported and unverified; component counts are "
                "derived from the comma-separated components field across all returned "
                "complaints, and recent complaints are sorted by filing date."
            )
        summary = {
            "crash_complaints": sum(1 for rec in records if rec["crash"]),
            "fire_complaints": sum(1 for rec in records if rec["fire"]),
            "injuries": sum(rec["injuries"] for rec in records),
            "deaths": sum(rec["deaths"] for rec in records),
        }
        return {
            "ok": True,
            "query": query,
            "limit": limit_value,
            "limit_capped": limit_capped,
            "count": len(returned),
            "matched": len(records),
            "total_reported": reported,
            "complaints": returned,
            "component_counts": component_counts,
            "summary": summary,
            "warnings": warnings,
            "note": note,
            "source": {
                "name": "NHTSA complaintsByVehicle",
                "url": NHTSA_COMPLAINTS_URL,
                "verified_date": VERIFIED_DATE,
            },
            "retrieved_at": _now_iso(),
        }

    # -- safety ratings --------------------------------------------------------

    def _empty_safety_variant(
        self, vehicle_id: Any, description: str | None, query: Mapping[str, Any]
    ) -> dict[str, Any]:
        return {
            "vehicle_id": _int_value(vehicle_id) if _int_value(vehicle_id) is not None else vehicle_id,
            "description": description,
            "detail_available": False,
            "overall": None,
            "front_crash_overall": None,
            "front_crash_driver": None,
            "front_crash_passenger": None,
            "side_crash_overall": None,
            "side_crash_driver": None,
            "side_crash_passenger": None,
            "side_pole": None,
            "rollover": None,
            "rollover_possibility": None,
            "dynamic_tip_result": None,
            "esc": None,
            "forward_collision_warning": None,
            "lane_departure_warning": None,
            "complaints_count": None,
            "recalls_count": None,
            "investigation_count": None,
            "not_rated_fields": [],
            "notes": [],
            "model_year": query["year"],
            "make": query["make"].upper(),
            "model": query["model"].upper(),
        }

    def _normalize_safety_detail(
        self,
        detail: Mapping[str, Any],
        vehicle_id: Any,
        description: str | None,
        query: Mapping[str, Any],
    ) -> dict[str, Any]:
        star_fields = [
            ("overall", "OverallRating"),
            ("front_crash_overall", "OverallFrontCrashRating"),
            ("front_crash_driver", "FrontCrashDriversideRating"),
            ("front_crash_passenger", "FrontCrashPassengersideRating"),
            ("side_crash_overall", "OverallSideCrashRating"),
            ("side_crash_driver", "SideCrashDriversideRating"),
            ("side_crash_passenger", "SideCrashPassengersideRating"),
            ("side_pole", "SidePoleCrashRating"),
            ("rollover", "RolloverRating"),
        ]
        variant: dict[str, Any] = {
            "vehicle_id": _int_value(detail.get("VehicleId"))
            if _int_value(detail.get("VehicleId")) is not None
            else _int_value(vehicle_id) if _int_value(vehicle_id) is not None else vehicle_id,
            "description": _clean(detail.get("VehicleDescription")) or description,
            "detail_available": True,
        }
        not_rated: list[str] = []
        for out_name, nhtsa_name in star_fields:
            value = _star(detail.get(nhtsa_name))
            variant[out_name] = value
            if value is None:
                not_rated.append(out_name)
        possibility = _float_value(detail.get("RolloverPossibility"))
        variant.update(
            {
                "rollover_possibility": possibility,
                "dynamic_tip_result": _clean(detail.get("dynamicTipResult")),
                "esc": _clean(detail.get("NHTSAElectronicStabilityControl")),
                "forward_collision_warning": _clean(detail.get("NHTSAForwardCollisionWarning")),
                "lane_departure_warning": _clean(detail.get("NHTSALaneDepartureWarning")),
                "complaints_count": _int_value(detail.get("ComplaintsCount")),
                "recalls_count": _int_value(detail.get("RecallsCount")),
                "investigation_count": _int_value(detail.get("InvestigationCount")),
                "not_rated_fields": not_rated,
                "notes": [],
                "model_year": _int_value(detail.get("ModelYear")) or query["year"],
                "make": _clean(detail.get("Make")) or query["make"].upper(),
                "model": _clean(detail.get("Model")) or query["model"].upper(),
            }
        )
        if not_rated:
            variant["notes"].append(
                "NHTSA did not publish these ratings (null): " + ", ".join(not_rated) + "."
            )
        return variant

    def safety(self, make: Any, model: Any, year: Any) -> dict[str, Any]:
        make_text = _require_text(make, "make", reason="invalid_make")
        model_text = _require_text(model, "model", reason="invalid_model")
        year_value = _year_value(year)
        query = {"make": make_text, "model": model_text, "year": year_value}
        url = NHTSA_SAFETY_LIST_URL.format(
            year=year_value,
            make=urllib.parse.quote(make_text, safe=""),
            model=urllib.parse.quote(model_text, safe=""),
        )
        payload = self._get_json(url, source="NHTSA SafetyRatings")
        if not isinstance(payload, Mapping):
            raise MechanicError(
                "NHTSA SafetyRatings: response was not a JSON object.",
                reason="bad_upstream_response",
            )
        raw_results = payload.get("Results")
        if raw_results is None:
            raw_results = []
        if not isinstance(raw_results, list):
            raise MechanicError(
                "NHTSA SafetyRatings: response did not include a Results list.",
                reason="bad_upstream_response",
            )

        variants: list[dict[str, Any]] = []
        warnings: list[str] = []
        truncated = len(raw_results) > MAX_SAFETY_VARIANTS
        if truncated:
            warnings.append(
                f"NHTSA returned {len(raw_results)} variants; only the first {MAX_SAFETY_VARIANTS} are included."
            )
        for item in raw_results[:MAX_SAFETY_VARIANTS]:
            if not isinstance(item, Mapping):
                continue
            vehicle_id = item.get("VehicleId")
            description = _clean(item.get("VehicleDescription"))
            if vehicle_id is None:
                continue
            detail_url = NHTSA_SAFETY_DETAIL_URL.format(
                vehicle_id=urllib.parse.quote(str(vehicle_id), safe="")
            )
            try:
                detail_payload = self._get_json(detail_url, source="NHTSA SafetyRatings detail")
            except MechanicError as exc:
                if exc.reason not in ("not_found", "bad_upstream_response"):
                    raise
                variant = self._empty_safety_variant(vehicle_id, description, query)
                variant["notes"].append(f"Vehicle detail could not be loaded: {exc}")
                variant["notes"].append(
                    "Stars are null because the detail request failed — not a zero-star result."
                )
                variants.append(variant)
                continue
            detail = None
            if isinstance(detail_payload, Mapping):
                detail_results = detail_payload.get("Results")
                if isinstance(detail_results, list) and detail_results and isinstance(detail_results[0], Mapping):
                    detail = detail_results[0]
            if detail is None:
                variant = self._empty_safety_variant(vehicle_id, description, query)
                variant["notes"].append(
                    "NHTSA detail response contained no Results entry; stars are null (not zero)."
                )
                variants.append(variant)
                continue
            variants.append(self._normalize_safety_detail(detail, vehicle_id, description, query))

        if not variants:
            note = "NHTSA SafetyRatings has no variants for this make/model/year."
        else:
            note = (
                "NHTSA 5-star safety ratings describe crash-test and rollover performance. "
                "A null rating means NHTSA did not publish that rating (often 'Not Rated'), "
                "not a zero-star result."
            )
        return {
            "ok": True,
            "query": query,
            "count": len(variants),
            "variants": variants,
            "total_found": len(raw_results),
            "truncated": truncated,
            "warnings": warnings,
            "note": note,
            "source": {
                "name": "NHTSA SafetyRatings",
                "list_url": url,
                "detail_url": NHTSA_SAFETY_DETAIL_URL,
                "verified_date": VERIFIED_DATE,
            },
            "retrieved_at": _now_iso(),
        }

    # -- fuel economy ----------------------------------------------------------

    def _menu_items(self, payload: Any) -> list[dict[str, str]]:
        if payload is None:
            return []
        items: Any = payload
        if isinstance(payload, Mapping):
            if "menuItem" in payload:
                items = payload.get("menuItem")
            elif "text" in payload or "value" in payload:
                items = [payload]
            else:
                return []
        if isinstance(items, Mapping):
            items = [items]
        if not isinstance(items, list):
            return []
        out: list[dict[str, str]] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            text = _clean(item.get("text")) or _clean(item.get("value"))
            value = _clean(item.get("value")) or text
            if text and value:
                out.append({"text": text, "value": value})
        return out

    def _model_score(self, query: str, candidate: str) -> int:
        qn = _normalize_phrase(query)
        qa = re.sub(r"[^0-9a-z]+", "", query.casefold())
        cn = _normalize_phrase(candidate)
        ca = re.sub(r"[^0-9a-z]+", "", candidate.casefold())
        if not qn and not qa:
            return 0
        if qn and qn == cn:
            return 100
        if qa and qa == ca:
            return 95
        if qn and cn.startswith(qn + " "):
            return 80
        if qa and ca.startswith(qa):
            return 75
        if len(qn) >= 3 and qn in cn:
            return 60
        if len(qa) >= 3 and qa in ca:
            return 50
        return 0

    def _match_models(self, model: str, items: list[dict[str, str]]) -> list[tuple[int, dict[str, str]]]:
        scored: list[tuple[int, str, dict[str, str]]] = []
        seen: set[tuple[str, str]] = set()
        for item in items:
            key = (item["text"], item["value"])
            if key in seen:
                continue
            seen.add(key)
            score = self._model_score(model, item["text"])
            if score > 0:
                scored.append((score, item["text"], item))
        if not scored:
            return []
        best = max(score for score, _, _ in scored)
        if best >= 95:
            selected = [(score, item) for score, _, item in scored if score == best]
        else:
            selected = [(score, item) for score, _, item in scored if score == best]
        selected.sort(key=lambda pair: (-pair[0], pair[1]["text"].casefold()))
        return selected

    def _match_make(self, make: str, items: list[dict[str, str]]) -> str | None:
        best: tuple[int, str] | None = None
        for item in items:
            score = self._model_score(make, item["text"])
            if score <= 0:
                continue
            if best is None or score > best[0]:
                best = (score, item["value"])
        return best[1] if best else None

    def _normalize_fuel_vehicle(
        self,
        detail: Mapping[str, Any],
        *,
        option: str,
        menu_model: str,
        fallback_id: Any,
        query_make: str,
        query_year: int,
    ) -> dict[str, Any]:
        vid = _int_value(detail.get("id"))
        if vid is None:
            vid = _int_value(fallback_id)
        fuel_type = _clean(detail.get("fuelType1")) or _clean(detail.get("fuelType"))
        unit = "MPGe" if (fuel_type or "").casefold() == "electricity" else "MPG"
        displ = _float_value(detail.get("displ"))
        if displ is not None:
            displ = round(displ, 3)
        return {
            "vehicle_id": vid if vid is not None else (fallback_id if fallback_id is not None else None),
            "menu_model": menu_model,
            "option": option,
            "year": _int_value(detail.get("year")) or query_year,
            "make": _clean(detail.get("make")) or query_make,
            "model": _clean(detail.get("model")) or menu_model,
            "base_model": _clean(detail.get("baseModel")),
            "city_mpg": _positive_int(detail.get("city08")),
            "highway_mpg": _positive_int(detail.get("highway08")),
            "combined_mpg": _positive_int(detail.get("comb08")),
            "mpg_unit": unit,
            "fuel_type": fuel_type,
            "fuel_type_secondary": _clean(detail.get("fuelType2")),
            "annual_fuel_cost_usd": _positive_int(detail.get("fuelCost08")),
            "transmission": _clean(detail.get("trany")),
            "cylinders": _positive_int(detail.get("cylinders")),
            "displacement_l": displ if displ and displ > 0 else None,
            "drive": _clean(detail.get("drive")),
            "vehicle_class": _clean(detail.get("VClass")),
        }

    def fuel(self, year: Any, make: Any, model: Any) -> dict[str, Any]:
        make_text = _require_text(make, "make", reason="invalid_make")
        model_text = _require_text(model, "model", reason="invalid_model")
        year_value = _year_value(
            year, min_year=EPA_MIN_YEAR, max_year=EPA_MAX_YEAR, reason="invalid_year"
        )
        warnings: list[str] = []

        model_menu = self._get_json(
            EPA_MODEL_MENU_URL,
            source="fueleconomy.gov",
            params={"year": year_value, "make": make_text, "format": "json"},
        )
        model_items = self._menu_items(model_menu)
        canonical_make = make_text
        if not model_items:
            make_menu = self._get_json(
                EPA_MAKE_MENU_URL,
                source="fueleconomy.gov",
                params={"year": year_value, "format": "json"},
            )
            make_items = self._menu_items(make_menu)
            if not make_items:
                raise MechanicError(
                    f"fueleconomy.gov has no data for model year {year_value} "
                    f"(verified coverage is {EPA_MIN_YEAR}-{EPA_VERIFIED_MAX_YEAR}).",
                    reason="year_not_found",
                )
            matched_make = self._match_make(make_text, make_items)
            if matched_make is None:
                raise MechanicError(
                    f"No fuel-economy make matching {make_text!r} for {year_value}. "
                    + f"({len(make_items)} makes available; check the spelling or use the EPA make menu.)",
                    reason="make_not_found",
                )
            canonical_make = matched_make
            if canonical_make != make_text:
                warnings.append(
                    f"Resolved make {make_text!r} to EPA make {canonical_make!r}."
                )
            model_menu = self._get_json(
                EPA_MODEL_MENU_URL,
                source="fueleconomy.gov",
                params={"year": year_value, "make": canonical_make, "format": "json"},
            )
            model_items = self._menu_items(model_menu)
            if not model_items:
                raise MechanicError(
                    f"fueleconomy.gov has no models for {canonical_make} in {year_value}.",
                    reason="model_not_found",
                )

        matches = self._match_models(model_text, model_items)
        if not matches:
            available = [item["text"] for item in model_items]
            sample = ", ".join(available[:20])
            more = "" if len(available) <= 20 else f", … ({len(available)} total)"
            raise MechanicError(
                f"No fuel-economy model matching {model_text!r} for {year_value} "
                f"{canonical_make}. Available models: {sample}{more}",
                reason="model_not_found",
            )
        if len(matches) > MAX_FUEL_MODELS:
            warnings.append(
                f"{len(matches)} models matched; using the first {MAX_FUEL_MODELS}."
            )
        selected_models = [item for _, item in matches[:MAX_FUEL_MODELS]]

        options: list[tuple[str, str, str]] = []
        seen_ids: set[str] = set()
        for item in selected_models:
            options_payload = self._get_json(
                EPA_OPTIONS_MENU_URL,
                source="fueleconomy.gov",
                params={
                    "year": year_value,
                    "make": canonical_make,
                    "model": item["value"],
                    "format": "json",
                },
            )
            for opt in self._menu_items(options_payload):
                vid = opt["value"]
                if vid in seen_ids:
                    continue
                seen_ids.add(vid)
                options.append((item["text"], vid, opt["text"]))
        total_options = len(options)
        if not options:
            raise MechanicError(
                f"fueleconomy.gov returned no vehicle options for {year_value} "
                f"{canonical_make} {model_text}.",
                reason="no_data",
            )

        max_variants = self._fuel_max_variants()
        variants: list[dict[str, Any]] = []
        failed = 0
        truncated = False
        for menu_model, vid, option_text in options:
            if len(variants) >= max_variants:
                truncated = True
                break
            detail_url = EPA_VEHICLE_URL.format(
                vehicle_id=urllib.parse.quote(str(vid), safe="")
            )
            try:
                detail = self._get_json(
                    detail_url,
                    source="fueleconomy.gov vehicle detail",
                    params={"format": "json"},
                )
            except MechanicError as exc:
                if exc.reason in ("not_found", "bad_upstream_response", "too_large"):
                    failed += 1
                    warnings.append(f"Vehicle id {vid} detail skipped: {exc}")
                    continue
                raise
            if not isinstance(detail, Mapping):
                failed += 1
                warnings.append(f"Vehicle id {vid} detail was not a JSON object; skipped.")
                continue
            variants.append(
                self._normalize_fuel_vehicle(
                    detail,
                    option=option_text,
                    menu_model=menu_model,
                    fallback_id=vid,
                    query_make=canonical_make,
                    query_year=year_value,
                )
            )
        if not variants:
            raise MechanicError(
                f"fueleconomy.gov returned {total_options} option(s) for {year_value} "
                f"{canonical_make} {model_text}, but no vehicle details could be loaded.",
                reason="no_data",
            )
        if truncated:
            warnings.append(
                f"Only the first {max_variants} vehicle variants were returned "
                f"(of {total_options} options)."
            )
        return {
            "ok": True,
            "query": {"year": year_value, "make": canonical_make, "model": model_text},
            "matched_models": [item["text"] for item in selected_models],
            "all_matched_model_count": len(matches),
            "option_count": total_options,
            "count": len(variants),
            "limit": max_variants,
            "truncated": truncated,
            "failed_details": failed,
            "variants": variants,
            "warnings": warnings,
            "source": {
                "name": "fueleconomy.gov REST API (U.S. DOE/EPA)",
                "base_url": EPA_BASE_URL + "/",
                "verified_date": VERIFIED_DATE,
            },
            "note": (
                "EPA fuel-economy values are laboratory estimates for comparison; annual fuel "
                "cost uses EPA assumptions and is null when not published."
            ),
            "retrieved_at": _now_iso(),
        }

    # -- diagnose --------------------------------------------------------------

    def _code_links(self) -> list[str]:
        return [OBD_ANETESA_REPO, OBD_ANETESA_CODES_URL, OBD_WAL33D_REPO]

    def _curated_result(self, code: str, entry: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "mode": "code",
            "code": code,
            "found": True,
            "meaning": entry["meaning"],
            "system": entry["system"],
            "severity": entry.get("severity"),
            "likely_causes": list(entry["likely_causes"]),
            "checks": list(entry["checks"]),
            "urgency": entry["urgency"],
            "code_scope": _dtc_scope(code),
            "links": self._code_links(),
            "source": {
                "name": "Eva Mechanic Desk curated common-code subset",
                "attribution": (
                    "Common OBD-II meanings written for Mechanic Desk; full generic lists: "
                    "anetesa/obd2-fault-codes (Fault code names: AI ELM (aielm.online), "
                    "CC BY 4.0) and Wal33D/dtc-database (MIT)."
                ),
                "note": "Embedded curated subset — limited coverage; common generic codes only.",
            },
            "coverage": {
                "limited": True,
                "note": (
                    f"Embedded subset has {len(CURATED_CODES)} common codes. Valid codes not in "
                    "this subset are looked up in live generic datasets when available."
                ),
            },
            "warnings": [],
            "caveats": list(DIAGNOSE_CAVEATS),
            "disclaimer": DISCLAIMER,
        }

    def _lookup_code(self, code: str) -> dict[str, Any]:
        curated = CURATED_CODES.get(code)
        if curated is not None:
            return self._curated_result(code, curated)

        family = code[0]
        scope = _dtc_scope(code)
        warnings: list[str] = []
        links = self._code_links()

        if family in ("P", "U"):
            try:
                payload = self._get_json(OBD_ANETESA_URL, source="anetesa OBD dataset")
                index = _parse_anetesa(payload)
                item = index.get(code)
                if item is not None:
                    meaning = item.get("meaning")
                    if meaning:
                        system = item.get("system")
                        severity = item.get("severity")
                        causes, checks, _ = _guidance_for_system(system)
                        urgency = _urgency_from_severity(severity)
                        return {
                            "ok": True,
                            "mode": "code",
                            "code": code,
                            "found": True,
                            "meaning": meaning,
                            "system": system,
                            "severity": severity,
                            "likely_causes": causes,
                            "checks": checks,
                            "urgency": urgency,
                            "code_scope": scope,
                            "links": [
                                OBD_ANETESA_REPO,
                                OBD_ANETESA_CODES_URL,
                                OBD_ANETESA_LICENSE_URL,
                                OBD_WAL33D_REPO,
                            ],
                            "source": {
                                "name": "anetesa/obd2-fault-codes",
                                "url": OBD_ANETESA_URL,
                                "license": "CC BY 4.0",
                                "attribution": OBD_ANETESA_ATTRIBUTION,
                                "note": "Meaning/system/severity from the live dataset; causes and checks are derived from the system category.",
                            },
                            "coverage": {
                                "limited": True,
                                "note": "Live dataset covers 298 common generic codes (290 P, 8 U; no B/C).",
                            },
                            "warnings": warnings,
                            "caveats": list(DIAGNOSE_CAVEATS),
                            "disclaimer": DISCLAIMER,
                        }
                    warnings.append(
                        f"{code} was found in the anetesa dataset without an English name; "
                        "tried the Wal33D generic list."
                    )
                else:
                    warnings.append(
                        f"{code} was not found in the anetesa dataset; tried the Wal33D generic list."
                    )
            except MechanicError as exc:
                warnings.append(
                    f"anetesa OBD dataset unavailable ({exc}); tried the Wal33D generic list."
                )

        filename = OBD_FAMILY_FILES.get(family)
        if filename:
            wal_url = f"{OBD_WAL33D_BASE_URL}/{filename}"
            try:
                text = self._get_text(wal_url, source="Wal33D OBD dataset")
                index = _parse_wal33d(text)
                meaning = index.get(code)
                if meaning:
                    causes, checks, urgency = _family_guidance(family)
                    return {
                        "ok": True,
                        "mode": "code",
                        "code": code,
                        "found": True,
                        "meaning": meaning,
                        "system": OBD_FAMILY_LABELS.get(family),
                        "severity": None,
                        "likely_causes": causes,
                        "checks": checks,
                        "urgency": urgency,
                        "code_scope": scope,
                        "links": [
                            OBD_WAL33D_REPO,
                            OBD_WAL33D_LICENSE_URL,
                            OBD_ANETESA_REPO,
                        ],
                        "source": {
                            "name": "Wal33D/dtc-database generic SAE J2012 files",
                            "url": wal_url,
                            "license": "MIT",
                            "attribution": OBD_WAL33D_ATTRIBUTION,
                            "note": "Meaning from the live generic family file; causes, checks and urgency are generic guidance for the code family.",
                        },
                        "coverage": {
                            "limited": True,
                            "note": "Generic SAE code list only; manufacturer-specific codes are not covered.",
                        },
                        "warnings": warnings,
                        "caveats": list(DIAGNOSE_CAVEATS),
                        "disclaimer": DISCLAIMER,
                    }
                warnings.append(
                    f"{code} was not found in the Wal33D generic {OBD_FAMILY_LABELS.get(family)} list either."
                )
            except MechanicError as exc:
                warnings.append(f"Wal33D OBD dataset unavailable ({exc}).")

        causes, checks, urgency = _family_guidance(family)
        if scope.startswith("manufacturer"):
            scope_note = (
                f"{code} is outside the generic SAE range ({scope}); its meaning varies by "
                "make/model. A generic lookup cannot interpret it reliably — read it with a "
                "factory-level scan tool and consult the manufacturer's service information."
            )
        else:
            scope_note = (
                f"{code} is a valid code but was not found in the embedded subset or the live "
                "generic datasets; coverage is limited and the code may be unused or "
                "vehicle-specific."
            )
        return {
            "ok": True,
            "mode": "code",
            "code": code,
            "found": False,
            "meaning": None,
            "system": OBD_FAMILY_LABELS.get(family),
            "severity": None,
            "likely_causes": causes,
            "checks": checks,
            "urgency": urgency,
            "code_scope": scope,
            "links": links,
            "source": {
                "name": "Eva Mechanic Desk embedded subset / live generic datasets",
                "note": "No matching entry found.",
            },
            "coverage": {
                "limited": True,
                "note": scope_note,
            },
            "warnings": warnings,
            "caveats": list(DIAGNOSE_CAVEATS),
            "disclaimer": DISCLAIMER,
        }

    def _symptom_result(self, key: str, query: str) -> dict[str, Any]:
        entry = SYMPTOMS[key]
        return {
            "ok": True,
            "mode": "symptom",
            "symptom": key,
            "title": entry["title"],
            "matched_query": query,
            "likely_causes": list(entry["likely_causes"]),
            "checks": list(entry["checks"]),
            "urgency": entry["urgency"],
            "see_a_professional": list(entry.get("see_a_professional") or []),
            "stop_driving_now_if": list(entry.get("stop_driving_now_if") or []),
            "links": [],
            "caveats": list(DIAGNOSE_CAVEATS),
            "disclaimer": DISCLAIMER,
        }

    def diagnose(self, code: Any = None, symptom: Any = None) -> dict[str, Any]:
        code_value: str | None = None
        if code is not None and (_clean(code) or ""):
            code_value = _normalize_dtc(code)
        symptom_text = _clean(symptom) if symptom is not None else None
        if code_value is None and not symptom_text:
            raise MechanicError(
                "Provide code or symptom (at least one).", reason="missing_query"
            )

        symptom_key: str | None = None
        if symptom_text:
            symptom_key = _match_symptom(symptom_text)
            if symptom_key is None:
                raise MechanicError(
                    f"Unknown symptom {symptom_text!r}. Supported symptoms: "
                    + ", ".join(SYMPTOMS)
                    + ".",
                    reason="unknown_symptom",
                )

        code_result = self._lookup_code(code_value) if code_value else None
        symptom_result = (
            self._symptom_result(symptom_key, symptom_text)
            if symptom_key and symptom_text
            else None
        )
        if code_result is not None and symptom_result is None:
            return code_result
        if symptom_result is not None and code_result is None:
            return symptom_result
        assert code_result is not None and symptom_result is not None
        return {
            "ok": True,
            "mode": "code+symptom",
            "code": code_value,
            "meaning": code_result.get("meaning"),
            "found": code_result.get("found"),
            "symptom": symptom_key,
            "symptom_title": symptom_result.get("title"),
            "likely_causes": _dedupe(
                list(code_result.get("likely_causes") or [])
                + list(symptom_result.get("likely_causes") or [])
            ),
            "checks": _dedupe(
                list(code_result.get("checks") or [])
                + list(symptom_result.get("checks") or [])
            ),
            "urgency": _max_urgency(
                [code_result.get("urgency") or "ok to drive", symptom_result.get("urgency") or "ok to drive"]
            ),
            "links": _dedupe(list(code_result.get("links") or []) + list(symptom_result.get("links") or [])),
            "code_result": code_result,
            "symptom_result": symptom_result,
            "warnings": list(code_result.get("warnings") or []),
            "caveats": list(DIAGNOSE_CAVEATS),
            "disclaimer": DISCLAIMER,
        }
