"""Search public address points and named destinations in the covered municipalities."""

from __future__ import annotations

import gzip
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from street_names import normalize_street_name

SNAPSHOT = Path(__file__).parent / "data/processed/destinations.json.gz"
CITIES = ("Boston", "Brookline", "Cambridge", "Medford", "Revere", "Somerville")

# Well-known civic hubs and campuses anchored strictly to MassGIS civic addresses
# already present in destinations.json.gz (no invented coordinates).
LOCAL_HUBS = (
    ("Inman Square", "1310 Cambridge Street", "Cambridge", "Neighborhood square"),
    ("Medford Square", "10 High Street", "Medford", "Neighborhood square"),
    ("Medford City Hall", "85 George P. Hassett Drive", "Medford", "Civic landmark"),
    ("Teele Square", "1154 Broadway", "Somerville", "Neighborhood square"),
    ("West Medford Square", "458 High Street", "Medford", "Neighborhood square"),
    ("Haines Square", "410 Salem Street", "Medford", "Neighborhood square"),
    ("Assembly Row", "355 Artisan Way", "Somerville", "Neighborhood square"),
    ("Bow Market", "1 Bow Market Way", "Somerville", "Venue"),
    ("MIT", "77 Massachusetts Avenue", "Cambridge", "Campus"),
    ("Harvard University", "1350 Massachusetts Avenue", "Cambridge", "Campus"),
    ("Tufts University", "419 Boston Avenue", "Medford", "Campus"),
    ("Brookline Town Hall", "333 Washington Street", "Brookline", "Civic landmark"),
    ("Coolidge Corner", "290 Harvard Street", "Brookline", "Neighborhood square"),
    ("Brookline Village", "15 Harvard Street", "Brookline", "Neighborhood square"),
    ("Fenway Park", "4 Jersey Street", "Boston", "Venue"),
    ("Boston Public Library", "700 Boylston Street", "Boston", "Civic landmark"),
    ("Copley Square", "560 Boylston Street", "Boston", "Neighborhood square"),
    ("Faneuil Hall", "1 Faneuil Hall Square", "Boston", "Civic landmark"),
    ("Boston City Hall", "1 City Hall Plaza", "Boston", "Civic landmark"),
    ("TD Garden", "100 Legends Way", "Boston", "Venue"),
    ("Boston University", "1 Silber Way", "Boston", "Campus"),
    ("Northeastern University", "360 Huntington Avenue 02115", "Boston", "Campus"),
    ("Revere City Hall", "281 Broadway", "Revere", "Civic landmark"),
)

KIND_PRIORITY = {
    "Neighborhood square": 0,
    "MBTA station": 1,
    "Campus": 2,
    "Parking facility": 3,
    "Venue": 4,
    "Civic landmark": 5,
    "Street address": 6,
    "Food & dining": 7,
    "Theater": 7,
    "Retail / market": 8,
    "Building": 9,
    "Local business": 10,
}


def _valid_building_name(name: str) -> bool:
    """Drop bare numeric unit/building IDs (e.g. '1', '2') from MassGIS buildings."""
    cleaned = name.strip()
    if len(cleaned) < 2:
        return False
    if re.fullmatch(r"[\d\W]+", cleaned):
        return False
    return True


def _classify_somerville_license(name: str) -> str:
    lower = name.casefold()
    if re.search(r"\b(?:theatre|theater|cinema)\b", lower):
        return "Theater"
    if re.search(r"\b(?:target|whole foods|market basket|cvs|walgreens|pharmacy|supermarket)\b", lower):
        return "Retail / market"
    if re.search(r"\b(?:foundation|university|visiting nurses|church|school|association|club)\b", lower):
        return "Local business"
    return "Food & dining"


@lru_cache(maxsize=1)
def destination_index():
    with gzip.open(SNAPSHOT, "rt") as stream:
        data = json.load(stream)
    numbers = defaultdict(list)
    places = []
    for city, records in data["cities"].items():
        for name, zipcode, lat, lon in records["addresses"]:
            key = normalize_street_name(name)
            if not key:
                continue
            numbers[key.split()[0]].append((key, city, zipcode, name, (lat, lon)))
        # Alternate building points at the same civic address are a single search result.
        seen = set()
        for name, address, lat, lon in records["places"]:
            if not _valid_building_name(name):
                continue
            if (name, address) not in seen:
                places.append(
                    (
                        normalize_street_name(name),
                        name,
                        address,
                        city,
                        (lat, lon),
                        "Building",
                    )
                )
                seen.add((name, address))

    def _lookup_address(address: str, town: str):
        zip_match = re.search(r"\s(\d{5})$", address.strip())
        zipcode = zip_match.group(1) if zip_match else None
        clean_addr = address[: zip_match.start()].strip() if zip_match else address
        key = normalize_street_name(clean_addr)
        if not key:
            return None
        matches = sorted(
            {
                p
                for n, city, postal, _, p in numbers[key.split()[0]]
                if n == key and city == town and (not zipcode or postal == zipcode)
            }
        )
        return matches[0] if len(matches) == 1 else None

    for hub_name, address, town, kind in LOCAL_HUBS:
        point = _lookup_address(address, town)
        if point:
            display_addr = re.sub(r"\s+\d{5}$", "", address)
            places.append((normalize_street_name(hub_name), hub_name, display_addr, town, point, kind))

    for venue, address, town, _source in data.get("venues", []):
        point = _lookup_address(address, town)
        if point:
            places.append((normalize_street_name(venue), venue, address, town, point, "Venue"))

    verified = {
        (key, city, point): address
        for key, _, address, city, point, kind in places
        if kind == "Venue"
    }
    for name, address, lat, lon in data.get("somerville_restaurants", {}).get("entries", []):
        key = normalize_street_name(name)
        point = (lat, lon)
        address = verified.get((key, "Somerville", point), address)
        places.append((key, name, address, "Somerville", point, _classify_somerville_license(name)))

    station_aliases = {
        "place-davis": ("Davis Square",),
        "place-portr": ("Porter Square",),
        "place-cntsq": ("Central Square",),
        "place-harsq": ("Harvard Square",),
        "place-knncl": ("Kendall Square",),
        "place-astao": ("Assembly Square",),
        "place-balsq": ("Ball Square",),
        "place-mgngl": ("Magoun Square",),
        "place-gilmn": ("Gilman Square",),
        "place-unsqu": ("Union Square",),
    }
    for stop_id, name, city, lat, lon in data["stations"]:
        station = (f"{name} Station", "", city, (lat, lon), "MBTA station")
        aliases = {name, station[0], *station_aliases.get(stop_id, ())}
        for alias in aliases:
            places.append((normalize_street_name(alias), *station))
    return numbers, places


