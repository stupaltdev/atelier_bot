from datetime import datetime, timedelta, timezone, tzinfo
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE)
_SAVED_OFFSET_RE = re.compile(r"^UTC([+-])(\d{2}):(\d{2})$")

_SKIP_ZONES = {"Factory", "localtime"}
_ALL_IANA = sorted(z for z in available_timezones() if z not in _SKIP_ZONES)
_IANA_BY_LOWER = {z.lower(): z for z in _ALL_IANA}
_IANA_BY_SPACED = {z.lower().replace("_", " "): z for z in _ALL_IANA}

# Prefer Region/City zones in autocomplete and city-only lookups.
_CITY_ZONES = [z for z in _ALL_IANA if "/" in z and not z.startswith(("Etc/", "SystemV/"))]

_ALIASES = {
    "utc": "UTC",
    "gmt": "UTC",
    "z": "UTC",
    "et": "America/New_York",
    "est": "America/New_York",
    "edt": "America/New_York",
    "eastern": "America/New_York",
    "ct": "America/Chicago",
    "cst": "America/Chicago",
    "cdt": "America/Chicago",
    "central": "America/Chicago",
    "mt": "America/Denver",
    "mst": "America/Denver",
    "mdt": "America/Denver",
    "mountain": "America/Denver",
    "pt": "America/Los_Angeles",
    "pst": "America/Los_Angeles",
    "pdt": "America/Los_Angeles",
    "pacific": "America/Los_Angeles",
    "akt": "America/Anchorage",
    "akst": "America/Anchorage",
    "akdt": "America/Anchorage",
    "ht": "Pacific/Honolulu",
    "hst": "Pacific/Honolulu",
    "uk": "Europe/London",
    "bst": "Europe/London",
    "cet": "Europe/Berlin",
    "cest": "Europe/Berlin",
    "eet": "Europe/Athens",
    "eest": "Europe/Athens",
    "wet": "Europe/Lisbon",
    "west": "Europe/Lisbon",
    "ist": "Asia/Kolkata",
    "jst": "Asia/Tokyo",
    "kst": "Asia/Seoul",
    "aest": "Australia/Sydney",
    "aedt": "Australia/Sydney",
    "acst": "Australia/Adelaide",
    "acdt": "Australia/Adelaide",
    "awst": "Australia/Perth",
    "nzst": "Pacific/Auckland",
    "nzdt": "Pacific/Auckland",
}

_POPULAR_ZONES = [
    "America/New_York",
    "America/Chicago",
    "America/Denver",
    "America/Los_Angeles",
    "America/Anchorage",
    "Pacific/Honolulu",
    "America/Toronto",
    "America/Vancouver",
    "America/Sao_Paulo",
    "America/Mexico_City",
    "Europe/London",
    "Europe/Paris",
    "Europe/Berlin",
    "Europe/Amsterdam",
    "Europe/Madrid",
    "Europe/Stockholm",
    "Europe/Athens",
    "Asia/Dubai",
    "Asia/Kolkata",
    "Asia/Singapore",
    "Asia/Tokyo",
    "Asia/Seoul",
    "Australia/Sydney",
    "Pacific/Auckland",
    "UTC",
]


def _parse_offset(raw: str) -> str | None:
    match = _OFFSET_RE.match(raw.strip())
    if not match:
        return None
    sign, raw_h, raw_m = match.groups()
    hours = int(raw_h)
    minutes = int(raw_m or 0)
    if minutes >= 60:
        return None
    total = hours * 60 + minutes
    if sign == "-" and total > 12 * 60:
        return None
    if sign == "+" and total > 14 * 60:
        return None
    if total == 0:
        return "UTC"
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def parse_timezone(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return None
    lower = text.lower()
    if lower in _ALIASES:
        return _ALIASES[lower]
    if lower in _IANA_BY_LOWER:
        return _IANA_BY_LOWER[lower]
    if lower in _IANA_BY_SPACED:
        return _IANA_BY_SPACED[lower]
    offset = _parse_offset(text)
    if offset is not None:
        return offset
    spaced = lower.replace("_", " ")
    city_matches = [z for z in _CITY_ZONES if z.split("/")[-1].replace("_", " ").lower() == spaced]
    if len(city_matches) == 1:
        return city_matches[0]
    return None


def resolve_tzinfo(name: str | None) -> tzinfo | None:
    if not name:
        return None
    if name == "UTC":
        return timezone.utc
    match = _SAVED_OFFSET_RE.match(name)
    if match:
        sign, raw_h, raw_m = match.groups()
        delta = timedelta(hours=int(raw_h), minutes=int(raw_m))
        if sign == "-":
            delta = -delta
        return timezone(delta, name=name)
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return None


def format_local_now(name: str, now: datetime | None = None) -> str:
    tz = resolve_tzinfo(name)
    if tz is None:
        return name
    current = now or datetime.now(tz)
    abbr = current.strftime("%Z")
    if abbr and abbr != name:
        return f"{current.strftime('%Y-%m-%d %H:%M')} {abbr}"
    return current.strftime("%Y-%m-%d %H:%M")


def suggest_timezones(typed: str, limit: int = 25) -> list[str]:
    query = typed.strip().lower()
    if not query:
        return [z for z in _POPULAR_ZONES if z.lower() in _IANA_BY_LOWER][:limit]

    results: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        if value not in seen and len(results) < limit:
            seen.add(value)
            results.append(value)

    if "clear".startswith(query) or query in {"off", "none", "reset", "remove", "unset"}:
        add("clear")

    for alias, target in _ALIASES.items():
        if alias.startswith(query):
            add(target)

    offset = _parse_offset(typed)
    if offset is not None:
        add(offset)

    spaced_query = query.replace("_", " ")
    # Prioritize Region/City matches whose city starts with the query, then any substring match.
    for z in _CITY_ZONES:
        city = z.split("/")[-1].replace("_", " ").lower()
        if city.startswith(spaced_query):
            add(z)
    for z in _ALL_IANA:
        norm = z.lower().replace("_", " ")
        if spaced_query in norm or query in z.lower():
            add(z)
    return results
