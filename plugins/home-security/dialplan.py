"""Country emergency dial plans used for escalation scripts.

Emergency numbers differ by country and service. The plugin never places a call;
the plan only tells a human operator which number to dial and what to say.
"""

from __future__ import annotations

from .errors import HomeSecurityError


def _plan(primary: str, police: str | None = None, fire: str | None = None,
          medical: str | None = None, notes: str = "") -> dict[str, str]:
    return {
        "primary": primary,
        "police": police or primary,
        "fire": fire or primary,
        "medical": medical or primary,
        "notes": notes,
    }


DIAL_PLANS: dict[str, dict[str, object]] = {
    "US": {"name": "United States", **_plan("911")},
    "CA": {"name": "Canada", **_plan("911")},
    "MX": {"name": "Mexico", **_plan("911")},
    "GB": {"name": "United Kingdom", **_plan("999", notes="112 also reaches emergency services.")},
    "IE": {"name": "Ireland", **_plan("999", notes="112 also works.")},
    "AU": {"name": "Australia", **_plan("000")},
    "NZ": {"name": "New Zealand", **_plan("111")},
    "DE": {"name": "Germany", **_plan("112", police="110")},
    "FR": {"name": "France", **_plan("112", police="17", fire="18", medical="15")},
    "IT": {"name": "Italy", **_plan("112", police="113", fire="115", medical="118")},
    "ES": {"name": "Spain", **_plan("112")},
    "PT": {"name": "Portugal", **_plan("112")},
    "NL": {"name": "Netherlands", **_plan("112")},
    "BE": {"name": "Belgium", **_plan("112")},
    "LU": {"name": "Luxembourg", **_plan("112")},
    "CH": {"name": "Switzerland", **_plan("112", police="117", fire="118", medical="144")},
    "AT": {"name": "Austria", **_plan("112")},
    "SE": {"name": "Sweden", **_plan("112")},
    "NO": {"name": "Norway", **_plan("112", fire="110", medical="113")},
    "DK": {"name": "Denmark", **_plan("112")},
    "FI": {"name": "Finland", **_plan("112")},
    "IS": {"name": "Iceland", **_plan("112")},
    "PL": {"name": "Poland", **_plan("112", police="997", fire="998", medical="999")},
    "CZ": {"name": "Czechia", **_plan("112")},
    "SK": {"name": "Slovakia", **_plan("112")},
    "HU": {"name": "Hungary", **_plan("112")},
    "RO": {"name": "Romania", **_plan("112")},
    "BG": {"name": "Bulgaria", **_plan("112")},
    "GR": {"name": "Greece", **_plan("112")},
    "HR": {"name": "Croatia", **_plan("112")},
    "SI": {"name": "Slovenia", **_plan("112")},
    "EE": {"name": "Estonia", **_plan("112")},
    "LV": {"name": "Latvia", **_plan("112")},
    "LT": {"name": "Lithuania", **_plan("112")},
    "TR": {"name": "Türkiye", **_plan("112", police="155", fire="110")},
    "UA": {"name": "Ukraine", **_plan("112", police="102", fire="101", medical="103")},
    "RU": {"name": "Russia", **_plan("112", police="102", fire="101", medical="103")},
    "JP": {"name": "Japan", **_plan("119", police="110", fire="119", medical="119",
                                   notes="119 is fire/ambulance; 110 is police.")},
    "KR": {"name": "South Korea", **_plan("112", fire="119", medical="119")},
    "CN": {"name": "China", **_plan("110", fire="119", medical="120")},
    "HK": {"name": "Hong Kong", **_plan("999")},
    "TW": {"name": "Taiwan", **_plan("110", fire="119", medical="119")},
    "SG": {"name": "Singapore", **_plan("999", fire="995", medical="995")},
    "MY": {"name": "Malaysia", **_plan("999")},
    "TH": {"name": "Thailand", **_plan("191", fire="199", medical="1669")},
    "VN": {"name": "Vietnam", **_plan("113", fire="114", medical="115")},
    "ID": {"name": "Indonesia", **_plan("110", fire="113", medical="119")},
    "PH": {"name": "Philippines", **_plan("911")},
    "IN": {"name": "India", **_plan("112", police="100", fire="101", medical="102")},
    "PK": {"name": "Pakistan", **_plan("1122", police="15", fire="16", medical="1122")},
    "BD": {"name": "Bangladesh", **_plan("999")},
    "AE": {"name": "United Arab Emirates", **_plan("999", fire="997", medical="998")},
    "SA": {"name": "Saudi Arabia", **_plan("999", fire="998", medical="997")},
    "QA": {"name": "Qatar", **_plan("999")},
    "KW": {"name": "Kuwait", **_plan("112")},
    "IL": {"name": "Israel", **_plan("100", fire="102", medical="101")},
    "ZA": {"name": "South Africa", **_plan("10111", fire="10177", medical="10177",
                                            notes="112 works from mobile phones.")},
    "NG": {"name": "Nigeria", **_plan("112")},
    "KE": {"name": "Kenya", **_plan("999", fire="999", medical="999")},
    "GH": {"name": "Ghana", **_plan("112")},
    "EG": {"name": "Egypt", **_plan("122", fire="180", medical="123")},
    "BR": {"name": "Brazil", **_plan("190", fire="193", medical="192")},
    "AR": {"name": "Argentina", **_plan("911", fire="100", medical="107")},
    "CL": {"name": "Chile", **_plan("133", fire="132", medical="131")},
    "CO": {"name": "Colombia", **_plan("123")},
    "PE": {"name": "Peru", **_plan("105", fire="116", medical="106")},
}