def exact_address(label: str, city: str):
    key = normalize_street_name(label)
    if not key:
        return None
    matches = {
        point
        for name, town, _, _, point in destination_index()[0].get(key.split()[0], ())
        if name == key and town == city
    }
    return next(iter(matches)) if len(matches) == 1 else None


def _tokens_prefix_match(term_tokens: list[str], candidate_tokens: list[str]) -> bool:
    return all(
        any(cand.startswith(tok) for cand in candidate_tokens)
        for tok in term_tokens
    )


def search_destinations(query: str, facilities: list[dict]) -> list[dict]:
    if re.match(r"^\s*\d", query):
        query = re.sub(
            r"(?:,?\s+(?:apt\.?|unit|suite|ste\.?)\s*#?\s*|\s+#)\w+(?:-\w+)?\b",
            "",
            query,
            flags=re.I,
        )
    key = normalize_street_name(query)
    key = re.sub(r"\bMASS AVE\b", "MASSACHUSETTS AVE", key)
    zip_match = re.search(r"\s(\d{5})(?: \d{4})?$", key)
    zipcode = zip_match[1] if zip_match else None
    if zip_match:
        key = key[: zip_match.start()]
    key = re.sub(r"\s+(?:MA|MASSACHUSETTS)(?: USA)?$", "", key)
    full_key = key
    city = next((c for c in CITIES if key.endswith(" " + c.upper())), None)
    if city:
        key = key[: -len(city)].strip()
    if len(key) < 2:
        return []

    numbers, places = destination_index()
    results = []
    key_tokens = key.split()

    # 1. Street address lookup when query begins with a house number + street prefix.
    if key[0].isdigit() and " " in key:
        street_tokens = key_tokens[1:]
        for candidate, town, postal, name, point in numbers.get(key_tokens[0], ()):
            if (city and town != city) or (zipcode and postal != zipcode):
                continue
            cand_street = candidate.split()[1:]
            if candidate == key:
                rank = 0
            elif candidate.startswith(key + " "):
                rank = 1
            elif len(street_tokens) <= len(cand_street) and all(
                cand_street[i].startswith(street_tokens[i])
                for i in range(len(street_tokens))
            ):
                rank = 2
            else:
                continue
            results.append((rank, KIND_PRIORITY["Street address"], name, "", town, point, "Street address"))

    # 2. Named places & facilities (always searched, including digit-leading names like '3 Little Figs').
    if not zipcode:
        facility_names = [
            (
                normalize_street_name(p["properties"]["NAME"]),
                p["properties"]["NAME"],
                p["properties"].get("ADDRESS") or "",
                p["properties"]["MUNICIPALITY"],
                tuple(reversed(p["geometry"]["coordinates"][:2])),
                "Parking facility",
            )
            for p in facilities
        ]
        for candidate, name, address, town, point, kind in places + facility_names:
            if city and town != city:
                continue
            term = key
            if kind == "Food & dining":
                term = re.sub(r"\s+RESTAURANT$", "", key)
            term_tokens = term.split()
            cand_tokens = candidate.split()
            if not cand_tokens:
                continue
            if candidate in {term, full_key}:
                rank = 0
            elif all(word in cand_tokens for word in term_tokens):
                rank = 1
            elif len(term) >= 3 and _tokens_prefix_match(term_tokens, cand_tokens):
                rank = 2
            else:
                continue
            results.append((rank, KIND_PRIORITY.get(kind, 9), name, address, town, point, kind))

    unique = {}
    for rank, _kind_order, name, address, town, point, kind in sorted(results):
        # Keep exact + word matches ahead of pure prefix matches, but never hide
        # close secondary matches when only 1-2 exact hits exist.
        dedupe_key = (name.casefold(), address.casefold(), town, point)
        if dedupe_key in unique:
            continue
        unique[dedupe_key] = dict(
            name=name,
            city=town,
            address=address,
            point=list(point),
            kind=kind,
        )
        if len(unique) >= 10:
            break
    return list(unique.values())
