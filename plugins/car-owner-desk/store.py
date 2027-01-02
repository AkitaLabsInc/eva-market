"""Car Owner Desk for Eva — ownership helpers with curated, verified links.

All tools are static: they build links and checklists and make **no network
requests**. Verified live 2027-01-02:

* History: CARFAX Canada (EN/FR) and CARFAX US, the official US NMVTIS
  consumer page (vehiclehistory.bja.ojp.gov), Ontario's $20 Used Vehicle
  Information Package, ICBC's B.C. vehicle history page ($20 + GST claims
  report; $100.95 + GST CARFAX Canada + lien check), NICB VINCheck (free US
  theft/salvage lookup, 5 searches/IP/day) and the free NHTSA vPIC VIN decoder.
* Insurance: FSRA average-premium and rate-approval pages (ON), ICBC (BC),
  AIRB (AB), SGI (SK), MPI (MB), SAAQ and AMF (QC), NL insurance regulation,
  IBC's auto-insurance basics (Canada) and NAIC's state insurance department
  directory (US).
* Rentals: Expedia.ca / Expedia.com / KAYAK cars, Costco Travel Canada rental
  cars, CAA member travel and CAA club car-rental pages, AAA travel. KAYAK
  ``/cars/{location}/{YYYY-MM-DD}/{YYYY-MM-DD}`` deep links were verified live.
* Roadside: CAA National (1-800-222-4357), CAA South Central Ontario, CAA
  Atlantic (+1 800-222-4357), CAA-Quebec and AAA (1-800-AAA-HELP /
  1-800-222-4357) — phone numbers read from official sites.
* Forums: verified Reddit communities plus ToyotaNation, BimmerFest,
  JeepForum and VW Vortex.

Honest gaps: no free API exists (verified) for full vehicle-history reports,
insurance quotes, rental prices/availability or roadside dispatch. Nothing
here is legal, insurance, financial or safety advice.
"""
from __future__ import annotations

import math
import re
import urllib.parse
from datetime import UTC, date, datetime
from typing import Any

VERSION = "0.1.0"
PLUGIN_NAME = "car-owner-desk"
VERIFIED_ON = "2027-01-02"

PROVINCES: dict[str, str] = {
    "AB": "Alberta",
    "BC": "British Columbia",
    "MB": "Manitoba",
    "NB": "New Brunswick",
    "NL": "Newfoundland and Labrador",
    "NS": "Nova Scotia",
    "NT": "Northwest Territories",
    "NU": "Nunavut",
    "ON": "Ontario",
    "PE": "Prince Edward Island",
    "QC": "Quebec",
    "SK": "Saskatchewan",
    "YT": "Yukon",
}
PROVINCE_ALIASES: dict[str, str] = {name.casefold(): code for code, name in PROVINCES.items()}
PROVINCE_ALIASES.update(
    {
        "p.e.i.": "PE",
        "pei": "PE",
        "newfoundland": "NL",
        "labrador": "NL",
        "northwest territories": "NT",
        "nwt": "NT",
    }
)

US_STATES: dict[str, str] = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}
US_STATE_ALIASES: dict[str, str] = {name.casefold(): code for code, name in US_STATES.items()}
US_STATE_ALIASES.update(
    {
        "washington dc": "DC",
        "washington d.c.": "DC",
        "d.c.": "DC",
    }
)

VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SPACE_RE = re.compile(r"\s+")

MAX_YEAR = 2100
MIN_YEAR = 1900

HISTORY_SERVICES: list[dict[str, str]] = [
    {
        "service": "CARFAX Canada (English)",
        "url": "https://www.carfax.ca/",
        "note": "Paid Canadian vehicle history report (formerly CARPROOF); enter the VIN on the site. No free API; never scraped.",
    },
    {
        "service": "CARFAX Canada (Français)",
        "url": "https://www.carfax.ca/fr-ca",
        "note": "French-language CARFAX Canada site; paid report.",
    },
    {
        "service": "CARFAX (United States)",
        "url": "https://www.carfax.com/",
        "note": "Paid US vehicle history report; enter the VIN on the site.",
    },
    {
        "service": "NMVTIS Consumer Access (US)",
        "url": "https://vehiclehistory.bja.ojp.gov/nmvtis_consumers",
        "note": "Official US DOJ/BJA NMVTIS consumer information; reports are sold through approved providers (some states offer limited free access).",
    },
    {
        "service": "Ontario Used Vehicle Information Package (UVIP)",
        "url": "https://www.ontario.ca/page/used-vehicle-information-package",
        "note": "Ontario only; $20 online or at ServiceOntario. Sellers must provide a UVIP to buyers of pre-owned vehicles; it describes the vehicle and its Ontario history.",
    },
    {
        "service": "ICBC vehicle history report (British Columbia)",
        "url": "https://icbc.com/vehicle-registration/buy-vehicle/buy-a-used-vehicle/Vehicle-history-reports",
        "note": "ICBC vehicle claims history report $20 plus GST; CARFAX Canada report with B.C. lien check $100.95 plus GST. Phone 604-661-2233 (Lower Mainland) or 1-800-464-5050 (rest of B.C.).",
    },
    {
        "service": "NICB VINCheck (US, free)",
        "url": "https://www.nicb.org/vincheck",
        "note": "Free US theft/salvage check from participating insurers; not a full history report; limited to 5 searches per IP per day.",
    },
    {
        "service": "NHTSA vPIC VIN decoder (free)",
        "url": "https://vpic.nhtsa.dot.gov/decoder/",
        "note": "Free official VIN decode (make/model/year/engine); not a history report and not used for title or claims data.",
    },
]

