"""Build Brookline street geometry, meter/accessible evidence, lots, and summaries."""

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
OUTPUT_DIR = BASE_DIR / "data" / "processed" / "brookline"
STREETS_OUTPUT_PATH = OUTPUT_DIR / "streets.geojson"
RULES_OUTPUT_PATH = OUTPUT_DIR / "parking_rules.json"
METERS_OUTPUT_PATH = OUTPUT_DIR / "meters.geojson"
ACCESSIBLE_OUTPUT_PATH = OUTPUT_DIR / "accessible_spaces.geojson"
LOTS_OUTPUT_PATH = OUTPUT_DIR / "lots.geojson"

MASSDOT_ROADS_URL = (
    "https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "MassDOTRoads_gdb/FeatureServer/0/query"
)
BROOKLINE_PARKING_BASE = (
    "https://services1.arcgis.com/Oknk0tvfHOElpgGU/arcgis/rest/services/"
    "Public_Parking_Feeder_Map_New_WFL1/FeatureServer"
)
BROOKLINE_METERS_URL = f"{BROOKLINE_PARKING_BASE}/1/query"
BROOKLINE_SPACES_URL = f"{BROOKLINE_PARKING_BASE}/2/query"
BROOKLINE_LOTS_URL = f"{BROOKLINE_PARKING_BASE}/3/query"
BROOKLINE_SOURCE_URL = "https://www.brooklinema.gov/170/Parking"

SOURCE_ID = "brookline_gis"
MASSDOT_SOURCE_ID = "massgis_massdot_roads_brookline"
METER_MATCH_THRESHOLD_METERS = 45
PAGE_SIZE = 2000


def clean_text(value: object) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return "" if text in {"", " "} else text


def fetch_json(url: str) -> tuple[dict, dict]:
    req = Request(url, headers={"User-Agent": "parkingmap Brookline GIS builder"})
    with urlopen(req, timeout=60) as resp:
        raw = resp.read()
        return json.loads(raw), {
            "url": url,
            "final_url": resp.geturl(),
            "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }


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
        req = Request(url, headers={"User-Agent": "parkingmap Brookline GIS builder"})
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
        "url": base_query_url,
        "where": where,
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
        "bytes": total_bytes,
        "sha256": digest.hexdigest(),
        "feature_count": len(features),
    }
    return features, meta