_ALIASES: dict[str, str] = {
    "usa": "US", "united states of america": "US", "america": "US", "u.s.": "US", "u.s.a.": "US",
    "uk": "GB", "great britain": "GB", "england": "GB", "scotland": "GB", "wales": "GB",
    "northern ireland": "GB", "britain": "GB",
    "uae": "AE", "emirates": "AE", "türkiye": "TR", "turkiye": "TR", "turkey": "TR",
    "south korea": "KR", "korea": "KR", "republic of korea": "KR",
    "czech republic": "CZ", "russia": "RU", "russian federation": "RU",
    "vietnam": "VN", "viet nam": "VN", "holland": "NL", "the netherlands": "NL",
    "new zealand": "NZ", "south africa": "ZA", "saudi": "SA",
}


def resolve_country(value: object) -> tuple[str, dict[str, object]]:
    """Resolve an ISO alpha-2 code or country name into ``(code, dial plan)``."""
    if not isinstance(value, str) or not value.strip():
        raise HomeSecurityError(
            "site.country is required (ISO alpha-2 code such as CA, US, GB, AU).",
            "unsupported_country",
            country="",
        )
    text = value.strip()
    upper = text.upper()
    if upper in DIAL_PLANS:
        return upper, _copy_plan(upper, DIAL_PLANS[upper])
    lowered = text.casefold().rstrip(".")
    alias = _ALIASES.get(lowered)
    if alias:
        return alias, _copy_plan(alias, DIAL_PLANS[alias])
    for code, record in DIAL_PLANS.items():
        if str(record["name"]).casefold() == lowered:
            return code, _copy_plan(code, record)
    raise HomeSecurityError(
        f"Unsupported country {text!r}. Use a two-letter ISO code such as CA, US, GB, AU, or add the country to the dial plan.",
        "unsupported_country",
        country=text[:40],
    )


def _copy_plan(code: str, record: dict[str, object]) -> dict[str, object]:
    plan = _plan(
        str(record["primary"]), str(record["police"]), str(record["fire"]),
        str(record["medical"]), str(record.get("notes", "")),
    )
    return {"country": code, "name": str(record["name"]), **plan}


def dial_plan(code: str) -> dict[str, object]:
    """Return the stored dial plan for an ISO alpha-2 country code."""
    upper = str(code).upper()
    if upper not in DIAL_PLANS:
        raise HomeSecurityError(f"Unsupported country code {code!r}.", "unsupported_country", country=str(code)[:10])
    return _copy_plan(upper, DIAL_PLANS[upper])


def number_for(code: str, service: str = "primary") -> str:
    """Emergency number for a service (primary, police, fire, medical)."""
    plan = dial_plan(code)
    return str(plan.get(service) or plan["primary"])