HISTORY_NOTES = [
    "VIN validation is format-only (17 characters, letters/digits excluding I, O and Q); no check-digit or registry verification is performed.",
    "Links only: enter the VIN on the provider's site. No provider is scraped and no report is fetched.",
    "History coverage varies by country and provider; a clean report is not a guarantee.",
]
HISTORY_CAVEATS = [
    "No free API for full vehicle history reports was verified: CARFAX and NMVTIS providers charge, Ontario's UVIP costs $20 and ICBC reports carry fees.",
    "Free options are limited: NICB VINCheck covers US theft/salvage records from participating insurers only; NHTSA vPIC decodes the VIN but has no history.",
    "This plugin never scrapes CARFAX or any history provider.",
]

IBC_AUTO = ("IBC — How auto insurance works (Canada)", "https://www.ibc.ca/insurance-basics/auto")
NAIC_STATES = (
    "NAIC — State insurance departments directory (US)",
    "https://content.naic.org/state-insurance-departments",
)

INSURANCE_BY_PROVINCE: dict[str, list[tuple[str, str]]] = {
    "ON": [
        (
            "FSRA — Your average premium (Ontario)",
            "https://www.fsrao.ca/consumers/auto-insurance/understanding-auto-insurance-rates/your-average-premium",
        ),
        (
            "FSRA — Auto insurance rate approvals (Ontario)",
            "https://www.fsrao.ca/consumers/auto-insurance/understanding-auto-insurance-rates/auto-insurance-rate-approvals",
        ),
        ("FSRA — Auto Rate Approvals tool", "https://autorateapprovals.fsrao.ca/"),
    ],
    "BC": [("ICBC — Auto insurance (British Columbia)", "https://www.icbc.com/insurance")],
    "AB": [
        (
            "Alberta Automobile Insurance Rate Board (AIRB)",
            "https://www.airbfordrivers.ca/",
        )
    ],
    "SK": [("SGI — Saskatchewan Government Insurance", "https://sgi.sk.ca/")],
    "MB": [("Manitoba Public Insurance (MPI)", "https://www.mpi.mb.ca/")],
    "QC": [
        (
            "SAAQ — Société de l'assurance automobile du Québec",
            "https://saaq.gouv.qc.ca/en/",
        ),
        (
            "AMF — Autorité des marchés financiers (Quebec)",
            "https://lautorite.qc.ca/en/",
        ),
    ],
    "NL": [
        (
            "Government of Newfoundland and Labrador — Insurance regulation",
            "https://www.gov.nl.ca/gs/insurance/",
        )
    ],
}

INSURANCE_FACTORS = [
    "Driving record: collisions, tickets, demerit points and claims history.",
    "Years licensed, driver age and driver training/experience.",
    "Vehicle year, make, model, trim and engine — repair cost, theft risk and rate group.",
    "Annual distance driven and commuting/pleasure use.",
    "Garaging address and where the vehicle is parked/driven (territory rating).",
    "Coverage types and limits: mandatory liability, Accident Benefits, collision, comprehensive, DCPD and endorsements.",
    "Deductibles for collision and comprehensive.",
    "Prior insurance history, lapses or cancellations.",
    "Discounts: multi-vehicle, bundling home/auto, winter tires, telematics, alumni/group, loyalty.",
    "Payment schedule, deposit and credit-based rating where permitted.",
    "Additional drivers listed on the policy.",
    "Vehicle use: business, delivery/rideshare, leasing or lienholder requirements.",
]

INSURANCE_NOTES = [
    "No quotes and no insurance advice: this tool returns public regulator/industry information links and a factor checklist only.",
    "Actual premiums come from licensed insurers or brokers and vary by driver, vehicle, location and coverage.",
    "No free API for insurance quotes was verified; regulators publish rate information, not personalized quotes.",
    "Verify that an insurer or broker is licensed with your provincial/state regulator.",
]