def round_coords(obj, decimals: int = 6):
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
            "coordinates": round_coords(geom["coordinates"], 6),
        },
        "properties": {
            "STNAME": street_name,
            "MUNICIPALITY": "Brookline",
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


def _format_brookline_hours(start_hr: object, end_hr: object, rate_desc: str) -> str:
    match = re.search(r"(\d{1,2}\s*[AP]M)\s*-\s*(\d{1,2}\s*[AP]M)", rate_desc, re.I)
    if match:
        start_s = re.sub(r"\s+", "", match.group(1).upper())
        end_s = re.sub(r"\s+", "", match.group(2).upper())
        start_s = re.sub(r"^(\d+)([AP]M)$", r"\1:00\2", start_s)
        end_s = re.sub(r"^(\d+)([AP]M)$", r"\1:00\2", end_s)
        return f"{start_s}-{end_s} (Mon-Sat)"
    if isinstance(start_hr, (int, float)) and isinstance(end_hr, (int, float)):
        return f"{int(start_hr)}:00AM-{int(end_hr)}:00PM (Mon-Sat)"
    return "8:00AM-8:00PM (Mon-Sat)"


def normalize_meter_feature(feature: dict) -> dict | None:
    geom = feature.get("geometry")
    if not geom or geom.get("type") != "Point":
        return None
    coords = geom.get("coordinates") or []
    if len(coords) < 2:
        return None
    props = feature.get("properties") or {}
    rate_desc = clean_text(props.get("RATEDESC"))
    permit_only = "permit only" in rate_desc.casefold()
    use_limit = props.get("USE_LIMIT_HRS")
    max_time = f"{int(use_limit)} hour" if isinstance(use_limit, (int, float)) and use_limit > 0 else ""
    rate_hourly = props.get("RATE_HOURLY")
    rate_str = f"{float(rate_hourly):.2f}" if isinstance(rate_hourly, (int, float)) and rate_hourly > 0 else ""
    op_hours = _format_brookline_hours(
        props.get("SERVICE_START_TIME"), props.get("SERVICE_END_TIME"), rate_desc
    )
    meter_id = clean_text(props.get("METERID")) or f"OBJ-{props.get('OBJECTID')}"
    return {
        "type": "Feature",
        "geometry": {
            "type": "Point",
            "coordinates": [round(float(coords[0]), 6), round(float(coords[1]), 6)],
        },
        "properties": {
            "MUNICIPALITY": "Brookline",
            "DATA_SOURCE": SOURCE_ID,
            "PARKING_EVIDENCE": "metered_space",
            "SPACE_ID": meter_id,
            "STATUS": "Permit Only" if permit_only else "In Service",
            "PERMIT_ONLY": permit_only,
            "OPERATION_HOURS": op_hours,
            "MAX_TIME": max_time,
            "RATE": rate_str,
            "RATE_DESC": rate_desc,
            "BLOCK": clean_text(props.get("BLOCK")),
            "MULTISPACE": clean_text(props.get("MULTISPACE")),
            "SOURCE_URL": BROOKLINE_SOURCE_URL,
        },
    }


def normalize_accessible_feature(feature: dict) -> dict | None:
    geom = feature.get("geometry")
    if not geom:
        return None
    centroid = _polygon_centroid(geom)
    if not centroid:
        return None
    props = feature.get("properties") or {}
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": centroid},
        "properties": {
            "MUNICIPALITY": "Brookline",
            "DATA_SOURCE": SOURCE_ID,
            "PARKING_EVIDENCE": "accessible_space",
            "SPACE_ID": f"brookline-acc-{props.get('OBJECTID')}",
            "ACCESS_TYPE": clean_text(props.get("AccessType")) or "Accessible",
            "STNAME": "",
            "SOURCE_URL": BROOKLINE_SOURCE_URL,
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


def build() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    raw_streets, street_meta = fetch_arcgis_geojson(
        MASSDOT_ROADS_URL,
        where="MGIS_TOWN='BROOKLINE'",
        out_fields=(
            "OBJECTID,STREETNAME,STREET_NAME,FM_ST_NAME,TO_ST_NAME,"
            "RDTYPE,ADMIN_TYPE,F_CLASS,FACILITY,JURISDICTN,ROW_WIDTH,LENGTH_FT,MGIS_TOWN"
        ),
    )
    raw_meters, meter_meta = fetch_arcgis_geojson(
        BROOKLINE_METERS_URL,
        where="1=1",
        out_fields=(
            "OBJECTID,METERTYPE,RATECODE,RATEDESC,METERID,MULTISPACE,"
            "USE_LIMIT_HRS,SERVICE_END_TIME,SERVICE_START_TIME,RATE_HOURLY,BLOCK"
        ),
    )
    raw_accessible, acc_meta = fetch_arcgis_geojson(
        BROOKLINE_SPACES_URL,
        where="HAccessible=1",
        out_fields="OBJECTID,HAccessible,AccessType,MeterType",
    )
    raw_lots, lots_meta = fetch_arcgis_geojson(
        BROOKLINE_LOTS_URL,
        where="1=1",
        out_fields=(
            "OBJECTID,NAME,LOCATION,OWNER,METER_NOS,NUM_SPACE,"
            "TIME_LIMIT,OVERNIGHT_RENTAL,OVERNIGHT_GUEST,NOTES,LOT_NUM"
        ),
    )

    street_features = [f for raw in raw_streets if (f := normalize_street_feature(raw))]
    meter_features = [f for raw in raw_meters if (f := normalize_meter_feature(raw))]
    accessible_features = [f for raw in raw_accessible if (f := normalize_accessible_feature(raw))]

    origin_lat = 42.3318
    grid, cell_size = build_grid_index(street_features, origin_lat)

    def _new_summary():
        return {
            "meter_count_estimate": 0,
            "active_meter_count_estimate": 0,
            "accessible_space_count": 0,
            "meter_operation_hours": Counter(),
            "meter_max_times": Counter(),
            "meter_rates": Counter(),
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
        props["MATCHED_STREET"] = street["street_name"]
        props["MATCHED_STREET_KEY"] = street["street_key"]
        props["MATCHED_SEGMENT_ID"] = street["segment_id"]
        props["MATCH_DISTANCE_METERS"] = round(dist, 2)
        props["MATCH_CONFIDENCE"] = "nearest_street_approx"
        all_distances.append(dist)
        is_public_active = not props.get("PERMIT_ONLY")
        for bucket in (street_summaries[street["street_key"]], segment_summaries[street["segment_id"]]):
            bucket["meter_count_estimate"] += 1
            if is_public_active:
                bucket["active_meter_count_estimate"] += 1
                bucket["meter_operation_hours"][props.get("OPERATION_HOURS") or ""] += 1
                bucket["meter_max_times"][props.get("MAX_TIME") or ""] += 1
                bucket["meter_rates"][props.get("RATE") or ""] += 1
            bucket["match_distances"].append(dist)

    for feature in accessible_features:
        props = feature["properties"]
        lon, lat = feature["geometry"]["coordinates"][:2]
        street, dist = nearest_street_grid((lon, lat), grid, cell_size, origin_lat, METER_MATCH_THRESHOLD_METERS)
        if street and dist <= METER_MATCH_THRESHOLD_METERS:
            props["STNAME"] = street["street_name"]
            props["MATCHED_SEGMENT_ID"] = street["segment_id"]
            props["MATCH_DISTANCE_METERS"] = round(dist, 2)
            segment_summaries[street["segment_id"]]["accessible_space_count"] += 1
            street_summaries[street["street_key"]]["accessible_space_count"] += 1

    now = datetime.now(timezone.utc).isoformat()
    streets_geojson = {
        "type": "FeatureCollection",
        "properties": {
            "municipality": "Brookline",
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
            "municipality": "Brookline",
            "source_id": SOURCE_ID,
            "source": meter_meta,
            "generated_at_utc": now,
            "feature_count": len(meter_features),
        },
        "features": meter_features,
    }
    accessible_geojson = {
        "type": "FeatureCollection",
        "properties": {
            "municipality": "Brookline",
            "source_id": SOURCE_ID,
            "source": acc_meta,
            "generated_at_utc": now,
            "feature_count": len(accessible_features),
        },
        "features": accessible_features,
    }

    lot_features = []
    for raw in raw_lots:
        geom = raw.get("geometry")
        centroid = _polygon_centroid(geom or {})
        if not centroid:
            continue
        lot_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": centroid},
                "properties": dict(raw.get("properties") or {}),
            }
        )
    lots_geojson = {
        "type": "FeatureCollection",
        "properties": {
            "municipality": "Brookline",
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
            "accessible_space_count": bucket["accessible_space_count"],
            "meter_match_confidence": match_conf,
            "meter_operation_hours": counter_to_list(bucket["meter_operation_hours"]),
            "meter_max_times": counter_to_list(bucket["meter_max_times"]),
            "meter_rates": counter_to_list(bucket["meter_rates"]),
            "meter_match_distance_meters": summarize_distances(bucket["match_distances"]),
        }

    rules_json = {
        "generated_at_utc": now,
        "municipality": "brookline",
        "source_id": SOURCE_ID,
        "sources": {
            "street_centerlines": street_meta,
            "metered_spaces": meter_meta,
            "accessible_spaces": acc_meta,
            "public_lots": lots_meta,
        },
        "parser_note": (
            "Brookline parking meters and accessible spaces are matched to the nearest "
            "MassDOT centerline segment within 45 m. Townwide baseline: 2-hour daytime "
            "limit Mon-Sat on non-metered streets and 2:00 AM-6:00 AM overnight street "
            "parking ban every night."
        ),
        "meter_match_threshold_meters": METER_MATCH_THRESHOLD_METERS,
        "meter_match_distance_meters": summarize_distances(all_distances),
        "unmatched_meter_spaces": unmatched,
        "streets": {k: _serialize_bucket(v, "nearest_street_approx") for k, v in sorted(street_summaries.items()) if k},
        "segments": {k: _serialize_bucket(v, "nearest_segment_approx") for k, v in sorted(segment_summaries.items())},
    }

    STREETS_OUTPUT_PATH.write_text(json.dumps(streets_geojson, separators=(",", ":")) + "\n")
    METERS_OUTPUT_PATH.write_text(json.dumps(meters_geojson, separators=(",", ":")) + "\n")
    ACCESSIBLE_OUTPUT_PATH.write_text(json.dumps(accessible_geojson, separators=(",", ":")) + "\n")
    LOTS_OUTPUT_PATH.write_text(json.dumps(lots_geojson, indent=2) + "\n")
    RULES_OUTPUT_PATH.write_text(json.dumps(rules_json, indent=2) + "\n")

    print(f"Brookline streets: {len(street_features)}")
    print(f"Brookline meters: {len(meter_features)} (unmatched: {unmatched})")
    print(f"Brookline accessible spaces: {len(accessible_features)}")
    print(f"Brookline municipal lots: {len(lot_features)}")


if __name__ == "__main__":
    build()
