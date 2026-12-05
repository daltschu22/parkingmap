"""Build Revere street geometry and segment-level resident parking rules from Revere GIS."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE_DIR = Path(__file__).parent
OUTPUT_DIR = BASE_DIR / "data" / "processed" / "revere"
STREETS_OUTPUT_PATH = OUTPUT_DIR / "streets.geojson"

REVERE_RESIDENT_PARKING_URL = (
    "https://gis.revere.org/arcgis/rest/services/Resident_Parking/MapServer/0/query"
)
REVERE_AUTHORITY_URL = "https://www.revere.org/departments/parking-clerk/residential-parking"
SOURCE_ID = "revere_gis_resident_parking"
PAGE_SIZE = 2000


def clean_text(value: object) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return "" if text in {"", " "} else text


def title_street(value: object) -> str:
    cleaned = clean_text(value)
    return cleaned.title() if cleaned.isupper() else cleaned


def round_coords(obj, decimals: int = 6):
    if isinstance(obj, list):
        if obj and isinstance(obj[0], (int, float)):
            return [round(float(obj[0]), decimals), round(float(obj[1]), decimals)]
        return [round_coords(item, decimals) for item in obj]
    return obj


def classify_revere_segment(raw_restriction: str, road_private: object) -> dict:
    """Map Revere GIS attributes to shared parking-access fields.

    Revere's official overnight resident-permit hours are 12:00 AM - 6:00 AM daily
    except holidays (https://www.revere.org/departments/parking-clerk/residential-parking).
    The GIS layer encodes midnight as '12PM-6AM'; normalize that typo to 12:00 AM - 6:00 AM
    while preserving the verbatim raw GIS value.
    """
    is_private = str(road_private or "").strip() == "1"
    if is_private:
        return {
            "ownership": "Private",
            "parking_access": "private_rules_apply",
            "parking_note": "Private way in Revere GIS; parking rules are set by property owners and posted signage.",
            "permit_schedule": None,
            "match_level": "revere_gis_segment",
            "confidence": "high",
            "restriction_label": "Private way",
        }

    code = clean_text(raw_restriction)
    if code == "24Hour":
        return {
            "ownership": "Public",
            "parking_access": "resident_permit_required",
            "parking_note": "Revere GIS lists this block as 24-hour resident-permit parking. Confirm posted signs.",
            "permit_schedule": None,
            "match_level": "revere_gis_segment",
            "confidence": "high",
            "restriction_label": "24-hour resident permit",
        }
    if code in {"12PM-6AM", "Overnight"}:
        return {
            "ownership": "Public",
            "parking_access": "resident_permit_time_restricted",
            "parking_note": (
                "Revere resident permit required overnight 12:00 AM–6:00 AM daily except holidays "
                "(GIS source code: 12PM-6AM). Open to visitors outside overnight hours unless otherwise posted."
            ),
            "permit_schedule": {
                "days": [0, 1, 2, 3, 4, 5, 6],
                "window": [0, 360],
                "holidays_excluded": True,
            },
            "match_level": "revere_gis_segment",
            "confidence": "high",
            "restriction_label": "Overnight 12:00 AM–6:00 AM (holidays excluded)",
        }
    if code == "12PM-6AM and 7AM-12PM":
        return {
            "ownership": "Public",
            "parking_access": "resident_permit_time_restricted",
            "parking_note": (
                "Revere resident permit required overnight 12:00 AM–6:00 AM and daytime 7:00 AM–12:00 PM "
                "(holidays excluded). Confirm posted signs for exceptions."
            ),
            "permit_schedule": {
                "days": [0, 1, 2, 3, 4, 5, 6],
                "windows": [[0, 360], [420, 720]],
                "holidays_excluded": True,
            },
            "match_level": "revere_gis_segment",
            "confidence": "high",
            "restriction_label": "12:00 AM–6:00 AM & 7:00 AM–12:00 PM (holidays excluded)",
        }
    if code == "12PM-6AM and 9AM-1PM":
        return {
            "ownership": "Public",
            "parking_access": "resident_permit_time_restricted",
            "parking_note": (
                "Revere resident permit required overnight 12:00 AM–6:00 AM and daytime 9:00 AM–1:00 PM "
                "(holidays excluded). Confirm posted signs for exceptions."
            ),
            "permit_schedule": {
                "days": [0, 1, 2, 3, 4, 5, 6],
                "windows": [[0, 360], [540, 780]],
                "holidays_excluded": True,
            },
            "match_level": "revere_gis_segment",
            "confidence": "high",
            "restriction_label": "12:00 AM–6:00 AM & 9:00 AM–1:00 PM (holidays excluded)",
        }
    if code == "DCR":
        return {
            "ownership": "State / DCR",
            "parking_access": "unknown",
            "parking_note": "DCR-controlled roadway in Revere GIS; state/DCR posted signs control parking.",
            "permit_schedule": None,
            "match_level": "none",
            "confidence": "none",
            "restriction_label": "DCR jurisdiction",
        }
    if code == "NotCity":
        return {
            "ownership": "Non-City",
            "parking_access": "unknown",
            "parking_note": "Marked non-city jurisdiction in Revere GIS (state highway, ramp, or private). Check posted signs.",
            "permit_schedule": None,
            "match_level": "none",
            "confidence": "none",
            "restriction_label": "Not City jurisdiction",
        }
    return {
        "ownership": "Unknown",
        "parking_access": "unknown",
        "parking_note": "Revere GIS has no confirmed resident-parking classification for this block. Check posted signs.",
        "permit_schedule": None,
        "match_level": "none",
        "confidence": "none",
        "restriction_label": code or "Unclassified",
    }


def fetch_revere_streets() -> tuple[list[dict], dict]:
    features: list[dict] = []
    offset = 0
    digest = hashlib.sha256()
    total_bytes = 0
    out_fields = (
        "objectid,fullstreetname,fromstreetname,tostreetnaname,"
        "road_private,resident_parking_restriction,label_text,comments"
    )
    while True:
        params = {
            "where": "1=1",
            "outFields": out_fields,
            "returnGeometry": "true",
            "outSR": "4326",
            "resultOffset": str(offset),
            "resultRecordCount": str(PAGE_SIZE),
            "f": "geojson",
        }
        url = f"{REVERE_RESIDENT_PARKING_URL}?{urlencode(params)}"
        req = Request(url, headers={"User-Agent": "parkingmap Revere GIS builder"})
        with urlopen(req, timeout=60) as resp:
            raw = resp.read()
        digest.update(raw)
        total_bytes += len(raw)
        page = json.loads(raw)
        page_features = page.get("features") or []
        features.extend(page_features)
        if not page.get("properties", {}).get("exceededTransferLimit") or not page_features:
            break
        offset += len(page_features)
    meta = {
        "url": REVERE_RESIDENT_PARKING_URL,
        "authority_url": REVERE_AUTHORITY_URL,
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
        "bytes": total_bytes,
        "sha256": digest.hexdigest(),
        "feature_count": len(features),
    }
    return features, meta


def normalize_feature(feature: dict) -> dict | None:
    geom = feature.get("geometry")
    if not geom or geom.get("type") not in {"LineString", "MultiLineString"}:
        return None
    props = feature.get("properties") or {}
    comments = clean_text(props.get("comments"))
    if "not driveable" in comments.casefold() or "paper street" in comments.casefold():
        return None
    raw_restriction = clean_text(props.get("resident_parking_restriction"))
    info = classify_revere_segment(raw_restriction, props.get("road_private"))
    street_name = clean_text(props.get("label_text")) or title_street(props.get("fullstreetname"))
    return {
        "type": "Feature",
        "geometry": {
            "type": geom["type"],
            "coordinates": round_coords(geom["coordinates"], 6),
        },
        "properties": {
            "STNAME": street_name,
            "MUNICIPALITY": "Revere",
            "DATA_SOURCE": SOURCE_ID,
            "REVERE_OBJECTID": props.get("objectid"),
            "OWNERSHIP": info["ownership"],
            "OWNERSHIP_SOURCE": "City of Revere Resident Parking GIS",
            "FROM_STREET": title_street(props.get("fromstreetname")),
            "TO_STREET": title_street(props.get("tostreetnaname")),
            "REVERE_RESTRICTION_RAW": raw_restriction,
            "REVERE_RESTRICTION_LABEL": info["restriction_label"],
            "REVERE_COMMENTS": comments,
            "PARKING_ACCESS": info["parking_access"],
            "PARKING_NOTE": info["parking_note"],
            "PERMIT_SCHEDULE": info["permit_schedule"],
            "PARKING_RULE_MATCH_LEVEL": info["match_level"],
            "PARKING_CONFIDENCE": info["confidence"],
        },
    }


def build() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    raw_features, source_meta = fetch_revere_streets()
    normalized = [f for raw in raw_features if (f := normalize_feature(raw))]
    counts = Counter(f["properties"]["PARKING_ACCESS"] for f in normalized)
    now = datetime.now(timezone.utc).isoformat()
    payload = {
        "type": "FeatureCollection",
        "properties": {
            "municipality": "Revere",
            "source_id": SOURCE_ID,
            "source": source_meta,
            "generated_at_utc": now,
            "feature_count": len(normalized),
            "parking_access_counts": dict(counts),
        },
        "features": normalized,
    }
    STREETS_OUTPUT_PATH.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    print(f"Revere streets: {len(normalized)}")
    print(f"Revere parking counts: {dict(counts)}")


if __name__ == "__main__":
    build()