RENTAL_DAYS_CHECKLIST = [
    "Compare the total price including taxes, airport fees, surcharges and young-driver fees — not just the daily rate.",
    "Check what insurance is included and whether your own policy or credit card covers damage/liability; understand the deductible.",
    "Confirm mileage limits, fuel policy (full-to-full vs prepaid) and toll/E-ZPass or transponder fees.",
    "Check the deposit, accepted card type, debit-card rules and minimum age/young-driver surcharge.",
    "Confirm free cancellation, change fees and no-show terms before booking.",
    "Verify cross-border travel is allowed and what documentation/insurance is required.",
    "Check winter tires/equipment and any seasonal restrictions.",
    "List additional drivers and confirm their licence/age requirements.",
    "Confirm one-way/return-location fees if picking up and dropping off in different places.",
    "Reserve the vehicle class you need (child seats, cargo, AWD) rather than relying on availability at the counter.",
    "Inspect and photograph the vehicle, fuel level and existing damage at pickup and keep the checklist.",
    "Review the final receipt for unexpected charges before leaving the lot.",
]

RENTAL_NOTES = [
    "No live prices or availability are fetched — rental prices change constantly; verify with the rental company or booking site.",
    "Pickup location and dates are applied only to the KAYAK link when all three are supplied; other links open each site's car search.",
    "CAA and AAA rates may require membership; Costco Travel requires Costco membership.",
]

ROADSIDE_PROVIDERS: list[dict[str, Any]] = [
    {
        "key": "caa_national",
        "name": "CAA National (Canada)",
        "region": "Canada",
        "url": "https://www.caa.ca/contact-us/",
        "phone": "1-800-222-4357",
        "notes": "24/7 emergency roadside assistance for CAA members; call or request assistance online.",
        "country": "Canada",
        "wide": True,
    },
    {
        "key": "caa_sco",
        "name": "CAA South Central Ontario",
        "region": "Ontario",
        "url": "https://www.caasco.com/campaigns/membership/caa-roadside-assistance",
        "notes": "Online roadside request for CAA South Central Ontario members.",
        "country": "Canada",
        "provinces": ["ON"],
    },
    {
        "key": "caa_atlantic",
        "name": "CAA Atlantic",
        "region": "New Brunswick, Nova Scotia, Prince Edward Island, Newfoundland and Labrador",
        "url": "https://atlantic.caa.ca/automotive/roadside",
        "phone": "+1 800-222-4357",
        "notes": "Roadside and bike assistance for CAA Atlantic members.",
        "country": "Canada",
        "provinces": ["NB", "NS", "PE", "NL"],
    },
    {
        "key": "caa_quebec",
        "name": "CAA-Quebec",
        "region": "Quebec",
        "url": "https://www.caaquebec.com/en/member-benefits/roadside-assistance",
        "notes": "24/7 roadside assistance in Canada and the U.S. for CAA-Quebec members.",
        "country": "Canada",
        "provinces": ["QC"],
    },
    {
        "key": "aaa",
        "name": "AAA (United States)",
        "region": "United States",
        "url": "https://www.aaa.com/roadside/",
        "phone": "1-800-AAA-HELP (1-800-222-4357)",
        "notes": "24/7 roadside assistance for AAA members; aaa.com redirects to your regional club — request online or in the AAA app.",
        "country": "United States",
        "wide": True,
    },
]

ROADSIDE_NOTES = [
    "No dispatch API: this tool does not contact a provider, open a ticket or send location data.",
    "Phone numbers were read from official CAA/AAA sites on 2027-01-02; regional clubs may publish different local numbers — confirm in the app or site.",
    "Membership rules, covered services and towing distances vary by club and plan.",
]
ROADSIDE_SAFETY = [
    "If anyone is injured or you are in danger, call 911 first.",
    "Pull as far off the road as safely possible, use hazard lights and stay in the vehicle if it is safe to do so.",
    "Do not stand behind or in front of the vehicle; use a warning triangle only if it is safe.",
    "Give the dispatcher your exact location, vehicle description, plate and what help you need.",
]

GENERAL_FORUMS: list[dict[str, str]] = [
    {
        "name": "r/MechanicAdvice",
        "url": "https://www.reddit.com/r/MechanicAdvice/",
        "scope": "General repair Q&A with mechanics and experienced owners",
    },
    {
        "name": "r/AskMechanics",
        "url": "https://www.reddit.com/r/AskMechanics/",
        "scope": "Questions for working mechanics",
    },
    {
        "name": "r/Cartalk",
        "url": "https://www.reddit.com/r/Cartalk/",
        "scope": "General car ownership, repair and troubleshooting",
    },
    {
        "name": "r/cars",
        "url": "https://www.reddit.com/r/cars/",
        "scope": "General car discussion and ownership",
    },
    {
        "name": "r/whatcarshouldIbuy",
        "url": "https://www.reddit.com/r/whatcarshouldIbuy/",
        "scope": "Car buying advice",
    },
]

