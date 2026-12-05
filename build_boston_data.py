"""Build Boston street geometry, meter evidence, municipal lots, and street sweeping."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from street_names import normalize_street_name

BASE_DIR = Path(__file__).parent
OUTPUT_DIR = BASE_DIR / "data" / "processed" / "boston"
STREETS_OUTPUT_PATH = OUTPUT_DIR / "streets.geojson"
RULES_OUTPUT_PATH = OUTPUT_DIR / "parking_rules.json"
METERS_OUTPUT_PATH = OUTPUT_DIR / "meters.geojson"
LOTS_OUTPUT_PATH = OUTPUT_DIR / "lots.geojson"
SWEEPING_OUTPUT_PATH = OUTPUT_DIR / "street_sweeping.json"

MASSDOT_ROADS_URL = (
    "https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "MassDOTRoads_gdb/FeatureServer/0/query"
)
BOSTON_METERS_URL = (
    "https://gisportal.boston.gov/arcgis/rest/services/"
    "Infrastructure/OpenData/MapServer/9/query"
)
BOSTON_LOTS_URL = (
    "https://gisportal.boston.gov/arcgis/rest/services/"
    "BTD/Cartegraph_BTD_readonly/MapServer/35/query"
)
BOSTON_SWEEPING_API_URL = (
    "https://data.boston.gov/api/3/action/datastore_search"
)
BOSTON_SWEEPING_RESOURCE_ID = "9fdbdcad-67c8-4b23-b6ec-861e77d56227"
BOSTON_METER_SOURCE_URL = "https://www.boston.gov/departments/parking-clerk/how-use-parking-meters"
BOSTON_SWEEPING_SOURCE_URL = "https://www.boston.gov/departments/public-works/street-cleaning-boston"

SOURCE_ID = "boston_gis"
MASSDOT_SOURCE_ID = "massgis_massdot_roads_boston"
METER_MATCH_THRESHOLD_METERS = 45
PAGE_SIZE = 2000


def clean_text(value: object) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return "" if text in {"", " "} else text


def fetch_arcgis_geojson(base_query_url: str, *, where: str, out_fields: str) -> tuple[list[dict], dict]:
    features: list[dict] = []
    offset = 0
    digest = hashlib.sha256()
    total_bytes = 0
    while True:
        params = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "true",
            "outSR": "4326",
            "resultOffset": str(offset),
            "resultRecordCount": str(PAGE_SIZE),
            "f": "geojson",
        }
        url = f"{base_query_url}?{urlencode(params)}"
        req = Request(url, headers={"User-Agent": "parkingmap Boston GIS builder"})
        with urlopen(req, timeout=90) as resp:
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
        "url": base_query_url,
        "where": where,
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
        "bytes": total_bytes,
        "sha256": digest.hexdigest(),
        "feature_count": len(features),
    }
    return features, meta


def round_coords(obj, decimals: int = 5):
    if isinstance(obj, list):
        if obj and isinstance(obj[0], (int, float)):
            return [round(float(obj[0]), decimals), round(float(obj[1]), decimals)]
        return [round_coords(item, decimals) for item in obj]
    return obj


def ownership_details(facility: object, jurisdiction: object) -> tuple[str, str, str]:
    if facility == 14:
        return "Private", "MassDOT FACILITY code 14", "medium"
    if str(jurisdiction or "").strip() == "2":
        return "Public", "MassDOT JURISDICTN code 2", "medium"
    return "Unknown", "Not resolved from MassDOT road attributes", "none"


def functional_class_text(value: object) -> str:
    return {
        0: "Local",
        1: "Interstate",
        2: "Principal Arterial",
        3: "Minor Arterial",
        5: "Urban Minor Arterial / Rural Major Collector",
        6: "Urban Collector / Rural Minor Collector",
    }.get(value, "Unknown")


def road_type_text(value: object) -> str:
    return {
        1: "Limited Access Highway",
        2: "Multi-lane Highway",
        3: "Numbered Route",
        4: "Major Road",
        5: "Local Road",
        6: "Local Road without Inventory",
        7: "Ramp",
    }.get(value, "Unknown")


def normalize_street_feature(feature: dict) -> dict | None:
    geom = feature.get("geometry")
    if not geom or geom.get("type") not in {"LineString", "MultiLineString"}:
        return None
    props = feature.get("properties") or {}
    street_name = clean_text(props.get("STREETNAME")) or clean_text(props.get("STREET_NAME"))
    ownership, ownership_source, ownership_confidence = ownership_details(
        props.get("FACILITY"), props.get("JURISDICTN")
    )
    return {
        "type": "Feature",
        "geometry": {
            "type": geom["type"],
            "coordinates": round_coords(geom["coordinates"], 5),
        },
        "properties": {
            "STNAME": street_name,
            "MUNICIPALITY": "Boston",
            "DATA_SOURCE": MASSDOT_SOURCE_ID,
            "OWNERSHIP": ownership,
            "OWNERSHIP_SOURCE": ownership_source,
            "OWNERSHIP_CONFIDENCE": ownership_confidence,
            "FUNC_CLASS": functional_class_text(props.get("F_CLASS")),
            "ROAD_TYPE": road_type_text(props.get("RDTYPE")),
            "FROM_STREET": clean_text(props.get("FM_ST_NAME")),
            "TO_STREET": clean_text(props.get("TO_ST_NAME")),
            "ROW_WIDTH": props.get("ROW_WIDTH"),
            "Shape_Leng": props.get("LENGTH_FT"),
            "MASSDOT_OBJECTID": props.get("OBJECTID"),
        },
    }


def _polygon_centroid(geometry: dict) -> list[float] | None:
    coords = geometry.get("coordinates") or []
    if geometry.get("type") == "Point" and len(coords) >= 2:
        return [round(float(coords[0]), 6), round(float(coords[1]), 6)]
    if geometry.get("type") == "Polygon":
        rings = coords[:1]
    elif geometry.get("type") == "MultiPolygon":
        rings = [poly[0] for poly in coords if poly]
    else:
        return None
    pts = [pt for ring in rings for pt in ring if isinstance(pt, list) and len(pt) >= 2]
    if not pts:
        return None
    return [
        round(sum(pt[0] for pt in pts) / len(pts), 6),
        round(sum(pt[1] for pt in pts) / len(pts), 6),
    ]


def _format_minutes_limit(minutes: int) -> str:
    if minutes >= 60 and minutes % 60 == 0:
        return f"{minutes // 60} hour"
    return f"{minutes} minute"


def summarize_boston_pay_policy(pay_policy: str) -> tuple[str, str]:
    """Convert Boston IPS pay_policy into (operation_hours, max_time)."""
    if not pay_policy:
        return "", ""
    clauses = []
    max_mins = None
    for part in pay_policy.split(","):
        m = re.match(
            r"^\s*(\d{2}:\d{2}[AP]M-\d{2}:\d{2}[AP]M)\s+([A-Z-]+)\s+\$[\d.]+\s+(\d+)\s*$",
            part.strip(),
            re.I,
        )
        if not m:
            continue
        span, days, mins_str = m.group(1), m.group(2).title(), m.group(3)
        span_clean = re.sub(r"\b0(\d:)", r"\1", span.upper())
        clauses.append(f"{span_clean} ({days})")
        mins = int(mins_str)
        if max_mins is None or mins < max_mins:
            max_mins = mins
    return "; ".join(clauses), (_format_minutes_limit(max_mins) if max_mins else "")


def _clean_boston_street(raw: str) -> str:
    # Boston IPS street names sometimes end with block markers like "NEWBURY ST A-B".
    cleaned = re.sub(r"\s+[A-Z]-[A-Z]$", "", clean_text(raw))
    return cleaned.title() if cleaned.isupper() else cleaned


def normalize_meter_feature(feature: dict) -> dict | None:
    geom = feature.get("geometry")
    if not geom or geom.get("type") != "Point":
        return None
    coords = geom.get("coordinates") or []
    if len(coords) < 2:
        return None
    lon, lat = float(coords[0]), float(coords[1])
    if not (-71.22 < lon < -70.95 and 42.22 < lat < 42.42):
        return None
    props = feature.get("properties") or {}
    active = (
        clean_text(props.get("meter_state")).upper() == "ACTIVE"
        and clean_text(props.get("space_state")).upper() == "ACTIVE"
    )
    pay_policy = clean_text(props.get("pay_policy"))
    op_hours, max_time = summarize_boston_pay_policy(pay_policy)
    meter_id = clean_text(props.get("meter_id")) or f"OBJ-{props.get('objectid')}"
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
        "properties": {
            "MUNICIPALITY": "Boston",
            "DATA_SOURCE": SOURCE_ID,
            "PARKING_EVIDENCE": "metered_space",
            "SPACE_ID": meter_id,
            "STATUS": "In Service" if active else "Inactive",
            "STNAME": _clean_boston_street(props.get("street") or ""),
            "BLOCK": clean_text(props.get("blk_no")),
            "SIDE_OF_STREET": clean_text(props.get("dir")),
            "FROM_STREET": clean_text(props.get("from_intersection")),
            "TO_STREET": clean_text(props.get("to_intersection")),
            "OPERATION_HOURS": op_hours,
            "MAX_TIME": max_time,
            # Boston IPS base_rate ($0.25) is the coin increment, not hourly rate.
            "RATE": "",
            "PAY_POLICY": pay_policy,
            "TOW_AWAY": clean_text(props.get("tow_away")),
            "PAY_BY_PHONE_ZONE": clean_text(props.get("g_passport_zones") or props.get("g_pm_zone")),
            "SPACE_COUNT_ATTR": int(props.get("numberofspaces") or 1),
            "SOURCE_URL": BOSTON_METER_SOURCE_URL,
        },
    }


def _to_local_meters(point: tuple[float, float], origin_lat: float) -> tuple[float, float]:
    lon, lat = point
    return lon * 111_320 * math.cos(math.radians(origin_lat)), lat * 110_540


def _distance_point_to_segment(point, start, end) -> float:
    px, py = point
    ax, ay = start
    bx, by = end
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def build_grid_index(street_features: list[dict], origin_lat: float, cell_size: float = 150.0):
    grid: dict[tuple[int, int], list[dict]] = defaultdict(list)
    for feature in street_features:
        props = feature["properties"]
        seg_id = props.get("MASSDOT_OBJECTID")
        geom = feature["geometry"]
        parts = geom["coordinates"] if geom["type"] == "MultiLineString" else [geom["coordinates"]]
        edges = []
        for part in parts:
            pts = [_to_local_meters((pt[0], pt[1]), origin_lat) for pt in part]
            edges.extend(zip(pts, pts[1:]))
        if not edges:
            continue
        xs = [p[0] for edge in edges for p in edge]
        ys = [p[1] for edge in edges for p in edge]
        bounds = (min(xs), min(ys), max(xs), max(ys))
        entry = {
            "segment_id": str(seg_id),
            "street_name": props.get("STNAME") or "",
            "street_key": normalize_street_name(props.get("STNAME")),
            "bounds": bounds,
            "edges": edges,
        }
        x0, y0 = int(math.floor(bounds[0] / cell_size)), int(math.floor(bounds[1] / cell_size))
        x1, y1 = int(math.floor(bounds[2] / cell_size)), int(math.floor(bounds[3] / cell_size))
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                grid[(cx, cy)].append(entry)
    return grid, cell_size


def nearest_street_grid(point: tuple[float, float], grid, cell_size: float, origin_lat: float, max_dist: float):
    lx, ly = _to_local_meters(point, origin_lat)
    cx, cy = int(math.floor(lx / cell_size)), int(math.floor(ly / cell_size))
    seen = set()
    best = None
    best_dist = float("inf")
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for entry in grid.get((cx + dx, cy + dy), ()):
                sid = entry["segment_id"]
                if sid in seen:
                    continue
                seen.add(sid)
                left, bottom, right, top = entry["bounds"]
                limit = min(best_dist, max_dist + 1.0)
                if lx < left - limit or lx > right + limit or ly < bottom - limit or ly > top + limit:
                    continue
                dist = min(_distance_point_to_segment((lx, ly), a, b) for a, b in entry["edges"])
                if dist < best_dist:
                    best, best_dist = entry, dist
    return best, best_dist


def summarize_distances(distances: list[float]) -> dict | None:
    if not distances:
        return None
    ordered = sorted(distances)
    p95_idx = min(len(ordered) - 1, math.ceil(len(ordered) * 0.95) - 1)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return {
        "min": round(ordered[0], 2),
        "mean": round(sum(ordered) / len(ordered), 2),
        "median": round(median, 2),
        "p95": round(ordered[p95_idx], 2),
        "max": round(ordered[-1], 2),
    }


def counter_to_list(counter: Counter) -> list[dict]:
    return [{"value": val, "count": cnt} for val, cnt in counter.most_common() if val]


def fetch_boston_street_sweeping() -> tuple[dict, dict]:
    records = []
    offset = 0
    limit = 1000
    digest = hashlib.sha256()
    total_bytes = 0
    while True:
        params = urlencode(
            {"resource_id": BOSTON_SWEEPING_RESOURCE_ID, "limit": limit, "offset": offset}
        )
        req = Request(
            f"{BOSTON_SWEEPING_API_URL}?{params}",
            headers={"User-Agent": "parkingmap Boston street sweeping builder"},
        )
        with urlopen(req, timeout=60) as resp:
            raw = resp.read()
        digest.update(raw)
        total_bytes += len(raw)
        data = json.loads(raw)
        batch = data["result"]["records"]
        records.extend(batch)
        if len(batch) < limit:
            break
        offset += len(batch)

    by_street: dict[str, list[dict]] = defaultdict(list)
    day_cols = [
        ("sunday", "Sun"),
        ("monday", "Mon"),
        ("tuesday", "Tue"),
        ("wednesday", "Wed"),
        ("thursday", "Thu"),
        ("friday", "Fri"),
        ("saturday", "Sat"),
    ]
    for r in records:
        st_name = clean_text(r.get("st_name"))
        key = normalize_street_name(st_name)
        if not key:
            continue
        days = (
            ["Daily"]
            if str(r.get("every_day") or "").lower() == "t"
            else [label for col, label in day_cols if str(r.get(col) or "").lower() == "t"]
        )
        weeks = [w for w in range(1, 6) if str(r.get(f"week_{w}") or "").lower() == "t"]
        by_street[key].append(
            {
                "street": st_name,
                "district": clean_text(r.get("dist_name")),
                "side": clean_text(r.get("side")),
                "from": clean_text(r.get("from")),
                "to": clean_text(r.get("to")),
                "start_time": clean_text(r.get("start_time")),
                "end_time": clean_text(r.get("end_time")),
                "days": days,
                "weeks": weeks,
                "year_round": str(r.get("year_round") or "").lower() == "t",
            }
        )

    meta = {
        "url": f"{BOSTON_SWEEPING_API_URL}?resource_id={BOSTON_SWEEPING_RESOURCE_ID}",
        "authority_url": BOSTON_SWEEPING_SOURCE_URL,
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
        "bytes": total_bytes,
        "sha256": digest.hexdigest(),
        "row_count": len(records),
    }
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "municipality": "boston",
        "source": meta,
        "street_count": len(by_street),
        "row_count": len(records),
        "streets": dict(sorted(by_street.items())),
    }
    return payload, meta


def build() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    raw_streets, street_meta = fetch_arcgis_geojson(
        MASSDOT_ROADS_URL,
        where="MGIS_TOWN='BOSTON'",
        out_fields=(
            "OBJECTID,STREETNAME,STREET_NAME,FM_ST_NAME,TO_ST_NAME,"
            "RDTYPE,ADMIN_TYPE,F_CLASS,FACILITY,JURISDICTN,ROW_WIDTH,LENGTH_FT,MGIS_TOWN"
        ),
    )
    raw_meters, meter_meta = fetch_arcgis_geojson(
        BOSTON_METERS_URL,
        where="1=1",
        out_fields=(
            "objectid,meter_id,pay_policy,tow_away,dir,blk_no,street,"
            "from_intersection,to_intersection,numberofspaces,g_passport_zones,"
            "g_pm_zone,meter_state,space_state"
        ),
    )
    raw_lots, lots_meta = fetch_arcgis_geojson(
        BOSTON_LOTS_URL,
        where="1=1",
        out_fields=(
            "objectid,addressnumber,street,neighborhood,lotnumber,"
            "numberofspaces,numberofevchargingstations,notes,city"
        ),
    )
    sweeping_payload, sweeping_meta = fetch_boston_street_sweeping()

    street_features = [f for raw in raw_streets if (f := normalize_street_feature(raw))]
    meter_features = [f for raw in raw_meters if (f := normalize_meter_feature(raw))]

    origin_lat = 42.345
    grid, cell_size = build_grid_index(street_features, origin_lat)

    def _new_summary():
        return {
            "meter_count_estimate": 0,
            "active_meter_count_estimate": 0,
            "meter_operation_hours": Counter(),
            "meter_max_times": Counter(),
            "match_distances": [],
        }

    street_summaries = defaultdict(_new_summary)
    segment_summaries = defaultdict(_new_summary)
    unmatched = 0
    all_distances = []

    for feature in meter_features:
        props = feature["properties"]
        lon, lat = feature["geometry"]["coordinates"][:2]
        street, dist = nearest_street_grid((lon, lat), grid, cell_size, origin_lat, METER_MATCH_THRESHOLD_METERS)
        if not street or dist > METER_MATCH_THRESHOLD_METERS:
            props["MATCH_CONFIDENCE"] = "unmatched_beyond_threshold"
            unmatched += 1
            continue
        props["MATCHED_STREET"] = street["street_name"] or props.get("STNAME") or ""
        props["MATCHED_STREET_KEY"] = street["street_key"] or normalize_street_name(props.get("STNAME"))
        props["MATCHED_SEGMENT_ID"] = street["segment_id"]
        props["MATCH_DISTANCE_METERS"] = round(dist, 2)
        props["MATCH_CONFIDENCE"] = "nearest_street_approx"
        all_distances.append(dist)
        active = props.get("STATUS") == "In Service"
        for bucket in (street_summaries[props["MATCHED_STREET_KEY"]], segment_summaries[street["segment_id"]]):
            bucket["meter_count_estimate"] += 1
            if active:
                bucket["active_meter_count_estimate"] += 1
                bucket["meter_operation_hours"][props.get("OPERATION_HOURS") or ""] += 1
                bucket["meter_max_times"][props.get("MAX_TIME") or ""] += 1
            bucket["match_distances"].append(dist)

    now = datetime.now(timezone.utc).isoformat()
    streets_geojson = {
        "type": "FeatureCollection",
        "properties": {
            "municipality": "Boston",
            "source_id": MASSDOT_SOURCE_ID,
            "source": street_meta,
            "generated_at_utc": now,
            "feature_count": len(street_features),
        },
        "features": street_features,
    }
    meters_geojson = {
        "type": "FeatureCollection",
        "properties": {
            "municipality": "Boston",
            "source_id": SOURCE_ID,
            "source": meter_meta,
            "generated_at_utc": now,
            "feature_count": len(meter_features),
        },
        "features": meter_features,
    }

    lot_features = []
    for raw in raw_lots:
        props = dict(raw.get("properties") or {})
        if not props.get("street") or props.get("lotnumber") is None:
            continue
        centroid = _polygon_centroid(raw.get("geometry") or {})
        if not centroid:
            continue
        lot_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": centroid},
                "properties": props,
            }
        )
    lots_geojson = {
        "type": "FeatureCollection",
        "properties": {
            "municipality": "Boston",
            "source_id": SOURCE_ID,
            "source": lots_meta,
            "generated_at_utc": now,
            "feature_count": len(lot_features),
        },
        "features": lot_features,
    }

    def _serialize_bucket(bucket: dict, match_conf: str) -> dict:
        return {
            "meter_count_estimate": bucket["meter_count_estimate"],
            "active_meter_count_estimate": bucket["active_meter_count_estimate"],
            "meter_match_confidence": match_conf,
            "meter_operation_hours": counter_to_list(bucket["meter_operation_hours"]),
            "meter_max_times": counter_to_list(bucket["meter_max_times"]),
            "meter_match_distance_meters": summarize_distances(bucket["match_distances"]),
        }

    rules_json = {
        "generated_at_utc": now,
        "municipality": "boston",
        "source_id": SOURCE_ID,
        "sources": {
            "street_centerlines": street_meta,
            "metered_spaces": meter_meta,
            "public_lots": lots_meta,
            "street_sweeping": sweeping_meta,
        },
        "parser_note": (
            "Boston parking meter points are matched to the nearest MassDOT centerline "
            "segment within 45 m. Meters are point evidence only and do not imply whole-street "
            "rules. IPS base_rate ($0.25 coin increment) is intentionally not shown as an hourly rate."
        ),
        "meter_match_threshold_meters": METER_MATCH_THRESHOLD_METERS,
        "meter_match_distance_meters": summarize_distances(all_distances),
        "unmatched_meter_spaces": unmatched,
        "streets": {k: _serialize_bucket(v, "nearest_street_approx") for k, v in sorted(street_summaries.items()) if k},
        "segments": {k: _serialize_bucket(v, "nearest_segment_approx") for k, v in sorted(segment_summaries.items())},
    }

    STREETS_OUTPUT_PATH.write_text(json.dumps(streets_geojson, separators=(",", ":")) + "\n")
    METERS_OUTPUT_PATH.write_text(json.dumps(meters_geojson, separators=(",", ":")) + "\n")
    LOTS_OUTPUT_PATH.write_text(json.dumps(lots_geojson, indent=2) + "\n")
    SWEEPING_OUTPUT_PATH.write_text(json.dumps(sweeping_payload, separators=(",", ":")) + "\n")
    RULES_OUTPUT_PATH.write_text(json.dumps(rules_json, indent=2) + "\n")

    print(f"Boston streets: {len(street_features)}")
    print(f"Boston meters: {len(meter_features)} (unmatched: {unmatched})")
    print(f"Boston municipal lots: {len(lot_features)}")
    print(f"Boston street sweeping rows: {sweeping_payload['row_count']} across {sweeping_payload['street_count']} streets")


if __name__ == "__main__":
    build()