MAKE_COMMUNITIES: dict[str, list[dict[str, str]]] = {
    "toyota": [
        {"name": "r/Toyota", "url": "https://www.reddit.com/r/Toyota/", "scope": "Toyota owners community"},
        {"name": "ToyotaNation", "url": "https://www.toyotanation.com/", "scope": "Independent Toyota forum (all models)"},
    ],
    "honda": [{"name": "r/Honda", "url": "https://www.reddit.com/r/Honda/", "scope": "Honda owners community"}],
    "ford": [{"name": "r/Ford", "url": "https://www.reddit.com/r/Ford/", "scope": "Ford owners community"}],
    "chevrolet": [{"name": "r/Chevrolet", "url": "https://www.reddit.com/r/Chevrolet/", "scope": "Chevrolet owners community"}],
    "gmc": [{"name": "r/GMC", "url": "https://www.reddit.com/r/GMC/", "scope": "GMC owners community"}],
    "dodge": [{"name": "r/Dodge", "url": "https://www.reddit.com/r/Dodge/", "scope": "Dodge owners community"}],
    "ram": [{"name": "r/ram_trucks", "url": "https://www.reddit.com/r/ram_trucks/", "scope": "Ram truck owners community"}],
    "jeep": [
        {"name": "r/Jeep", "url": "https://www.reddit.com/r/Jeep/", "scope": "Jeep owners community"},
        {"name": "JeepForum", "url": "https://www.jeepforum.com/", "scope": "Independent Jeep enthusiast forum"},
    ],
    "nissan": [{"name": "r/Nissan", "url": "https://www.reddit.com/r/Nissan/", "scope": "Nissan owners community"}],
    "subaru": [{"name": "r/Subaru", "url": "https://www.reddit.com/r/Subaru/", "scope": "Subaru owners community"}],
    "mazda": [{"name": "r/mazda", "url": "https://www.reddit.com/r/mazda/", "scope": "Mazda owners community"}],
    "hyundai": [{"name": "r/Hyundai", "url": "https://www.reddit.com/r/Hyundai/", "scope": "Hyundai owners community"}],
    "kia": [{"name": "r/Kia", "url": "https://www.reddit.com/r/Kia/", "scope": "Kia owners community"}],
    "volkswagen": [
        {"name": "r/Volkswagen", "url": "https://www.reddit.com/r/Volkswagen/", "scope": "Volkswagen owners community"},
        {"name": "VW Vortex", "url": "https://www.vwvortex.com/", "scope": "Independent Volkswagen enthusiast forum"},
    ],
    "bmw": [
        {"name": "r/BMW", "url": "https://www.reddit.com/r/BMW/", "scope": "BMW owners community"},
        {"name": "BimmerFest", "url": "https://www.bimmerfest.com/", "scope": "Independent BMW enthusiast forum"},
    ],
    "mercedes": [{"name": "r/mercedes_benz", "url": "https://www.reddit.com/r/mercedes_benz/", "scope": "Mercedes-Benz owners community"}],
    "audi": [{"name": "r/Audi", "url": "https://www.reddit.com/r/Audi/", "scope": "Audi owners community"}],
    "lexus": [{"name": "r/Lexus", "url": "https://www.reddit.com/r/Lexus/", "scope": "Lexus owners community"}],
    "tesla": [{"name": "r/TeslaLounge", "url": "https://www.reddit.com/r/TeslaLounge/", "scope": "Tesla owners community"}],
    "volvo": [{"name": "r/Volvo", "url": "https://www.reddit.com/r/Volvo/", "scope": "Volvo owners community"}],
    "mitsubishi": [{"name": "r/mitsubishi", "url": "https://www.reddit.com/r/mitsubishi/", "scope": "Mitsubishi owners community"}],
    "chrysler": [{"name": "r/Chrysler", "url": "https://www.reddit.com/r/Chrysler/", "scope": "Chrysler owners community"}],
    "buick": [{"name": "r/Buick", "url": "https://www.reddit.com/r/Buick/", "scope": "Buick owners community"}],
    "cadillac": [{"name": "r/Cadillac", "url": "https://www.reddit.com/r/Cadillac/", "scope": "Cadillac owners community"}],
    "acura": [{"name": "r/Acura", "url": "https://www.reddit.com/r/Acura/", "scope": "Acura owners community"}],
    "infiniti": [{"name": "r/infiniti", "url": "https://www.reddit.com/r/infiniti/", "scope": "Infiniti owners community"}],
    "lincoln": [{"name": "r/lincoln", "url": "https://www.reddit.com/r/lincoln/", "scope": "Lincoln owners community"}],
    "mini": [{"name": "r/MINI", "url": "https://www.reddit.com/r/MINI/", "scope": "MINI owners community"}],
    "porsche": [{"name": "r/Porsche", "url": "https://www.reddit.com/r/Porsche/", "scope": "Porsche owners community"}],
    "land rover": [{"name": "r/LandRover", "url": "https://www.reddit.com/r/LandRover/", "scope": "Land Rover owners community"}],
    "jaguar": [{"name": "r/Jaguar", "url": "https://www.reddit.com/r/Jaguar/", "scope": "Jaguar owners community"}],
    "alfa romeo": [{"name": "r/AlfaRomeo", "url": "https://www.reddit.com/r/AlfaRomeo/", "scope": "Alfa Romeo owners community"}],
    "fiat": [{"name": "r/Fiat", "url": "https://www.reddit.com/r/Fiat/", "scope": "Fiat owners community"}],
    "genesis": [{"name": "r/GenesisMotors", "url": "https://www.reddit.com/r/GenesisMotors/", "scope": "Genesis owners community"}],
}
MAKE_ALIASES = {
    "vw": "volkswagen",
    "chevy": "chevrolet",
    "mercedes-benz": "mercedes",
    "merc": "mercedes",
}

FORUM_NOTES = [
    "Links only: no forum is scraped and no threads are fetched.",
    "Community posts are anecdotal, not professional advice — verify diagnosis, parts and safety with a qualified mechanic.",
    "Reddit and independent forums may require login or block automated access; open links in a browser.",
]
FORUM_CAVEATS = [
    "A forum reply is not a diagnosis; safety-critical repairs (brakes, steering, airbags) need a qualified technician.",
    "Make-specific communities are curated for common makes only; unmapped makes get a Reddit search link.",
]

DISCLAIMERS = [
    "Nothing here is legal, insurance, financial or safety advice.",
    "Links point to public information sources; verify details, fees and eligibility with the provider or regulator.",
    "No free full-history, insurance-quote, rental-price or roadside-dispatch API was verified; tools return curated links and checklists only.",
    "VIN validation is format-only and does not confirm registration, title or ownership.",
]


class CarOwnerError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details or {}


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = _SPACE_RE.sub(" ", str(value)).strip()
    return text or None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def normalize_vin(value: Any) -> str | None:
    """Return an uppercased 17-character VIN or None when no VIN was supplied."""
    raw = _clean(value)
    if raw is None:
        return None
    vin = "".join(raw.split()).upper()
    if not VIN_RE.fullmatch(vin):
        raise CarOwnerError(
            "VIN must be exactly 17 characters using letters A-Z (excluding I, O and Q) "
            "and digits 0-9; check the VIN and try again.",
            reason="invalid_vin",
        )
    return vin


def resolve_region(value: Any) -> dict[str, str] | None:
    """Resolve a Canadian province/territory, US state, or country alias."""
    token = _clean(value)
    if token is None:
        return None
    low = token.casefold()
    upper = token.upper()
    if low in ("canada", "can"):
        return {"code": "CANADA", "name": "Canada", "country": "Canada"}
    if low in (
        "us",
        "usa",
        "u.s.",
        "u.s.a.",
        "united states",
        "united states of america",
        "america",
    ):
        return {"code": "US", "name": "United States", "country": "United States"}
    if upper in PROVINCES:
        return {"code": upper, "name": PROVINCES[upper], "country": "Canada"}
    if upper in US_STATES:
        return {"code": upper, "name": US_STATES[upper], "country": "United States"}
    if low in PROVINCE_ALIASES:
        code = PROVINCE_ALIASES[low]
        return {"code": code, "name": PROVINCES[code], "country": "Canada"}
    if low in US_STATE_ALIASES:
        code = US_STATE_ALIASES[low]
        return {"code": code, "name": US_STATES[code], "country": "United States"}
    return None


REGION_HELP = (
    "Supply a Canadian province/territory code or name (e.g. ON, Ontario), "
    "'canada', a US state code or name (e.g. CA, California) or 'us'."
)


def _parse_date(value: Any, label: str) -> date | None:
    raw = _clean(value)
    if raw is None:
        return None
    if not DATE_RE.fullmatch(raw):
        raise CarOwnerError(
            f"{label} must be in YYYY-MM-DD format (e.g. 2027-03-14).",
            reason="invalid_date",
        )
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as exc:
        raise CarOwnerError(
            f"{label} is not a valid calendar date: {raw}.",
            reason="invalid_date",
        ) from exc


class CarOwnerDesk:
    """Static ownership helpers: links, checklists and honest caveats."""

    def __init__(self, services: Any = None) -> None:
        self._services = services

    # -- status -----------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": VERSION,
            "toolset": "owner",
            "verified_on": VERIFIED_ON,
            "network": "none",
            "tools": [
                "owner_status",
                "owner_history_links",
                "owner_insurance",
                "owner_rentals",
                "owner_roadside",
                "owner_forums",
            ],
            "sources": {
                "history": [item["url"] for item in HISTORY_SERVICES],
                "insurance": {
                    "canada": IBC_AUTO[1],
                    "ontario": [url for _, url in INSURANCE_BY_PROVINCE["ON"]],
                    "british_columbia": [url for _, url in INSURANCE_BY_PROVINCE["BC"]],
                    "alberta": [url for _, url in INSURANCE_BY_PROVINCE["AB"]],
                    "saskatchewan": [url for _, url in INSURANCE_BY_PROVINCE["SK"]],
                    "manitoba": [url for _, url in INSURANCE_BY_PROVINCE["MB"]],
                    "quebec": [url for _, url in INSURANCE_BY_PROVINCE["QC"]],
                    "newfoundland_and_labrador": [url for _, url in INSURANCE_BY_PROVINCE["NL"]],
                    "united_states": NAIC_STATES[1],
                },
                "rentals": [
                    "https://www.expedia.ca/Cars",
                    "https://www.expedia.com/Cars",
                    "https://www.kayak.com/cars",
                    "https://www.costcotravel.ca/Rental-Cars",
                    "https://www.caa.ca/services/travel/member-travel/",
                    "https://www.caasco.com/travel/car-rentals",
                    "https://atlantic.caa.ca/travel/car-rentals",
                    "https://www.aaa.com/travel/",
                ],
                "roadside": [item["url"] for item in ROADSIDE_PROVIDERS],
                "forums": [item["url"] for item in GENERAL_FORUMS],
            },
            "coverage": {
                "history": "Canada and US services listed (no region filtering)",
                "insurance": "Canadian provinces/territories + all US states via NAIC directory",
                "rentals": "Canada and US oriented, global sites",
                "roadside": "CAA providers in Canada, AAA in the United States",
                "forums": f"General Reddit communities + curated communities for {len(MAKE_COMMUNITIES)} makes",
            },
            "free_apis": {
                "verified_available": [
                    "NHTSA vPIC VIN decoder (free VIN decode only — not a history report)",
                    "NICB VINCheck (free US theft/salvage lookup; 5 searches per IP per day; not a full history report)",
                ],
                "not_available": [
                    "full vehicle history reports (CARFAX, NMVTIS providers, Ontario UVIP and ICBC reports are paid or provider-based)",
                    "insurance quotes (regulators publish rate information, not quotes)",
                    "rental car prices/availability",
                    "roadside dispatch",
                ],
            },
            "gaps": [
                "No free API for CARFAX/Carfax Canada, NMVTIS or provincial history reports was verified; Carfax is never scraped.",
                "No free API for auto insurance quotes was verified; quotes require a licensed insurer or broker.",
                "No free API for rental car prices was verified; links open aggregator/partner search pages and make no price claims.",
                "No public roadside dispatch API was verified; CAA/AAA links and verified phone numbers only.",
            ],
            "caveats": list(DISCLAIMERS),
            "disclaimers": list(DISCLAIMERS),
            "notes": [
                "All owner tools are static: they make no network requests and fetch no prices, reports or quotes.",
                "Verified links and phone numbers checked 2027-01-02; sites can change.",
            ],
        }

    # -- history ----------------------------------------------------------

    def history_links(self, *, vin: Any = None) -> dict[str, Any]:
        normalized = normalize_vin(vin)
        links = [
            {"service": item["service"], "url": item["url"], "note": item["note"]}
            for item in HISTORY_SERVICES
        ]
        notes = list(HISTORY_NOTES)
        if normalized:
            notes.insert(
                0,
                "VIN normalized and included in this result; enter it on the provider's site (no VIN-specific URL patterns are verified).",
            )
        else:
            notes.insert(
                0,
                "No VIN supplied: links open provider home/info pages. Supply a 17-character VIN to have it validated and carried with the result.",
            )
        return {
            "ok": True,
            "vin": normalized,
            "vin_valid": None if normalized is None else True,
            "count": len(links),
            "links": links,
            "no_free_history_api": (
                "No free API for full vehicle history reports was verified. CARFAX/CARFAX Canada, "
                "NMVTIS providers, Ontario's UVIP and ICBC reports are paid or provider-based; "
                "NICB VINCheck and NHTSA vPIC are free but limited (theft/salvage lookup and VIN decode only)."
            ),
            "notes": notes,
            "caveats": list(HISTORY_CAVEATS),
            "retrieved_at": iso_utc(datetime.now(tz=UTC).timestamp()),
        }

    # -- insurance --------------------------------------------------------

    def insurance(
        self,
        *,
        region: Any,
        make: Any = None,
        model: Any = None,
        year: Any = None,
    ) -> dict[str, Any]:
        resolved = resolve_region(region)
        if resolved is None:
            if _clean(region) is None:
                raise CarOwnerError(
                    f"region is required. {REGION_HELP}", reason="missing_region"
                )
            raise CarOwnerError(
                f"Unrecognized region '{_clean(region)}'. {REGION_HELP}",
                reason="invalid_region",
            )
        year_value: int | None = None
        if year is not None and year != "":
            raw_year = _num(year)
            if raw_year is None or not float(raw_year).is_integer():
                raise CarOwnerError(
                    "year must be a whole number (1900-2100).", reason="invalid_year"
                )
            year_value = int(raw_year)
            if year_value < MIN_YEAR or year_value > MAX_YEAR:
                raise CarOwnerError(
                    f"year must be between {MIN_YEAR} and {MAX_YEAR}.",
                    reason="invalid_year",
                )
        make_value = _clean(make)
        model_value = _clean(model)

        links: list[dict[str, str]] = []
        notes = list(INSURANCE_NOTES)
        if resolved["country"] == "Canada":
            if resolved["code"] == "CANADA":
                links.append({"name": IBC_AUTO[0], "url": IBC_AUTO[1]})
                notes.append(
                    "Province-specific regulator links are returned when a province or territory is supplied."
                )
            else:
                for name, url in INSURANCE_BY_PROVINCE.get(resolved["code"], []):
                    links.append({"name": name, "url": url})
                links.append({"name": IBC_AUTO[0], "url": IBC_AUTO[1]})
                if resolved["code"] not in INSURANCE_BY_PROVINCE:
                    notes.append(
                        f"No province-specific regulator link is verified for {resolved['name']}; "
                        "IBC explains how rates are set — check your provincial regulator for licensing and complaints."
                    )
                if resolved["code"] == "ON":
                    notes.append(
                        "FSRA publishes average-premium information and rate approvals; individual quotes vary by driver and coverage."
                    )
                if resolved["code"] == "BC":
                    notes.append("ICBC is British Columbia's public auto insurer; basic insurance is purchased through ICBC.")
                if resolved["code"] == "QC":
                    notes.append("SAAQ sets the public insurance scheme; AMF regulates insurers and brokers.")
        else:
            links.append({"name": NAIC_STATES[0], "url": NAIC_STATES[1]})
            if resolved["code"] != "US":
                notes.append(
                    f"Select {resolved['name']} in the NAIC directory to reach its Department of Insurance."
                )

        factors = list(INSURANCE_FACTORS)
        vehicle_parts = [
            part
            for part in (
                str(year_value) if year_value is not None else None,
                make_value,
                model_value,
            )
            if part
        ]
        vehicle_text = " ".join(vehicle_parts) if vehicle_parts else None
        if vehicle_text:
            factors.insert(
                0,
                f"Your vehicle ({vehicle_text}): year/make/model/trim/engine affect rate group, repair cost and theft risk.",
            )

        return {
            "ok": True,
            "region": resolved,
            "vehicle": {"year": year_value, "make": make_value, "model": model_value},
            "count": len(links),
            "links": links,
            "factors": factors,
            "notes": notes,
            "disclaimers": [
                "Not insurance advice and no quotes: premiums come from licensed insurers or brokers."
            ],
            "retrieved_at": iso_utc(datetime.now(tz=UTC).timestamp()),
        }

    # -- rentals ----------------------------------------------------------

    def rentals(
        self,
        *,
        pickup_location: Any = None,
        pickup_date: Any = None,
        dropoff_date: Any = None,
    ) -> dict[str, Any]:
        location = _clean(pickup_location)
        if location and len(location) > 120:
            raise CarOwnerError(
                "pickup_location is too long (max 120 characters).",
                reason="invalid_location",
            )
        pickup = _parse_date(pickup_date, "pickup_date")
        dropoff = _parse_date(dropoff_date, "dropoff_date")
        if pickup and dropoff and dropoff < pickup:
            raise CarOwnerError(
                "dropoff_date cannot be before pickup_date.", reason="invalid_date_range"
            )
        rental_days = (dropoff - pickup).days if pickup and dropoff else None

        kayak_url = "https://www.kayak.com/cars"
        kayak_note = "KAYAK car search (global; choose CAD/USD as needed)."
        if location and pickup and dropoff:
            slug = urllib.parse.quote(location, safe=",-")
            kayak_url = (
                f"https://www.kayak.com/cars/{slug}/"
                f"{pickup.isoformat()}/{dropoff.isoformat()}"
            )
            kayak_note = "KAYAK search pre-filled with pickup location and dates."

        link_specs = [
            ("Expedia.ca — Cars", "https://www.expedia.ca/Cars", "Canadian Expedia car search."),
            ("Expedia.com — Cars", "https://www.expedia.com/Cars", "US/global Expedia car search."),
            ("KAYAK — Cars", kayak_url, kayak_note),
            (
                "Costco Travel Canada — Rental Cars",
                "https://www.costcotravel.ca/Rental-Cars",
                "Costco membership required; Canadian rental-car low price finder.",
            ),
            (
                "CAA — Member Travel",
                "https://www.caa.ca/services/travel/member-travel/",
                "CAA member travel benefits (Canada).",
            ),
            (
                "CAA South Central Ontario — Car Rentals",
                "https://www.caasco.com/travel/car-rentals",
                "CAA South Central Ontario member car rentals.",
            ),
            (
                "CAA Atlantic — Car Rentals",
                "https://atlantic.caa.ca/travel/car-rentals",
                "CAA Atlantic member car rentals.",
            ),
            (
                "AAA — Travel",
                "https://www.aaa.com/travel/",
                "AAA member travel services (US); aaa.com may redirect to your regional club.",
            ),
        ]
        links = [
            {"name": name, "url": url, "note": note}
            for name, url, note in link_specs
        ]
        notes = list(RENTAL_NOTES)
        if not (location and pickup and dropoff):
            notes.append(
                "To pre-fill the KAYAK link, supply pickup_location, pickup_date and dropoff_date together."
            )
        return {
            "ok": True,
            "trip": {
                "pickup_location": location,
                "pickup_date": pickup.isoformat() if pickup else None,
                "dropoff_date": dropoff.isoformat() if dropoff else None,
            },
            "rental_days": rental_days,
            "count": len(links),
            "links": links,
            "checklist": list(RENTAL_DAYS_CHECKLIST),
            "notes": notes,
            "disclaimers": [
                "No live prices or availability are fetched; confirm total price and terms with the rental company."
            ],
            "retrieved_at": iso_utc(datetime.now(tz=UTC).timestamp()),
        }

    # -- roadside ---------------------------------------------------------

    def roadside(self, *, region: Any = None) -> dict[str, Any]:
        resolved: dict[str, str] | None = None
        if _clean(region) is not None:
            resolved = resolve_region(region)
            if resolved is None:
                raise CarOwnerError(
                    f"Unrecognized region '{_clean(region)}'. {REGION_HELP}",
                    reason="invalid_region",
                )

        providers: list[dict[str, Any]] = []
        notes = list(ROADSIDE_NOTES)
        if resolved is None:
            selected = ROADSIDE_PROVIDERS
        elif resolved["country"] == "Canada":
            if resolved["code"] == "CANADA":
                selected = [p for p in ROADSIDE_PROVIDERS if p["key"] == "caa_national"]
            else:
                selected = []
                for provider in ROADSIDE_PROVIDERS:
                    if provider["country"] != "Canada":
                        continue
                    if provider.get("wide"):
                        selected.append(provider)
                    elif resolved["code"] in provider.get("provinces", []):
                        selected.append(provider)
                if not any(not p.get("wide") for p in selected):
                    notes.append(
                        f"No province-specific CAA club link is verified for {resolved['name']}; "
                        "CAA National can route you or use your local club's published number."
                    )
        else:
            selected = [p for p in ROADSIDE_PROVIDERS if p["key"] == "aaa"]

        for provider in selected:
            entry: dict[str, Any] = {
                "name": provider["name"],
                "region": provider["region"],
                "url": provider["url"],
            }
            if provider.get("phone"):
                entry["phone"] = provider["phone"]
            entry["notes"] = provider["notes"]
            providers.append(entry)

        return {
            "ok": True,
            "region": resolved,
            "count": len(providers),
            "providers": providers,
            "notes": notes,
            "safety": list(ROADSIDE_SAFETY),
            "retrieved_at": iso_utc(datetime.now(tz=UTC).timestamp()),
        }

    # -- forums -----------------------------------------------------------

    def forums(self, *, make: Any = None, model: Any = None) -> dict[str, Any]:
        make_value = _clean(make)
        model_value = _clean(model)
        entries: list[dict[str, str]] = [dict(item) for item in GENERAL_FORUMS]
        seen = {item["url"] for item in entries}
        notes = list(FORUM_NOTES)

        mapped_key: str | None = None
        if make_value:
            key = make_value.casefold()
            key = MAKE_ALIASES.get(key, key)
            mapped_key = key
            for item in MAKE_COMMUNITIES.get(key, []):
                if item["url"] not in seen:
                    entries.append(dict(item))
                    seen.add(item["url"])
            if key not in MAKE_COMMUNITIES:
                notes.append(
                    f"No curated make-specific community is mapped for '{make_value}'; "
                    f"the Reddit search link below is included — check r/{make_value} manually if desired."
                )
        elif model_value:
            notes.append(
                "Only a model was supplied (no make); the Reddit search link uses the model term."
            )

        search_terms = " ".join(
            part for part in (make_value, model_value) if part
        )
        search_urls: list[str] = []
        if search_terms:
            query_url = "https://www.reddit.com/search/?" + urllib.parse.urlencode(
                {"q": search_terms}
            )
            entries.append(
                {
                    "name": f"Reddit search: {search_terms}",
                    "url": query_url,
                    "scope": f"Search Reddit discussions about {search_terms}",
                }
            )
            search_urls.append(query_url)

        return {
            "ok": True,
            "make": make_value,
            "model": model_value,
            "count": len(entries),
            "forums": entries,
            "search_urls": search_urls,
            "notes": notes,
            "caveats": list(FORUM_CAVEATS),
            "retrieved_at": iso_utc(datetime.now(tz=UTC).timestamp()),
        }
